
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.main import create_app
from backend.models import AuditEvent, Conversation, Incident, Message, Reservation, Ticket, Unit
from backend.seed import seed_demo


@pytest.fixture
def demo(tmp_path):
    app = create_app(tmp_path / "playbook.db")
    with TestClient(app) as client:
        with app.state.session_factory() as session:
            source_id, synthetic_id = seed_demo(session)
        yield client, app.state.session_factory, source_id, synthetic_id


def test_seeding_preserves_existing_records(demo):
    _, factory, source_id, synthetic_id = demo
    with factory.begin() as session:
        row = session.get(Reservation, source_id)
        row.status = "cancelled"
        row.check_out = date(2026, 12, 15)
        row.conversations.append(Conversation())
    with factory() as session:
        assert seed_demo(session) == (source_id, synthetic_id)
        source = session.get(Reservation, source_id)
        synthetic = session.get(Reservation, synthetic_id)
        assert source.unit_id == synthetic.unit_id
        assert source.status == "cancelled" and source.check_out == date(2026, 12, 15)
        assert len(source.conversations) == 1
        assert session.scalar(select(func.count(Unit.id))) == 1
        assert session.scalar(select(func.count(Reservation.id))) == 2


def test_reservation_context_uses_allowlisted_fields(demo):
    client, factory, source_id, synthetic_id = demo
    secret = "synthetic-test-credential"
    with factory.begin() as session:
        session.add(Conversation(reservation_id=source_id, messages=[Message(role="guest", body=secret)]))
    response = client.get(f"/api/reservations/{source_id}/context")
    assert response.status_code == 200
    context = response.json()
    assert context["check_in_time"] == "15:00:00"
    assert context["check_out_time"] == "11:00:00"
    assert context["provenance"] == "arbio_mock"
    assert context["source_policies"] and context["amenities"] == ["Wi-Fi"]
    assert context["conversations"][0]["message_count"] == 1
    assert not context["access_authorized"]
    assert secret not in response.text
    assert "body" not in context["conversations"][0]
    rows = client.get("/api/reservations/demo").json()
    assert {row["provenance"] for row in rows} == {"arbio_mock", "synthetic_demo"}
    assert len({row["unit_id"] for row in rows}) == 1
    assert rows[1]["reservation_id"] == synthetic_id


def test_playbook_endpoints_and_missing_reservation(demo):
    client, _, _, _ = demo
    assert len(client.get("/api/playbook").json()["rules"]) == 16
    assert client.get("/api/playbook/no_hot_water").json()["scope"] == "unit"
    assert client.get("/api/playbook/nonexistent").status_code == 404
    assert client.get("/api/reservations/9000/context").status_code == 404
    payload = {"reservation_id": 9000, "message": "The shower is broken."}
    assert client.post("/api/playbook/evaluate", json=payload).status_code == 404


def test_invalid_message_is_not_echoed(demo):
    client, _, source_id, _ = demo
    private_text = "synthetic-test-credential" * 100
    response = client.post("/api/playbook/evaluate", json={
        "reservation_id": source_id, "message": private_text,
    })
    assert response.status_code == 422
    assert "synthetic-test-credential" not in response.text


def test_evaluation_is_read_only(demo):
    client, factory, source_id, _ = demo

    def evaluate(message):
        response = client.post("/api/playbook/evaluate", json={"reservation_id": source_id, "message": message})
        assert response.status_code == 200
        return response.json()

    plans = evaluate("The bathroom is dirty and the Wi-Fi is not working.")["plans"]
    assert [(plan["team"], plan["scope"]) for plan in plans] == [
        ("housekeeping", "reservation"), ("maintenance", "unit"),
    ]
    urgent = evaluate("There is an active water leak and the door won't lock.")["plans"]
    assert {plan["issue_type"] for plan in urgent} == {"water_leak", "lock_failure"}
    assert all(
        plan["priority"] == "urgent" and plan["escalation"]["required"]
        and plan["human_review_required"] and not plan["troubleshooting_steps"]
        for plan in urgent
    )
    access = evaluate("I can't enter the apartment.")["plans"][0]
    assert access["scope"] == "reservation"
    assert "authorization_unverified" in access["escalation"]["reasons"]
    payment = evaluate("I was charged twice and need a refund.")["plans"][0]
    assert payment["team"] == "billing" and payment["human_approval_required"]
    assert not payment["ticket_required"]
    assert evaluate("The Wi-Fi is working again.")["plans"] == []
    assert evaluate("Something strange happened.")["plans"][0]["action"] == "request_clarification"
    result = evaluate("Please help. My secret is synthetic-test-credential.")
    assert "synthetic-test-credential" not in str(result)
    with factory() as session:
        for model in (Ticket, Incident, Message, AuditEvent, Conversation):
            assert session.scalar(select(func.count(model.id))) == 0
