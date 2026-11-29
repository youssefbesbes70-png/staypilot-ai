
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Conversation, IncidentReservation, Message, Reservation, Ticket, TicketReport, utc_now
from ..operations_schemas import Assignment, ResolutionInput, Status, StatusUpdate
from ..playbook_schemas import ActionPlan, Evidence, PlaybookRule, Priority, Scope
from .audit_service import record
from .incident_service import TERMINAL, get_incident, incident_tickets, register_report
from .operations_errors import OperationError
from .playbook_engine import PlaybookEngine


ACTIVE = {
    Status.OPEN, Status.ASSIGNED, Status.IN_PROGRESS, Status.WAITING_FOR_GUEST,
    Status.WAITING_FOR_TEAM, Status.ESCALATED,
}
TRANSITIONS = {
    Status.OPEN: ACTIVE - {Status.OPEN},
    Status.ASSIGNED: ACTIVE - {Status.OPEN, Status.ASSIGNED},
    Status.IN_PROGRESS: ACTIVE - {Status.OPEN, Status.IN_PROGRESS},
    Status.WAITING_FOR_GUEST: ACTIVE - {Status.OPEN, Status.WAITING_FOR_GUEST},
    Status.WAITING_FOR_TEAM: ACTIVE - {Status.OPEN, Status.WAITING_FOR_TEAM},
    Status.ESCALATED: ACTIVE - {Status.OPEN, Status.ESCALATED},
    Status.RESOLVED: {Status.CLOSED},
    Status.CLOSED: set(),
}
PRIORITY_LEVEL = {Priority.NORMAL: 0, Priority.HIGH: 1, Priority.URGENT: 2}


def set_next_step(ticket: Ticket) -> None:
    action = {
        Status.OPEN: "Review the request",
        Status.ASSIGNED: "Review and plan the work",
        Status.IN_PROGRESS: "Record progress and verification",
        Status.WAITING_FOR_GUEST: "Wait for guest clarification or confirmation",
        Status.WAITING_FOR_TEAM: "Wait for team verification",
        Status.ESCALATED: "Review promptly and confirm the next safe action",
        Status.RESOLVED: "Review the record for closure",
        Status.CLOSED: "No follow-up pending",
    }
    ticket.next_actor = "guest" if ticket.status == Status.WAITING_FOR_GUEST else ticket.owner
    ticket.next_action = action[ticket.status]
    if ticket.status in {Status.OPEN, Status.ASSIGNED, Status.ESCALATED}:
        ticket.next_action = {
            "missing_supplies": "Check stock and coordinate delivery with housekeeping.",
            "dirty_bathroom": "Coordinate housekeeping review and cleaning.",
            "no_hot_water": "Verify affected taps and identify unit or shared equipment.",
            "unable_to_enter": "Verify check-in eligibility and the authorized access fallback.",
            "physical_danger": "Confirm the guest is safe and alert the responsible duty team.",
        }.get(ticket.issue_type, ticket.next_action)


def get_ticket(session: Session, ticket_id: int) -> Ticket:
    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        raise OperationError("Ticket not found", 404)
    validate_ticket(session, ticket)
    return ticket


def validate_ticket(session: Session, ticket: Ticket) -> None:
    if ticket.scope == Scope.RESERVATION:
        reservation = session.get(Reservation, ticket.reservation_id) if ticket.reservation_id else None
        if reservation is None or reservation.unit_id != ticket.unit_id or ticket.incident_id is not None:
            raise OperationError("Ticket and reservation relationships are inconsistent")
    elif ticket.scope == Scope.UNIT:
        if ticket.reservation_id is not None:
            raise OperationError("Unit tickets cannot be assigned to a single reservation")
        if ticket.incident_id is not None:
            incident = get_incident(session, ticket.incident_id)
            if incident.unit_id != ticket.unit_id or incident.issue_type != ticket.issue_type:
                raise OperationError("Ticket and incident relationships are inconsistent")
    else:
        raise OperationError("Unknown ticket scope")


