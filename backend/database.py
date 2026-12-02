from pathlib import Path
from contextlib import contextmanager

from sqlalchemy import URL, Engine, create_engine, event, make_url, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from .models import Base
from .operations_migration import OPERATIONS_TABLES


def make_engine(path: Path | str) -> Engine:
    if isinstance(path, str):
        url = make_url(path)
        if url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}:
            raise ValueError("DATABASE_URL must be PostgreSQL")
        return create_engine(url.set(drivername="postgresql+psycopg"), poolclass=NullPool, hide_parameters=True,
                             connect_args={"connect_timeout": 8, "prepare_threshold": None})
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite+pysqlite", database=str(path)))

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    return engine


def lock_writes(session) -> None:
    if session.get_bind().dialect.name == "postgresql":
        schema = session.get_bind().get_execution_options().get("portfolio_schema")
        if schema:
            session.execute(text("SELECT pg_advisory_xact_lock(1990202601, hashtext(:schema))"), {"schema": schema})
        else:
            session.execute(text("SELECT pg_advisory_xact_lock(1990202601)"))
    else:
        session.execute(text("BEGIN IMMEDIATE"))


def initialize_database(engine: Engine) -> None:
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(1990202601)"))
            Base.metadata.create_all(connection)
            for ddl in (
                "CREATE INDEX IF NOT EXISTS ix_active_ticket_match ON tickets (scope, unit_id, reservation_id, issue_type, status)",
                "CREATE INDEX IF NOT EXISTS ix_active_incident_match ON incidents (unit_id, issue_type, status)",
            ):
                connection.exec_driver_sql(ddl)
        return
    base_tables = [table for table in Base.metadata.sorted_tables if table not in OPERATIONS_TABLES and table.name != "deployment_state"]
    Base.metadata.create_all(engine, tables=base_tables)


def make_session_factory(engine: Engine) -> sessionmaker:
    return sessionmaker(engine)


@contextmanager
def provider_lock(engine, local_lock, key: int):
    """Serialize cross-instance provider writes without holding the main work lock."""
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            yield connection.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key})
    else:
        acquired = local_lock.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                local_lock.release()
