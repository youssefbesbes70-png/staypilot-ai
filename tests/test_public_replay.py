from collections import Counter

from fastapi.testclient import TestClient

from backend.main import create_app


def test_public_combined_replay_has_only_synthetic_data_and_stays_isolated(tmp_path):
    with TestClient(create_app(tmp_path / "local.db")) as client:
        def post(path, payload=None):
            response = client.post("/api/arbio/scenarios/runs" + path, json=payload)
            assert response.is_success, response.text
            return response.json()

        initial = state = post("", {"scenarios": ["S04", "S02", "S01"]})
        prefix = "/" + state["run_id"]
        actions = {"visit_front_building", "call_building_management", "refer_keybox", "confirm_entry"}
        while event := state["next_event"]:
            if event["prerequisite"] in actions:
                post(prefix + "/actions", {"action": event["prerequisite"]})
            state = post(prefix + "/next", {"event_id": event["id"]})
        assert Counter(event["status"] for event in state["outcomes"]) == {
            "applied": 17, "blocked": 4, "skipped": 1,
        }
        building = next(item for item in state["incidents"] if item["scope"] == "building")
        assert building["confirmed_reservations"] == ["rsv-demo-replay-0", "rsv-demo-replay-1"]
        assert not building["potentially_affected_reservations"]
        assert any("restoration remains unverified" in observation for observation in building["evidence"])
        assert any("Independent" in item["explanation"] and not item["parent_id"] for item in state["incidents"])
        assert client.get("/api/tickets").json() == []
        assert post(prefix + "/reset") == initial
