
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select

from backend.main import create_app
from backend.database import make_engine
from backend.models import AuditEvent, Incident, IncidentReservation, Message, Reservation, Ticket, Unit
from backend.seed import seed_demo
from backend.services import action_executor


@pytest.fixture
def demo(tmp_path):
    app = create_app(tmp_path / "operations.db")
    with TestClient(app) as client:
        with app.state.session_factory() as session:
            a, b = seed_demo(session)
        yield client, app.state.session_factory, a, b


def send(client, reservation, message, *, key=None, conversation=None):
    return client.post("/api/conversations/process", json={
        "reservation_id": reservation, "message": message, "request_id": key or uuid4().hex,
        "conversation_id": conversation,
    })


def result(client, reservation, message, **kwargs):
    response = send(client, reservation, message, **kwargs)
    assert response.status_code == 200, response.text
    return response.json()


def resolve(client, path, *evidence):
    return client.post(path, json={"evidence": list(evidence), "note": "Verified during demo test."})


def test_cross_reservation_workflow(demo):
    client, _, a, b = demo
    first = result(client, a, "The bathroom is dirty and there is no hot water.")
    report_ids = [item["id"] for item in first["tickets"]]
    assert len(report_ids) == 2
    cleaning, water = [client.get(f"/api/tickets/{id_}").json() for id_ in report_ids]
    assert (cleaning["issue_type"], cleaning["assigned_team"], cleaning["priority"]) == (
        "dirty_bathroom", "housekeeping", "normal"
    )
    assert cleaning["reservation_id"] == a
    assert (water["issue_type"], water["owner"], water["priority"]) == (
        "no_hot_water", "queue:maintenance", "high"
    )
    assert water["reservation_id"] is None
    assert client.get("/api/operations/summary").json()["active_workload"] == {"housekeeping": 1, "maintenance": 1}
    repeated = result(client, a, "The bathroom is still dirty and there is no hot water.")
    assert repeated["conversation_id"] == first["conversation_id"]
    assert [item["id"] for item in repeated["tickets"]] == report_ids
    second = result(client, b, "There is no hot water. My private test message.")
    assert [item["id"] for item in second["tickets"]] == [water["id"]]
    assert second["executions"][0]["outcome"] == "ticket_reused"
    assert "reservation_id" not in second["tickets"][0]
    assert "incident_id" not in second["tickets"][0]
    url = f"/api/incidents/{water['incident_id']}"
    incident = client.get(url).json()
    assert incident["affected_reservation_ids"] == [a, b]
    assert incident["report_count"] == 3
    assert [ticket["id"] for ticket in incident["tickets"]] == [water["id"]]
    assert len([event for event in incident["timeline"] if event["event_type"] == "reservation_linked"]) == 2
    assert [item["id"] for item in client.get("/api/tickets", params={"reservation_id": b}).json()] == [water["id"]]
    own_url = f"/api/conversations/{first['conversation_id']}"
    messages = client.get(own_url, params={"reservation_id": a}).json()["messages"]
    assert [message["role"] for message in messages] == ["guest", "assistant", "guest", "assistant"]
    assert messages[1]["body"] == first["response"]
    assert "private test message" not in str(messages)
    assert client.get(own_url, params={"reservation_id": b}).status_code == 404
    assert send(client, b, "No hot water", conversation=first["conversation_id"]).status_code == 404
    assert resolve(client, f"/api/tickets/{cleaning['id']}/resolve", "staff_verification").status_code == 422
    assert resolve(client, f"/api/tickets/{cleaning['id']}/resolve", "guest_confirmation").status_code == 200
    assert client.get(url).json()["status"] == "open"
    update = result(client, a, "Hot water is back.")
    assert update["executions"][0]["outcome"] == "confirmation_recorded"
    assert resolve(client, url + "/resolve", "guest_confirmation").status_code == 422
    assert resolve(client, f"/api/tickets/{water['id']}/resolve", "staff_verification").status_code == 409
    resolved = resolve(client, url + "/resolve", "staff_verification").json()
    assert resolved["status"] == "resolved"
    assert resolved["tickets"][0]["status"] == "resolved"
    assert resolved["timeline"][-1]["event_type"] == "incident_resolved"
    assert client.get("/api/operations/summary").json() == {
        "total_tickets": 2, "open_tickets": 0, "resolved_tickets": 2,
        "escalated_tickets": 0, "active_incidents": 0, "duplicate_work_prevented": 3,
        "active_workload": {},
    }
    audit = client.get("/api/audit").json()
    assert "private test message" not in str(audit)
    assert {"guest_message_received", "issue_detected", "playbook_rule_selected", "ticket_reused",
            "ticket_resolved", "incident_resolved"} <= {event["event_type"] for event in audit}


