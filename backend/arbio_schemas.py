
from datetime import date, datetime, time
from typing import Literal

from pydantic import Field

from .operations_schemas import TicketView
from .playbook_schemas import StrictModel


class Place(StrictModel):
    id: str
    pms_id: str
    parent: str | None
    layer: Literal["city", "property", "building"]
    name: str
    country: str | None = None
    checkout_default: time | None = None


class Equipment(StrictModel):
    name: str
    status: str
    id: str


class SourceUnit(StrictModel):
    id: str
    pms_id: str
    building_id: str
    property_id: str
    city_id: str
    city: str
    country: str
    name: str
    capacity: int
    equipment: list[Equipment]
    wifi_available: bool
    checkout_default: time | None
    shared_system: str | None = None


class SourceStay(StrictModel):
    id: str
    unit_id: str
    arrival: date
    departure: date
    check_in: time
    check_out: time
    channel: str
    lifecycle: str
    payment: str
    guests: int
    created_at: datetime


class SourceMessage(StrictModel):
    id: str
    at: datetime
    role: Literal["guest", "automation", "staff"]
    actor_id: str | None
    attachment_count: int
    excerpt: str | None = None


class SourceConversation(StrictModel):
    id: str
    reservation_id: str
    channel: str
    latest_activity_at: datetime
    messages: list[SourceMessage]


class Party(StrictModel):
    id: str
    parent_id: str | None
    kind: str
    label: str
    city: str | None
    languages: list[str]
    status: str


class Job(StrictModel):
    id: str
    unit_id: str
    reservation_id: str | None
    department: str
    status: str
    scheduled_date: date | None
    scheduled_time: time | None
    finished_at: datetime | None
    assignee_ids: list[str]
    unresolved_assignees: int


class Knowledge(StrictModel):
    id: str
    revision: int
    author_id: str
    at: datetime
    status: str
    ai_eligible: bool
    resource_ids: list[str]
    title: str
    reviewed_summary: str | None = None
    freshness: Literal["unreviewed", "corroborated_structure", "older_note", "restricted"]


class Device(StrictModel):
    id: str
    provider: str
    status: str
    battery: int | None
    last_seen: datetime | None


class AccessWindow(StrictModel):
    id: str
    reservation_id: str
    device_id: str
    status: str
    valid_from: datetime
    valid_until: datetime


class Notice(StrictModel):
    id: str
    at: datetime
    topic: str
    building_id: str | None = None
    effective_from: datetime | None = None
    estimated_end: datetime | None = None


class Event(StrictModel):
    id: str
    at: datetime
    kind: str
    reservation_id: str | None = None
    unit_id: str | None = None
    device_id: str | None = None
    conditional: bool
    summary: str | None = None
    prerequisite: str | None = None


class Scenario(StrictModel):
    id: str
    title: str
    description: str
    supported: bool
    reservation_ids: list[str]
    unit_ids: list[str]
    events: list[Event]


class Snapshot(StrictModel):
    digest: str
    at: datetime
    timezone: str
    places: list[Place]
    units: list[SourceUnit]
    reservations: list[SourceStay]
    conversations: list[SourceConversation]
    people: list[Party]
    jobs: list[Job]
    knowledge: list[Knowledge]
    devices: list[Device]
    access_windows: list[AccessWindow]
    notices: list[Notice]
    scenarios: list[Scenario]

    def counts(self) -> dict[str, int]:
        fields = ("places", "units", "reservations", "conversations", "people", "jobs",
                  "knowledge", "devices", "access_windows", "notices", "scenarios")
        return {**{field: len(getattr(self, field)) for field in fields},
                "messages": sum(len(row.messages) for row in self.conversations),
                "events": sum(len(row.events) for row in self.scenarios)}


class DatasetStatus(StrictModel):
    imported: bool
    snapshot_at: datetime | None = None
    timezone: str | None = None
    source_sha256: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)


class StartScenario(StrictModel):
    scenarios: list[Literal["S01", "S02", "S04"]] = Field(min_length=1, max_length=3)


class SimulatedAction(StrictModel):
    action: Literal["visit_front_building", "call_building_management", "refer_keybox",
                    "confirm_entry", "call_vendor", "contact_owner", "confirm_visit", "ask_owner_about_repair"]


class AdvanceEvent(StrictModel):
    event_id: str = Field(pattern=r"^S\d{2}-\d{2}$")


class BookingConflict(StrictModel):
    unit_id: str
    reservation_ids: list[str]
    overlap_starts: date
    overlap_ends: date
    coordinator: Literal["central_ops"] = "central_ops"
    guest_owner: Literal["guest_comm_de_at"] = "guest_comm_de_at"
    source: str = "StayPilot public demonstration policy"


class EventResult(StrictModel):
    event_id: str
    at: datetime
    status: Literal["applied", "blocked", "skipped"]
    explanation: str
    response: str | None = None


class ReplayTicket(TicketView):
    guest_owner: str
    coordinator: str
    work_team: str
    external_partner: str | None
    response_due_at: datetime
    response_target: str
    repair_target: str | None
    source_reference: str
    first_response_at: datetime | None
    response_status: Literal["pending", "met", "late", "overdue"]


class IncidentRelationship(StrictModel):
    id: str
    scope: Literal["reservation", "unit", "building"]
    title: str
    status: str
    unit_ids: list[str]
    confirmed_reservations: list[str]
    potentially_affected_reservations: list[str] = Field(default_factory=list)
    ticket_ids: list[int]
    evidence: list[str] = Field(default_factory=list)
    explanation: str
    parent_id: str | None = None
    building_id: str | None = None
    coordination_targets: list[str] = Field(default_factory=list)


class ReplayFollowUp(StrictModel):
    incident_id: str
    due_at: datetime
    action: str


class ReplayReview(StrictModel):
    source_event: str
    title: str
    reason: str
    owner: str
    options: list[str]
    next_action: str
    status: Literal["pending", "blocked"] = "pending"


class ReplayState(StrictModel):
    run_id: str
    scenarios: list[str]
    simulated_at: datetime
    next_event: Event | None
    available_actions: list[str]
    events: list[Event]
    outcomes: list[EventResult]
    tickets: list[ReplayTicket]
    incidents: list[IncidentRelationship]
    decisions: list[str]
    completed_actions: list[str] = Field(default_factory=list)
    follow_ups: list[ReplayFollowUp] = Field(default_factory=list)
    reviews: list[ReplayReview] = Field(default_factory=list)
