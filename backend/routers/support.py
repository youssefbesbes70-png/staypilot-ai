
from datetime import datetime, timedelta
from hmac import compare_digest
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request
from pydantic import Field
from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session

from ..agents.schemas import AgentTurn
from ..models import AuditEvent, Conversation, Incident, IncidentReservation, IssueProposal, Message, Reservation, Ticket, TicketReport, utc_now
from ..operations_schemas import ConversationView, MessageView
from ..playbook_schemas import StrictModel
from ..services.audit_service import record
from ..services.action_executor import record_guest_confirmation
from ..services.conversation_service import queue_handoff
from ..services.issue_proposals import ProposalView, decide_proposal, proposal_view
from ..services.operations_errors import OperationError
from ..services.ticket_service import ACTIVE
from ..services.operational_priority import PRIORITIES, SAFETY, latest_assessments
from ..services.operational_cases import sync_case_closure
from .agent import Copilot, copilot, select_reservation, services, turn
from .playbook import database_session

router = APIRouter(tags=["Guest and support workspace"])
Database = Annotated[Session, Depends(database_session)]
ConversationId = Annotated[int, Path(gt=0)]
def demo_cookie_name(request: Request) -> str:
    # Browsers share cookies across ports, so isolate concurrent demo servers.
    return f"staypilot_guest_demo_{request.url.port or 80}"


def staff_cookie_name(request: Request) -> str:
    return f"staypilot_staff_demo_{request.url.port or 80}"

GUEST_STATUS = {
    "open": ("Request received", "Our support team can review your report."),
    "assigned": ("Assigned to the appropriate team", "The assigned team will review what is needed."),
    "in_progress": ("Our team is reviewing your request", "Check here for updates."),
    "waiting_for_guest": ("Waiting for your confirmation", "Reply with an update when you can."),
    "waiting_for_team": ("Waiting for a team update", "Check here for updates."),
    "escalated": ("Escalated for staff review", "Keep the support conversation open for updates."),
    "resolved": ("Resolved", "Tell us if the issue returns."),
    "closed": ("Closed", "Send a new message if you still need assistance."),
}


class GuestInput(StrictModel):
    message: str = Field(min_length=1, max_length=2000)
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,100}$")


class GuestWork(StrictModel):
    reference: str
    title: str
    status: str
    next_step: str
    reported_at: datetime
    updated_at: datetime
    under_review: bool
    can_confirm: bool


class GuestState(StrictModel):
    unit: str
    arrival: str
    departure: str
    messages: list[MessageView]
    support_mode: str
    requests: list[GuestWork]
    simulated_at: datetime | None = None


class GuestTurn(StrictModel):
    state: GuestState
    mode: Literal["gemini", "deterministic", "human_queue"]
    assistant_message_id: int | None


class InboxItem(StrictModel):
    id: int
    reservation_reference: str
    unit: str
    preview: str
    updated_at: datetime
    mode: str
    reason: str | None
    owner: str | None
    active_count: int
    priority: str
    safety: bool = False


class InboxDetail(StrictModel):
    item: InboxItem
    conversation: ConversationView
    arrival: str
    departure: str
    incident_titles: list[str]


class StaffReply(GuestInput):
    pass


class Attention(StrictModel):
    urgent_tickets: int
    queued_conversations: int
    due_reviews: int
    conversations: list[InboxItem]


def guest_reservation(request, session):
    session_key = request.cookies.get(demo_cookie_name(request), "")
    if not compare_digest(session_key.encode(), request.app.state.demo_guest_token.encode()):
        raise OperationError("Open the seeded guest demo to start a local session", 403)
    reservation = session.scalar(select(Reservation).where(
        Reservation.reference == request.app.state.context_service.demo_references[0]
    ))
    if reservation is None:
        raise OperationError("Seed the local demo reservations first", 409)
    return reservation


def latest(session, reservation):
    return session.scalar(select(Conversation).where(
        Conversation.reservation_id == reservation.id, Conversation.status == "open"
    ).order_by(Conversation.id.desc()).limit(1))


def scoped_tickets(session, reservation_id):
    reported = select(TicketReport.ticket_id).where(TicketReport.reservation_id == reservation_id)
    return list(session.scalars(select(Ticket).where(or_(
        Ticket.reservation_id == reservation_id, Ticket.id.in_(reported)
    )).order_by(Ticket.updated_at.desc(), Ticket.id.desc())))