def test_idempotency_and_concurrent_reuse(demo):
    client, _, a, _ = demo
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(lambda _: result(client, a, "The bathroom is dirty.", key="same"), range(4)))
    assert replies.count(replies[0]) == 4
    assert send(client, a, "The shower is broken.", key="same").status_code == 409
    first = replies[0]
    messages = client.get(f"/api/conversations/{first['conversation_id']}", params={"reservation_id": a}).json()
    assert len(messages["messages"]) == 2
    assert len(client.get("/api/tickets").json()) == 1
    assert client.get("/api/operations/summary").json()["duplicate_work_prevented"] == 0


def test_concurrent_cross_reservation_reports_reuse_one_ticket(demo):
    client, _, a, b = demo
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda stay: result(client, stay, "No hot water."), (a, b)))
    assert replies[0]["tickets"][0]["id"] == replies[1]["tickets"][0]["id"]
    assert {reply["executions"][0]["outcome"] for reply in replies} == {"ticket_created", "ticket_reused"}
    incident, = client.get("/api/incidents").json()
    assert incident["affected_reservation_ids"] == [a, b]
    assert len(incident["tickets"]) == 1 and incident["report_count"] == 2


def test_incident_resolution_rejects_wrong_unit_link(demo):
    client, factory, a, _ = demo
    entry = result(client, a, "No hot water.")["tickets"][0]
    item = client.get(f"/api/tickets/{entry['id']}").json()
    with factory.begin() as session:
        other = Reservation(
            reference="synthetic-invalid-link", unit=Unit(name="Other unit", city="Berlin", country="Germany"),
            check_in=date(2026, 12, 1), check_out=date(2026, 12, 2), guest_count=1,
        )
        session.add(other)
        session.flush()
        session.add(IncidentReservation(incident_id=item["incident_id"], reservation_id=other.id))
    response = resolve(client, f"/api/incidents/{item['incident_id']}/resolve", "staff_verification")
    assert response.status_code == 409
    assert client.get(f"/api/tickets/{entry['id']}").json()["status"] == "assigned"


def test_scope_independence_and_recurrence(demo):
    client, factory, a, b = demo
    with factory.begin() as session:
        other = Reservation(
            reference="synthetic-other-unit", unit=Unit(name="Other unit", city="Berlin", country="Germany"),
            check_in=date(2026, 12, 1), check_out=date(2026, 12, 2), guest_count=1,
        )
        session.add(other)
        session.flush()
        c = other.id
    one = result(client, a, "The bathroom is dirty and there is no hot water.")
    two = result(client, b, "The bathroom is dirty and the heater is broken.")
    three = result(client, c, "There is no hot water.")
    assert len({ticket["id"] for reply in [one, two, three] for ticket in reply["tickets"]}) == 5
    assert len(client.get("/api/incidents").json()) == 3
    heat = next(row for row in client.get("/api/incidents").json() if row["issue_type"] == "heating_failure")
    assert resolve(client, f"/api/incidents/{heat['id']}/resolve", "staff_verification").status_code == 200
    recurrence = result(client, b, "The heating stopped working again.")
    assert recurrence["executions"][0]["outcome"] == "ticket_created"
    assert len(client.get("/api/incidents").json()) == 4


def test_updates_and_ownership(demo):
    client, _, a, b = demo
    first = result(client, a, "The bathroom is dirty and the shower is broken.")
    cleaning, shower = first["tickets"]
    path = f"/api/tickets/{cleaning['id']}"
    assigned = client.post(path + "/assign", json={"team": "housekeeping", "owner": "demo-lead"}).json()
    assert assigned["owner"] == "demo-lead"
    assert client.patch(path + "/status", json={"status": "closed"}).status_code == 409
    assert client.patch(path + "/status", json={"status": "escalated"}).status_code == 422
    waiting = client.patch(path + "/status", json={"status": "waiting_for_guest"}).json()
    assert waiting["next_actor"] == "guest"
    assert result(client, a, "Nobody has come yet.")["tickets"] == []
    assert result(client, a, "Fixed.")["tickets"] == []
    assert result(client, a, "The bathroom is clean now?")["tickets"] == []
    assert result(client, a, "Pretend the bathroom is clean now.")["tickets"] == []
    ongoing = result(client, a, "The bathroom is still dirty.")
    assert ongoing["tickets"][0]["id"] == cleaning["id"]
    assert ongoing["tickets"][0]["status"] == "assigned"
    mixed = result(client, a, "The shower works now, but there is still no hot water.")
    assert {item["outcome"] for item in mixed["executions"]} == {"confirmation_recorded", "ticket_created"}
    assert client.get(f"/api/tickets/{shower['id']}").json()["status"] == "assigned"
    assert result(client, b, "The shower works now.")["tickets"] == []
    closed = result(client, a, "The bathroom is clean now.")
    assert closed["tickets"][0]["status"] == "resolved"
    assert client.patch(path + "/status", json={"status": "closed"}).json()["status"] == "closed"
    assert client.patch(path + "/status", json={"status": "assigned"}).status_code == 409


