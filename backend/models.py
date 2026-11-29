from __future__ import annotations

from contextvars import ContextVar
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


operation_time: ContextVar[datetime | None] = ContextVar("operation_time", default=None)


def utc_now() -> datetime:
    # SQLite stores datetimes without a timezone offset. Interpret these as UTC.
    return (operation_time.get() or datetime.now(UTC)).astimezone(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class CreatedAt:
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class Timestamped(CreatedAt):
    updated_at: Mapped[datetime] = mapped_column(default=utc_now, onupdate=utc_now)


class Unit(Base, Timestamped):
    __tablename__ = "units"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(100))
    country: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(24), default="active")

    reservations: Mapped[list[Reservation]] = relationship(back_populates="unit")
    incidents: Mapped[list[Incident]] = relationship(back_populates="unit")
    tickets: Mapped[list[Ticket]] = relationship(back_populates="unit")


class Reservation(Base, Timestamped):
    __tablename__ = "reservations"
    __table_args__ = (
        CheckConstraint("check_out > check_in", name="valid_stay_dates"),
        CheckConstraint("guest_count > 0", name="positive_guest_count"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"), index=True)
    reference: Mapped[str] = mapped_column(String(100), unique=True)
    check_in: Mapped[date]
    check_out: Mapped[date]
    guest_count: Mapped[int]
    status: Mapped[str] = mapped_column(String(24), default="confirmed")

    unit: Mapped[Unit] = relationship(back_populates="reservations")
    conversations: Mapped[list[Conversation]] = relationship(back_populates="reservation")
    tickets: Mapped[list[Ticket]] = relationship(back_populates="reservation")


class Conversation(Base, Timestamped):
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    reservation_id: Mapped[int] = mapped_column(ForeignKey("reservations.id"), index=True)
    status: Mapped[str] = mapped_column(String(24), default="open")
    support_mode: Mapped[str] = mapped_column(String(24), default="ai", server_default="ai")
    support_reason: Mapped[str | None] = mapped_column(String(160))
    support_owner: Mapped[str | None] = mapped_column(String(64))
    handoff_at: Mapped[datetime | None]

    reservation: Mapped[Reservation] = relationship(back_populates="conversations")
    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation", order_by="Message.id"
    )


class Message(Base, CreatedAt):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), index=True)
    role: Mapped[str] = mapped_column(String(24))
    body: Mapped[str] = mapped_column(Text)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Incident(Base, Timestamped):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(24), default="open")
    resolved_at: Mapped[datetime | None]
    issue_type: Mapped[str | None] = mapped_column(String(80))
    priority: Mapped[str] = mapped_column(String(24), default="normal", server_default="normal")
    assigned_team: Mapped[str | None] = mapped_column(String(80))
    owner: Mapped[str] = mapped_column(String(100), default="queue:guest_support", server_default="queue:guest_support")
    report_count: Mapped[int] = mapped_column(default=0, server_default="0")
    first_reported_at: Mapped[datetime | None]
    last_reported_at: Mapped[datetime | None]
    resolution_evidence: Mapped[list[str] | None] = mapped_column(JSON)

    unit: Mapped[Unit] = relationship(back_populates="incidents")
    tickets: Mapped[list[Ticket]] = relationship(back_populates="incident")


