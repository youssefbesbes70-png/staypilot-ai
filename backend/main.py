from contextlib import asynccontextmanager
from datetime import datetime
from os import getenv
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config import FRONTEND_DIR, database_path
from .arbio_schemas import Snapshot
from .agents.provider import GeminiProvider, Settings
from .database import initialize_database, make_engine, make_session_factory
from .import_arbio import snapshot_path
from .models import operation_time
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
from .services.scenario_replay import ScenarioLab


def create_app(db_path: Path | None = None, arbio_path: Path | None = None, llm_provider=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = make_engine(db_path if db_path is not None else database_path())
        try:
            initialize_database(engine)
            migrate_operations(engine)
            app.state.session_factory = make_session_factory(engine)
            app.state.playbook_engine = PlaybookEngine(load_playbook())
            app.state.context_service = ContextService()
            app.state.gemini_provider = llm_provider if llm_provider is not None else GeminiProvider(Settings.load())
            app.state.partners = Partners()
            app.state.demo_guest_token = token_urlsafe(32)
            app.state.demo_staff_token = token_urlsafe(32)
            clock = getenv("STAYPILOT_DEMO_CLOCK")
            app.state.demo_clock = datetime.fromisoformat(clock) if clock else None
            app.state.synthetic_analytics = getenv("STAYPILOT_SYNTHETIC_ANALYTICS") == "true"
            if app.state.demo_clock and app.state.demo_clock.utcoffset() is None:
                raise ValueError("STAYPILOT_DEMO_CLOCK requires an explicit UTC offset")
            path = arbio_path if arbio_path is not None else snapshot_path()
            snapshot = Snapshot.model_validate_json(path.read_bytes()) if path.is_file() else None
            with TemporaryDirectory(prefix="staypilot-replay-") as folder:
                lab = ScenarioLab(Path(folder), snapshot, app.state.playbook_engine)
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
                content={"detail": "Provide a positive reservation ID and a message of 1–2000 characters."},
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
                            httponly=True, samesite="strict", path="/api/guest")
        return response

    @app.get("/demo", include_in_schema=False)
    def demo() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "operations" / "demo.html", media_type="text/html")

    @app.get("/operations", include_in_schema=False)
    def operations(request: Request) -> FileResponse:
        response = FileResponse(
            FRONTEND_DIR / "operations" / "index.html", media_type="text/html"
        )
        response.set_cookie(staff_cookie_name(request), request.app.state.demo_staff_token,
                            httponly=True, samesite="strict", path="/api/support")
        response.set_cookie(staff_cookie_name(request), request.app.state.demo_staff_token,
                            httponly=True, samesite="strict", path="/api/operations/cases")
        response.set_cookie(staff_cookie_name(request), request.app.state.demo_staff_token,
                            httponly=True, samesite="strict", path="/api/operations/analytics")
        return response

    return app


app = create_app()
