"""Hosted cross-instance tests. Point the opt-in suite at an empty disposable DB."""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.agents.provider import GeminiProvider, Settings
from backend.config import database_path
from backend.deployment_access import COOKIE
from backend.main import create_app
from backend.models import Reservation
from backend.routers import voice
from backend.routers.voice import voice_lease


def test_sqlite_remains_default_and_hosting_fails_closed(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("STAYPILOT_DEMO_PASSWORD", raising=False)
    assert database_path().suffix == ".db"
    monkeypatch.setenv("VERCEL", "1")
    with pytest.raises(RuntimeError, match="Hosted demo requires PostgreSQL"):
        create_app()


@pytest.mark.skipif(not os.getenv("STAYPILOT_TEST_DATABASE_URL"), reason="requires a disposable PostgreSQL database")
def test_postgres_hosted_work_replay_and_access_survive_new_instances(monkeypatch):
    url = os.environ["STAYPILOT_TEST_DATABASE_URL"]
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("STAYPILOT_DEMO_PASSWORD", "synthetic-test-password-not-for-deployment")
    monkeypatch.delenv("STAYPILOT_DEMO_CLOCK", raising=False)
    monkeypatch.delenv("STAYPILOT_SYNTHETIC_ANALYTICS", raising=False)
    monkeypatch.setenv("GRADIUM_ENABLED", "true")
    monkeypatch.setenv("GRADIUM_API_KEY", "fake-test-key")

    async def simulated_relay(socket, key):
        assert key == "fake-test-key"
        await socket.send_json({"type": "ready"})
        assert await socket.receive_bytes() == bytes(3840)
        await socket.send_json({"type": "text", "text": "test transcript"})
        assert await socket.receive_text() == "finish"
        await socket.send_json({"type": "complete", "has_text": True})
        return True

    monkeypatch.setattr(voice, "relay_voice", simulated_relay)
    credentials = ("judge", os.environ["STAYPILOT_DEMO_PASSWORD"])
    origin = {"origin": "https://testserver"}

    def client():
        provider = GeminiProvider(Settings(enabled=False))
        return TestClient(create_app(llm_provider=provider), base_url="https://testserver")

    with client() as first, client() as second:
        assert first.get("/api/health").json() == {"status": "ok"}
        assert first.get("/operations").status_code == 401
        assert first.get("/api/tickets", auth=credentials).status_code == 401
        assert first.get("/", follow_redirects=False).headers["location"] == "/demo"
        assert first.app.state.demo_clock.isoformat() == "2026-12-12T12:00:00+00:00"
        assert first.app.state.synthetic_analytics
        assert "Demo password" in first.get("/").text
        assert first.post("/demo/login", headers=origin, data={"password": "incorrect"}).status_code == 401
        assert first.post("/demo/login", data={"password": credentials[1]}).status_code == 403
        assert "Sign out" in first.post("/demo/login", headers=origin, data={"password": credentials[1]}).text
        conflict = second.post("/demo/login", headers=origin, data={"password": credentials[1]})
        assert conflict.status_code == 409
        assert "Another browser" in conflict.text
        assert first.get("/demo").status_code == 200
        assert second.get("/demo", auth=credentials).status_code == 409
        second.cookies.set(COOKIE, first.cookies.get(COOKIE), domain="testserver.local", path="/")
        assert first.get("/guest/demo").status_code == 200
        assert first.get("/guest-assets/voice.js").status_code == 200
        assert second.get("/guest/demo").status_code == 200
        assert second.post("/api/guest/support/handoff", headers={"origin": "https://other.example"}).status_code == 403
        with second.app.state.session_factory() as session:
            assert session.scalar(select(func.count()).select_from(Reservation)) == 2

        body = {"request_id": "cross-worker-event", "message": "There is no hot water."}
        route = "/api/guest/support/messages"
        with ThreadPoolExecutor(2) as worker:
            sent = list(worker.map(lambda browser: browser.post(route, json=body, headers=origin), [first, second]))
        assert sent[0].status_code == sent[1].status_code == 200
        assert sent[0].json()["assistant_message_id"] == sent[1].json()["assistant_message_id"]
        assert len(second.get("/api/tickets").json()) == 1

        replay = first.post("/api/arbio/scenarios/runs", headers=origin, json={"scenarios": ["S04"]})
        assert replay.status_code == 201
        run = replay.json()
        path = "/api/arbio/scenarios/runs/" + run["run_id"]
        event = run["next_event"]["id"]
        advanced = second.post(path + "/next", headers=origin, json={"event_id": event})
        assert advanced.status_code == 200
        assert len(first.get(path).json()["outcomes"]) == 1
        assert first.post(path + "/next", headers=origin, json={"event_id": event}).json() == advanced.json()

        with first.websocket_connect("wss://testserver/api/guest/voice/stream", headers=origin) as stream:
            assert stream.receive_json() == {"type": "ready"}
            stream.send_bytes(bytes(3840))
            assert stream.receive_json()["text"] == "test transcript"
            stream.send_text("finish")
            assert stream.receive_json()["has_text"]
            assert stream.receive()["type"] == "websocket.close"
        assert second.get("/api/operations/partners").json()["gradium_transcription"]

        assert voice_lease(first.app.state.session_factory, "voice:test", "one")
        assert not voice_lease(second.app.state.session_factory, "voice:test", "two")
        voice_lease(first.app.state.session_factory, "voice:test", "one", release=True)
        assert voice_lease(second.app.state.session_factory, "voice:test", "two")

    with client() as cold:
        cold.cookies.set(COOKIE, first.cookies.get(COOKIE), domain="testserver.local", path="/")
        assert len(cold.get("/api/tickets").json()) == 1
        assert len(cold.get(path).json()["outcomes"]) == 1
        assert cold.get("/guest/demo").status_code == 200
        assert 429 in [cold.post(route, json=body, headers=origin).status_code for _ in range(13)]
        assert cold.post("/demo/logout", headers=origin).status_code == 200
        assert cold.cookies.get(COOKIE) is None
        assert "Demo password" in cold.get("/").text
        with client() as new_browser:
            assert new_browser.post("/demo/login", headers=origin, data={"password": credentials[1]}).status_code == 200
