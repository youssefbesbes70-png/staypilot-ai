"""Server-only partner configuration and safe health reporting."""
from threading import Lock
from os import environ

import httpx2
from sqlalchemy.exc import SQLAlchemyError

from .config import PROJECT_ROOT
from .database import lock_writes
from .models import DeploymentState
from .services.operations_errors import OperationError


def partner_settings():
    path = PROJECT_ROOT / ".env"
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip().startswith(("GRADIUM_", "TAVILY_", "CLICKHOUSE_")):
                values[key.strip()] = value.strip().strip("'\"")
    values.update({key: value.strip() for key, value in environ.items()
                   if key.startswith(("GRADIUM_", "TAVILY_", "CLICKHOUSE_"))})
    return values


class Partners:
    def __init__(self, settings=None, *, sessions=None):
        self.sessions = sessions
        self.settings = partner_settings() if settings is None else settings
        self.statuses = {}
        self.lock = Lock()
        self.analytics_lock = Lock()
        self.research_lock = Lock()

    def configuration_status(self, name):
        prefix = name.upper()
        flag = self.settings.get(prefix + "_ENABLED", "").lower()
        if not flag:
            return "not_configured"
        if flag not in {"true", "yes", "1"}:
            return "disabled"
        required = ["API_KEY"] if name != "clickhouse" else ["HOST", "USERNAME", "PASSWORD"]
        return "configured" if all(self.settings.get(prefix + "_" + item) for item in required) else "not_configured"

    def require(self, name):
        if self.configuration_status(name) != "configured":
            raise OperationError("This integration is unavailable. Core support is still available.", 503)

    def observed(self, name, result):
        if self.sessions is not None:
            try:
                with self.sessions.begin() as session:
                    lock_writes(session)
                    row = session.get(DeploymentState, "partner_observations")
                    if row:
                        row.value = {**row.value, name: result}
                    else:
                        session.add(DeploymentState(key="partner_observations", value={name: result}))
            except SQLAlchemyError:
                pass  # Observability must not override provider fallback.
            return
        with self.lock:
            self.statuses[name] = result

    def observations(self):
        if self.sessions is not None:
            with self.sessions() as session:
                row = session.get(DeploymentState, "partner_observations")
                return row.value if row else {}
        with self.lock:
            return dict(self.statuses)

    def status(self, name):
        base = self.configuration_status(name)
        return self.observations().get(name, base) if base == "configured" else base

    def post(self, name, url, **kwargs):
        self.require(name)
        try:
            with httpx2.Client(timeout=httpx2.Timeout(14, connect=4), follow_redirects=False) as client:
                response = client.post(url, **kwargs)
                response.raise_for_status()
                return response
        except (httpx2.HTTPError, ValueError, OSError):
            self.observed(name, "temporarily_unavailable")
            raise OperationError("Partner request could not complete. You can retry or continue with core support.", 503) from None
