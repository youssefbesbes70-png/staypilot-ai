from contextlib import asynccontextmanager
from datetime import datetime
from os import getenv
from pathlib import Path
from secrets import token_urlsafe
from hmac import digest
from tempfile import TemporaryDirectory

from fastapi import FastAPI, Request
from sqlalchemy import select
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config import FRONTEND_DIR, database_path
from .arbio_schemas import Snapshot
from .agents.provider import GeminiProvider, Settings
from .database import initialize_database, make_engine, make_session_factory
from .import_arbio import snapshot_path
from .models import Reservation, operation_time
from .operations_migration import migrate_operations
from .routers.health import router
from .routers.arbio import router as arbio_router
from .routers.agent import router as agent_router
from .routers.operations import router as operations_router
from .routers.support import demo_cookie_name, router as support_router, staff_cookie_name
from .routers.cases import router as cases_router
from .routers.voice import router as voice_router
from .routers.partners import router as partners_router
from .partners import Partners
from .routers.playbook import router as playbook_router
from .services.context_service import ContextService
from .services.operations_errors import OperationError
from .services.playbook_engine import PlaybookEngine, load_playbook
from .services.scenario_replay import ScenarioLab, DurableScenarioLab
from .deployment_access import DeploymentAccess
from .portfolio import PortfolioAccess, PortfolioGemini, PortfolioSessions, PortfolioStore
from .seed import seed_demo


