from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from backend.agents.provider import GeminiProvider, Settings
from backend.main import create_app
from backend.models import operation_time
from backend.seed import seed_demo
from tests.test_support import send


@pytest.fixture
def stay(tmp_path):
    app = create_app(tmp_path / "workflow.db", tmp_path / "missing.json", GeminiProvider(Settings(enabled=False)))
    with TestClient(app) as client:
        with app.state.session_factory() as session:
            reservation, _ = seed_demo(session)
        client.get("/guest/demo")
        yield client, reservation


def reply(client, body, key):
    result = send(client, body, key)
    return result["state"]["messages"][-1]["body"]


def test_information_requests_are_grounded_and_read_only(stay):
    guest, _ = stay
    text = reply(guest, "Hi, what is the Wi-Fi password for my apartment?", "wifi")
    assert "can’t verify a Wi-Fi password" in text
    assert "reservation or check-in guide" in text
    text = reply(guest, "Hi, what time do I need to check out of my apartment?", "checkout")
    assert all(word in text for word in ["14 December 2026", "10:00", "11:00"])
    assert "15:00" in reply(guest, "What time is check-in?", "checkin")
    assert guest.get("/api/tickets").json() == []


def test_wifi_troubleshooting_scopes_single_device_and_verifies_outcome(stay):
    guest, reservation = stay
    question = "My phone cannot connect to the Wi-Fi, but my laptop is connected and working perfectly."
    assert "another device is connected" in reply(guest, question, "single")
    assert guest.get("/api/tickets").json() == guest.get("/api/incidents").json() == []
    result = guest.post("/api/playbook/evaluate", json={"reservation_id": reservation, "message": question}).json()
    assert result["classifications"][0]["issue_type"] == "poor_wifi"
    assert "working again" in reply(guest, "I disconnected and connected again, and now the Wi-Fi works perfectly. Thank you!", "fixed")
    assert guest.get("/api/tickets").json() == []


def test_recovery_closes_isolated_pending_wifi_work(stay):
    guest, _ = stay
    text = "The Wi-Fi network is visible on my phone, but I cannot connect to it. Can you help me fix it?"
    assert "reconnect" in reply(guest, text, "assess")
    assert guest.get("/api/tickets").json() == []
    assert "SP-00001" in reply(guest, "I already tried reconnecting. Both devices still cannot connect to Wi-Fi.", "persist")
    assert guest.get("/api/guest/support").json()["support_mode"] == "ai"
    assert "marked request" in reply(guest, "The Wi-Fi works perfectly now.", "resolved")
    ticket, = guest.get("/api/tickets").json()
    details = guest.get(f"/api/tickets/{ticket['id']}").json()
    assert details["guest_confirmation_count"] == 1
    item, = guest.get("/api/guest/support").json()["requests"]
    assert item["status"] == "Resolved" and not item["can_confirm"]
    assert guest.get("/api/incidents").json()[0]["status"] == "resolved"


def test_service_and_partial_resolution_commit_the_correct_work(stay):
    guest, _ = stay
    body = "Could you please arrange two extra towels for my apartment tonight?"
    assert "2 towels" in reply(guest, body, "towels")
    reply(guest, body, "towels")
    audit = guest.get("/api/audit?limit=100").json()
    event, = [event for event in audit if event["event_type"] == "service_fulfillment_requested"]
    assert event["details"]["quantity"] == 2
    assert event["details"]["requested_timing"] == "tonight"
    reply(guest, "The shower is absolutely freezing and the bathroom was dirty when I arrived.", "report")
    text = reply(guest, "The bathroom has been cleaned now, thank you! But the shower is still cold.", "partial")
    tickets = {item["issue_type"]: item for item in guest.get("/api/tickets").json()}
    assert tickets["dirty_bathroom"]["status"] == "resolved"
    assert tickets["no_hot_water"]["status"] in {"assigned", "escalated"}
    assert "current status" in text and "marked request" in text


@pytest.mark.parametrize("held", [False, True])
def test_emergency_guidance_is_immediate_and_preserves_ownership(stay, held):
    guest, _ = stay
    if held:
        guest.post("/api/guest/support/handoff")
    token = operation_time.set(datetime(2026, 11, 28, 9, tzinfo=UTC))
    try:
        result = send(guest, "There is smoke coming from the electrical socket in the living room, and I can smell something burning. What should I do?", "emergency")
    finally:
        operation_time.reset(token)
    message = result["state"]["messages"][-1]
    assert message["body"].startswith("Leave the area")
    assert "call 112" in message["body"] and "Do not touch the socket" in message["body"]
    thread, = guest.get("/api/support/inbox").json()
    brief = guest.get(f"/api/support/inbox/{thread['id']}/copilot").json()
    assert "safe location" in brief["recommended_next_action"]
    assert "call 112" in brief["suggested_reply"]
    assert result["state"]["support_mode"] == "queued"
    if held:
        assert message["role"] == "safety"
        assert brief["active_tickets"][0]["priority"] == "urgent"
        assert guest.get("/api/tickets").json()[0]["status"] == "escalated"
    else:
        assert guest.get("/api/tickets").json()[0]["status"] == "escalated"


