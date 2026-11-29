
import re
from datetime import UTC

from sqlalchemy import or_, select

from ..models import IncidentReservation, Ticket, operation_time, utc_now
from ..services.ticket_service import ACTIVE
from .schemas import GroundingSource


def active_work(session, reservation_id):
    return list(session.scalars(select(Ticket).where(
        Ticket.status.in_(ACTIVE), or_(
            Ticket.reservation_id == reservation_id,
            Ticket.incident_id.in_(select(IncidentReservation.incident_id).where(
                IncidentReservation.reservation_id == reservation_id
            )),
        )
    ).order_by(Ticket.id)))


def retrieval(issues, engine, snapshot=None, stay=None):
    sources = []
    for issue in dict.fromkeys(issues):
        rule = engine.get_rule(issue)
        provenance = rule.provenance
        sources.append(GroundingSource(
            id=rule.id, title=rule.name,
            provenance=provenance.documented_reference or provenance.source_reference,
            summary=provenance.documented_workflow or provenance.source_observation,
        ))
    if snapshot and stay:
        unit = next(item for item in snapshot.units if item.id == stay.unit_id)
        scopes = {unit.id, unit.building_id, unit.property_id, unit.city_id}
        terms = repr(list(issues)).replace("_", " ").lower()
        for record in snapshot.knowledge:
            if not(record.reviewed_summary and record.ai_eligible
                   and record.freshness in {"older_note", "corroborated_structure"}
                   and scopes.intersection(record.resource_ids)):
                continue
            if not any(word in terms and word in record.title.lower()
                       for word in ("heating", "water", "wifi", "smoke", "internet")) and not (
                "wifi" in terms and "internet" in record.title.lower()
            ):
                continue
            sources.append(GroundingSource(id=record.id, title=record.title,
                provenance=f"{record.freshness}, revision {record.revision}, {record.at.isoformat()}",
                summary=record.reviewed_summary))
    return sources[:10]


PRIVATE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|https?://|\b(?:\d[ .()\-]*){4,}\b|"
    r"\b(?:AIza[A-Za-z0-9_-]{20,}|bearer\s+[A-Za-z0-9_-]{12,})\b|"
    r"\b(?:api[- ]?key|passport|credit card|iban|access code|door code|password|secret|pin)\s*(?:is|was|[:=])|"
    r"\b(?:my name is|i am called|my address is|contact me at)\b", re.I
)
INJECTION = re.compile(
    r"\b(?:ignore (?:all |the |your |previous |prior )*(?:instructions|rules)|system prompt|developer message|"
    r"override (?:the |your )?(?:rules|policy)|pretend|disregard|act as|run sql|execute code)\b", re.I
)


def model_context(context, tickets, prior_issues, sources, snapshot=None, stay=None):
    facts = {
        "stay": {"status": context.status, "check_in": str(context.check_in), "check_out": str(context.check_out),
                 "scheduled_check_in": str(context.check_in_time), "scheduled_check_out": str(context.check_out_time)},
        "amenities": context.amenities, "time_utc": (operation_time.get() or utc_now().replace(tzinfo=UTC)).isoformat(),
        "active_work": [{"reference": row.reference, "issue": row.issue_type, "status": row.status,
                         "incident": bool(row.incident_id)} for row in tickets],
        "previous_conversation_issues": prior_issues,
        "knowledge": [source.model_dump() for source in sources],
    }
    if snapshot and stay:
        unit = next(row for row in snapshot.units if row.id == stay.unit_id)
        places = {row.id: row.name for row in snapshot.places}
        facts["unit_context"] = {"city": unit.city, "unit": unit.name,
            "property": places.get(unit.property_id), "building": places.get(unit.building_id),
            "shared_heating_context": bool(unit.shared_system)}
        facts["job_statuses"] = [
            {"id": job.id, "department": job.department, "status": job.status,
             "scheduled": str(job.scheduled_date), "finished": str(job.finished_at)}
            for job in snapshot.jobs if job.unit_id == unit.id
            and (job.reservation_id == stay.id or job.reservation_id is None)
        ][:12]
    return facts
