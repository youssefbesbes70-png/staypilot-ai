
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AuditEvent, Incident, IncidentReservation, Message, Reservation, Ticket, TicketReport, utc_now
from ..operations_schemas import ExecutionResult, GuestTicket, ResolutionInput
from ..playbook_schemas import ActionPlan, ActionType, Evidence, ReservationContext, Scope, Trigger
from .audit_service import record
from .context_service import ContextService
from .issue_classifier import CLAUSE, classify_issues
from .playbook_engine import PlaybookEngine
from .ticket_service import ACTIVE, incident_tickets, finish_ticket, report_ticket, validate_ticket


CONFIRMATIONS = {
    "poor_wifi": r"\b(?:now\s+)?(?:the\s+)?(?:wi[ -]?fi|internet)\s+(?:is\s+)?(?:works|working)(?:\s+(?:now|again|perfectly|fine))+\b",
    "broken_shower": r"\bshower\s+(?:is\s+)?(?:works|working)\s+(?:now|again)\b",
    "no_hot_water": r"\bhot water\s+(?:(?:is\s+)?back|(?:is\s+)?(?:works|working)\s+(?:now|again))\b",
    "heating_failure": r"\b(?:heat|heating|heater)\s+(?:is\s+)?(?:works|working)\s+(?:now|again)\b",
    "dirty_bathroom": r"\bbathroom\s+(?:is\s+(?:now\s+clean|clean\s+now)|(?:has been|was)\s+cleaned(?:\s+now)?)\b",
    "dirty_apartment": r"\b(?:apartment|flat)\s+is\s+(?:now\s+clean|clean\s+now)\b",
}
AMBIGUOUS = re.compile(
    r"\b(?:nobody|no one)\s+(?:has\s+)?(?:come|came|arrived)\b|"
    r"^\s*(?:it(?:'s| is)?\s+)?(?:fixed|resolved|works now|working now)[.!]?\s*$",
    re.I,
)
AMBIGUOUS_CONFIRMATION = re.compile(
    r"\?|^\s*(?:if|please|confirm|is|does|can you|could you|when)\b|"
    r"\b(?:not sure|maybe|might|would|should|never|no longer)\b", re.I,
)
CONFIRMATION_PREFIX = re.compile(
    r"\s*(?:(?:i can confirm(?: that)?|yes|thanks|i disconnected and connected again,? and)[,\s]+)?(?:(?:the|my|our)\s+)?",
    re.I,
)
CONFIRMATION_SUFFIX = re.compile(r"[\s,.!]*(?:(?:thanks|thank you)[.!]?)?\s*", re.I)
GUEST_GUIDANCE = {
    "unable_to_enter": "Please use your verified reservation page or message support through your booking platform so we can verify your stay.",
    "lock_failure": "If you feel unsafe, move to a safe place and contact local emergency services.",
    "physical_danger": "Move to safety if you can and call local emergency services from a safe place.",
    "smoke_alarm": "If you see smoke or suspect a fire, leave safely and call local emergency services.",
    "water_leak": "Keep away from the affected area. If there is immediate danger, contact local emergency services.",
    "poor_wifi": "Is one device affected or can none of your devices connect?",
    "no_hot_water": "Is hot water unavailable at all taps or only in the shower? Please leave repairs to our team.",
    "heating_failure": "Which rooms are affected? Does anyone need urgent assistance?",
    "unknown": "Could you tell me what you need help with?",
}


def guest_confirmations(message: str) -> list[str]:
    # Questions, instructions and hypotheticals do not supply closure evidence.
    clauses = [clause for sentence in re.split(r"(?<=[.!?])\s+", message)
               if "?" not in sentence for clause in CLAUSE.split(sentence)]
    detected = []
    for issue, pattern in CONFIRMATIONS.items():
        for clause in clauses:
            match = re.search(pattern, clause, re.I)
            if (
                match and not AMBIGUOUS_CONFIRMATION.search(clause)
                and CONFIRMATION_PREFIX.fullmatch(clause[:match.start()])
                and CONFIRMATION_SUFFIX.fullmatch(clause[match.end():])
            ):
                detected.append(issue)
                break
    return detected