def guest_state(session, reservation, simulated_at=None):
    conversation = latest(session, reservation)
    tickets = scoped_tickets(session, reservation.id)
    confirmed_ids = set(session.scalars(select(AuditEvent.ticket_id).where(
        AuditEvent.event_type == "resolution_evidence_received",
        AuditEvent.actor == "guest",
        AuditEvent.details["reservation_id"].as_integer() == reservation.id,
    )))
    work = []
    for ticket in tickets:
        status, step = GUEST_STATUS.get(ticket.status, ("In review", "Check here for updates."))
        if ticket.id in confirmed_ids and ticket.status in ACTIVE:
            status, step = "Guest reports fixed · awaiting verification", "Our team still needs to verify the outcome."
        report_time = session.scalar(select(TicketReport.created_at).where(
            TicketReport.ticket_id == ticket.id, TicketReport.reservation_id == reservation.id
        ).order_by(TicketReport.created_at).limit(1))
        work.append(GuestWork(reference=ticket.reference, title=ticket.title, status=status,
            next_step=step, reported_at=report_time or ticket.created_at, updated_at=ticket.updated_at,
            under_review=ticket.status in {"in_progress", "waiting_for_team", "escalated"},
            can_confirm=bool(ticket.issue_type and ticket.status in ACTIVE and ticket.id not in confirmed_ids)))
    return GuestState(unit=reservation.unit.name, arrival=str(reservation.check_in),
        departure=str(reservation.check_out), support_mode=conversation.support_mode if conversation else "ai",
        messages=[MessageView.model_validate(message) for message in conversation.messages[-60:]]
        if conversation else [], requests=work, simulated_at=simulated_at)


@router.get("/api/guest/support")
def get_guest_state(request: Request, session: Database) -> GuestState:
    return guest_state(session, guest_reservation(request, session), request.app.state.demo_clock)


@router.post("/api/guest/support/messages")
def send_guest_message(payload: GuestInput, request: Request, session: Database) -> GuestTurn:
    with session.begin():
        reservation = guest_reservation(request, session)
        stay_id = reservation.id
    turn_result = turn(AgentTurn(reservation=f"local:{stay_id}", request_id=payload.request_id,
                               message=payload.message), request, session)
    reservation = session.get(Reservation, stay_id)
    return GuestTurn(state=guest_state(session, reservation, request.app.state.demo_clock),
                     mode=turn_result.ai.mode if turn_result.ai else "human_queue",
                     assistant_message_id=turn_result.assistant_message_id)


@router.post("/api/guest/support/handoff")
def request_human(request: Request, session: Database) -> GuestState:
    with session.begin():
        session.execute(text("BEGIN IMMEDIATE"))
        reservation = guest_reservation(request, session)
        conversation = latest(session, reservation)
        if conversation is None:
            conversation = Conversation(reservation_id=reservation.id)
            session.add(conversation)
            session.flush()
        if conversation.support_mode == "ai":
            session.add(Message(conversation_id=conversation.id, role="guest", body="I would like to speak to a person."))
            queue_handoff(session, conversation, "Guest requested a person")
            conversation.updated_at = utc_now()
            session.flush()
        return guest_state(session, reservation, request.app.state.demo_clock)


