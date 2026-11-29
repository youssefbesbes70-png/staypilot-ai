
from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Reservation
from ..playbook_schemas import (
    ActionType,
    EvaluateRequest,
    EvaluationResult,
    Playbook,
    PlaybookRule,
    ReservationContext,
    Trigger,
)
from ..services.issue_classifier import classify_issues

router = APIRouter(prefix="/api", tags=["Playbook"])


def database_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def get_context(request: Request, session: Session, reservation_id: int) -> ReservationContext:
    context = request.app.state.context_service.get(session, reservation_id)
    if context is None:
        raise HTTPException(status_code=404, detail="Reservation not found")
    return context


@router.get("/playbook")
def playbook(request: Request) -> Playbook:
    return request.app.state.playbook_engine.playbook


@router.get("/playbook/{issue_type}")
def playbook_rule(issue_type: str, request: Request) -> PlaybookRule:
    rule = request.app.state.playbook_engine.get_rule(issue_type)
    if rule.issue_type != issue_type:
        raise HTTPException(status_code=404, detail="Playbook rule not found")
    return rule


@router.get("/reservations/demo")
def demo_reservations(
    request: Request, session: Session = Depends(database_session)
) -> list[ReservationContext]:
    service = request.app.state.context_service
    ids = session.scalars(
        select(Reservation.id)
        .where(Reservation.reference.in_(service.demo_references))
        .order_by(Reservation.id)
    ).all()
    contexts = [get_context(request, session, id_) for id_ in ids]
    return [context for context in contexts if context.provenance != "database"]


@router.get("/reservations/{reservation_id}/context")
def reservation_context(
    reservation_id: int, request: Request, session: Session = Depends(database_session)
) -> ReservationContext:
    return get_context(request, session, reservation_id)


@router.post("/playbook/evaluate")
def evaluate(
    payload: EvaluateRequest, request: Request, session: Session = Depends(database_session)
) -> EvaluationResult:
    context = get_context(request, session, payload.reservation_id)
    classifications = classify_issues(payload.message)
    engine = request.app.state.playbook_engine
    danger = any(issue.issue_type == "physical_danger" for issue in classifications)
    plans = [
        engine.build_action_plan(
            issue.issue_type, context, (Trigger.DANGER,) if danger else ()
        )
        for issue in classifications
    ]
    for plan in plans:
        if plan.issue_type == "poor_wifi" and not danger:
            plan.action = ActionType.TROUBLESHOOT
            plan.ticket_required = False
            plan.guest_response_guidance = "Reconnect on the affected device and check whether a second device can connect."
            plan.rationale.append("Initial assessment uses troubleshooting before opening work. Prior failed steps and device scope are checked during the live workflow.")
    # Present urgent plans first, keeping classifier order within each priority.
    plans.sort(key=lambda plan: {"urgent": 0, "high": 1, "normal": 2}[plan.priority])
    ordered_issues = {issue.issue_type: issue for issue in classifications}
    return EvaluationResult(
        reservation_id=payload.reservation_id,
        classifications=[ordered_issues[plan.issue_type] for plan in plans],
        plans=plans,
        message_status="evaluated" if plans else "no_active_issue_detected",
    )
