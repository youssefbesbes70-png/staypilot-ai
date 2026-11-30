"""Shared deployment access and abuse limits for the single-operator demo."""
import base64
from binascii import Error
from datetime import UTC, datetime
from hashlib import sha256
from hmac import compare_digest, digest
from secrets import token_urlsafe
from urllib.parse import parse_qs

from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

from .database import lock_writes
from .models import DeploymentState


COOKIE = "__Host-staypilot_access"
SESSION_SECONDS = 7200
COOKIE_ATTRIBUTES = "Path=/; HttpOnly; Secure; SameSite=Lax"


def login_page(status=200, message=""):
    alert = f'<p role="alert">{message}</p>' if message else ""
    return HTMLResponse(f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in | StayPilot AI</title>
<style>
* {{box-sizing:border-box}} body {{margin:0;min-height:100vh;display:grid;place-items:center;
padding:1rem;background:#f1f3eb;color:#181c13;font:1rem system-ui}}
main {{width:min(100%,28rem);padding:2rem;background:white;border:1px solid #ccd1c4;border-radius:1.25rem}}
h1 {{font-size:2.5rem;margin:.5rem 0;letter-spacing:-.05em}}
label {{display:block;margin-top:1.5rem;font-weight:600}}
input,button {{display:block;width:100%;margin-top:.5rem;padding:.8rem;font:inherit;border:1px solid #768266;border-radius:.6rem}}
button {{background:#ddf299;font-weight:700;cursor:pointer}}
:focus-visible {{outline:3px solid #5c7827;outline-offset:3px}}
[role=alert] {{background:#f9efdc;padding:.75rem;border-radius:.6rem}}
</style></head><body><main><strong>StayPilot AI</strong><h1>Sign in</h1>
<p>Enter the demo password to explore the synthetic guest and operations workflows.</p>{alert}
<form method="post" action="/demo/login"><label for="password">Demo password</label>
<input type="password" id="password" name="password" autocomplete="current-password" maxlength="512" required>
<button type="submit">Open demo</button></form></main></body></html>''', status,
        headers={"Cache-Control": "no-store"})


async def read_password(scope, receive):
    request = Request(scope, receive)
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        return b""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 8192:
            return b""
        body.extend(chunk)
    try:
        return parse_qs(body.decode("ascii"), max_num_fields=4).get("password", [""])[0].encode()
    except ValueError:
        return b""



class DeploymentAccess:
    def __init__(self, app, *, password):
        self.app = app
        self.secret = password.encode()
        self.version = sha256(self.secret).hexdigest()

    def authenticate(self, request, password=None, logout=False):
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
        basic_attempt = can_login and bool(basic)
        can_login = basic_attempt and compare_digest(credentials, b"judge:" + self.secret)
        if password is not None:
            can_login = compare_digest(password, self.secret)
        if password is None and not basic_attempt and not signed:
            return 401, None
        now = int(datetime.now(UTC).timestamp())
        with request.app.state.session_factory.begin() as session:
            lock_writes(session)
            lease = session.get(DeploymentState, "access")
            data = lease.value if lease else {}
            active = data.get("until", 0) > now and data.get("version") == self.version
            valid = signed and active and compare_digest(data["hash"], candidate)
            if logout:
                if valid:
                    session.delete(lease)
                return 200, None
            if (password is not None or basic_attempt) and not valid:
                minute = now // 60
                attempts = session.get(DeploymentState, "login_budget")
                value = attempts.value if attempts else {}
                count = value.get("count", 0) if value.get("minute") == minute else 0
                if count >= 12:
                    return 429, None
                update = {"minute": minute, "count": count + 1}
                if attempts:
                    attempts.value = update
                else:
                    session.add(DeploymentState(key="login_budget", value=update))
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
        form = kind == "http" and scope["method"] == "POST" and request.url.path == "/demo/login"
        logout = kind == "http" and scope["method"] == "POST" and request.url.path == "/demo/logout"
        if unsafe and (not host or origin != f"https://{host}"):
            status, cookie = 403, None
        else:
            password = await read_password(scope, receive) if form else None
            status, cookie = await run_in_threadpool(self.authenticate, request, password, logout)
        if logout and status in {200, 401}:
            response = RedirectResponse("/demo", 303, headers={"Cache-Control": "no-store"})
            response.headers.append("Set-Cookie", f"{COOKIE}=; {COOKIE_ATTRIBUTES}; Max-Age=0")
            return await response(scope, receive, send)
        if form:
            if status == 200:
                response = RedirectResponse("/demo", 303, headers={"Cache-Control": "no-store"})
                if cookie:
                    response.headers.append("Set-Cookie", f"{COOKIE}={cookie}; {COOKIE_ATTRIBUTES}; Max-Age={SESSION_SECONDS}")
            else:
                response = login_page(status, {
                    401: "The demo password is incorrect. Try again.",
                    403: "Open the demo directly in your browser and try again.",
                    409: "Another browser is using the demo. Sign out there or try again after that session expires.",
                    429: "Too many sign-in attempts. Try again in a minute.",
                }[status])
            return await response(scope, receive, send)
        if status != 200:
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            elif scope["method"] == "GET" and request.url.path == "/demo" and not request.headers.get("authorization"):
                await login_page()(scope, receive, send)
            elif (scope["method"] == "GET" and not request.url.path.startswith("/api/")
                  and "text/html" in request.headers.get("accept", "")):
                await RedirectResponse("/demo", 303, headers={"Cache-Control": "no-store"})(scope, receive, send)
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
                        f"{COOKIE}={cookie}; {COOKIE_ATTRIBUTES}; Max-Age={SESSION_SECONDS}"
                    ).encode()))
                message = {**message, "headers": headers}
            await send(message)
        await self.app(scope, receive, send_private)