def test_relocation_prepares_staff_review_without_booking(stay):
    guest, _ = stay
    result = send(guest, "The heating does not work. Can we move to a hotel for tonight?", "move")
    assert result["state"]["support_mode"] == "queued"
    assert "confirm availability and suitability" in result["state"]["messages"][-1]["body"]
    assert {item["issue_type"] for item in guest.get("/api/tickets").json()} == {"heating_failure"}


@pytest.mark.parametrize(("text", "recovered"), [
    ("I disconnected and reconnected my phone and laptop. The internet is working perfectly on both devices now. Thank you!", True),
    ("Both devices are online again.", True),
    ("There is no Wi-Fi problem anymore. Everything is fixed, and I don't need a technician. Please close my Wi-Fi request.", True),
    ("I fixed it myself.", True),
    ("Everything is back to normal.", True),
    ("Das WLAN funktioniert wieder.", True),
    ("It works on my phone but not my laptop.", False),
    ("It worked briefly but stopped again.", False),
    ("I tried reconnecting, but nothing changed.", False),
    ("The internet is working for now.", False),
    ("Please cancel the Wi-Fi request.", False),
    ("It's working on my phone, but the Wi-Fi is still down on my laptop.", False),
])
def test_wifi_semantics_with_prior_transcribed_wording(stay, text, recovered):
    guest, _ = stay
    assert "reconnect" in reply(guest, "Hello, I connected to the Wi-Fi, but the internet isn't working. Can you help me?", "transcript")
    response = reply(guest, text, "followup")
    assert ("I’ve recorded that the connection is working for you" in response) == recovered
    audit = guest.get("/api/audit?limit=100").json()
    assert sum(row["event_type"] == "troubleshooting_resolved" for row in audit) == int(recovered)
    assert guest.get("/api/tickets").json() == guest.get("/api/incidents").json() == []


@pytest.mark.parametrize(("message", "guidance"), [
    ("While waiting outside, I noticed a strong smell of gas near the apartment entrance. I'm worried there might be a gas leak.", "Stay outside"),
    ("There is smoke coming from the kitchen.", "Leave the area"),
    ("I got an electric shock from exposed wires.", "Leave the area"),
    ("Water is coming through the ceiling.", "Move away"),
    ("There is mould and my child cannot breathe.", "Call 112"),
])
def test_human_owned_access_does_not_block_new_emergency(stay, message, guidance):
    guest, _ = stay
    send(guest, "I've just arrived. The access code doesn't work and I cannot get inside.", "locked")
    thread, = guest.get("/api/support/inbox").json()
    guest.get("/operations")
    assert guest.post(f"/api/support/inbox/{thread['id']}/ownership/accept").status_code == 200
    first = send(guest, message, "hazard")
    second = send(guest, message, "hazard-again")
    assert first["state"]["support_mode"] == second["state"]["support_mode"] == "human"
    assert second["state"]["messages"][-1]["body"].startswith(guidance)
    tickets = guest.get("/api/tickets").json()
    assert [row["issue_type"] for row in tickets] == ["physical_danger", "unable_to_enter"]
    assert tickets[0]["priority"] == "urgent"
    events = guest.get("/api/audit?limit=100").json()
    event, = [row for row in events if row["event_type"] == "emergency_escalated"]
    assert event["details"]["team"] == "property_management"


def test_operational_clock_keeps_guest_and_staff_on_same_demo_time(tmp_path, monkeypatch):
    monkeypatch.setenv("STAYPILOT_DEMO_CLOCK", "2026-12-12T12:00:00+00:00")
    app = create_app(tmp_path / "workflow.db", tmp_path / "missing.json", GeminiProvider(Settings(enabled=False)))
    with TestClient(app) as client:
        with app.state.session_factory() as session:
            seed_demo(session)
        client.get("/guest/demo")
        result = send(client, "I cant get inside, the code doesnt work", "access")
        assert result["state"]["simulated_at"].startswith("2026-12-12T12:00:00")
        assert all("2026-12-12T12:00:00" in item["created_at"] for item in result["state"]["messages"])
        row, = client.get("/api/support/inbox").json()
        root = f"/api/support/inbox/{row['id']}"
        client.post(root + "/ownership/accept")
        reply = client.post(root + "/reply", json={"message": "I’m reviewing the report.", "request_id": "staff"})
        assert reply.json()["created_at"] == "2026-12-12T12:00:00"
        assert not any(item["event_type"] == "reservation_discrepancy" for item in client.get("/api/audit").json())
