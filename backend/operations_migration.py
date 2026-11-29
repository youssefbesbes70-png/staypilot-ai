
from sqlalchemy import Engine, inspect

from .models import (AnalyticsCursor, CaseEvidence, CaseTicket, IncidentReservation, IssueProposal, OperationalCase,
                     ProcessedRequest, RelocationOffer, TicketReport, TroubleshootingSession)


ADDITIONS = {
    "conversations": {
        "support_mode": "VARCHAR(24) NOT NULL DEFAULT 'ai'",
        "support_reason": "VARCHAR(160)",
        "support_owner": "VARCHAR(64)",
        "handoff_at": "DATETIME",
    },
    "tickets": {
        "issue_type": "VARCHAR(80)",
        "rule_id": "VARCHAR(80)",
        "owner": "VARCHAR(100) NOT NULL DEFAULT 'queue:guest_support'",
        "next_actor": "VARCHAR(100) NOT NULL DEFAULT 'guest_support'",
        "next_action": "VARCHAR(200) NOT NULL DEFAULT 'Review the request'",
        "escalation_reason": "VARCHAR(200)",
        "resolution_evidence": "JSON",
    },
    "incidents": {
        "issue_type": "VARCHAR(80)",
        "priority": "VARCHAR(24) NOT NULL DEFAULT 'normal'",
        "assigned_team": "VARCHAR(80)",
        "owner": "VARCHAR(100) NOT NULL DEFAULT 'queue:guest_support'",
        "report_count": "INTEGER NOT NULL DEFAULT 0",
        "first_reported_at": "DATETIME",
        "last_reported_at": "DATETIME",
        "resolution_evidence": "JSON",
    },
}
OPERATIONS_TABLES = (
    IncidentReservation.__table__, TicketReport.__table__, ProcessedRequest.__table__, IssueProposal.__table__,
    TroubleshootingSession.__table__, OperationalCase.__table__, CaseTicket.__table__,
    CaseEvidence.__table__, RelocationOffer.__table__,
    AnalyticsCursor.__table__,
)


def migrate_operations(engine: Engine) -> None:
    if engine.dialect.name == "postgresql":
        return  # PostgreSQL starts with complete SQLAlchemy metadata.
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        for table, columns in ADDITIONS.items():
            existing = {column["name"] for column in inspect(connection).get_columns(table)}
            for column, definition in columns.items():
                if column not in existing:
                    connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            if table in {"tickets", "incidents"} and "owner" not in existing:
                connection.exec_driver_sql(
                    f"UPDATE {table} SET owner = 'queue:' || assigned_team WHERE assigned_team IS NOT NULL"
                )
        for table in OPERATIONS_TABLES:
            table.create(connection, checkfirst=True)
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_active_ticket_match "
            "ON tickets (scope, unit_id, reservation_id, issue_type, status)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_active_incident_match "
            "ON incidents (unit_id, issue_type, status)"
        )
