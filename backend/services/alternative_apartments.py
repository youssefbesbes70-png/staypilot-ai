"""Read-only relocation eligibility from the sanitized official snapshot and labeled demo fixture."""
from datetime import UTC, date, timedelta

from sqlalchemy import select

from ..models import Reservation, Ticket, Unit, utc_now
from .operational_priority import SAFETY
from .ticket_service import ACTIVE


def alternatives(session, snapshot, reservation, case, *, include_demo=False):
    now = utc_now().date()
    start = max(reservation.check_in, now)
    end = reservation.check_out
    if start >= end:
        return []
    origin = next((unit for unit in snapshot.units if unit.name == reservation.unit.name), None) if snapshot else None
    result = []
    if snapshot:
        for unit in snapshot.units:
            if unit.name == reservation.unit.name or unit.city.casefold() != reservation.unit.city.casefold():
                continue
            scope = ("same building" if origin and unit.building_id == origin.building_id else
                     "same complex" if origin and unit.property_id == origin.property_id else "same city")
            bookings = [(stay.arrival, stay.departure) for stay in snapshot.reservations
                        if stay.unit_id == unit.id and stay.lifecycle not in {"cancelled", "canceled", "completed", "no_show"}]
            local_units = list(session.scalars(select(Unit.id).where(
                Unit.name == unit.name, Unit.city == unit.city, Unit.country == unit.country)))
            bookings += list(session.execute(select(Reservation.check_in, Reservation.check_out).where(
                Reservation.unit_id.in_(local_units), Reservation.status.not_in(["completed","cancelled","canceled","no_show"]))))
            blocked = sorted((a, b) for a, b in bookings if a < end and b > start)
            first_conflict = max(start, blocked[0][0]) if blocked else end
            hazards = list(session.scalars(select(Ticket.issue_type).where(
                Ticket.unit_id.in_(local_units), Ticket.status.in_(ACTIVE))))
            reasons = []
            status = "requires_verification"
            if unit.capacity < reservation.guest_count:
                status = "ineligible"
                reasons.append("Published capacity is below party size; group splitting requires separate consent and review")
            if any(issue in SAFETY for issue in hazards) or any(item.status in {"broken", "out_of_order", "failed"} for item in unit.equipment):
                status = "ineligible"
                reasons.append("Unresolved safety or equipment defect")
            elif hazards:
                reasons.append("Open local work must be checked for suitability")
            if origin and unit.shared_system and unit.shared_system == origin.shared_system and set(case.symptoms) & {"no_hot_water", "heating_failure"}:
                reasons.append("Possible exposure to the same infrastructure problem")
            if blocked:
                if status != "ineligible":
                    status = "partially_available" if first_conflict > start else "ineligible"
                reasons.append("Known booking overlaps part or all of the requested period")
            if status != "ineligible":
                reasons.append("Verify bed layout, live calendar, access readiness, amenities and guest requirements")
                if case.facts.get("infant"):
                    reasons.append("Confirm infant suitability")
                if case.facts.get("step_free"):
                    reasons.append("Confirm step-free access")
                if (utc_now().replace(tzinfo=UTC) - snapshot.at) > timedelta(days=1):
                    reasons.append("Replay fixture uses historical demo dates")
            result.append({"id": unit.id, "unit": unit.name, "search_scope": scope, "status": status,
                           "evidence": "synthetic replay fixture and local records",
                           "remaining_from": str(start), "remaining_to": str(end),
                           "available_through": str(first_conflict) if first_conflict > start else None,
                           "reasons": reasons})
    if (include_demo and reservation.unit.city.casefold() == "berlin" and reservation.reference.startswith("rsv-")
        and date(2026, 12, 11) <= start < end <= date(2026, 12, 14) and reservation.guest_count <= 2):
        result.append({"id": "synthetic-berlin-demo", "unit": "Synthetic Berlin alternative",
                       "search_scope": "same city",
                       "status": "requires_verification" if case.facts.get("step_free") or case.facts.get("pet") else "eligible",
                       "evidence": "labeled synthetic in-stay fixture, no booking-channel availability asserted",
                       "remaining_from": str(start), "remaining_to": str(end), "available_through": str(end),
                       "reasons": ["Fixture covers two guests and supports an infant; pet and accessibility features unverified",
                                   "Review local arrival timing and obtain explicit consent before simulation"]})
    order = {"same building": 0, "same complex": 1, "same city": 2}
    return sorted(result, key=lambda row: (order[row["search_scope"]], row["id"]))
