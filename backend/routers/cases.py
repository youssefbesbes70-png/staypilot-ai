from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import lock_writes, provider_lock
from ..models import CaseEvidence, OperationalCase, RelocationOffer, Reservation, utc_now
from ..playbook_schemas import StrictModel
from ..services.alternative_apartments import alternatives
from ..services.operational_cases import active_offers, append_fact, case_view, follow_ups, history, replan
from ..services.operational_priority import PRIORITIES
from ..services.operations_errors import OperationError
from ..services.external_research import fresh_evidence, research_query, search
from ..services.audit_service import record
from .playbook import database_session
from .support import staff_cookie_name


router = APIRouter(prefix="/api/operations/cases", tags=["Operational cases"])
Database = Annotated[Session, Depends(database_session)]


class CaseAction(StrictModel):
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,90}$")
    action: Literal["offer", "complete_simulation", "invalidate_offer", "technician_failure",
                    "technician_verified", "reevaluate", "acknowledge_follow_up"]
    candidate_id: str | None = Field(None, max_length=80)
    offer_id: int | None = Field(None, gt=0)
    follow_up_id: int | None = Field(None, gt=0)
    effective_at: datetime | None = None


class ResearchRequest(StrictModel):
    purpose: Literal["laundry", "outage", "equipment"]


def get_case(session, case_id):
    case = session.get(OperationalCase, case_id)
    if case is None:
        raise OperationError("Operational case not found", 404)
    return case


def candidates(session, request, case):
    return alternatives(session, request.app.state.scenario_lab.snapshot,
                        session.get(Reservation, case.reservation_id), case,
                        include_demo=request.app.state.demo_clock is not None)


@router.get("")
def list_cases(session: Database):
    rows = list(session.scalars(select(OperationalCase)))
    rows.sort(key=lambda row: (row.state == "resolved", not row.assessment.get("safety", False),
                               PRIORITIES.get(row.assessment.get("guest_priority"), 4),
                               row.assessment.get("response_due_at") or "", row.id))
    return [case_view(session, row) for row in rows]


@router.get("/{case_id}")
def detail(case_id: int, session: Database):
    return case_view(session, get_case(session, case_id))


@router.get("/{case_id}/alternatives")
def list_candidates(case_id: int, request: Request, session: Database):
    return candidates(session, request, get_case(session, case_id))


@router.post("/{case_id}/research")
def research_case(case_id: int, payload: ResearchRequest, request: Request, session: Database):
    if not compare_digest(request.cookies.get(staff_cookie_name(request), "").encode(),
                          request.app.state.demo_staff_token.encode()):
        raise OperationError("Open the local operations workspace to request research.", 403)
    partners = request.app.state.partners
    with provider_lock(session.get_bind(), partners.research_lock, 1990202603) as acquired:
        if not acquired:
            raise OperationError("Public research is already in progress. Try again shortly.", 409)
        with session.begin():
            case = get_case(session, case_id)
            reservation = session.get(Reservation, case.reservation_id)
            query = research_query(partners, reservation, case, payload.purpose,
                                   demo_reference=request.app.state.context_service.demo_references[0])
            prior = fresh_evidence(history(session, case), payload.purpose, query)
            if prior:
                return {"case_reference": case.reference, **prior.data, "cached": True}
        result = search(partners, query, payload.purpose)
        with session.begin():
            case = get_case(session, case_id)
            append_fact(session, case, "research:" + result["retrieved_at"], "external_research",
                        source="public_tavily", **result)
            record(session, "external_research_completed", "Retrieved public sources for staff verification.",
                   case_id=case.id, reservation_id=case.reservation_id, purpose=payload.purpose)
            return {"case_reference": case.reference, **result, "cached": False}


