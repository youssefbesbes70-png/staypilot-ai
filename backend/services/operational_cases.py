"""Operational decisions and immutable evidence for the existing work engine."""
import re
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import select

from ..models import AuditEvent, CaseEvidence, CaseTicket, OperationalCase, RelocationOffer, Reservation, Ticket, utc_now
from .action_executor import guest_confirmations
from .alternative_apartments import alternatives
from .audit_service import record
from .guest_workflows import CHECKOUT, QUESTION, RELOCATE, WITHDRAWAL
from .issue_classifier import classify_issues
from .operational_priority import ESSENTIAL, SAFETY, assess, guest_facts
from .operations_errors import OperationError
from .ticket_service import ACTIVE


HEAT = {"no_hot_water", "heating_failure"}
PENDING_OFFERS = {"assessment_pending", "offered", "accepted"}
CONSENT = re.compile(r"^\s*I\s+(accept|decline)\s+(RO-\d+)\s*[.!]?\s*$", re.I)
RECURRENCE = re.compile(r"\b(?:again|returned|stopped working|only worked)\b", re.I)


def history(session, case):
    return list(session.scalars(select(CaseEvidence).where(CaseEvidence.case_id == case.id)
                                .order_by(CaseEvidence.effective_at, CaseEvidence.id)))


def offers(session, case):
    return list(session.scalars(select(RelocationOffer).where(RelocationOffer.case_id == case.id)
                                .order_by(RelocationOffer.id)))


def cases_for(session, reservation_id):
    return list(session.scalars(select(OperationalCase).where(OperationalCase.reservation_id == reservation_id)
                                .order_by(OperationalCase.id)))


def append_fact(session, case, key, kind, *, source="guest", effective_at=None, message_id=None, **data):
    session.add(CaseEvidence(case_id=case.id, event_key=key, kind=kind, source=source,
                             effective_at=effective_at or utc_now(), message_id=message_id, data=data))


def active_offers(session, case):
    return [offer for offer in offers(session, case) if offer.status in PENDING_OFFERS]


def ensure_follow_up(session, case, key, *, owner, reason, due_at, dependency=None):
    if session.scalar(select(CaseEvidence.id).where(CaseEvidence.case_id == case.id,
                                                     CaseEvidence.event_key == key)) is None:
        append_fact(session, case, key, "follow_up_open", source="system", owner=owner, reason=reason,
                    due_at=due_at, dependency=dependency)


def follow_ups(session, case):
    rows = history(session, case)
    completed = {e.data.get("follow_up_id") for e in rows if e.kind == "follow_up_acknowledged"}
    return [{"id": e.id, "status": "acknowledged" if e.id in completed else "pending", **e.data}
            for e in rows if e.kind == "follow_up_open"]


def path_options(case):
    essential = bool(set(case.symptoms) & ESSENTIAL)
    safety = bool(set(case.symptoms) & SAFETY)
    rows = [
        ("repair_now", "recommended" if case.path == "repair_now" else "review",
         "Route the affected function to the responsible team and verify the scope.",
         ["Repair feasibility and timing"], ["Property Management for work beyond authorization"]),
        ("repair_later", "recommended" if case.path == "repair_later" else "requires_verification" if not safety else "ineligible",
         "Use routine coordination or a reviewed safe workaround before deferring repair.",
         ["Safe workaround and affected-stay impact"] if essential else [], []),
        ("relocate", "recommended" if case.path == "relocate" else "requires_verification" if essential else "ineligible",
         "Protect the guest's accommodation needs while property work remains open.",
         ["Verified candidate for the remaining stay", "Current explicit guest consent"], ["Authorized relocation review"]),
        ("compensate_or_cancel", "requires_verification",
         "Review if restoration and a suitable alternative are unavailable.",
         ["Paid amount and booking terms", "Confirmed impact and alternatives"], ["Authorized guest-experience review"]),
    ]
    return [{"path": key, "eligibility": status, "reason": reason, "missing": missing,
             "approvals": approval, "cost": None, "cost_note": "Cost unverified"}
            for key, status, reason, missing, approval in rows]


