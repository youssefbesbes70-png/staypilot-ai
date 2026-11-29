
from datetime import datetime
from enum import StrEnum

from pydantic import ConfigDict, Field
from .agents.schemas import AIReport

from .playbook_schemas import Evidence, Priority, StrictModel, Team


class Status(StrEnum):
    OPEN = "open"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    WAITING_FOR_GUEST = "waiting_for_guest"
    WAITING_FOR_TEAM = "waiting_for_team"
    ESCALATED = "escalated"
    RESOLVED = "resolved"
    CLOSED = "closed"


class ProcessRequest(StrictModel):
    reservation_id: int = Field(gt=0)
    conversation_id: int | None = Field(default=None, gt=0)
    request_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    message: str = Field(min_length=1, max_length=2000)


class GuestTicket(StrictModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    reference: str
    title: str
    status: str


class ExecutionResult(StrictModel):
    issue_type: str
    rule_id: str
    outcome: str
    ticket: GuestTicket | None = None
    human_review_required: bool = False
    human_approval_required: bool = False
    guidance_source: str | None = None


class ProcessResult(StrictModel):
    conversation_id: int
    reservation_id: int
    guest_message_id: int
    assistant_message_id: int | None
    response: str
    tickets: list[GuestTicket]
    executions: list[ExecutionResult]
    ai: AIReport | None = None


class MessageView(StrictModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: str
    body: str
    created_at: datetime


class ConversationView(StrictModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    reservation_id: int
    status: str
    messages: list[MessageView]


class TicketView(GuestTicket):
    assessment: dict | None = None
    issue_type: str | None
    description: str
    scope: str
    unit_id: int
    unit_name: str | None = None
    reservation_id: int | None
    incident_id: int | None
    assigned_team: str | None
    owner: str
    priority: str
    rule_id: str | None
    next_actor: str
    next_action: str
    escalation_reason: str | None
    resolution_evidence: list[str] | None
    resolution: str | None
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class TicketDetail(TicketView):
    source_message_ids: list[int]
    required_evidence: list[Evidence]
    allowed_statuses: list[Status]
    guest_confirmation_count: int = 0


class AuditView(StrictModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    ticket_id: int | None
    conversation_id: int | None
    actor: str
    event_type: str
    details: dict


class IncidentView(StrictModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: int
    unit_name: str | None = None
    issue_type: str | None
    title: str
    status: str
    priority: str
    assigned_team: str | None
    owner: str
    report_count: int
    first_reported_at: datetime | None
    last_reported_at: datetime | None
    resolution_evidence: list[str] | None
    resolved_at: datetime | None
    affected_reservation_ids: list[int]
    tickets: list[TicketView]
    required_evidence: list[Evidence]
    timeline: list[AuditView]


class StatusUpdate(StrictModel):
    status: Status
    reason: str | None = Field(default=None, max_length=200)


class Assignment(StrictModel):
    team: Team
    owner: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9 .:_-]+$")


class ResolutionInput(StrictModel):
    evidence: set[Evidence] = Field(min_length=1)
    note: str = Field(min_length=1, max_length=500)


class OperationsSummary(StrictModel):
    total_tickets: int
    open_tickets: int
    resolved_tickets: int
    escalated_tickets: int
    active_incidents: int
    duplicate_work_prevented: int
    active_workload: dict[str, int] = Field(default_factory=dict)
