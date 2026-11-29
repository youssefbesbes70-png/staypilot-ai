
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from backend.agents.provider import GeminiProvider, Settings
from backend.main import create_app
from backend.models import operation_time
from backend.seed import seed_demo
from tests.test_agent import FakeGemini, interpretation, issue


@pytest.fixture
def workspace(tmp_path):
    fake = FakeGemini()
    app = create_app(tmp_path / "workspace.db", tmp_path / "missing.json", fake)
    with TestClient(app) as guest, TestClient(app) as staff:
        with app.state.session_factory() as session:
            a, b = seed_demo(session)
        # Each TestClient starts lifespan. Open the guest session after both lifespans are up.
        assert guest.get("/guest/demo").status_code == 200
        yield guest, staff, fake, a, b


def send(guest, message, request_id="request-one"):
    result = guest.post("/api/guest/support/messages", json={"message": message, "request_id": request_id})
    assert result.status_code == 200, result.text
    return result.json()


def test_guest_to_inbox_and_human_reply(workspace):
    guest, staff, fake, _, _ = workspace
    assert guest.get("/api/guest/support").json()["messages"] == []
    fake.responses.append(interpretation(
        issue("no_hot_water", "absolutely freezing"), issue("dirty_bathroom", "bathroom was dirty")
    ))
    text = "The shower is absolutely freezing and the bathroom was dirty when I arrived."
    result = send(guest, text)
    assert result["mode"] == "gemini"
    assert {item["title"] for item in result["state"]["requests"]} == {"No hot water", "Dirty bathroom"}
    send(guest, text)
    assert len(fake.inputs) == 1
    assert len(staff.get("/api/tickets").json()) == 2
    handoff = guest.post("/api/guest/support/handoff").json()
    assert handoff["support_mode"] == "queued"
    row, = staff.get("/api/support/inbox").json()
    assert row["reason"] == "Guest requested a person"
    root = f"/api/support/inbox/{row['id']}"
    assert staff.post(root + "/reply", json={"message": "Test", "request_id": "early"}).status_code == 409
    assert staff.post(root + "/ownership/accept").json()["mode"] == "human"
    fake.responses.append(interpretation(issue("heating_failure", "heater is broken")))
    assert send(guest, "The heater is broken too.", "held")["mode"] == "human_queue"
    assert len(fake.inputs) == 2
    assert len(staff.get("/api/tickets").json()) == 2
    brief = staff.get(root + "/copilot").json()
    assert brief["mode"] == "deterministic" and len(brief["active_tickets"]) == 2
    assert [proposal["issue_type"] for proposal in brief["issue_proposals"]] == ["heating_failure"]
    reply = {"message": "I’m reviewing both requests for your stay.", "request_id": "human-one"}
    response = staff.post(root + "/reply", json=reply).json()
    assert response == staff.post(root + "/reply", json=reply).json()
    assert response["role"] == "human"
    for _ in range(3):
        transcript = guest.get("/api/guest/support").json()["messages"]
        assert transcript[-1]["body"] == reply["message"] and transcript[-1]["role"] == "human"
        assert staff.get(root).status_code == 200
    assert len(fake.inputs) == 2
    assert staff.post(root + "/ownership/return").json()["mode"] == "ai"
    fake.responses.append(interpretation(issue("heating_failure", "heater is broken")))
    assert send(guest, "The heater is broken.", "returned")["mode"] == "gemini"
    assert len(fake.inputs) == 3


def test_guest_request_privacy_confirmation_and_validated_input(workspace):
    guest, staff, fake, _, b = workspace
    assert staff.get("/api/guest/support").status_code == 403
    other = staff.post("/api/conversations/process", json={
        "reservation_id": b, "message": "The bathroom is dirty.", "request_id": "other",
    }).json()
    other_ref = other["tickets"][0]["reference"]
    assert guest.post(f"/api/guest/support/requests/{other_ref}/confirm").status_code == 404
    assert guest.post("/api/guest/support/messages", json={
        "reservation_id": b, "message": "test", "request_id": "bad",
    }).status_code == 422
    fake.responses.append(interpretation(issue("no_hot_water", "no hot water"), issue("dirty_bathroom", "bathroom is dirty")))
    result = send(guest, "There is no hot water and the bathroom is dirty.")
    requests = result["state"]["requests"]
    assert other_ref not in str(requests)
    water = next(row for row in requests if row["title"] == "No hot water")
    clean = next(row for row in requests if row["title"] == "Dirty bathroom")
    assert "unit_id" not in water and "incident_id" not in water and "owner" not in water
    checked = guest.post(f"/api/guest/support/requests/{water['reference']}/confirm").json()
    assert next(row for row in checked["requests"] if row["reference"] == water["reference"])["status"] != "Resolved"
    checked = guest.post(f"/api/guest/support/requests/{clean['reference']}/confirm").json()
    assert next(row for row in checked["requests"] if row["reference"] == clean["reference"])["status"] == "Resolved"
    assert staff.get("/api/incidents").json()[0]["status"] == "open"