def replan(session, engine, case, reservation, *, actor, trigger, at=None):
    before = {"path": case.path, "state": case.state, "assessment": case.assessment}
    facts = case.facts
    open_offers = active_offers(session, case)
    next_stay = session.scalar(select(Reservation).where(
        Reservation.unit_id == reservation.unit_id, Reservation.id != reservation.id,
        Reservation.status.not_in(["completed", "cancelled", "canceled", "no_show"]),
        Reservation.check_in >= reservation.check_out,
    ).order_by(Reservation.check_in, Reservation.id).limit(1))
    # Starts a date-based readiness assessment. Midnight is not a confirmed arrival time.
    arrival = datetime.combine(next_stay.check_in, time()) if next_stay else None
    baseline = min((engine.get_rule(issue).priority for issue in case.symptoms),
                   key=lambda value: {"urgent": 0, "high": 1, "normal": 2, "low": 3}.get(value, 4))
    relocated = bool(facts.get("simulated_relocation_completed") and not facts.get("guest_impact_recurred"))
    case.assessment = assess(case.issue_type, baseline, facts=facts,
                             relocated=relocated, arrival=arrival,
                             reported_at=case.created_at, now=at)
    if case.state == "monitoring" and facts.get("technician_failure"):
        case.state = "verification_required"
    if set(case.symptoms) & SAFETY:
        case.path = "repair_now"
    elif open_offers:
        case.path = "relocate"
    elif case.state == "monitoring" or (relocated and case.assessment["repair_priority"] != "urgent"):
        case.path = "repair_later"
    else:
        case.path = "repair_now" if set(case.symptoms) & ESSENTIAL else "repair_later"
    if case.path != "relocate":
        case.assessment["missing"] = [item for item in case.assessment["missing"]
                                      if item != "Suitability and availability of alternative accommodation"]
    after = {"path": case.path, "state": case.state, "assessment": case.assessment}
    if before != after:
        record(session, "operational_case_replanned", "Reassessed the current case using scoped evidence.",
               actor=actor, reservation_id=reservation.id, case_id=case.id, trigger=trigger,
               previous=before, current=after)
    if case.issue_type == "checkout_verification":
        ensure_follow_up(session, case, "followup:checkout", owner="guest_support",
                         reason="Verify the applicable checkout time with the reservation owner.",
                         due_at=case.assessment["response_due_at"])
    if case.state in {"monitoring", "verification_required"} and set(case.symptoms) & ESSENTIAL:
        recovery = next((row for row in reversed(history(session, case)) if row.kind == "guest_reported_recovery"), None)
        if recovery:
            ensure_follow_up(session, case, f"followup:restoration:{recovery.id}", owner="property_management",
                             reason="Reconcile the guest’s report with technical evidence and confirm restoration.",
                             due_at=None, dependency="Linked repair or safety verification")
    case.updated_at = utc_now()