@router.post("/{case_id}/actions")
def act(case_id: int, payload: CaseAction, request: Request, session: Database):
    if not compare_digest(request.cookies.get(staff_cookie_name(request), "").encode(),
                          request.app.state.demo_staff_token.encode()):
        raise OperationError("Open the local operations workspace before recording case actions", 403)
    with session.begin():
        lock_writes(session)
        case = get_case(session, case_id)
        reservation = session.get(Reservation, case.reservation_id)
        key = f"staff:{payload.request_id}"
        existing = session.scalar(select(CaseEvidence).where(CaseEvidence.case_id == case.id, CaseEvidence.event_key == key))
        operation = payload.model_dump(mode="json", exclude={"request_id"})
        if existing:
            if existing.data.get("operation") != operation:
                raise OperationError("Request ID already used for different case evidence")
            return case_view(session, case)
        now = utc_now()
        effective = payload.effective_at
        if effective:
            if effective.tzinfo is None:
                raise OperationError("Effective time needs an explicit UTC offset", 422)
            effective = effective.astimezone(UTC).replace(tzinfo=None)
            if effective > now:
                raise OperationError("Effective evidence cannot be in the future", 422)
        kind = payload.action
        if kind == "offer":
            candidate = next((row for row in candidates(session, request, case) if row["id"] == payload.candidate_id), None)
            if not candidate or candidate["status"] != "eligible":
                raise OperationError("Verify eligibility before offering this apartment")
            try:
                hour = now.replace(tzinfo=UTC).astimezone(ZoneInfo("Europe/Berlin")).hour
            except ZoneInfoNotFoundError:
                # The only offer-eligible fixture spans December in Berlin.
                hour = (now + timedelta(hours=1)).hour
            if case.facts.get("infant") and (hour >= 22 or hour < 7):
                raise OperationError("Late-night infant relocation requires separate staff assessment")
            pending = active_offers(session, case)
            if not pending or any(item.status != "assessment_pending" for item in pending):
                raise OperationError("A fresh guest relocation request is required, with no other offer in progress")
            offer = pending[0]
            offer.status, offer.candidate_id, offer.candidate_facts = "offered", candidate["id"], candidate
            offer.expires_at = now + timedelta(minutes=30)
            kind = "offer_recorded"
        elif kind in {"complete_simulation", "invalidate_offer"}:
            offer = session.get(RelocationOffer, payload.offer_id) if payload.offer_id else None
            if not offer or offer.case_id != case.id or offer.status not in {"offered", "accepted"}:
                raise OperationError("Select a current offer in this case")
            if kind == "complete_simulation":
                valid = any(row["id"] == offer.candidate_id and row["status"] == "eligible"
                            for row in candidates(session, request, case))
                if offer.status != "accepted" or offer.expires_at and offer.expires_at <= now or not valid:
                    raise OperationError("A valid offer and matching current guest consent are required")
                offer.status = "simulated_completed"
                case.facts = {**case.facts, "simulated_relocation_completed": True, "guest_impact_recurred": False}
                kind = "relocation_simulated"
            else:
                offer.status = "invalidated"
                kind = "offer_invalidated"
        elif kind == "reevaluate":
            for offer in active_offers(session, case):
                if offer.expires_at and offer.expires_at <= now:
                    offer.status = "expired"
        else_data = {}
        if kind == "acknowledge_follow_up":
            current = next((item for item in follow_ups(session, case) if item["id"] == payload.follow_up_id), None)
            if not current or current["status"] != "pending":
                raise OperationError("Select a pending follow-up in this case")
            kind = "follow_up_acknowledged"
            else_data["follow_up_id"] = payload.follow_up_id
        append_fact(session, case, key, kind, source="demo_staff", effective_at=effective, operation=operation,
                    simulation=True, **else_data)
        if payload.action in {"technician_failure", "technician_verified"}:
            observed = [e for e in history(session, case) if e.kind in {"technician_failure", "technician_verified"}]
            failure = observed[-1].kind == "technician_failure"
            case.facts = {**case.facts, "technician_failure": failure}
            if failure and case.state in {"monitoring", "resolved"}:
                case.state = "verification_required"
        replan(session, request.app.state.playbook_engine, case, reservation,
               actor="demo_staff", trigger=key, at=now)
        session.flush()
        return case_view(session, case)
