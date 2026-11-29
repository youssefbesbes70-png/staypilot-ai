"""Shared deployment access and abuse limits for the single-operator demo."""
import base64
from binascii import Error
from datetime import UTC, datetime
from hashlib import sha256
from hmac import compare_digest, digest
from secrets import token_urlsafe

from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, RedirectResponse

from .database import lock_writes
from .models import DeploymentState


COOKIE = "__Host-staypilot_access"
SESSION_SECONDS = 7200


class DeploymentAccess:
    def __init__(self, app, *, password):
        self.app = app
        self.secret = password.encode()
        self.version = sha256(self.secret).hexdigest()

    def authenticate(self, request):
        path = request.url.path
        cookie = request.cookies.get(COOKIE, "")
        token, _, signature = cookie.partition(".")
        candidate = digest(self.secret, token.encode(), "sha256").hex()
        signed = len(token) == 43 and len(signature) == 64 and compare_digest(signature, candidate)
        basic = request.headers.get("authorization", "")
        credentials = b""
        if basic.lower().startswith("basic ") and len(basic) < 1024:
            try:
                credentials = base64.b64decode(basic[6:], validate=True)
            except (Error, ValueError):
                pass
        can_login = request.scope["type"] == "http" and request.scope["method"] == "GET" and path == "/demo"
        can_login = can_login and compare_digest(credentials, b"judge:" + self.secret)
        if not can_login and not signed:
            return 401, None
        now = int(datetime.now(UTC).timestamp())
        with request.app.state.session_factory.begin() as session:
            lock_writes(session)
            lease = session.get(DeploymentState, "access")
            data = lease.value if lease else {}
            active = data.get("until", 0) > now and data.get("version") == self.version
            valid = signed and active and compare_digest(data["hash"], candidate)
            issued = None
            if not valid:
                if not can_login:
                    return 401, None
                if active:
                    return 409, None
                token = token_urlsafe(32)
                signature = digest(self.secret, token.encode(), "sha256").hex()
                issued = f"{token}.{signature}"
                data = {"hash": signature,
                        "until": now + SESSION_SECONDS, "version": self.version}
                if lease:
                    lease.value = data
                else:
                    session.add(DeploymentState(key="access", value=data))
            method = request.scope.get("method")
            socket = request.scope["type"] == "websocket"
            if not socket and not path.startswith("/api/"):
                return 200, issued
            # Use a shared UTC window. Polling gets a separate, higher budget.
            paid = (socket or path.startswith("/api/guest/voice/") and method == "POST"
                    or path in {"/api/guest/support/messages", "/api/agent/process", "/api/operations/analytics/sync"}
                    or path.endswith(("/research", "/copilot")))
            minute, day = now // 60, now // 86400
            key = "paid_budget" if paid else "read_budget"
            quota = session.get(DeploymentState, key)
            old = quota.value if quota else {}
            count = old.get("count", 0) if old.get("minute") == minute else 0
            daily = old.get("daily", 0) if old.get("day") == day else 0
            if count >= (12 if paid else 120) or (paid and daily >= 80):
                return 429, None
            value = {"minute": minute, "count": count + 1, "day": day, "daily": daily + 1}
            if quota:
                quota.value = value
            else:
                session.add(DeploymentState(key=key, value=value))
        return 200, issued

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        request = HTTPConnection(scope)
        if kind == "http" and scope["method"] == "GET":
            if request.url.path == "/api/health":
                return await self.app(scope, receive, send)
            if request.url.path == "/":
                return await RedirectResponse("/demo", headers={"Cache-Control": "no-store"})(scope, receive, send)
        host = request.headers.get("host")
        origin = request.headers.get("origin")
        unsafe = kind == "websocket" or scope.get("method") not in {"GET", "HEAD", "OPTIONS"}
        if unsafe and (not host or origin != f"https://{host}"):
            status, cookie = 403, None
        else:
            status, cookie = await run_in_threadpool(self.authenticate, request)
        if status != 200:
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                headers = {"Cache-Control": "no-store"}
                if status == 401 and request.url.path == "/demo":
                    headers["WWW-Authenticate"] = 'Basic realm="StayPilot judges"'
                if status == 429:
                    headers["Retry-After"] = "60"
                detail = {401: "Sign in at /demo.", 403: "Same-origin HTTPS required.",
                          409: "The single judging session is already active.", 429: "Demo request budget reached."}
                await JSONResponse({"detail": detail[status]}, status, headers=headers)(scope, receive, send)
            return

        async def send_private(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"cache-control"]
                headers.append((b"cache-control", b"private, no-store"))
                if cookie:
                    headers.append((b"set-cookie", (
                        f"{COOKIE}={cookie}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age={SESSION_SECONDS}"
                    ).encode()))
                message = {**message, "headers": headers}
            await send(message)
        await self.app(scope, receive, send_private)