def test_guest_fallback_and_escalation_without_key(tmp_path):
    app = create_app(tmp_path / "local.db", tmp_path / "missing.json", GeminiProvider(Settings(enabled=False)))
    with TestClient(app) as client:
        with app.state.session_factory() as session:
            seed_demo(session)
        assert client.get("/demo").status_code == 200
        client.get("/guest/demo")
        result = send(client, "The apartment door does not lock.")
        assert result["mode"] == "deterministic"
        assert result["state"]["support_mode"] == "queued"
        assert client.get("/api/support/overview").json()["queued_conversations"] == 1


def test_demo_sessions_on_different_ports_keep_distinct_cookies(tmp_path):
    app = create_app(tmp_path / "ports.db", tmp_path / "missing.json", GeminiProvider(Settings()))
    with TestClient(app, base_url="http://localhost:8018") as client:
        first = client.get("/guest/demo")
        second = client.get("http://localhost:8019/guest/demo")
        assert first.headers["set-cookie"].startswith("staypilot_guest_demo_8018=")
        assert second.headers["set-cookie"].startswith("staypilot_guest_demo_8019=")


def test_judge_message_creates_two_requests_in_fallback(tmp_path):
    app = create_app(tmp_path / "fallback.db", tmp_path / "missing.json", GeminiProvider(Settings()))
    with TestClient(app) as guest:
        with app.state.session_factory() as session:
            seed_demo(session)
        assert 'href="/guest/demo?support=1"' in guest.get("/demo").text
        guest.get("/guest/demo?support=1")
        payload = "The shower is absolutely freezing and the bathroom was dirty when I arrived."
        result = send(guest, payload)
        assert result["mode"] == "deterministic"
        assert {item["title"] for item in result["state"]["requests"]} == {"Dirty bathroom", "No hot water"}
        guest.get("/guest/demo?support=1")
        assert send(guest, payload) == result
        assert len(guest.get("/api/guest/support").json()["messages"]) == 2