def report_ticket(
    session: Session, reservation: Reservation, message: Message,
    rule: PlaybookRule, plan: ActionPlan,
) -> tuple[Ticket, bool]:
    conversation = session.get(Conversation, message.conversation_id)
    if conversation is None or conversation.reservation_id != reservation.id or message.role != "guest":
        raise OperationError("Guest report does not belong to the reservation")
    if (rule.id, rule.scope, rule.issue_type) != (plan.rule_id, plan.scope, plan.issue_type):
        raise OperationError("Action plan does not match the approved rule")
    if not rule.ticket_required or not plan.ticket_required:
        raise OperationError("Action plan does not authorize a ticket")
    incident = None
    query = select(Ticket).where(
        Ticket.scope == rule.deduplication_policy,
        Ticket.unit_id == reservation.unit_id,
        Ticket.issue_type == rule.issue_type,
        Ticket.status.in_(ACTIVE),
    )
    if rule.scope == Scope.UNIT:
        incident = register_report(session, reservation, conversation.id, rule, plan)
        query = query.where(Ticket.incident_id == incident.id, Ticket.reservation_id.is_(None))
    else:
        query = query.where(Ticket.reservation_id == reservation.id)
    matches = session.scalars(query).all()
    if len(matches) > 1:
        raise OperationError("Multiple active tickets require staff review")
    reused = bool(matches)
    if reused:
        ticket = matches[0]
        validate_ticket(session, ticket)
    else:
        team = plan.escalation.team or plan.team
        ticket = Ticket(
            issue_type=rule.issue_type, rule_id=rule.id, title=rule.name, description=rule.description,
            category=rule.category, scope=rule.scope, unit_id=reservation.unit_id,
            reservation_id=reservation.id if rule.scope == Scope.RESERVATION else None,
            incident_id=incident.id if incident else None, priority=plan.priority,
            status=Status.ASSIGNED, assigned_team=team, owner=f"queue:{team}",
        )
        session.add(ticket)
        session.flush()

    audit_context = {
        "ticket_id": ticket.id, "conversation_id": conversation.id,
        "incident_id": ticket.incident_id, "reservation_id": reservation.id, "rule_id": rule.id,
    }
    record(
        session, "ticket_reused" if reused else "ticket_created",
        "Reused active work with the same scope and issue." if reused else "Created and assigned internal work.",
        **audit_context,
    )
    if PRIORITY_LEVEL.get(ticket.priority, -1) < PRIORITY_LEVEL[plan.priority]:
        previous = ticket.priority
        ticket.priority = plan.priority
        record(session, "priority_changed", "Raised priority based on the current report.",
               previous=previous, priority=ticket.priority, **audit_context)
    if plan.escalation.required and plan.action != "request_human_review":
        if plan.escalation.team and ticket.assigned_team != plan.escalation.team:
            ticket.assigned_team = plan.escalation.team
            ticket.owner = f"queue:{plan.escalation.team}"
            record(session, "ownership_changed", "Transferred internal ownership for escalation.",
                   team=ticket.assigned_team, **audit_context)
        ticket.status = Status.ESCALATED
        ticket.escalation_reason = ", ".join(plan.escalation.reasons)
        record(session, "ticket_escalated", "Flagged the issue for human escalation.", **audit_context)
    elif reused and ticket.status == Status.WAITING_FOR_GUEST:
        ticket.status = Status.ASSIGNED
        record(session, "ticket_status_changed", "Guest follow-up returned work to its owner.",
               status=ticket.status, **audit_context)

    ticket.updated_at = utc_now()
    set_next_step(ticket)
    if incident:
        incident.owner = ticket.owner
        incident.assigned_team = ticket.assigned_team
        incident.priority = ticket.priority
        if ticket.status == Status.ESCALATED:
            incident.status = Status.ESCALATED
    session.add(TicketReport(ticket_id=ticket.id, message_id=message.id, reservation_id=reservation.id))
    return ticket, reused


def change_status(session: Session, ticket: Ticket, change: StatusUpdate) -> None:
    if change.status not in TRANSITIONS.get(ticket.status, set()):
        raise OperationError("Invalid ticket status transition. Use the resolution action with evidence.")
    if change.status == Status.ESCALATED and not change.reason:
        raise OperationError("Escalation requires a reason", 422)
    previous = ticket.status
    ticket.status = change.status
    set_next_step(ticket)
    if change.status == Status.ESCALATED:
        ticket.escalation_reason = change.reason
        if ticket.incident_id:
            get_incident(session, ticket.incident_id).status = Status.ESCALATED
        record(session, "ticket_escalated", "Operator escalated internal work.",
               actor="operator", ticket_id=ticket.id, incident_id=ticket.incident_id)
    record(session, "ticket_status_changed", "Operator changed the ticket lifecycle state.",
           actor="operator", ticket_id=ticket.id, incident_id=ticket.incident_id,
           previous=previous, status=change.status)


