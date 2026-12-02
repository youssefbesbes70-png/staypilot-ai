"""Anonymous portfolio admission, storage isolation and provider budgets."""
from contextvars import ContextVar
from hmac import digest
from ipaddress import ip_address
from os import getenv
import re
from secrets import token_urlsafe
from time import time

from sqlalchemy import event, text
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, RedirectResponse

from .agents.provider import ProviderError
from .models import Base
from .seed import seed_demo

COOKIE = "__Host-staypilot_public"
TENANT = ContextVar("portfolio_tenant")
FALLBACK = ContextVar("portfolio_fallback", default=False)
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
SCHEMA = re.compile(r"spv_[a-f0-9]{32}")
PAGES = {"/demo", "/guest", "/guest/demo", "/operations"}
WRITE = re.compile(
    r"/api/(?:guest/(?:support/(?:messages|handoff|requests/[^/]+/confirm)|voice/(?:transcribe|speak/\d+))"
    r"|support/inbox/\d+/(?:ownership/[^/]+|proposals/\d+/[^/]+|reply)"
    r"|operations/(?:analytics/sync|cases/\d+/(?:research|actions))"
    r"|tickets/\d+/(?:status|assign|resolve)|incidents/\d+/resolve"
    r"|agent/process|conversations/process|playbook/evaluate|arbio/scenarios/runs(?:/[a-f0-9]{32}/(?:next|actions|reset))?)"
)
READ = re.compile(
    r"/api/(?:guest/(?:support|voice/status)|support/(?:overview|inbox(?:/\d+(?:/copilot)?)?)"
    r"|operations/(?:summary|partners|cases(?:/\d+(?:/alternatives)?)?)"
    r"|tickets(?:/\d+)?|incidents(?:/\d+)?|audit|playbook(?:/[a-z_]+)?"
    r"|reservations/(?:demo|\d+/context)|agent/(?:status|reservations|conversations(?:/\d+(?:/copilot)?)?)"
    r"|arbio/(?:status|units|scenarios(?:/runs/[a-f0-9]{32}(?:/incidents)?)?))"
)


class PortfolioGemini:
    def __init__(self, provider):
        self.provider = provider

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def generate(self, *args, **kwargs):
        if FALLBACK.get():
            raise ProviderError("portfolio_limit")
        return self.provider.generate(*args, **kwargs)


class PortfolioSessions:
    def __init__(self, engine):
        self.engine = engine

        @event.listens_for(engine, "begin")
        def select_schema(connection):
            schema = connection.get_execution_options().get("portfolio_schema")
            if schema:
                connection.execute(text("SELECT set_config('search_path', :schema, true)"),
                                   {"schema": schema})
                connection.exec_driver_sql("SET LOCAL statement_timeout = '8000ms'")

    @property
    def kw(self):
        return {"bind": self.engine.execution_options(portfolio_schema=TENANT.get())}

    def __call__(self):
        return Session(**self.kw)

    def begin(self):
        return sessionmaker(**self.kw).begin()


