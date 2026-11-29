
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from ..models import AuditEvent, Incident, IncidentReservation, Ticket, TicketReport
from ..operations_schemas import (
    Assignment, AuditView, ConversationView, IncidentView, OperationsSummary, ProcessRequest,
    ProcessResult, ResolutionInput, Status, StatusUpdate, TicketDetail, TicketView,
)
from ..playbook_schemas import Priority, Team
from ..services import conversation_service, incident_service, ticket_service
from ..services.operational_priority import latest_assessments, ticket_rank
from ..services.operational_cases import sync_case_closure
from .playbook import database_session


router = APIRouter(prefix="/api", tags=["Operations"])
Database = Annotated[Session, Depends(database_session)]
Id = Annotated[int, Path(gt=0)]


def ticket_detail(session: Session, request: Request, ticket: Ticket) -> TicketDetail:
    message_ids = session.scalars(select(TicketReport.message_id).where(
        TicketReport.ticket_id == ticket.id
    ).order_by(TicketReport.message_id)).all()
    return TicketDetail(
        **TicketView.model_validate(ticket).model_copy(update={
            "assessment": latest_assessments(session, [ticket.id]).get(ticket.id)
        }).model_dump(),
        source_message_ids=list(message_ids),
        required_evidence=ticket_service.required_evidence(request.app.state.playbook_engine, ticket.issue_type),
        allowed_statuses=sorted(ticket_service.TRANSITIONS.get(ticket.status, set())),
        guest_confirmation_count=session.scalar(select(func.count(func.distinct(
            AuditEvent.details["reservation_id"].as_integer()
        ))).where(AuditEvent.ticket_id == ticket.id, AuditEvent.actor == "guest",
                  AuditEvent.event_type == "resolution_evidence_received")) or 0,
    )


def incident_detail(session: Session, request: Request, incident: Incident) -> IncidentView:
    affected = session.scalars(select(IncidentReservation.reservation_id).where(
        IncidentReservation.incident_id == incident.id
    ).order_by(IncidentReservation.reservation_id)).all()
    timeline = session.scalars(select(AuditEvent).where(
        AuditEvent.details["incident_id"].as_integer() == incident.id
    ).order_by(AuditEvent.id)).all()
    engine = request.app.state.playbook_engine
    evidence = ticket_service.required_evidence(engine, incident.issue_type)
    tickets = incident_service.incident_tickets(session, incident)
    # Include requirements for any active linked work and the unit verification gate.
    required = set(evidence)
    for ticket in tickets:
        if ticket.status in ticket_service.ACTIVE:
            required.update(ticket_service.required_evidence(engine, ticket.issue_type))
    if not ({"staff_verification", "staff_safety_clearance"} & required):
        required.add("staff_verification")
    return IncidentView(
        id=incident.id, unit_id=incident.unit_id, unit_name=incident.unit.name,
        issue_type=incident.issue_type, title=incident.title,
        status=incident.status, priority=incident.priority, assigned_team=incident.assigned_team,
        owner=incident.owner, report_count=incident.report_count,
        first_reported_at=incident.first_reported_at, last_reported_at=incident.last_reported_at,
        resolution_evidence=incident.resolution_evidence, resolved_at=incident.resolved_at,
        affected_reservation_ids=list(affected), tickets=tickets, timeline=list(timeline),
        required_evidence=sorted(required),
    )


@router.post("/conversations/process")
def process_conversation(payload: ProcessRequest, request: Request, session: Database) -> ProcessResult:
    with session.begin():
        session.execute(text("BEGIN IMMEDIATE"))
        return conversation_service.process(
            session, request.app.state.playbook_engine, request.app.state.context_service, payload
        )


@router.get("/conversations/{conversation_id}")
def conversation(
    conversation_id: Id, session: Database, reservation_id: Annotated[int, Query(gt=0)],
) -> ConversationView:
    return conversation_service.view_conversation(session, conversation_id, reservation_id)


@router.get("/tickets")
def tickets(
    session: Database, status: Status | None = None, priority: Priority | None = None,
    team: Team | None = None, reservation_id: Annotated[int | None, Query(gt=0)] = None,
    unit_id: Annotated[int | None, Query(gt=0)] = None,
) -> list[TicketView]:
    query = select(Ticket)
    for column, value in (
        (Ticket.status, status), (Ticket.priority, priority), (Ticket.assigned_team, team),
        (Ticket.unit_id, unit_id),
    ):
        if value is not None:
            query = query.where(column == value)
    if reservation_id is not None:
        query = query.where(or_(
            Ticket.reservation_id == reservation_id,
            Ticket.incident_id.in_(select(IncidentReservation.incident_id).where(
                IncidentReservation.reservation_id == reservation_id
            )),
        ))
    rows = list(session.scalars(query))
    assessments = latest_assessments(session, [row.id for row in rows])
    rows.sort(key=lambda row: ticket_rank(row, assessments.get(row.id)))
    return [TicketView.model_validate(row).model_copy(update={"assessment": assessments.get(row.id)}) for row in rows]