def record_guest_confirmation(
    session: Session, engine: PlaybookEngine, reservation: Reservation,
    message: Message, issue_type: str, *, allow_close=True, ticket_id=None,
) -> tuple[ExecutionResult, str]:
    rule = engine.get_rule(issue_type)
    candidates = select(Ticket).where(
        Ticket.issue_type == issue_type, Ticket.unit_id == reservation.unit_id,
        Ticket.scope == rule.scope, Ticket.status.in_(ACTIVE),
    )
    if rule.scope == Scope.RESERVATION:
        candidates = candidates.where(Ticket.reservation_id == reservation.id)
    else:
        candidates = candidates.join(IncidentReservation, IncidentReservation.incident_id == Ticket.incident_id)
        candidates = candidates.where(IncidentReservation.reservation_id == reservation.id)
    if ticket_id is not None:
        candidates = candidates.where(Ticket.id == ticket_id)
    tickets = session.scalars(candidates).all()
    if len(tickets) != 1:
        return ExecutionResult(issue_type=issue_type, rule_id=rule.id, outcome="clarification_requested"), (
            f"Thanks for the update about {rule.name.lower()}. I could not identify an active request for your stay."
        )
    ticket = tickets[0]
    validate_ticket(session, ticket)
    record(session, "resolution_evidence_received", "Recorded a guest confirmation scoped to this stay.",
           actor="guest", reservation_id=reservation.id, ticket_id=ticket.id,
           incident_id=ticket.incident_id, conversation_id=message.conversation_id,
           evidence=[Evidence.GUEST], message_id=message.id, rule_id=rule.id)
    if session.get(TicketReport, (ticket.id, message.id)) is None:
        session.add(TicketReport(ticket_id=ticket.id, message_id=message.id, reservation_id=reservation.id))
    ticket.updated_at = utc_now()
    if ticket.scope == Scope.RESERVATION:
        ticket.resolution_evidence = sorted(set(ticket.resolution_evidence or []) | {Evidence.GUEST})
    incident = session.get(Incident, ticket.incident_id) if ticket.incident_id else None
    isolated_wifi = (
        issue_type == "poor_wifi" and incident is not None
        and ticket.owner == "queue:maintenance"
        and ticket.status in {"assigned", "escalated"}
        and session.scalar(select(AuditEvent.id).where(
            AuditEvent.ticket_id == ticket.id, AuditEvent.actor == "operator",
            AuditEvent.event_type.in_(["ticket_status_changed", "ownership_changed", "ticket_escalated"])
        ).limit(1)) is None
        and [link.reservation_id for link in session.scalars(select(IncidentReservation).where(
            IncidentReservation.incident_id == incident.id))] == [reservation.id]
        and [work.id for work in incident_tickets(session, incident) if work.status in ACTIVE] == [ticket.id]
    )
    if allow_close and (ticket.scope == Scope.RESERVATION or isolated_wifi) and engine.evaluate_resolution(
        issue_type, {Evidence.GUEST}
    ).ready_for_review:
        finish_ticket(session, ticket, ResolutionInput(
            evidence={Evidence.GUEST}, note="Guest confirmed the issue was resolved for their stay."
        ), "guest")
        if isolated_wifi:
            incident.status = ticket.status
            incident.resolved_at = ticket.resolved_at
            incident.resolution_evidence = ticket.resolution_evidence
            record(session, "incident_resolved", "Closed isolated pending Wi-Fi work on guest evidence.",
                   actor="guest", incident_id=incident.id, reservation_id=reservation.id)
        outcome, response = "ticket_resolved", f"Thanks for confirming. I marked request {ticket.reference} resolved."
    else:
        outcome = "confirmation_recorded"
        response = (f"I recorded your update on {ticket.reference}. Our team still needs to verify "
                    "restoration before closing the shared request." if ticket.scope == Scope.UNIT else
                    f"I recorded your update on {ticket.reference}. The request remains open pending staff review.")
    return ExecutionResult(
        issue_type=issue_type, rule_id=rule.id, outcome=outcome,
        ticket=GuestTicket.model_validate(ticket),
    ), response