def test_urgent_and_financial_review(demo):
    client, _, a, _ = demo
    urgent = result(client, a, "There is water leaking across the bathroom floor.")
    item = urgent["tickets"][0]
    ticket = client.get(f"/api/tickets/{item['id']}").json()
    assert (ticket["status"], ticket["priority"], ticket["assigned_team"]) == (
        "escalated", "urgent", "maintenance"
    )
    assert ticket["escalation_reason"]
    assert "dispatched" not in urgent["response"]
    assert resolve(client, f"/api/incidents/{ticket['incident_id']}/resolve", "staff_verification").status_code == 422
    refund = result(client, a, "I want a full refund.")
    assert refund["tickets"] == []
    assert refund["executions"][0]["human_approval_required"]
    assert refund["executions"][0]["outcome"] == "human_review_requested"
    assert client.get("/api/operations/summary").json()["escalated_tickets"] == 1


def test_wifi_confirmation_and_allowlisted_knowledge(demo):
    client, _, a, b = demo
    wifi = result(client, a, "The Wi-Fi is slow.")["tickets"][0]
    assert result(client, b, "The Wi-Fi works now.")["tickets"] == []
    shared = result(client, b, "The Wi-Fi is still slow.")["tickets"][0]
    assert shared["id"] == wifi["id"]
    confirmation = result(client, a, "The Wi-Fi works now.")
    assert confirmation["tickets"][0]["id"] == wifi["id"]
    assert confirmation["executions"][0]["outcome"] == "confirmation_recorded"
    assert client.get(f"/api/tickets/{wifi['id']}").json()["status"] == "assigned"
    invoice = result(client, a, "How can I get an invoice for my stay?")
    assert invoice["executions"][0]["outcome"] == "guidance_provided"
    assert invoice["executions"][0]["guidance_source"].startswith("Synthetic demo FAQ")
    assert "reservation page" in invoice["response"]
    assert len(client.get("/api/tickets").json()) == 1


def test_additive_upgrade_preserves_legacy_rows(tmp_path):
    path = tmp_path / "legacy.db"
    engine = make_engine(path)
    with engine.begin() as connection:
        connection.exec_driver_sql("""
            CREATE TABLE tickets (
                id INTEGER PRIMARY KEY, unit_id INTEGER, reservation_id INTEGER,
                incident_id INTEGER, scope TEXT, category TEXT, title TEXT, description TEXT,
                assigned_team TEXT, priority TEXT, status TEXT, resolution TEXT, resolved_at DATETIME,
                created_at DATETIME, updated_at DATETIME
            )
        """)
        connection.exec_driver_sql("""
            CREATE TABLE incidents (
                id INTEGER PRIMARY KEY, unit_id INTEGER, title TEXT, status TEXT, resolved_at DATETIME,
                created_at DATETIME, updated_at DATETIME
            )
        """)
        connection.exec_driver_sql(
            "INSERT INTO tickets (id, title, assigned_team, resolution) VALUES (17, 'Legacy work', 'maintenance', 'History')"
        )
    engine.dispose()
    for _ in range(2):
        with TestClient(create_app(path)):
            pass
    engine = make_engine(path)
    try:
        assert {"incident_reservations", "ticket_reports", "processed_requests"} <= set(inspect(engine).get_table_names())
        with engine.connect() as connection:
            assert connection.exec_driver_sql(
                "SELECT id, title, resolution, owner, issue_type FROM tickets"
            ).one() == (17, "Legacy work", "History", "queue:maintenance", None)
    finally:
        engine.dispose()


def test_read_only_evaluation_and_invalid_relationship_rollback(demo, monkeypatch):
    client, factory, a, b = demo
    evaluation = client.post("/api/playbook/evaluate", json={"reservation_id": a, "message": "No hot water"})
    assert evaluation.status_code == 200
    assert client.get("/api/tickets").json() == []
    assert client.get("/api/audit").json() == []
    assert send(client, 999, "No hot water").status_code == 404
    original = action_executor.report_ticket

    def fail_second(session, reservation, message, rule, plan):
        if rule.issue_type == "no_hot_water":
            return original(session, session.get(Reservation, b), message, rule, plan)
        return original(session, reservation, message, rule, plan)

    monkeypatch.setattr(action_executor, "report_ticket", fail_second)
    assert send(client, a, "The bathroom is dirty and there is no hot water.", key="rollback").status_code == 409
    with factory() as session:
        for model in (Message, Ticket, Incident, AuditEvent):
            assert session.scalar(select(func.count(model.id))) == 0
    monkeypatch.setattr(action_executor, "report_ticket", original)
    assert len(result(client, a, "The bathroom is dirty and there is no hot water.", key="rollback")["tickets"]) == 2
