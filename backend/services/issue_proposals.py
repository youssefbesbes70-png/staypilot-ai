import re
from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select

from ..agents.grounding import PRIVATE, active_work, retrieval
from ..agents.schemas import GroundingSource
from ..models import IssueProposal, Message, Ticket, TicketReport, utc_now
from ..playbook_schemas import ActionType, Priority, StrictModel, Team, Trigger
from .action_executor import guest_confirmations
from .audit_service import record
from .issue_classifier import classify_issues
from .operations_errors import OperationError
from .ticket_service import report_ticket, validate_ticket


class ProposalEvidence(StrictModel):
    message_id: int
    excerpt: str
    intent: Literal["report", "ongoing", "recurrence", "resolved"]
    urgency: str | None = None
    discrepancy: str | None = None


class ProposalView(StrictModel):
    id: int
    issue_type: str
    title: str
    status: Literal["pending", "accepted", "dismissed", "existing"]
    ticket_reference: str | None
    team: Team
    priority: Priority
    source: GroundingSource
    next_action: str
    can_create: bool
    evidence: list[ProposalEvidence]
    missing_information: list[str]


URGENCY_SIGNAL = re.compile(r"\b(?:urgent(?:ly)?|emergency|immediately|right now|asap)\b", re.I)
SAFETY_ISSUES = {"physical_danger", "smoke_alarm", "unable_to_enter", "lock_failure"}


def proposals_for(session, conversation_id):
    return list(session.scalars(select(IssueProposal).where(
        IssueProposal.conversation_id == conversation_id
    ).order_by(IssueProposal.id)))


def stay_discrepancy(context, at: datetime):
    try:
        local = at.replace(tzinfo=UTC).astimezone(ZoneInfo(context.timezone or "Europe/Berlin"))
    except ZoneInfoNotFoundError:
        local = at
    day = local.date()
    clock = local.time()
    if day == context.check_in and context.check_in_time and clock < context.check_in_time:
        return f"Arrival is before the scheduled {context.check_in_time:%H:%M} local check-in. Verify early arrival eligibility."
    if (day < context.check_in or day > context.check_out
        or (day == context.check_out and context.check_out_time and clock >= context.check_out_time)):
        return "Message received outside the booked stay window. Verify the affected stay and timing."
    if context.status in {"cancelled", "canceled", "no_show"}:
        return "Reservation is marked inactive. Verify the affected stay before acting."
    return None


def collect_evidence(session, engine, reservation, message, context, decision):
    existing = {row.issue_type: row for row in proposals_for(session, message.conversation_id)}
    active = {}
    for ticket in active_work(session, reservation.id):
        rule = engine.get_rule(ticket.issue_type)
        if ticket.issue_type == rule.issue_type and ticket.unit_id == reservation.unit_id and ticket.scope == rule.scope:
            validate_ticket(session, ticket)
            active.setdefault(ticket.issue_type, []).append(ticket)
    findings = {item.issue_type: item for item in decision.report.findings} if decision else {}
    identified = decision.identified if decision else None
    reports = {item.issue_type for item in (
        classify_issues(message.body) if identified is None else identified
    ) if item.issue_type != "unknown"}
    confirmations = decision.confirmed if decision else None
    resolved = set(guest_confirmations(message.body) if confirmations is None else confirmations) - reports
    discrepancy = stay_discrepancy(context, message.created_at)
    for issue in sorted(reports | resolved):
        proposal = existing.get(issue)
        tickets = active.get(issue, [])
        if issue in resolved and proposal is None and not tickets:
            continue
        if proposal is None:
            linked = tickets[0] if len(tickets) == 1 else None
            proposal = IssueProposal(conversation_id=message.conversation_id, issue_type=issue,
                                     status="existing" if linked else "pending",
                                     ticket_id=linked.id if linked else None, evidence=[])
            session.add(proposal)
        finding = findings.get(issue)
        intent = "resolved" if issue in resolved else (
            finding.intent if finding and finding.intent in {"ongoing", "recurrence"} else
            "ongoing" if proposal.evidence or tickets else "report"
        )
        excerpt = finding.evidence if finding and finding.evidence.casefold() in message.body.casefold() else message.body
        if PRIVATE.search(message.body):
            excerpt = "Sensitive text withheld. Review the original message in the staff conversation."
        urgency = None
        if issue not in resolved:
            if issue in SAFETY_ISSUES:
                urgency = "Immediate safety review"
            elif (finding and finding.urgency_signal) or URGENCY_SIGNAL.search(message.body):
                urgency = "Urgency indicated in the guest message"
        proposal.evidence = [*proposal.evidence, ProposalEvidence(
            message_id=message.id, excerpt=excerpt[:280], intent=intent, urgency=urgency,
            discrepancy=discrepancy or ("Several active requests match. Verify the intended request." if len(tickets) > 1 else None),
        ).model_dump()]
        proposal.updated_at = utc_now()
        session.flush()
        record(session, "handoff_issue_evidence", "Recorded a reported issue for staff review.",
               conversation_id=message.conversation_id, ticket_id=proposal.ticket_id,
               proposal_id=proposal.id, issue_type=issue, message_id=message.id, intent=intent,
               mode=decision.report.mode if decision else "deterministic")


