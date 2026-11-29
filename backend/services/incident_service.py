
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Incident, IncidentReservation, Reservation, Ticket, utc_now
from ..operations_schemas import Status
from ..playbook_schemas import ActionPlan, PlaybookRule, Scope
from .audit_service import record
from .operations_errors import OperationError


TERMINAL = (Status.RESOLVED, Status.CLOSED)


def get_incident(session: Session, incident_id: int) -> Incident:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise OperationError("Incident not found", 404)
    return incident


def register_report(
    session: Session, reservation: Reservation, conversation_id: int,
    rule: PlaybookRule, plan: ActionPlan,
) -> Incident:
    if rule.scope != Scope.UNIT or plan.scope != Scope.UNIT or plan.issue_type != rule.issue_type:
        raise OperationError("Incident requires a matching unit-scoped rule")
    matches = session.scalars(select(Incident).where(
        Incident.unit_id == reservation.unit_id,
        Incident.issue_type == rule.issue_type,
        Incident.status.not_in(TERMINAL),
    )).all()
    if len(matches) > 1:
        raise OperationError("Multiple active incidents require staff review")
    now = utc_now()
    if matches:
        incident = matches[0]
    else:
        team = plan.escalation.team or plan.team
        incident = Incident(
            unit_id=reservation.unit_id, issue_type=rule.issue_type, title=rule.name,
            priority=plan.priority, assigned_team=team, owner=f"queue:{team}",
            first_reported_at=now, report_count=0,
        )
        session.add(incident)
        session.flush()
        record(session, "incident_created", "Opened a unit incident for the canonical issue.",
               incident_id=incident.id, conversation_id=conversation_id, rule_id=rule.id)
    if session.get(IncidentReservation, (incident.id, reservation.id)) is None:
        session.add(IncidentReservation(incident_id=incident.id, reservation_id=reservation.id))
        record(session, "reservation_linked", "Linked this reservation to the unit incident.",
               incident_id=incident.id, reservation_id=reservation.id, conversation_id=conversation_id)
    incident.last_reported_at = now
    incident.report_count += 1
    return incident


def incident_tickets(session: Session, incident: Incident) -> list[Ticket]:
    tickets = list(session.scalars(select(Ticket).where(
        Ticket.incident_id == incident.id
    ).order_by(Ticket.id)))
    if any(
        ticket.scope != Scope.UNIT or ticket.unit_id != incident.unit_id
        or ticket.reservation_id is not None or ticket.issue_type != incident.issue_type
        for ticket in tickets
    ):
        raise OperationError("Incident and ticket relationships are inconsistent")
    return tickets