class PortfolioStore:
    def __init__(self, engine, secret):
        self.engine = engine
        self.secret = secret.encode()
        defaults = {"TTL_SECONDS": 7200, "SESSIONS_MAX": 40, "CREATES_IP_DAY": 20,
                    "REQUESTS_SESSION_MIN": 100, "REQUESTS_IP_MIN": 180, "REQUESTS_GLOBAL_MIN": 450,
                    "WRITES_SESSION_LIFETIME": 150, "REPLAY_SESSION_MIN": 12, "RESETS_SESSION_MIN": 3,
                    "PAID_SESSION_DAY": 10, "PAID_IP_DAY": 24, "PAID_GLOBAL_DAY": 75,
                    "PAID_GLOBAL_CONCURRENT": 3}
        self.limits = {name: max(1, int(getenv("STAYPILOT_PUBLIC_" + name, value)))
                       for name, value in defaults.items()}
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(1990202620)"))
            conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS public.staypilot_visitors (
                tenant TEXT PRIMARY KEY, expires BIGINT NOT NULL)""")
            conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS public.staypilot_limits (
                bucket TEXT NOT NULL, period BIGINT NOT NULL, uses INTEGER NOT NULL,
                expires BIGINT NOT NULL, PRIMARY KEY (bucket, period))""")

    def fingerprint(self, value):
        return digest(self.secret, value.encode(), "sha256").hex()

    def charge(self, conn, key, period, expires, limit):
        return conn.scalar(text("""INSERT INTO public.staypilot_limits(bucket, period, uses, expires)
            VALUES (:key, :period, 1, :expires)
            ON CONFLICT (bucket, period) DO UPDATE SET uses = staypilot_limits.uses + 1
            WHERE staypilot_limits.uses < :limit RETURNING uses"""),
            {"key": key, "period": period, "expires": expires, "limit": self.limits[limit]}) is not None

    def admit(self, token, ip, page, write, paid, replay, reset):
        now = int(time())
        schema = "spv_" + self.fingerprint("visitor:" + token)[:32] if TOKEN.fullmatch(token) else ""
        minute, day = now // 60, now // 86400
        ip = self.fingerprint("ip:" + ip)[:24]
        issued = None
        with self.engine.begin() as conn:
            valid = conn.scalar(text("SELECT expires FROM public.staypilot_visitors WHERE tenant=:name"),
                                {"name": schema})
            if not valid or valid <= now:
                if not page:
                    return 401, None, None, False
                conn.execute(text("SELECT pg_advisory_xact_lock(1990202621)"))
                if not self.charge(conn, "create:" + ip, day, (day + 1) * 86400, "CREATES_IP_DAY"):
                    return 429, None, None, False
                expired = conn.scalars(text("SELECT tenant FROM public.staypilot_visitors WHERE expires < :cut LIMIT 4"),
                                       {"cut": now - 120}).all()
                for old in expired:
                    if SCHEMA.fullmatch(old):
                        conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{old}" CASCADE')
                        conn.execute(text("DELETE FROM public.staypilot_visitors WHERE tenant=:name"), {"name": old})
                conn.execute(text("DELETE FROM public.staypilot_limits WHERE expires < :now"), {"now": now})
                if conn.scalar(text("SELECT count(*) FROM public.staypilot_visitors")) >= self.limits["SESSIONS_MAX"]:
                    return 429, None, None, False
                issued = token_urlsafe(32)
                schema = "spv_" + self.fingerprint("visitor:" + issued)[:32]
                conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
                conn.execute(text("SELECT set_config('search_path', :schema, true)"), {"schema": schema})
                Base.metadata.create_all(conn)
                with Session(bind=conn, join_transaction_mode="create_savepoint") as seed:
                    seed_demo(seed)
                valid = now + self.limits["TTL_SECONDS"]
                conn.execute(text("INSERT INTO public.staypilot_visitors VALUES (:name, :expires)"),
                             {"name": schema, "expires": valid})
            checks = [("ip:" + ip, minute, (minute + 1)*60, "REQUESTS_IP_MIN"),
                      (schema, minute, (minute + 1)*60, "REQUESTS_SESSION_MIN"),
                      ("global", minute, (minute + 1)*60, "REQUESTS_GLOBAL_MIN")]
            if write:
                checks.append(("write:" + schema, valid, valid, "WRITES_SESSION_LIFETIME"))
            if reset:
                checks.append(("reset:" + schema, minute, (minute + 1)*60, "RESETS_SESSION_MIN"))
            if replay:
                checks.append(("replay:" + schema, minute, (minute + 1)*60, "REPLAY_SESSION_MIN"))
            if not all(self.charge(conn, *check) for check in checks):
                return 429, None, issued, False
            fallback = paid and not all(self.charge(conn, key, day, (day + 1)*86400, limit)
                for key, limit in (("paid:" + schema, "PAID_SESSION_DAY"), ("paid-ip:" + ip, "PAID_IP_DAY"),
                                   ("paid-global", "PAID_GLOBAL_DAY")))
        return 200, schema, issued, fallback

    def reset(self):
        with self.engine.begin() as conn:
            schema = TENANT.get()
            conn.execute(text("SELECT set_config('search_path', :schema, true)"), {"schema": schema})
            names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables if t.name not in {"units", "reservations"})
            conn.exec_driver_sql(f"TRUNCATE {names} RESTART IDENTITY")