def execute_plan(
    session: Session, engine: PlaybookEngine, reservation: Reservation, message: Message,
    plan: ActionPlan, contexts: ContextService,
) -> tuple[ExecutionResult, str]:
    rule = engine.get_rule(plan.issue_type)
    if plan.human_review_required:
        record(session, "human_action_required", "The rule requires a human decision.",
               reservation_id=reservation.id, conversation_id=message.conversation_id,
               rule_id=rule.id, approval_required=plan.human_approval_required)
    ticket = None
    source = None
    if rule.ticket_required and plan.ticket_required and plan.action not in {ActionType.CLARIFY, ActionType.REVIEW}:
        ticket, reused = report_ticket(session, reservation, message, rule, plan)
        outcome = "ticket_reused" if reused else "ticket_created"
        department = {
            "guest_support": "Guest Communication", "guest_comm_de_at": "Guest Communication",
            "property_management_de": "Property Management", "property_management_at": "Property Management",
            "cleancrew_berlin": "Housekeeping", "sauber_co_wien": "Housekeeping",
        }.get(ticket.assigned_team, (ticket.assigned_team or "support").replace("_", " ").capitalize())
        response = (f"{ticket.title} is already recorded under {ticket.reference}. "
                    f"I added your update. Its current status is {ticket.status.replace('_', ' ')}."
                    if reused else f"{department} can review {ticket.title.lower()} under {ticket.reference}.")
        if plan.issue_type == "no_hot_water" and not reused and plan.action not in {ActionType.ESCALATE, ActionType.TROUBLESHOOT}:
            response += " " + GUEST_GUIDANCE["no_hot_water"]
        if plan.escalation.required:
            response += " I flagged it for urgent human review."
        if plan.action in {ActionType.ESCALATE, ActionType.TROUBLESHOOT}:
            guidance = GUEST_GUIDANCE.get(plan.issue_type)
            if guidance:
                response += " " + guidance
        if plan.troubleshooting_steps:
            response += " " + " ".join(plan.troubleshooting_steps)
    elif plan.action == ActionType.REVIEW:
        outcome = "human_review_requested"
        response = "I recorded your request for human review. Any refund or booking decision requires approval."
        question = "How do I cancel my stay?"
        if rule.issue_type == "payment_dispute" and re.search(r"\bcancel(?:lation)?\b", message.body, re.I):
            guidance = contexts.public_faq.get(question)
            if guidance:
                source = "Synthetic demo FAQ — " + question
                response += " " + guidance
    elif plan.action == ActionType.TROUBLESHOOT:
        outcome = "guidance_provided"
        response = " ".join([GUEST_GUIDANCE.get(plan.issue_type,
            "Check the instructions in your reservation guide or ask support to verify them."), *plan.troubleshooting_steps])
    else:
        outcome = "clarification_requested"
        response = (
            GUEST_GUIDANCE["unknown"] if rule.issue_type == "unknown"
            else f"Please share more detail about {rule.name.lower()} so support can review it."
        )
        question = "How can I get an invoice for my stay?"
        if rule.issue_type == "unknown" and re.fullmatch(
            r"\s*how (?:can|do) i (?:get|request) (?:an?|my) invoice(?: for my stay)?[?.]?\s*",
            message.body, re.I,
        ):
            guidance = contexts.public_faq.get(question)
            if guidance:
                outcome, response = "guidance_provided", guidance
                source = "Synthetic demo FAQ — " + question
    if source:
        record(session, "knowledge_guidance_provided", "Selected a demo-allowlisted FAQ answer.",
               conversation_id=message.conversation_id, rule_id=rule.id, source=source)
    return ExecutionResult(
        issue_type=plan.issue_type, rule_id=rule.id, outcome=outcome,
        ticket=GuestTicket.model_validate(ticket) if ticket else None,
        human_review_required=plan.human_review_required,
        human_approval_required=plan.human_approval_required,
        guidance_source=source,
    ), response


def execute_message(
    session: Session, engine: PlaybookEngine, reservation: Reservation, message: Message,
    context: ReservationContext, contexts: ContextService, *,
    identified=None, confirmed=None, handoff=False,
) -> tuple[list[ExecutionResult], list[str]]:
    if handoff:
        record(session, "human_action_required", "Guest requested human assistance.",
               reservation_id=reservation.id, conversation_id=message.conversation_id)
        return [ExecutionResult(issue_type="unknown", rule_id=engine.get_rule("unknown").id,
            outcome="human_review_requested", human_review_required=True)], [
            "I recorded your request for human assistance for the support team."
        ]
    classifications = classify_issues(message.body) if identified is None else identified
    active_issues = {item.issue_type for item in classifications if item.issue_type != "unknown"}
    confirmations = [issue for issue in (guest_confirmations(message.body) if confirmed is None else confirmed)
                     if issue not in active_issues]
    if confirmations:
        classifications = [item for item in classifications if item.issue_type != "unknown"]
    results, responses = [], []
    for issue in confirmations:
        result, response = record_guest_confirmation(session, engine, reservation, message, issue)
        results.append(result)
        responses.append(response)
    danger = "physical_danger" in active_issues
    classifications.sort(key=lambda item: engine.get_rule(item.issue_type).priority != "urgent")
    for classification in classifications:
        issue_type = classification.issue_type
        plan = engine.build_action_plan(issue_type, context, {Trigger.DANGER} if danger else ())
        record(session, "issue_detected", "Matched a canonical issue signal.",
               conversation_id=message.conversation_id, issue_type=issue_type, message_id=message.id)
        record(session, "playbook_rule_selected", "Selected a playbook rule for the issue.",
               conversation_id=message.conversation_id, rule_id=plan.rule_id, action=plan.action)
        result, response = execute_plan(session, engine, reservation, message, plan, contexts)
        results.append(result)
        responses.append(response)
    if not responses or (not active_issues and not confirmations and AMBIGUOUS.search(message.body)):
        clarification = "Which issue are you updating, and is it still happening for your stay?"
        if not results:
            rule = engine.get_rule("unknown")
            results.append(ExecutionResult(
                issue_type="unknown", rule_id=rule.id, outcome="clarification_requested"
            ))
        responses = [clarification]
    return results, responses