def create_app(db_path: Path | None = None, arbio_path: Path | None = None, llm_provider=None, *, require_hosted=False) -> FastAPI:
    hosted = require_hosted or getenv("VERCEL") == "1" or bool(getenv("STAYPILOT_DEMO_PASSWORD"))
    public = hosted and getenv("STAYPILOT_PUBLIC_DEMO") == "1"
    password = getenv("STAYPILOT_DEMO_PASSWORD", "")
    if hosted and (len(password) < 32 or not getenv("DATABASE_URL") or db_path is not None):
        raise RuntimeError("Hosted demo requires PostgreSQL and a random STAYPILOT_DEMO_PASSWORD of at least 32 characters")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = make_engine(db_path if db_path is not None else database_path())
        try:
            if hosted and (engine.url.query.get("sslmode") not in {"require", "verify-ca", "verify-full"}):
                raise RuntimeError("Hosted DATABASE_URL must require TLS")
            initialize_database(engine)
            migrate_operations(engine)
            app.state.session_factory = make_session_factory(engine)
            path = arbio_path if arbio_path is not None and not hosted else snapshot_path()
            snapshot = Snapshot.model_validate_json(path.read_bytes()) if path.is_file() else None
            app.state.context_service = ContextService()
            if hosted:
                allowed = set(app.state.context_service.demo_references)
                if snapshot:
                    allowed.update(row.id for row in snapshot.reservations)
                with app.state.session_factory() as session:
                    if session.scalar(select(Reservation.id).where(Reservation.reference.not_in(allowed)).limit(1)):
                        raise RuntimeError("Hosted demo requires a dedicated synthetic database")
            if engine.dialect.name == "postgresql":
                with app.state.session_factory() as session:
                    seed_demo(session)
            if public:
                app.state.portfolio_store = PortfolioStore(engine, password)
                app.state.session_factory = PortfolioSessions(engine)
            app.state.hosted = hosted
            app.state.playbook_engine = PlaybookEngine(load_playbook())
            app.state.gemini_provider = llm_provider if llm_provider is not None else GeminiProvider(Settings.load())
            if public:
                app.state.gemini_provider = PortfolioGemini(app.state.gemini_provider)
            app.state.partners = Partners(sessions=app.state.session_factory if engine.dialect.name == "postgresql" else None)
            app.state.demo_guest_token = digest(password.encode(), b"staypilot-guest", "sha256").hex() if hosted else token_urlsafe(32)
            app.state.demo_staff_token = digest(password.encode(), b"staypilot-staff", "sha256").hex() if hosted else token_urlsafe(32)
            clock = getenv("STAYPILOT_DEMO_CLOCK", "2026-12-12T12:00:00+00:00" if hosted else "").strip()
            app.state.demo_clock = datetime.fromisoformat(clock) if clock else None
            app.state.synthetic_analytics = getenv("STAYPILOT_SYNTHETIC_ANALYTICS", "true" if hosted else "").strip().lower() in {"true", "1", "yes"}
            if app.state.demo_clock and app.state.demo_clock.utcoffset() is None:
                raise ValueError("STAYPILOT_DEMO_CLOCK requires an explicit UTC offset")
            with TemporaryDirectory(prefix="staypilot-replay-") as folder:
                lab = (DurableScenarioLab(Path(folder), snapshot, app.state.playbook_engine, app.state.session_factory)
                       if engine.dialect.name == "postgresql" else ScenarioLab(Path(folder), snapshot, app.state.playbook_engine))
                app.state.scenario_lab = lab
                try:
                    yield
                finally:
                    lab.close()
        finally:
            engine.dispose()

    app = FastAPI(title="StayPilot AI", version="0.1.0", lifespan=lifespan)
    app.include_router(router)
    app.include_router(playbook_router)
    app.include_router(operations_router)
    app.include_router(arbio_router)
    app.include_router(agent_router)
    app.include_router(support_router)
    app.include_router(cases_router)
    app.include_router(voice_router)
    app.include_router(partners_router)
    app.mount("/guest-assets", StaticFiles(directory=FRONTEND_DIR / "guest", check_dir=True), name="guest-assets")
    app.mount("/operations-assets", StaticFiles(directory=FRONTEND_DIR / "operations", check_dir=True), name="operations-assets")

    @app.middleware("http")
    async def use_demo_clock(request: Request, call_next):
        clock = request.app.state.demo_clock
        if clock is None or not request.url.path.startswith("/api/") or request.url.path.startswith("/api/arbio/"):
            return await call_next(request)
        token = operation_time.set(clock)
        try:
            return await call_next(request)
        finally:
            operation_time.reset(token)

    @app.exception_handler(OperationError)
    async def operation_error(_request: Request, error: OperationError):
        return JSONResponse(status_code=error.status, content={"detail": str(error)})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        if request.url.path == "/api/playbook/evaluate":
            return JSONResponse(
                status_code=422,
                content={"detail": "Provide a positive reservation ID and a message of 1ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬Å“2000 characters."},
            )
        if request.url.path in {"/api/conversations/process", "/api/agent/process", "/api/guest/support/messages"} or request.url.path.endswith("/reply"):
            return JSONResponse(
                status_code=422,
                content={"detail": "Provide a valid reservation ID, request ID, and guest message."},
            )
        return await request_validation_exception_handler(request, error)

    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse("/guest")

    @app.get("/guest", include_in_schema=False)
    def guest() -> RedirectResponse:
        return RedirectResponse("/guest/demo")

    @app.get("/guest/demo", include_in_schema=False)
    def guest_demo(request: Request) -> FileResponse:
        response = FileResponse(FRONTEND_DIR / "guest" / "index.html", media_type="text/html")
        response.set_cookie(demo_cookie_name(request), request.app.state.demo_guest_token,
                            httponly=True, secure=hosted, samesite="strict", path="/api/guest")
        return response

    @app.get("/demo", include_in_schema=False)
    def demo():
        path = FRONTEND_DIR / "operations" / "demo.html"
        if not hosted:
            return FileResponse(path, media_type="text/html")
        html = path.read_text(encoding="utf-8")
        if public:
            reset = ('<form method="post" action="/demo/reset" '
                     'onsubmit="return confirm(&quot;Reset your demo conversations, tickets and replay?&quot;)">'
                     '<button type="submit">Reset Demo</button></form>')
            links = ('<p>Fictional reservations and synthetic operations data. '
                     'Built at Big Berlin Hack 2026 for the Arbio challenge.</p>'
                     '<p><a href="/guest/demo">Explore Guest Experience</a> '
                     '<a href="https://github.com/youssefbesbes70-png/staypilot-ai">View GitHub Repository</a></p>')
            return HTMLResponse(html.replace("</main>", f"{links}{reset}</main>"))
        logout = '<form method="post" action="/demo/logout"><button type="submit">Sign out</button></form>'
        return HTMLResponse(html.replace("</main>", f"{logout}</main>"))

    @app.get("/operations", include_in_schema=False)
    def operations(request: Request):
        path = FRONTEND_DIR / "operations" / "index.html"
        if public:
            html = path.read_text(encoding="utf-8").replace('<a href="/docs">API docs</a>', '<a href="/demo">Demo home</a>')
            response = HTMLResponse(html)
        else:
            response = FileResponse(path, media_type="text/html")
        response.set_cookie(staff_cookie_name(request), request.app.state.demo_staff_token,
                            httponly=True, secure=hosted, samesite="strict", path="/api/support")
        response.set_cookie(staff_cookie_name(request), request.app.state.demo_staff_token,
                            httponly=True, secure=hosted, samesite="strict", path="/api/operations/cases")
        response.set_cookie(staff_cookie_name(request), request.app.state.demo_staff_token,
                            httponly=True, secure=hosted, samesite="strict", path="/api/operations/analytics")
        return response

    if public:
        app.add_middleware(PortfolioAccess)
    elif hosted:
        app.add_middleware(DeploymentAccess, password=password)
    return app


app = create_app()
