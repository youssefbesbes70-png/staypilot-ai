"""Explainable demo priority policy. Existing ticket priority remains the work team's priority."""
import re
from datetime import UTC, timedelta

from sqlalchemy import select

from ..agents.grounding import active_work
from ..models import AuditEvent, CaseTicket, OperationalCase, utc_now
from .audit_service import record
from .ticket_service import ACTIVE


SAFETY = frozenset({"physical_danger", "smoke_alarm"})
ESSENTIAL = frozenset({"unable_to_enter", "lock_failure", "water_leak", "broken_shower",
                       "no_hot_water", "heating_failure"})
PRIORITIES = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
INFANT = re.compile(r"\b(?:infant|baby|[1-9]\d?[- ]month[- ]old)\b", re.I)
REMOTE = re.compile(r"\b(?:work(?:ing)? remotely|work(?:ing)? from (?:the |this )?(?:apartment|flat)|remote work(?:er)?)\b", re.I)
ACCESSIBILITY = re.compile(r"\b(?:wheelchair user|use a wheelchair|require step.free access|need step.free access)\b", re.I)
PET = re.compile(r"\b(?:travel(?:ling|ing)? with (?:my|our|a) (?:dog|cat|pet)|bring (?:my|our|a) (?:dog|cat|pet))\b", re.I)


def assess(issue, default, *, facts=None, relocated=False, arrival=None, reported_at=None, now=None):
    facts = facts or {}
    now = now or utc_now()
    guest = default
    repair = default
    factors = []
    missing = []
    safety = issue in SAFETY
    if safety:
        guest = repair = "urgent"
        factors.append("Immediate reported safety risk")
    elif issue in ESSENTIAL:
        factors.append("Essential apartment function")
        if issue in {"no_hot_water", "heating_failure", "broken_shower"} and facts.get("infant"):
            guest = "urgent"
            factors.append("Guest reported travelling with an infant (demo assistance policy)")
        if facts.get("step_free") and issue in {"unable_to_enter", "broken_shower"}:
            guest = "urgent"
            factors.append("Guest reported an accessibility requirement (demo assistance policy)")
        if facts.get("suitable_alternative") is False and issue == "broken_shower":
            guest = "urgent"
            factors.append("No verified suitable alternative covers the remaining stay")
        elif issue in {"no_hot_water", "broken_shower", "heating_failure"} and facts.get("suitable_alternative") is None:
            missing.append("Suitability and availability of alternative accommodation")
        if relocated:
            guest = "normal"
            factors.append("Guest accommodation impact addressed by verified simulated relocation")
        if arrival is not None and timedelta() <= arrival - now <= timedelta(hours=24):
            repair = "urgent"
            factors.append("A confirmed next arrival is within 24 hours (demo readiness threshold)")
    elif issue == "poor_wifi" and facts.get("remote_work") and facts.get("nights", 0) >= 3:
        guest = "high" if default == "normal" else default
        factors.append("Guest reports remote work on a stay of at least three nights (Arbio §8)")
    if not factors:
        factors.append("Playbook issue baseline")
    anchor = reported_at or now
    delay = {"urgent": timedelta(), "high": timedelta(hours=2), "normal": timedelta(hours=24),
             "low": timedelta(hours=24)}.get(guest, timedelta(hours=24))
    overdue = now > anchor + delay
    return {"guest_priority": guest, "repair_priority": repair, "department_priority": default,
            "response_due_at": (anchor + delay).replace(tzinfo=UTC).isoformat(),
            "readiness_due_at": arrival.replace(tzinfo=UTC).isoformat() if arrival else None,
            "factors": factors, "missing": missing, "safety": safety,
            "response_target_elapsed": overdue,
            "policy": "Arbio procedure with explicit demo thresholds"}


def guest_facts(body):
    return {key: True for key, signal in (("infant", INFANT), ("remote_work", REMOTE),
                                          ("step_free", ACCESSIBILITY), ("pet", PET)) if signal.search(body)}


def latest_assessments(session, ticket_ids):
    if not ticket_ids:
        return {}
    found = {}
    for row in session.scalars(select(AuditEvent).where(
        AuditEvent.event_type == "operational_priority_assessed", AuditEvent.ticket_id.in_(ticket_ids)
    ).order_by(AuditEvent.id.desc())):
        found.setdefault(row.ticket_id, row.details["assessment"])
    # Each reservation may have its own guest-impact case on the same unit ticket.
    grouped = {}
    for ticket_id, assessment in session.execute(select(CaseTicket.ticket_id, OperationalCase.assessment)
        .join(OperationalCase, OperationalCase.id == CaseTicket.case_id)
        .where(CaseTicket.ticket_id.in_(ticket_ids), OperationalCase.state != "resolved")):
        if assessment:
            previous = grouped.get(ticket_id)
            rank = lambda value: (PRIORITIES.get(value["guest_priority"], 4), value["response_due_at"])
            if previous is None or rank(assessment) < rank(previous):
                grouped[ticket_id] = assessment
    found.update(grouped)
    return found


def ticket_rank(ticket, assessment=None):
    assessment = assessment or {}
    priority = assessment.get("guest_priority", ticket.priority)
    active = ticket.status in ACTIVE
    rank = (0 if ticket.issue_type in SAFETY else 1 if priority == "urgent" else
            2 if ticket.issue_type in ESSENTIAL else 3 if priority == "high" else 4)
    due = assessment.get("response_due_at") or assess(ticket.issue_type, priority, reported_at=ticket.created_at)["response_due_at"]
    return (not active, rank, due, ticket.created_at, ticket.id)


def assess_guest_work(session, reservation, message, issue_types):
    current_facts = guest_facts(message.body)
    if current_facts:
        record(session, "operational_guest_context", "Recorded guest-reported support requirements.",
               reservation_id=reservation.id, conversation_id=message.conversation_id,
               message_id=message.id, facts=current_facts)
    facts = {}
    for event in session.scalars(select(AuditEvent).where(
        AuditEvent.event_type == "operational_guest_context",
        AuditEvent.details["reservation_id"].as_integer() == reservation.id)):
        facts.update(event.details["facts"])
    facts["nights"] = (reservation.check_out - reservation.check_in).days
    work = [t for t in active_work(session, reservation.id) if t.issue_type in issue_types or current_facts]
    previous = latest_assessments(session, [t.id for t in work])
    for t in work:
        decision = assess(t.issue_type, t.priority, facts=facts, reported_at=t.created_at)
        before = previous.get(t.id)
        if before != decision:
            record(session, "operational_priority_assessed", "Assessed guest assistance and property readiness separately.",
                   ticket_id=t.id, reservation_id=reservation.id, conversation_id=message.conversation_id,
                   message_id=message.id, previous=before, assessment=decision)