def proposal_plan(proposal, engine, context):
    return engine.build_action_plan(proposal.issue_type, context,
                                    {Trigger.DANGER} if proposal.issue_type == "physical_danger" else ())


def ticket_allowed(plan):
    return plan.ticket_required and plan.action not in {ActionType.REVIEW, ActionType.CLARIFY}


def proposal_view(session, proposal, engine, context):
    plan = proposal_plan(proposal, engine, context)
    evidence = [ProposalEvidence.model_validate(item) for item in proposal.evidence]
    reported_resolved = evidence[-1].intent == "resolved"
    can_create = proposal.status == "pending" and ticket_allowed(plan) and not reported_resolved
    ticket = session.get(Ticket, proposal.ticket_id) if proposal.ticket_id else None
    if reported_resolved:
        action = "Verify the guest’s reported resolution before taking further action."
    elif proposal.status in {"accepted", "existing"} and ticket:
        action = ticket.next_action
    elif proposal.status == "dismissed":
        action = "The operator dismissed this proposal."
    elif can_create:
        action = ("Review promptly and create or reuse an escalated internal request."
                  if plan.escalation.required else
                  "Review the evidence and create or reuse an internal request for the responsible team.")
    else:
        action = "Review the report and clarify the missing information with the guest."
    return ProposalView(id=proposal.id, issue_type=proposal.issue_type,
                        title=engine.get_rule(proposal.issue_type).name, status=proposal.status,
                        ticket_reference=ticket.reference if ticket else None,
                        team=plan.escalation.team or plan.team, priority=plan.priority,
                        source=retrieval([proposal.issue_type], engine)[0], next_action=action,
                        can_create=can_create, evidence=evidence,
                        missing_information=list(dict.fromkeys([
                            *plan.missing_information, *(item.discrepancy for item in evidence if item.discrepancy),
                        ])))


def decide_proposal(session, conversation, proposal, action, engine, context):
    target = "accepted" if action == "create" else "dismissed"
    if proposal.status == target:
        return
    if conversation.support_mode != "human" or not conversation.support_owner:
        raise OperationError("Accept ownership before deciding on an issue proposal")
    if proposal.status != "pending":
        raise OperationError("This issue proposal has already been reviewed")
    if action == "create":
        plan = proposal_plan(proposal, engine, context)
        if not ticket_allowed(plan) or proposal.evidence[-1]["intent"] == "resolved":
            raise OperationError("Review the evidence before creating a request")
        messages = [session.get(Message, item["message_id"]) for item in proposal.evidence
                    if item["intent"] != "resolved"]
        if not messages or any(not item or item.conversation_id != conversation.id or item.role != "guest" for item in messages):
            raise OperationError("The report is outside this conversation")
        rule = engine.get_rule(proposal.issue_type)
        ticket, _ = report_ticket(session, conversation.reservation, messages[0], rule, plan)
        from .operational_cases import attach_work, cases_for
        case = next((row for row in cases_for(session, conversation.reservation_id)
                     if proposal.issue_type in row.symptoms), None)
        if case:
            attach_work(session, case, ticket.id)
        for message in messages[1:]:
            if session.get(TicketReport, (ticket.id, message.id)) is None:
                session.add(TicketReport(ticket_id=ticket.id, message_id=message.id,
                                         reservation_id=conversation.reservation_id))
        proposal.ticket_id = ticket.id
    proposal.status = target
    proposal.updated_at = conversation.updated_at = utc_now()
    record(session, f"issue_proposal_{target}", "Operator reviewed the reported issue.",
           actor="operator", conversation_id=conversation.id, ticket_id=proposal.ticket_id,
           proposal_id=proposal.id, issue_type=proposal.issue_type)