def assign_ticket(session: Session, ticket: Ticket, assignment: Assignment) -> None:
    if ticket.status not in ACTIVE:
        raise OperationError("Only active tickets can be assigned")
    targets = [ticket]
    if ticket.incident_id:
        incident = get_incident(session, ticket.incident_id)
        if incident.status in TERMINAL:
            raise OperationError("The linked incident is already finished")
        targets = [linked for linked in incident_tickets(session, incident) if linked.status in ACTIVE]
        incident.assigned_team = assignment.team
        incident.owner = assignment.owner
    for target in targets:
        if target.status == Status.OPEN:
            target.status = Status.ASSIGNED
        target.assigned_team = assignment.team
        target.owner = assignment.owner
        set_next_step(target)
        record(session, "ownership_changed", "Operator assigned an internal team and owner.",
               actor="operator", ticket_id=target.id, incident_id=target.incident_id, team=assignment.team)


def required_evidence(engine: PlaybookEngine, issue_type: str | None) -> list[Evidence]:
    return [item.evidence for item in engine.get_rule(issue_type or "unknown").resolution_conditions]


def validate_evidence(engine: PlaybookEngine, issue_type: str | None, evidence: set[Evidence]) -> None:
    required = set(required_evidence(engine, issue_type))
    if not required.issubset(evidence):
        raise OperationError("Missing required evidence: " + ", ".join(sorted(required - evidence)), 422)


def finish_ticket(
    session: Session, ticket: Ticket, resolution: ResolutionInput, actor: str
) -> None:
    ticket.resolution_evidence = sorted(resolution.evidence)
    ticket.status = Status.RESOLVED
    ticket.resolved_at = utc_now()
    ticket.resolution = resolution.note
    set_next_step(ticket)
    for event_type, explanation in (
        ("resolution_evidence_received", "Recorded the evidence types for the work item."),
        ("ticket_resolved", "Resolved the work item after its evidence requirements were met."),
    ):
        record(session, event_type, explanation, actor=actor, ticket_id=ticket.id,
               incident_id=ticket.incident_id, evidence=ticket.resolution_evidence)


def resolve_ticket(
    session: Session, engine: PlaybookEngine, ticket: Ticket, resolution: ResolutionInput
) -> None:
    if ticket.incident_id:
        raise OperationError("Resolve the associated master incident to update linked work")
    if ticket.status not in ACTIVE:
        raise OperationError("Only active tickets can be resolved")
    validate_evidence(engine, ticket.issue_type, resolution.evidence)
    finish_ticket(session, ticket, resolution, "operator")


def resolve_incident(
    session: Session, engine: PlaybookEngine, incident_id: int, resolution: ResolutionInput
) -> None:
    incident = get_incident(session, incident_id)
    if incident.status in TERMINAL:
        raise OperationError("Incident is already finished")
    if not (resolution.evidence & {Evidence.STAFF, Evidence.SAFETY}):
        raise OperationError("Unit incidents require staff repair verification or safety clearance", 422)
    validate_evidence(engine, incident.issue_type, resolution.evidence)
    # Validate all links and evidence before touching any work item.
    for link in session.scalars(select(IncidentReservation).where(
        IncidentReservation.incident_id == incident.id
    )):
        reservation = session.get(Reservation, link.reservation_id)
        if reservation is None or reservation.unit_id != incident.unit_id:
            raise OperationError("An affected reservation belongs to a different unit")
    tickets = incident_tickets(session, incident)
    active = [ticket for ticket in tickets if ticket.status in ACTIVE]
    if not active:
        raise OperationError("Incident has no active work to resolve")
    for ticket in active:
        validate_evidence(engine, ticket.issue_type, resolution.evidence)
    for ticket in active:
        finish_ticket(session, ticket, resolution, "operator")
    incident.status = Status.RESOLVED
    incident.resolved_at = utc_now()
    incident.resolution_evidence = sorted(resolution.evidence)
    record(session, "incident_resolved", "Verified evidence and resolved linked work atomically.",
           actor="operator", incident_id=incident.id, evidence=incident.resolution_evidence)
