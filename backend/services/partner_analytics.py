"""Replayable SQLite audit outbox with idempotent ClickHouse aggregation."""
from datetime import UTC
from time import sleep
from uuid import UUID, uuid4, uuid5
import re
from urllib.parse import urlsplit

from sqlalchemy import func, select

from ..database import provider_lock
from ..models import AnalyticsCursor, AuditEvent, Conversation, Reservation, Ticket
from .operations_errors import OperationError


TABLE = "staypilot_demo_events_v1"
COLUMNS = ["event_id", "event_time", "event_type", "case_key", "department",
           "previous_priority", "priority", "outcome", "run_id"]
METRICS = {
    "guest_message_received": "Processed guest messages",
    "troubleshooting_resolved": "Guest-confirmed troubleshooting recoveries",
    "ticket_created": "Internal tickets created",
    "ticket_reused": "Existing tickets reused",
    "operational_priority_assessed": "Ticket priority assessments",
    "operational_case_replanned": "Case reassessments",
    "ticket_escalated": "Ticket escalations",
    "conversation_queued": "Human handoffs",
    "voice_transcribed": "Gradium transcriptions",
    "voice_synthesized": "Gradium audio responses",
    "external_research_completed": "Tavily searches",
    "relocation_withdrawn": "Relocation withdrawals",
    "emergency_escalated": "Internal emergency escalations recorded",
}
ALLOWED_VALUES = frozenset({"urgent", "high", "normal", "low", "repair_now", "repair_later", "relocate",
                            "compensate_or_cancel", "guest_support", "housekeeping", "maintenance",
                            "safety", "property_management", "guest_experience", "billing", "finance"})


def safe(value):
    return value if isinstance(value, str) and value in ALLOWED_VALUES else ""


def make_client(settings):
    import clickhouse_connect

    raw = settings["CLICKHOUSE_HOST"]
    url = urlsplit(raw if "://" in raw else "https://" + raw)
    if (url.scheme != "https" or not url.hostname or url.username or url.password or
        url.path not in ("", "/") or url.query or url.fragment or
        settings.get("CLICKHOUSE_SECURE", "true").lower() not in {"true", "1", "yes"}):
        raise ValueError("invalid_secure_endpoint")
    database = settings.get("CLICKHOUSE_DATABASE", "default")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database):
        raise ValueError("invalid_database")
    return clickhouse_connect.get_client(host=url.hostname,
        port=int(settings.get("CLICKHOUSE_PORT") or url.port or 8443), secure=True,
        username=settings["CLICKHOUSE_USERNAME"], password=settings["CLICKHOUSE_PASSWORD"],
        database=database, connect_timeout=4, send_receive_timeout=8, query_retries=0)


def projection(session, run_id, refs, through):
    rows = list(session.scalars(select(AuditEvent).where(AuditEvent.id > through)
                                .order_by(AuditEvent.id).limit(200)))
    output = []
    for event in rows:
        if event.event_type not in METRICS:
            continue
        details = event.details
        stay_id = details.get("reservation_id")
        if event.conversation_id and not stay_id:
            thread = session.get(Conversation, event.conversation_id)
            stay_id = thread.reservation_id if thread else None
        stay = session.get(Reservation, stay_id) if stay_id else None
        if not stay or stay.reference not in refs:
            continue
        ticket = session.get(Ticket, event.ticket_id) if event.ticket_id else None
        case = details.get("case_id") or event.ticket_id
        previous = details.get("previous") or {}
        current = details.get("current") or {}
        assessment = details.get("assessment") or current.get("assessment") or {}
        old_assessment = (previous.get("assessment") or previous) if isinstance(previous, dict) else {}
        output.append([str(uuid5(UUID(run_id), "event:" + str(event.id))),
                       event.created_at.replace(tzinfo=UTC), event.event_type,
                       str(uuid5(UUID(run_id), "case:" + str(case))) if case else "",
                       safe(ticket.assigned_team) if ticket else "",
                       safe(old_assessment.get("guest_priority")),
                       safe(assessment.get("guest_priority")) or (safe(ticket.priority) if ticket and
                           event.event_type != "ticket_created" else ""),
                       safe(current.get("path")), run_id])
    return output, rows[-1].id if rows else through