def observe_guest(session, engine, reservation, message, decision, *, checkout_conflict=False,
                  snapshot=None, include_demo=False):
    baseline = {x.issue_type for x in classify_issues(message.body)}
    model_reports = {x.issue_type for x in (decision.identified or [])} if decision else set()
    reports = (baseline | model_reports) - {"unknown", "wifi_credentials", "payment_dispute", "poor_wifi"}
    confirmed = set(guest_confirmations(message.body)) | set(decision.confirmed or [] if decision else [])
    cases = cases_for(session, reservation.id)
    by_issue = {case.issue_type: case for case in cases}
    facts = guest_facts(message.body)
    for event in session.scalars(select(AuditEvent).where(
        AuditEvent.event_type == "operational_guest_context",
        AuditEvent.details["reservation_id"].as_integer() == reservation.id,
    )):
        facts = {**event.details["facts"], **facts}
    facts["nights"] = (reservation.check_out - reservation.check_in).days
    touched = {}
    def ensure(issue):
        if issue in by_issue:
            return by_issue[issue]
        case = OperationalCase(reservation_id=reservation.id, issue_type=issue, state="open",
                               path="repair_now" if issue in ESSENTIAL | SAFETY else "repair_later",
                               symptoms=[issue], facts=facts, assessment={})
        session.add(case)
        session.flush()
        by_issue[issue] = case
        return case

    recurrent = bool(RECURRENCE.search(message.body))
    if checkout_conflict and CHECKOUT.search(message.body) and QUESTION.search(message.body):
        case = ensure("checkout_verification")
        append_fact(session, case, f"message:{message.id}:checkout", "knowledge_conflict", message_id=message.id,
                    sources=["Reservation summary", "Checkout guide"], values=["11:00", "10:00"])
        touched[case.id] = case
    for issue in sorted(reports):
        # Co-reported heating and hot-water symptoms are a hypothesis within this stay, never a building merge.
        inherited = next((case.issue_type for case in by_issue.values() if issue in case.symptoms), None)
        key = (inherited or ("no_hot_water" if issue == "heating_failure" and "no_hot_water" in reports
                            and issue not in by_issue else issue))
        case = ensure(key)
        case.symptoms = sorted(set(case.symptoms) | {issue})
        if set(case.symptoms) >= HEAT:
            case.facts = {**case.facts, "suspected_cause": "Potential shared heating/hot-water equipment; technical verification required"}
        kind = "recurrence" if recurrent or case.state in {"monitoring", "resolved"} else "guest_report"
        if kind == "recurrence" and case.facts.get("simulated_relocation_completed"):
            case.facts = {**case.facts, "guest_impact_recurred": True}
        case.state = "open"
        append_fact(session, case, f"message:{message.id}:{issue}", kind, message_id=message.id, issue=issue)
        touched[case.id] = case
    for case in set(by_issue.values()):
        if set(case.symptoms) & (confirmed - reports):
            append_fact(session, case, f"message:{message.id}:recovery", "guest_reported_recovery", message_id=message.id)
            if not set(case.symptoms) & (SAFETY | reports):
                case.state = "verification_required" if case.facts.get("technician_failure") else "monitoring"
            touched[case.id] = case
        if guest_facts(message.body):
            append_fact(session, case, f"message:{message.id}:context", "guest_context",
                        message_id=message.id, **guest_facts(message.body))
            touched[case.id] = case
    withdrawing = bool(WITHDRAWAL.search(message.body))
    consent = CONSENT.fullmatch(message.body)
    if withdrawing or consent:
        for case in set(by_issue.values()):
            for offer in active_offers(session, case):
                target = None
                if withdrawing:
                    target = "withdrawn"
                elif offer.reference == consent[2].upper() and offer.status == "offered":
                    target = ("expired" if offer.expires_at and offer.expires_at <= utc_now()
                              else "accepted" if consent[1].lower() == "accept" else "declined")
                if target:
                    offer.status = target
                    append_fact(session, case, f"message:{message.id}:offer:{offer.id}", f"offer_{target}",
                                message_id=message.id, offer_id=offer.id)
                    if target == "withdrawn":
                        record(session, "relocation_withdrawn", "Guest withdrew the local move request.",
                               case_id=case.id, reservation_id=reservation.id, conversation_id=message.conversation_id)
                    touched[case.id] = case
    elif RELOCATE.search(message.body):
        relevant = [case for case in set(by_issue.values()) if set(case.symptoms) & ESSENTIAL and case.state != "resolved"]
        case = min(relevant, key=lambda row: (row.issue_type not in reports, row.id)) if relevant else ensure("relocation_request")
        if not active_offers(session, case):
            session.add(RelocationOffer(case_id=case.id, status="assessment_pending"))
        candidates = alternatives(session, snapshot, reservation, case, include_demo=include_demo)
        assessment = {"synthetic_eligible": any(row["status"] == "eligible" for row in candidates),
                      "requires_verification": sum(row["status"] == "requires_verification" for row in candidates)}
        append_fact(session, case, f"message:{message.id}:relocation", "relocation_requested",
                    message_id=message.id, **assessment)
        record(session, "relocation_review_requested", "Assessed alternatives for the remaining stay.",
               conversation_id=message.conversation_id, message_id=message.id, case_id=case.id, **assessment)
        touched[case.id] = case
    for case in touched.values():
        case.facts = {**case.facts, **facts}
        replan(session, engine, case, reservation, actor="guest", trigger=f"message:{message.id}")
    return by_issue