@pytest.mark.parametrize("with_model", [False, True])
def test_handoff_proposals_keep_evidence_and_require_staff_review(tmp_path, with_model):
    fake = FakeGemini()
    fake.responses = [
        interpretation(issue("unable_to_enter", "cant get inside")),
        interpretation(issue("no_hot_water", "absolutely freezing"), issue("dirty_bathroom", "bathroom was dirty")),
        interpretation(issue("no_hot_water", "no hot water", "ongoing"), issue("dirty_bathroom", "still dirty", "ongoing")),
        interpretation(),
        interpretation(issue("dirty_bathroom", "still dirty", "ongoing")),
    ]
    provider = fake if with_model else GeminiProvider(Settings(enabled=False))
    app = create_app(tmp_path / "review.db", tmp_path / "missing.json", provider)
    with TestClient(app) as staff:
        with app.state.session_factory() as session:
            seed_demo(session)
        guest = TestClient(app)
        guest.get("/guest/demo")
        first = send(guest, "I cant get inside, the code doesnt work", "access")
        assert first["state"]["support_mode"] == "queued"
        assert [row["reference"] for row in first["state"]["requests"]] == ["SP-00001"]
        row, = staff.get("/api/support/inbox").json()
        assert row["priority"] == "urgent"
        root = f"/api/support/inbox/{row['id']}"
        text = "The shower is absolutely freezing and the bathroom was dirty when I arrived."
        for request_id, message in [
            ("new", text),
            ("repeat", "The bathroom is still dirty and there is still no hot water."),
            ("person", "This is really frustrating. Can I speak to a real person, please?"),
            ("new", text),
        ]:
            result = send(guest, message, request_id)
            assert result["mode"] == "human_queue"
            assert result["state"]["support_mode"] == "queued"
            assert len(result["state"]["requests"]) == 1
            assert sum(msg["role"] == "assistant" for msg in result["state"]["messages"]) == 1
            assert "issue_proposals" not in result["state"]
        brief = staff.get(root + "/copilot").json()
        proposals = {item["issue_type"]: item for item in brief["issue_proposals"]}
        assert set(proposals) == {"no_hot_water", "dirty_bathroom"}
        assert all(p["status"] == "pending" and len(p["evidence"]) == 2 for p in proposals.values())
        assert all(name in brief["summary"] for name in ["SP-00001", "No hot water", "Dirty bathroom"])
        assert brief["active_tickets"][0]["status"] == "escalated"
        water = root + f"/proposals/{proposals['no_hot_water']['id']}/create"
        cleaning = root + f"/proposals/{proposals['dirty_bathroom']['id']}/dismiss"
        assert guest.post(water).status_code == 403
        staff.get("/operations")
        assert staff.post(water).status_code == 409
        assert staff.post(root + "/ownership/accept").json()["mode"] == "human"
        approved = staff.post(water)
        assert approved.status_code == 200, approved.text
        assert approved.json() == staff.post(water).json()
        assert approved.json()["status"] == "accepted"
        assert staff.post(cleaning).json()["status"] == "dismissed"
        afterward = send(guest, "The bathroom is still dirty.", "after")
        assert afterward["state"]["support_mode"] == "human"
        assert {item["title"] for item in afterward["state"]["requests"]} == {"Unable to enter apartment", "No hot water"}
        after_brief = staff.get(root + "/copilot").json()
        assert {p["status"] for p in after_brief["issue_proposals"]} == {"accepted", "dismissed"}
        assert "Dirty bathroom" in after_brief["summary"]
        assert sum(msg["role"] == "assistant" for msg in afterward["state"]["messages"]) == 1
        assert staff.get(root).json()["item"]["owner"] == "Demo support operator"
        human = staff.post(root + "/reply", json={"message": "I’m reviewing your reports.", "request_id": "staff"})
        assert human.status_code == 200
        assert guest.get("/api/guest/support").json()["messages"][-1]["role"] == "human"
        audit = staff.get("/api/audit?limit=100").json()
        assert sum(event["event_type"] == "issue_proposal_accepted" for event in audit) == 1
        assert sum(event["event_type"] == "issue_proposal_dismissed" for event in audit) == 1
        assert len(fake.inputs) == (5 if with_model else 0)


def test_handoff_resolution_and_restricted_action_require_review(tmp_path):
    app = create_app(tmp_path / "review.db", tmp_path / "missing.json", GeminiProvider(Settings(enabled=False)))
    with TestClient(app) as client:
        with app.state.session_factory() as session:
            seed_demo(session)
        client.get("/guest/demo")
        client.post("/api/guest/support/handoff")
        send(client, "There is no hot water. I want a refund.", "report")
        send(client, "Hot water is back.", "resolution")
        row, = client.get("/api/support/inbox").json()
        root = f"/api/support/inbox/{row['id']}"
        client.get("/operations")
        client.post(root + "/ownership/accept")
        proposals = client.get(root + "/copilot").json()["issue_proposals"]
        assert {p["issue_type"] for p in proposals} == {"no_hot_water", "payment_dispute"}
        water = next(p for p in proposals if p["issue_type"] == "no_hot_water")
        assert water["evidence"][-1]["intent"] == "resolved"
        for proposal in proposals:
            assert proposal["can_create"] is False
            assert client.post(root + f"/proposals/{proposal['id']}/create").status_code == 409
        assert client.get("/api/tickets").json() == []


def test_handoff_links_an_existing_scoped_request_and_flags_stay_timing(tmp_path):
    app = create_app(tmp_path / "existing.db", tmp_path / "missing.json", GeminiProvider(Settings(enabled=False)))
    with TestClient(app) as client:
        with app.state.session_factory() as session:
            seed_demo(session)
        client.get("/guest/demo")
        send(client, "There is no hot water.", "initial")
        client.post("/api/guest/support/handoff")
        token = operation_time.set(datetime(2026, 11, 28, 9, tzinfo=UTC))
        try:
            send(client, "There is still no hot water. This is urgent.", "continued")
        finally:
            operation_time.reset(token)
        row, = client.get("/api/support/inbox").json()
        root = f"/api/support/inbox/{row['id']}"
        proposal, = client.get(root + "/copilot").json()["issue_proposals"]
        assert proposal["status"] == "existing"
        assert proposal["ticket_reference"] == "SP-00001"
        assert proposal["can_create"] is False
        evidence, = proposal["evidence"]
        assert evidence["intent"] == "ongoing"
        assert "outside the booked stay window" in evidence["discrepancy"]
        assert evidence["urgency"]
        ticket, = client.get("/api/tickets").json()
        assert ticket["priority"] == "high"
