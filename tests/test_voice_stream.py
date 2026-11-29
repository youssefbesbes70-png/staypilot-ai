import asyncio
import base64
import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.main import create_app
from backend.partners import Partners
from backend.routers import voice
from backend.seed import seed_demo
from backend.services import voice_stream


class Upstream:
    def __init__(self):
        self.events = asyncio.Queue()
        self.sent = []

    async def send(self, raw):
        payload = json.loads(raw)
        self.sent.append(payload)
        if payload["type"] == "setup":
            self.push(type="ready")
        elif payload["type"] == "audio" and len(self.sent) == 2:
            self.push(type="text", start_s=0.3, text="Hello")
            self.push(type="text", start_s=0.3, text="Hello")
            self.push(type="end_text", stop_s=0.7)
            self.push(type="step")
        elif payload["type"] == "end_of_stream":
            self.push(type="text", start_s=1.1, text="again")
            self.push(type="end_of_stream")

    def push(self, **value):
        self.events.put_nowait(json.dumps(value))

    async def recv(self):
        return await self.events.get()

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.recv()


@pytest.fixture
def demo(tmp_path, monkeypatch):
    upstream = Upstream()
    closed = []

    class Connection:
        async def __aenter__(self):
            return upstream

        async def __aexit__(self, *args):
            closed.append(True)

    def connect(url, *, additional_headers, **options):
        assert url == voice_stream.ENDPOINT
        assert additional_headers == {"x-api-key": "server-only-test-key"}
        return Connection()

    async def fake_relay(socket, key):
        return await voice_stream.relay_voice(socket, key, open_stream=connect)

    monkeypatch.setattr(voice, "relay_voice", fake_relay)
    app = create_app(tmp_path / "voice.db", tmp_path / "absent.json")
    with TestClient(app) as client:
        app.state.partners = Partners({"GRADIUM_ENABLED": "true", "GRADIUM_API_KEY": "server-only-test-key"})
        with app.state.session_factory() as session:
            seed_demo(session)
        yield client, upstream, closed


PATH = "/api/guest/voice/stream"
SAME_ORIGIN = {"origin": "http://testserver"}


def test_authenticated_voice_relays_progress_and_final_audio_without_operational_work(demo):
    client, upstream, closed = demo
    client.get("/guest/demo")
    with client.websocket_connect(PATH, headers=SAME_ORIGIN) as stream:
        assert stream.receive_json() == {"type": "ready"}
        pcm = bytes(3840)
        stream.send_bytes(pcm)
        assert stream.receive_json() == {"type": "text", "text": "Hello"}
        assert stream.receive_json() == {"type": "end_text"}
        assert [row["type"] for row in upstream.sent] == ["setup", "audio"]
        assert base64.b64decode(upstream.sent[-1]["audio"]) == pcm
        assert client.get("/api/guest/support").json()["messages"] == []
        stream.send_text("finish")
        assert stream.receive_json() == {"type": "text", "text": "again"}
        assert stream.receive_json() == {"type": "complete", "has_text": True}
        assert stream.receive()["type"] == "websocket.close"
    assert closed
    assert client.get("/api/guest/support").json()["messages"] == []
    assert client.get("/api/tickets").json() == client.get("/api/incidents").json() == []


def test_cancel_closes_provider_without_finalizing(demo):
    client, upstream, closed = demo
    client.get("/guest/demo")
    with client.websocket_connect(PATH, headers=SAME_ORIGIN) as stream:
        assert stream.receive_json() == {"type": "ready"}
        stream.close()
        assert stream.receive()["type"] == "websocket.close"
    assert closed and [row["type"] for row in upstream.sent] == ["setup"]


def test_origin_and_seeded_cookie_are_required(demo):
    client, upstream, _ = demo
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(PATH, headers=SAME_ORIGIN):
        pass
    client.get("/guest/demo")
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(PATH, headers={"origin": "http://other.example"}):
        pass
    assert not upstream.sent


def test_invalid_frame_reports_safe_error(demo):
    client, upstream, _ = demo
    client.get("/guest/demo")
    with client.websocket_connect(PATH, headers=SAME_ORIGIN) as stream:
        stream.receive_json()
        stream.send_bytes(b"invalid")
        assert stream.receive_json() == {"type": "error"}
    assert [row["type"] for row in upstream.sent] == ["setup"]


def test_audio_duration_limit_finalizes_once(demo, monkeypatch):
    client, upstream, _ = demo
    monkeypatch.setattr(voice_stream, "MAX_FRAMES", 1)
    client.get("/guest/demo")
    with client.websocket_connect(PATH, headers=SAME_ORIGIN) as stream:
        stream.receive_json()
        stream.send_bytes(bytes(3840))
        events = [stream.receive_json() for _ in range(5)]
        assert {row["type"] for row in events} == {"limit", "text", "end_text", "complete"}
    assert [row["type"] for row in upstream.sent] == ["setup", "audio", "end_of_stream"]


def test_provider_failure_preserves_typed_support(demo, monkeypatch):
    client, _, _ = demo

    async def unavailable(*args):
        raise TimeoutError("private provider details")

    monkeypatch.setattr(voice, "relay_voice", unavailable)
    client.get("/guest/demo")
    with client.websocket_connect(PATH, headers=SAME_ORIGIN) as stream:
        assert stream.receive_json() == {"type": "error"}
        assert stream.receive()["code"] == 1011
    assert client.get("/api/guest/support").status_code == 200
    assert client.get("/api/tickets").json() == []