def link_work(session, engine, reservation, message, cases, executions):
    for result in executions:
        if not result.ticket:
            continue
        case = cases.get(result.issue_type)
        if case is None:
            case = next((item for item in cases_for(session, reservation.id) if item.issue_type == result.issue_type), None)
        if case is None:
            case = next((item for item in cases.values() if result.issue_type in item.symptoms), None)
        if case is None:
            case = OperationalCase(reservation_id=reservation.id, issue_type=result.issue_type,
                                   path="repair_later", state="open", symptoms=[result.issue_type], facts={}, assessment={})
            session.add(case)
            session.flush()
            cases[result.issue_type] = case
            replan(session, engine, case, reservation, actor="system", trigger=f"message:{message.id}")
        attach_work(session, case, result.ticket.id)
        if result.issue_type in SAFETY:
            ensure_follow_up(session, case, f"followup:duty:{result.ticket.id}", owner="property_management",
                             reason="Guest Communication to alert on-call Property Management and record the contact.",
                             due_at=case.assessment.get("response_due_at"))
        if result.ticket.status == "resolved":
            sync_case_closure(session, result.ticket.id, f"message:{message.id}:closure")


def attach_work(session, case, ticket_id):
    if session.get(CaseTicket, (case.id, ticket_id)) is None:
        session.add(CaseTicket(case_id=case.id, ticket_id=ticket_id))


def sync_case_closure(session, ticket_id, key):
    linked_cases = list(session.scalars(select(OperationalCase).join(CaseTicket).where(CaseTicket.ticket_id == ticket_id)))
    for case in linked_cases:
        active = session.scalar(select(Ticket.id).join(CaseTicket).where(
            CaseTicket.case_id == case.id, Ticket.status.in_(ACTIVE)).limit(1))
        if not active and case.state != "resolved":
            case.state = "resolved"
            append_fact(session, case, key, "work_resolved", source="system")


def case_view(session, case):
    linked = list(session.scalars(select(Ticket).join(CaseTicket).where(CaseTicket.case_id == case.id)
                                  .order_by(Ticket.id)))
    reservation = session.get(Reservation, case.reservation_id)
    rows = history(session, case)
    return {
        "id": case.id, "reference": case.reference, "reservation_id": case.reservation_id,
        "unit": reservation.unit.name, "issue_type": case.issue_type, "symptoms": case.symptoms,
        "state": case.state, "path": case.path, "options": path_options(case), "assessment": case.assessment,
        "suspected_cause": case.facts.get("suspected_cause"),
        "tickets": [{"id": t.id, "reference": t.reference, "team": t.assigned_team, "status": t.status,
                     "incident_id": t.incident_id, "active": t.status in ACTIVE} for t in linked],
        "coordinator": next((t.assigned_team for t in reversed(linked) if t.status in ACTIVE), "guest_support"),
        "follow_ups": follow_ups(session, case),
        "offers": [{"id": o.id, "reference": o.reference, "status": o.status,
                    "candidate": o.candidate_facts, "expires_at": o.expires_at} for o in offers(session, case)],
        "evidence": [{"kind": e.kind, "source": e.source, "effective_at": e.effective_at,
                      "ingested_at": e.created_at, "message_id": e.message_id, "data": e.data} for e in rows],
    }