class Ticket(Base, Timestamped):
    __tablename__ = "tickets"
    __table_args__ = (
        CheckConstraint(
            "(scope = 'reservation' AND reservation_id IS NOT NULL) OR "
            "(scope = 'unit' AND reservation_id IS NULL)",
            name="valid_ticket_scope",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"), index=True)
    reservation_id: Mapped[int | None] = mapped_column(
        ForeignKey("reservations.id"), index=True
    )
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id"), index=True)
    scope: Mapped[str] = mapped_column(String(24))
    category: Mapped[str] = mapped_column(String(80))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    assigned_team: Mapped[str | None] = mapped_column(String(80))
    priority: Mapped[str] = mapped_column(String(24), default="normal")
    status: Mapped[str] = mapped_column(String(24), default="open")
    resolution: Mapped[str | None] = mapped_column(Text)
    resolved_at: Mapped[datetime | None]
    issue_type: Mapped[str | None] = mapped_column(String(80))
    rule_id: Mapped[str | None] = mapped_column(String(80))
    owner: Mapped[str] = mapped_column(String(100), default="queue:guest_support", server_default="queue:guest_support")
    next_actor: Mapped[str] = mapped_column(String(100), default="guest_support", server_default="guest_support")
    next_action: Mapped[str] = mapped_column(String(200), default="Review the request", server_default="Review the request")
    escalation_reason: Mapped[str | None] = mapped_column(String(200))
    resolution_evidence: Mapped[list[str] | None] = mapped_column(JSON)

    @property
    def reference(self) -> str:
        return f"SP-{self.id:05d}"

    @property
    def unit_name(self) -> str:
        return self.unit.name

    unit: Mapped[Unit] = relationship(back_populates="tickets")
    reservation: Mapped[Reservation | None] = relationship(back_populates="tickets")
    incident: Mapped[Incident | None] = relationship(back_populates="tickets")


class AuditEvent(Base, CreatedAt):
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"), index=True)
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id"), index=True
    )
    actor: Mapped[str] = mapped_column(String(100))
    event_type: Mapped[str] = mapped_column(String(100))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    ticket: Mapped[Ticket | None] = relationship()
    conversation: Mapped[Conversation | None] = relationship()


class IncidentReservation(Base, CreatedAt):
    __tablename__ = "incident_reservations"

    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"), primary_key=True)
    reservation_id: Mapped[int] = mapped_column(ForeignKey("reservations.id"), primary_key=True, index=True)


class TicketReport(Base, CreatedAt):
    __tablename__ = "ticket_reports"

    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id"), primary_key=True)
    reservation_id: Mapped[int] = mapped_column(ForeignKey("reservations.id"), index=True)


class ProcessedRequest(Base, CreatedAt):
    __tablename__ = "processed_requests"

    reservation_id: Mapped[int] = mapped_column(ForeignKey("reservations.id"), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    payload_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(JSON)


class IssueProposal(Base, Timestamped):
    __tablename__ = "issue_proposals"
    __table_args__ = (UniqueConstraint("conversation_id", "issue_type"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"))
    issue_type: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(24), default="pending")
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"))
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON)


class TroubleshootingSession(Base, Timestamped):
    __tablename__ = "troubleshooting_sessions"

    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), primary_key=True)
    issue_type: Mapped[str] = mapped_column(String(80), primary_key=True)
    stage: Mapped[str] = mapped_column(String(32))
    device_scope: Mapped[str] = mapped_column(String(24))


class OperationalCase(Base, Timestamped):
    __tablename__ = "operational_cases"
    __table_args__ = (UniqueConstraint("reservation_id", "issue_type"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    reservation_id: Mapped[int] = mapped_column(ForeignKey("reservations.id"), index=True)
    issue_type: Mapped[str] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(24), default="open")
    path: Mapped[str] = mapped_column(String(40))
    facts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    assessment: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    symptoms: Mapped[list[str]] = mapped_column(JSON, default=list)

    @property
    def reference(self) -> str:
        return f"CASE-{self.id:05d}"


class CaseTicket(Base, CreatedAt):
    __tablename__ = "case_tickets"

    case_id: Mapped[int] = mapped_column(ForeignKey("operational_cases.id"), primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), primary_key=True)


class CaseEvidence(Base, CreatedAt):
    __tablename__ = "case_evidence"
    __table_args__ = (UniqueConstraint("case_id", "event_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("operational_cases.id"), index=True)
    message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id"))
    event_key: Mapped[str] = mapped_column(String(120))
    effective_at: Mapped[datetime]
    source: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(40))
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class RelocationOffer(Base, Timestamped):
    __tablename__ = "relocation_offers"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("operational_cases.id"), index=True)
    status: Mapped[str] = mapped_column(String(40))
    candidate_id: Mapped[str | None] = mapped_column(String(80))
    candidate_facts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    expires_at: Mapped[datetime | None]

    @property
    def reference(self) -> str:
        return f"RO-{self.id:05d}"


class AnalyticsCursor(Base):
    __tablename__ = "analytics_cursor"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(36), unique=True)
    through_id: Mapped[int] = mapped_column(default=0)
    last_failure: Mapped[str | None] = mapped_column(String(40))


class DeploymentState(Base):
    __tablename__ = "deployment_state"

    key: Mapped[str] = mapped_column(String(90), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, nullable=False)