class PortfolioAccess:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        request = HTTPConnection(scope)
        path, method = scope["path"], scope.get("method")
        socket = kind == "websocket"
        static = path.startswith(("/guest-assets/", "/operations-assets/"))
        if method in {"GET", "HEAD"} and (static or path == "/api/health"):
            return await self.app(scope, receive, send)
        if path == "/" and method == "GET":
            return await RedirectResponse("/demo", headers={"Cache-Control": "no-store"})(scope, receive, send)
        page = method == "GET" and path in PAGES
        write = socket or method in {"POST", "PATCH"}
        paid = (socket or path.startswith("/api/guest/voice/") and write
                or path in {"/api/agent/process", "/api/guest/support/messages", "/api/operations/analytics/sync"}
                or path.endswith(("/research", "/copilot")))
        reset = path == "/demo/reset" and method == "POST"

        async def reject(status, detail):
            if socket:
                return await send({"type": "websocket.close", "code": 1008})
            headers = {"Cache-Control": "no-store"}
            if status == 429:
                headers["Retry-After"] = "60"
            return await JSONResponse({"detail": detail}, status, headers=headers)(scope, receive, send)

        allowed = (socket and path == "/api/guest/voice/stream") or page or reset or (
            method == "GET" and READ.fullmatch(path)) or (method in {"POST", "PATCH"} and WRITE.fullmatch(path))
        if not allowed:
            return await reject(404, "This route is unavailable in the public demo.")
        if write and request.headers.get("origin") != f"https://{request.headers.get('host', '')}":
            return await reject(403, "Use the demo from its own HTTPS page.")
        # Vercel overwrites this header at its edge. Outside Vercel use the direct peer.
        raw_ip = (request.headers.get("x-vercel-forwarded-for", "") if getenv("VERCEL") == "1"
                  else request.client.host if request.client else "")
        try:
            ip = str(ip_address(raw_ip))
        except ValueError:
            ip = "unknown"
        max_body = 600_000 if path == "/api/guest/voice/transcribe" else 32_768
        length = request.headers.get("content-length")
        if length and (not length.isdecimal() or len(length) > 8 or int(length) > max_body):
            return await reject(413, "Request is too large for the public demo.")
        store = request.app.state.portfolio_store
        status, schema, issued, fallback = await run_in_threadpool(
            store.admit, request.cookies.get(COOKIE, ""), ip, page, write and not reset, paid, "/scenarios/runs" in path, reset)
        if status != 200:
            return await reject(status, "Demo capacity reached. Try again later." if status == 429 else
                                "Open the demo landing page to start or renew your session.")
        if fallback and path not in {"/api/agent/process", "/api/guest/support/messages"}:
            return await reject(429, "Live provider budget reached. Text support is still available.")
        tenant_marker = TENANT.set(schema)
        fallback_marker = FALLBACK.set(fallback)
        lease = None
        async def private_send(message):
            nonlocal lease
            if message["type"] == "http.response.start":
                raw = [(k, v) for k, v in message["headers"] if k.lower() != b"cache-control"]
                raw.append((b"cache-control", b"private, no-store"))
                if issued:
                    raw.append((b"set-cookie", f"{COOKIE}={issued}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age={store.limits['TTL_SECONDS']}".encode()))
                message = {**message, "headers": raw}
            if message["type"] == "http.response.body" and not message.get("more_body") and lease is not None:
                await run_in_threadpool(lease.close)
                lease = None
            return await send(message)

        received = 0

        async def receive_bounded():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > max_body:
                    raise HTTPException(413, "Request is too large for the public demo.")
            return message

        try:
            if write or paid:
                lease = await run_in_threadpool(store.engine.connect)
                acquired = await run_in_threadpool(self.reserve, lease, schema, reset, paid and not fallback,
                                                  store.limits["PAID_GLOBAL_CONCURRENT"], socket)
                if not acquired:
                    return await reject(429, "Another demo action is in progress. Try again shortly.")
            if reset:
                await run_in_threadpool(store.reset)
                return await RedirectResponse("/demo", 303)(scope, receive, private_send)
            return await self.app(scope, receive_bounded, private_send)
        finally:
            if lease is not None:
                await run_in_threadpool(lease.close)
            FALLBACK.reset(fallback_marker)
            TENANT.reset(tenant_marker)

    @staticmethod
    def reserve(lease, schema, reset, paid, max_slots, socket=False):
        operation = "pg_try_advisory_xact_lock" if reset else "pg_try_advisory_xact_lock_shared"
        if not lease.scalar(text(f"SELECT {operation}(1990202624, hashtext(:schema))"), {"schema": schema}):
            return False
        if not paid:
            return True
        # A completed browser dictation can submit while the socket records its final audit.
        lane = 1990202627 if socket else 1990202625
        if not lease.scalar(text("SELECT pg_try_advisory_xact_lock(:lane, hashtext(:schema))"),
                            {"lane": lane, "schema": schema}):
            return False
        return any(lease.scalar(text("SELECT pg_try_advisory_xact_lock(1990202626, :slot)"), {"slot": i})
                   for i in range(max_slots))