@router.post("/api/guest/support/requests/{reference}/confirm")
def confirm_guest_request(reference: Annotated[str, Path(pattern=r"^SP-\d{5,}$")],
                          request: Request, session: Database) -> GuestState:
    with session.begin():
        session.execute(text("BEGIN IMMEDIATE"))
        reservation = guest_reservation(request, session)
        ticket = next((row for row in scoped_tickets(session, reservation.id) if row.reference == reference), None)
        if ticket is None:
            raise OperationError("Request not found", 404)
        if not ticket.issue_type or ticket.status not in ACTIVE:
            return guest_state(session, reservation, request.app.state.demo_clock)
        already_confirmed = session.scalar(select(AuditEvent.id).where(
            AuditEvent.event_type == "resolution_evidence_received",
            AuditEvent.actor == "guest",
            AuditEvent.ticket_id == ticket.id,
            AuditEvent.details["reservation_id"].as_integer() == reservation.id,
        ).limit(1))
        if already_confirmed:
            return guest_state(session, reservation, request.app.state.demo_clock)
        conversation = latest(session, reservation)
        if conversation is None:
            conversation = Conversation(reservation_id=reservation.id)
            session.add(conversation)
            session.flush()
        report = Message(conversation_id=conversation.id, role="guest",
                         body=f"I confirm that the issue in request {ticket.reference} is fixed for my stay.")
        session.add(report)
        session.flush()
        engine = request.app.state.playbook_engine
        _, response = record_guest_confirmation(session, engine, reservation, report,
            ticket.issue_type, allow_close=conversation.support_mode == "ai", ticket_id=ticket.id)
        if ticket.status == "resolved":
            sync_case_closure(session, ticket.id, f"message:{report.id}:tracker-closure")
        if conversation.support_mode == "ai":
            session.add(Message(conversation_id=conversation.id, role="assistant", body=response))
        record(session, "guest_tracker_confirmation", "Guest confirmed their own request.",
               actor="guest", ticket_id=ticket.id, conversation_id=conversation.id, reservation_id=reservation.id)
        conversation.updated_at = utc_now()
        session.flush()
        return guest_state(session, reservation, request.app.state.demo_clock)


def inbox_item(session, conversation):
    stay = conversation.reservation
    tickets = [row for row in scoped_tickets(session, stay.id) if row.status in ACTIVE]
    assessments = latest_assessments(session, [row.id for row in tickets])
    safety = session.scalar(select(IssueProposal.id).where(
        IssueProposal.conversation_id == conversation.id,
        IssueProposal.status == "pending",
        IssueProposal.issue_type.in_(["physical_danger", "smoke_alarm"]),
    ).limit(1))
    return InboxItem(id=conversation.id, reservation_reference=stay.reference, unit=stay.unit.name,
        preview=conversation.messages[-1].body[:150] if conversation.messages else "No messages yet",
        updated_at=conversation.updated_at, mode=conversation.support_mode, reason=conversation.support_reason,
        owner=conversation.support_owner, active_count=len(tickets),
        safety=bool(safety or any(row.issue_type in SAFETY for row in tickets)),
        priority="urgent" if safety else min((assessments.get(row.id, {}).get("guest_priority", row.priority)
                                             for row in tickets), key=lambda p: PRIORITIES.get(p, 4), default="normal"))


def staff_conversation(session, conversation_id):
    conversation = session.get(Conversation, conversation_id)
    if conversation is None or conversation.status != "open":
        raise OperationError("Open conversation not found", 404)
    return conversation


@router.get("/api/support/inbox")
def inbox(session: Database) -> list[InboxItem]:
    conversations = session.scalars(select(Conversation).where(
        Conversation.status == "open"
    ).order_by(Conversation.updated_at.desc(), Conversation.id.desc()).limit(100))
    rows = [inbox_item(session, conversation) for conversation in conversations]
    return sorted(rows, key=lambda row: (not row.safety, PRIORITIES.get(row.priority, 4), row.mode != "queued", row.updated_at, row.id))


@router.get("/api/support/overview")
def attention(session: Database) -> Attention:
    waiting = [inbox_item(session, row) for row in session.scalars(select(Conversation).where(
        Conversation.support_mode == "queued", Conversation.status == "open"
    ).order_by(Conversation.handoff_at))]
    urgent = list(session.scalars(select(Ticket.id).where(Ticket.status.in_(ACTIVE), Ticket.priority == "urgent")))
    now = utc_now()
    return Attention(urgent_tickets=len(urgent), queued_conversations=len(waiting),
        due_reviews=sum(row.priority == "urgent" or
                        (row.priority == "high" and now - session.get(Conversation, row.id).handoff_at >= timedelta(hours=2))
                        for row in waiting),
        conversations=sorted(waiting, key=lambda row: (not row.safety, PRIORITIES.get(row.priority, 4), row.updated_at, row.id))[:6])


@router.get("/api/support/inbox/{conversation_id}")
def detail(conversation_id: ConversationId, session: Database) -> InboxDetail:
    conversation = staff_conversation(session, conversation_id)
    stay = conversation.reservation
    incidents = session.scalars(select(Incident.title).join(IncidentReservation).where(
        IncidentReservation.reservation_id == stay.id
    ).distinct()).all()
    return InboxDetail(item=inbox_item(session, conversation),
        conversation=ConversationView.model_validate(conversation), arrival=str(stay.check_in),
        departure=str(stay.check_out), incident_titles=list(incidents))


