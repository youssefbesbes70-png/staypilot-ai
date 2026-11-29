from pathlib import Path

from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.orm import sessionmaker

from .models import Base
from .operations_migration import OPERATIONS_TABLES


def make_engine(path: Path) -> Engine:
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


def initialize_database(engine: Engine) -> None:
    base_tables = [table for table in Base.metadata.sorted_tables if table not in OPERATIONS_TABLES]
    Base.metadata.create_all(engine, tables=base_tables)


def make_session_factory(engine: Engine) -> sessionmaker:
    return sessionmaker(engine)