@router.get("/tickets/{ticket_id}")
def ticket(ticket_id: Id, request: Request, session: Database) -> TicketDetail:
    return ticket_detail(session, request, ticket_service.get_ticket(session, ticket_id))


@router.patch("/tickets/{ticket_id}/status")
def change_ticket_status(ticket_id: Id, payload: StatusUpdate, request: Request, session: Database) -> TicketDetail:
    with session.begin():
        session.execute(text("BEGIN IMMEDIATE"))
        row = ticket_service.get_ticket(session, ticket_id)
        ticket_service.change_status(session, row, payload)
        session.flush()
        return ticket_detail(session, request, row)


@router.post("/tickets/{ticket_id}/assign")
def assign_ticket(ticket_id: Id, payload: Assignment, request: Request, session: Database) -> TicketDetail:
    with session.begin():
        session.execute(text("BEGIN IMMEDIATE"))
        row = ticket_service.get_ticket(session, ticket_id)
        ticket_service.assign_ticket(session, row, payload)
        session.flush()
        return ticket_detail(session, request, row)


@router.post("/tickets/{ticket_id}/resolve")
def resolve_ticket(ticket_id: Id, payload: ResolutionInput, request: Request, session: Database) -> TicketDetail:
    with session.begin():
        session.execute(text("BEGIN IMMEDIATE"))
        row = ticket_service.get_ticket(session, ticket_id)
        ticket_service.resolve_ticket(session, request.app.state.playbook_engine, row, payload)
        sync_case_closure(session, row.id, f"ticket:{row.id}:staff-closure")
        session.flush()
        return ticket_detail(session, request, row)


@router.get("/incidents")
def incidents(request: Request, session: Database) -> list[IncidentView]:
    return [
        incident_detail(session, request, row)
        for row in session.scalars(select(Incident).order_by(Incident.id.desc()))
    ]


@router.get("/incidents/{incident_id}")
def incident(incident_id: Id, request: Request, session: Database) -> IncidentView:
    return incident_detail(session, request, incident_service.get_incident(session, incident_id))


@router.post("/incidents/{incident_id}/resolve")
def resolve_incident(incident_id: Id, payload: ResolutionInput, request: Request, session: Database) -> IncidentView:
    with session.begin():
        session.execute(text("BEGIN IMMEDIATE"))
        ticket_service.resolve_incident(session, request.app.state.playbook_engine, incident_id, payload)
        for item in incident_service.incident_tickets(session, incident_service.get_incident(session, incident_id)):
            sync_case_closure(session, item.id, f"ticket:{item.id}:incident-closure")
        session.flush()
        return incident_detail(session, request, incident_service.get_incident(session, incident_id))


@router.get("/audit")
def audit(session: Database, limit: Annotated[int, Query(ge=1, le=250)] = 100) -> list[AuditView]:
    return [
        AuditView.model_validate(row)
        for row in session.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit))
    ]


@router.get("/operations/summary")
def summary(session: Database) -> OperationsSummary:
    ticket_counts = dict(session.execute(
        select(Ticket.status, func.count()).group_by(Ticket.status)
    ).all())
    active_incidents = session.scalar(select(func.count(Incident.id)).where(
        Incident.status.not_in(incident_service.TERMINAL)
    ))
    reused = session.scalar(select(func.count(AuditEvent.id)).where(AuditEvent.event_type == "ticket_reused"))
    workload = {team or "unassigned": count for team, count in session.execute(
        select(Ticket.assigned_team, func.count()).where(Ticket.status.in_(ticket_service.ACTIVE))
        .group_by(Ticket.assigned_team).order_by(Ticket.assigned_team)
    )}
    return OperationsSummary(
        total_tickets=sum(ticket_counts.values()),
        open_tickets=sum(ticket_counts.get(status, 0) for status in ticket_service.ACTIVE),
        resolved_tickets=sum(ticket_counts.get(status, 0) for status in incident_service.TERMINAL),
        escalated_tickets=ticket_counts.get(Status.ESCALATED, 0),
        active_incidents=active_incidents, duplicate_work_prevented=reused, active_workload=workload,
    )
