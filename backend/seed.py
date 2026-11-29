
from sqlalchemy import select
from sqlalchemy.orm import Session

from .database import lock_writes
from .config import database_path
from .database import initialize_database, make_engine
from .models import Reservation, Unit
from .services.context_service import demo_fixtures


def seed_demo(session: Session) -> tuple[int, int]:
    """Insert missing demo rows in a fresh session without changing existing rows."""
    source, synthetic = demo_fixtures()
    unit_values = source.unit.model_dump()
    fixtures = (source.reservation, synthetic.reservation)
    references = [fixture.reference for fixture in fixtures]
    with session.begin():
        lock_writes(session)
        existing = {
            row.reference: row
            for row in session.scalars(select(Reservation).where(Reservation.reference.in_(references)))
        }
        units = list(session.scalars(select(Unit).filter_by(**unit_values).order_by(Unit.id)))
        claimed_units = {row.unit_id for row in existing.values()}
        if len(claimed_units) > 1 or claimed_units - {unit.id for unit in units}:
            raise ValueError("Demo references conflict with existing unit assignments")
        if claimed_units:
            unit = next(unit for unit in units if unit.id in claimed_units)
        elif len(units) == 1:
            unit = units[0]
        elif units:
            raise ValueError("Multiple units match the demo fixture")
        else:
            unit = Unit(**unit_values)
            session.add(unit)
        rows = []
        for fixture in fixtures:
            row = existing.get(fixture.reference)
            if row is None:
                row = Reservation(unit=unit, **fixture.model_dump(
                    include={"reference", "check_in", "check_out", "guest_count"}
                ))
                session.add(row)
            rows.append(row)
        session.flush()
        return rows[0].id, rows[1].id


def main() -> None:
    engine = make_engine(database_path())
    try:
        initialize_database(engine)
        with Session(engine) as session:
            source_id, synthetic_id = seed_demo(session)
        print(f"Arbio mock reservation: {source_id}")
        print(f"Synthetic demo reservation: {synthetic_id}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
