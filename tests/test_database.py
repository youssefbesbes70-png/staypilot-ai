from sqlalchemy import inspect, text

from backend.database import initialize_database, make_engine


def test_database_initializes(tmp_path):
    path = tmp_path / "nested" / "test.db"
    engine = make_engine(path)
    try:
        initialize_database(engine)
        initialize_database(engine)
        assert path.is_file()
        assert set(inspect(engine).get_table_names()) == {
            "units", "reservations", "conversations", "messages",
            "tickets", "incidents", "audit_events",
        }
        assert {fk["referred_table"] for fk in inspect(engine).get_foreign_keys("tickets")} == {
            "units", "reservations", "incidents",
        }
        with engine.connect() as connection:
            assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
    finally:
        engine.dispose()
