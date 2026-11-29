import pytest
from fastapi.testclient import TestClient

from backend.agents.provider import GeminiProvider, Settings
from backend.main import create_app
from backend.seed import seed_demo


@pytest.fixture
def app_client(tmp_path):
    app = create_app(tmp_path / "work.db", tmp_path / "absent.json",
                     GeminiProvider(Settings(enabled=False)))
    with TestClient(app) as client:
        with app.state.session_factory() as session:
            first, second = seed_demo(session)
        client.get("/guest/demo")
        yield client, first, second


def turn(client, stay, key, text):
    response = client.post("/api/agent/process", json={
        "reservation": f"local:{stay}", "request_id": key, "message": text,
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(("message", "first_words"), [
    ("Water is coming through the ceiling.", "Move away from the affected room"),
    ("There is mould and my child cannot breathe.", "Call 112 now"),
    ("I smell gas in the apartment.", "Leave the building"),
])
def test_audited_emergencies_are_immediate(app_client, message, first_words):
    client, stay, _ = app_client
    result = turn(client, stay, "safety", message)
    assert result["response"].startswith(first_words)
    assert result["ai"]["status"] == "emergency_fast_path"
    assert client.get("/api/tickets").json()[0]["priority"] == "urgent"


def test_global_ranking_and_guest_repair_priorities(app_client):
    client, stay, other = app_client
    turn(client, stay, "water", "There is no hot water.")
    turn(client, stay, "baby", "I am travelling with a six-month-old baby.")
    turn(client, other, "smoke", "There is smoke coming from the electrical socket.")
    turn(client, stay, "clean", "The bathroom is dirty.")
    rows = client.get("/api/tickets").json()
    assert [row["issue_type"] for row in rows] == ["physical_danger", "no_hot_water", "dirty_bathroom"]
    assert rows[1]["assessment"]["guest_priority"] == "urgent"
    assert rows[1]["assessment"]["repair_priority"] == "high"


def test_ordinary_mould_is_not_an_emergency(app_client):
    client, stay, _ = app_client
    result = turn(client, stay, "mould", "There is mould on the bathroom wall.")
    assert result["ai"]["status"] != "emergency_fast_path"


def test_withdrawal_and_recurrence_update_original_case(app_client):
    client, stay, _ = app_client
    first = turn(client, stay, "water", "There is no hot water.")
    turn(client, stay, "baby", "I am travelling with a six-month-old baby.")
    turned = turn(client, stay, "move", "The shower is still cold, and we need hot water for our baby. Is there another suitable apartment available where we could move today?")
    case, = client.get("/api/operations/cases").json()
    assert case["offers"][0]["status"] == "assessment_pending"
    assert case["path"] == "relocate"
    assert case["assessment"]["guest_priority"] == "urgent"
    assert case["assessment"]["repair_priority"] == "high"
    assert turned["executions"][0]["outcome"] == "relocation_review_requested"
    assert "confirm availability and suitability" in turned["response"]
    assert any(x["kind"] == "relocation_requested" and "synthetic_eligible" in x["data"] for x in case["evidence"])
    turn(client, stay, "withdraw", "Hot water is back. I no longer need to move.")
    brief_path = f"/api/agent/conversations/{first['conversation_id']}/copilot?reservation=local:{stay}"
    brief = client.get(brief_path).json()
    assert not brief["required_approvals"]
    turn(client, stay, "recurrence", "The hot water stopped working again and the radiators are cold.")
    updated, = client.get("/api/operations/cases").json()
    assert updated["id"] == case["id"]
    assert updated["symptoms"] == ["heating_failure", "no_hot_water"]
    assert updated["suspected_cause"]
    assert updated["state"] == "open"
    assert updated["offers"][0]["status"] == "withdrawn"
    assert "Suitability and availability of alternative accommodation" not in updated["assessment"]["missing"]
    assert {x["kind"] for x in updated["evidence"]} >= {"guest_reported_recovery", "recurrence", "offer_withdrawn"}


def test_reopened_cleaning_links_a_new_ticket(app_client):
    client, stay, _ = app_client
    turn(client, stay, "first", "The bathroom is dirty.")
    turn(client, stay, "fixed", "The bathroom has been cleaned now.")
    assert client.get("/api/operations/cases").json()[0]["state"] == "resolved"
    turn(client, stay, "again", "The bathroom is dirty again.")
    row, = client.get("/api/operations/cases").json()
    assert row["state"] == "open"
    assert [t["status"] for t in row["tickets"]] == ["resolved", "assigned"]


def test_simulated_offer_requires_identity_consent_and_recheck(tmp_path, monkeypatch):
    monkeypatch.setenv("STAYPILOT_DEMO_CLOCK", "2026-12-12T12:00:00+00:00")
    app = create_app(tmp_path / "offers.db", tmp_path / "absent.json", GeminiProvider(Settings(enabled=False)))
    with TestClient(app) as client:
        with app.state.session_factory() as session:
            stay, _ = seed_demo(session)
        client.get("/guest/demo")
        turn(client, stay, "shower", "The shower is broken.")
        turn(client, stay, "move", "Can we move to a hotel for tonight?")
        case, = client.get("/api/operations/cases").json()
        root = f"/api/operations/cases/{case['id']}"
        candidate, = client.get(root + "/alternatives").json()
        offer_action = {"action": "offer", "request_id": "offer", "candidate_id": candidate["id"]}
        assert client.post(root + "/actions", json=offer_action).status_code == 403
        client.get("/operations")
        reply = client.post(root + "/actions", json=offer_action)
        assert reply.status_code == 200, reply.text
        offer, = reply.json()["offers"]
        complete = {"action": "complete_simulation", "request_id": "complete", "offer_id": offer["id"]}
        assert client.post(root + "/actions", json=complete).status_code == 409
        turn(client, stay, "vague", "Yes, that sounds good.")
        assert client.post(root + "/actions", json=complete).status_code == 409
        turn(client, stay, "accept", f"I accept {offer['reference']}.")
        done = client.post(root + "/actions", json=complete)
        assert done.status_code == 200, done.text
        assert done.json()["offers"][0]["status"] == "simulated_completed"
        assert done.json()["assessment"]["guest_priority"] == "normal"
        assert done.json()["assessment"]["repair_priority"] == "high"


def test_checkout_follow_up_is_owned_and_idempotent(app_client):
    client, stay, _ = app_client
    for key in ("checkout1", "checkout2"):
        result = turn(client, stay, key, "What time is checkout?")
        assert "verify" in result["response"]
    case, = client.get("/api/operations/cases").json()
    follow_up, = case["follow_ups"]
    assert follow_up["owner"] == "guest_support"
    assert follow_up["due_at"]
    assert len([row for row in case["evidence"] if row["kind"] == "knowledge_conflict"]) == 2
    client.get("/operations")
    path = f"/api/operations/cases/{case['id']}/actions"
    data = {"request_id": "ack", "action": "acknowledge_follow_up", "follow_up_id": follow_up["id"]}
    assert client.post(path, json=data).json()["follow_ups"][0]["status"] == "acknowledged"
    assert client.post(path, json=data).status_code == 200


def test_older_technical_evidence_cannot_override_newer_failure(app_client):
    client, stay, _ = app_client
    turn(client, stay, "first", "There is no hot water.")
    turn(client, stay, "fixed", "Hot water is back.")
    case, = client.get("/api/operations/cases").json()
    assert case["state"] == "monitoring"
    client.get("/operations")
    path = f"/api/operations/cases/{case['id']}/actions"
    failure = client.post(path, json={"request_id": "new", "action": "technician_failure",
                                     "effective_at": "2026-11-20T10:00:00+00:00"}).json()
    assert failure["state"] == "verification_required"
    older = client.post(path, json={"request_id": "old", "action": "technician_verified",
                                   "effective_at": "2026-11-19T10:00:00+00:00"}).json()
    assert older["state"] == "verification_required"
    assert len(older["follow_ups"]) == 1
