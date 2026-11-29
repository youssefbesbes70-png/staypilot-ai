from hmac import compare_digest

from fastapi import APIRouter, Request
from sqlalchemy import select

from ..models import AuditEvent
from ..services.operations_errors import OperationError
from ..services.partner_analytics import sync_analytics
from .support import staff_cookie_name


router = APIRouter(prefix="/api/operations", tags=["Technology partners"])


@router.get("/partners")
def partner_status(request: Request):
    provider = request.app.state.gemini_provider
    unavailable = provider.unavailable
    gemini = ("fallback" if unavailable == "disabled" else "not_configured" if unavailable == "missing_key"
              else "temporarily_unavailable" if unavailable else "configured")
    if not unavailable:
        with request.app.state.session_factory() as session:
            if session.scalar(select(AuditEvent.id).where(AuditEvent.event_type == "agent_decision",
                    AuditEvent.details["status"].as_string() == "validated",
                    AuditEvent.details["mode"].as_string() == "gemini",
                    AuditEvent.details["model"].as_string() == provider.model).limit(1)):
                gemini = "verified"
    partners = request.app.state.partners
    observed = partners.observations()
    statuses = {name: partners.configuration_status(name) for name in ("gradium", "tavily", "clickhouse")}
    return {"gemini": gemini,
            **{name: observed.get(name, base) if base == "configured" else base for name, base in statuses.items()},
            "gradium_transcription": statuses["gradium"] == "configured" and observed.get("gradium_stt") == "verified",
            "gradium_playback": statuses["gradium"] == "configured" and observed.get("gradium_tts") == "verified"}


@router.post("/analytics/sync")
def analytics(request: Request):
    if not compare_digest(request.cookies.get(staff_cookie_name(request), "").encode(),
                          request.app.state.demo_staff_token.encode()):
        raise OperationError("Open Operations to sync analytics.", 403)
    if request.app.state.demo_clock is None or not request.app.state.synthetic_analytics:
        raise OperationError("Analytics export is limited to an isolated in-stay demo.", 403)
    return sync_analytics(request.app.state.partners, request.app.state.session_factory,
                          request.app.state.context_service.demo_references)