def sync_analytics(partners, sessions, refs, *, client_factory=make_client):
    partners.require("clickhouse")
    with provider_lock(sessions.kw["bind"], partners.analytics_lock, 1990202602) as acquired:
        if not acquired:
            raise OperationError("Analytics sync is in progress.", 409)
        return _sync_analytics(partners, sessions, refs, client_factory)


def _sync_analytics(partners, sessions, refs, client_factory):
    client = None
    try:
        with sessions.begin() as session:
            cursor = session.get(AnalyticsCursor, 1)
            if cursor is None:
                cursor = AnalyticsCursor(id=1, run_id=str(uuid4()), through_id=0)
                session.add(cursor)
            run_id, through = cursor.run_id, cursor.through_id
            output, end = projection(session, run_id, refs, through)
        try:
            stage = "connect"
            for attempt in range(2):
                try:
                    client = client_factory(partners.settings)
                    break
                except (ValueError, KeyError):
                    raise
                except Exception:
                    if attempt:
                        raise
                    sleep(0.25)
            stage = "prepare_table"
            client.command(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
                event_id UUID, event_time DateTime64(3, 'UTC'), event_type LowCardinality(String),
                case_key String, department LowCardinality(String), previous_priority LowCardinality(String),
                priority LowCardinality(String), outcome LowCardinality(String), run_id String
            ) ENGINE = ReplacingMergeTree ORDER BY (run_id, event_id)""")
            if output:
                stage = "insert"
                client.insert(TABLE, output, column_names=COLUMNS)
            stage = "aggregate"
            groups = client.query(f"""SELECT payload.1, payload.2, payload.3, payload.4, uniqExact(event_id)
                FROM (
                    SELECT event_id, any(tuple(event_type, department, priority, outcome)) AS payload
                    FROM {TABLE} WHERE run_id = {{run:String}} GROUP BY event_id
                )
                GROUP BY payload""", parameters={"run": run_id}).result_rows
        except Exception:
            partners.observed("clickhouse", "temporarily_unavailable")
            with sessions.begin() as session:
                session.get(AnalyticsCursor, 1).last_failure = stage
            raise OperationError(f"ClickHouse is unavailable during {stage.replace('_', ' ')}. The local cursor was preserved.", 503) from None
        with sessions.begin() as session:
            cursor = session.get(AnalyticsCursor, 1)
            cursor.through_id = end
            cursor.last_failure = None
            backlog = session.scalar(select(func.count(AuditEvent.id)).where(AuditEvent.id > end))
        partners.observed("clickhouse", "verified")
        metrics = {key: 0 for key in METRICS}
        departments, paths = {}, {}
        maintenance = urgent = 0
        for kind, dept, priority, outcome, count in groups:
            if kind not in metrics:
                continue
            metrics[kind] += count
            if kind == "ticket_created":
                if dept:
                    departments[dept] = departments.get(dept, 0) + count
                maintenance += count if dept == "maintenance" else 0
            if kind == "operational_case_replanned" and priority == "urgent":
                urgent += count
            if kind == "operational_case_replanned" and outcome:
                paths[outcome] = paths.get(outcome, 0) + count
        return {"environment": "isolated synthetic demo", "source": "ClickHouse",
                "queued_audit_rows_to_review": backlog,
                "metrics": [{"label": METRICS[key], "value": count} for key, count in metrics.items()] +
                           [{"label": "Maintenance tickets created", "value": maintenance},
                            {"label": "Case reassessments with urgent guest priority", "value": urgent}],
                "departments": departments, "paths": paths}
    finally:
        if client:
            client.close()