def staff_selection(request, conversation):
    snapshot = request.app.state.scenario_lab.snapshot
    reference = conversation.reservation.reference
    official = snapshot and any(stay.id == reference for stay in snapshot.reservations)
    return f"arbio:{reference}" if official else f"local:{conversation.reservation_id}"


@router.get("/api/support/inbox/{conversation_id}/copilot")
def staff_copilot(conversation_id: ConversationId, request: Request, session: Database,
                  use_gemini: bool = False) -> Copilot:
    conversation = staff_conversation(session, conversation_id)
    return copilot(conversation_id, staff_selection(request, conversation), request, session, use_gemini)


@router.post("/api/support/inbox/{conversation_id}/proposals/{proposal_id}/{action}")
def review_proposal(conversation_id: ConversationId, proposal_id: Annotated[int, Path(gt=0)],
                    action: Literal["create", "dismiss"], request: Request, session: Database) -> ProposalView:
    cookie = request.cookies.get(staff_cookie_name(request), "")
    if not compare_digest(cookie.encode(), request.app.state.demo_staff_token.encode()):
        raise OperationError("Open the local operations workspace before reviewing proposals", 403)
    with session.begin():
        session.execute(text("BEGIN IMMEDIATE"))
        conversation = staff_conversation(session, conversation_id)
        proposal = session.get(IssueProposal, proposal_id)
        if proposal is None or proposal.conversation_id != conversation.id:
            raise OperationError("Issue proposal not found for this conversation", 404)
        _, stay = select_reservation(session, request, staff_selection(request, conversation))
        contexts, engine = services(request, stay)
        context = contexts.get(session, conversation.reservation_id)
        decide_proposal(session, conversation, proposal, action, engine, context)
        session.flush()
        return proposal_view(session, proposal, engine, context)


@router.post("/api/support/inbox/{conversation_id}/ownership/{action}")
def ownership(conversation_id: ConversationId, action: Literal["accept", "return"], session: Database) -> InboxItem:
    with session.begin():
        session.execute(text("BEGIN IMMEDIATE"))
        conversation = staff_conversation(session, conversation_id)
        if action == "accept" and conversation.support_mode == "queued":
            conversation.support_mode, conversation.support_owner = "human", "Demo support operator"
        elif action == "return" and conversation.support_mode == "human":
            conversation.support_mode, conversation.support_owner = "ai", None
            conversation.support_reason = conversation.handoff_at = None
        elif action == "accept" and conversation.support_mode == "human" or action == "return" and conversation.support_mode == "ai":
            return inbox_item(session, conversation)
        else:
            raise OperationError("This conversation is not in the expected support state")
        conversation.updated_at = utc_now()
        record(session, "conversation_ownership", "Local operator changed conversation ownership.",
               actor="operator", conversation_id=conversation.id, mode=conversation.support_mode)
        session.flush()
        return inbox_item(session, conversation)


@router.post("/api/support/inbox/{conversation_id}/reply")
def staff_reply(conversation_id: ConversationId, payload: StaffReply, session: Database) -> MessageView:
    with session.begin():
        session.execute(text("BEGIN IMMEDIATE"))
        conversation = staff_conversation(session, conversation_id)
        event = session.scalar(select(AuditEvent).where(
            AuditEvent.conversation_id == conversation.id, AuditEvent.event_type == "human_reply",
            AuditEvent.details["request_id"].as_string() == payload.request_id
        ))
        if event:
            existing = session.get(Message, event.details["message_id"])
            if existing.body != payload.message:
                raise OperationError("Reply request ID was already used with different input")
            return MessageView.model_validate(existing)
        if conversation.support_mode != "human":
            raise OperationError("Accept ownership before replying")
        message = Message(conversation_id=conversation.id, role="human", body=payload.message)
        session.add(message)
        conversation.updated_at = utc_now()
        session.flush()
        record(session, "human_reply", "Operator sent a reply inside the local conversation.",
               actor="operator", conversation_id=conversation.id, request_id=payload.request_id, message_id=message.id)
        return MessageView.model_validate(message)
