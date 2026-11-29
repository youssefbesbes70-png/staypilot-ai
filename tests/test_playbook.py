
import json

import pytest
from pydantic import ValidationError

from backend.config import DATA_DIR
from backend.playbook_schemas import Evidence, ReservationContext, Trigger
from backend.services.issue_classifier import classify_issues
from backend.services.playbook_engine import PlaybookEngine, load_playbook, validate_playbook


def test_playbook_loads_and_validates():
    book = load_playbook()
    assert len(book.rules) == 16
    assert validate_playbook(book.model_dump()) == book


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("id", "rule-02", "Duplicate rule IDs"),
        ("issue_type", "poor_wifi", "Duplicate rule IDs or issue types"),
        ("initial_action", "send_refund", "Input should be"),
        ("required_context", ["unit_id"], "must match ticket scope"),
        ("guest_response_guidance", "", "at least 1 character"),
    ],
)
def test_invalid_rule(field, value, error):
    data = json.loads((DATA_DIR / "playbook.json").read_bytes())
    data["rules"][0][field] = value
    with pytest.raises(ValidationError, match=error):
        validate_playbook(data)


def test_unsafe_resolution_configuration_rejected():
    data = json.loads((DATA_DIR / "playbook.json").read_bytes())
    rule = next(rule for rule in data["rules"] if rule["issue_type"] == "water_leak")
    rule["resolution_conditions"][0]["evidence"] = "guest_confirmation"
    with pytest.raises(ValidationError, match="staff safety clearance"):
        validate_playbook(data)


@pytest.mark.parametrize(
    ("message", "issues"),
    [
        ("The bathroom is DIRTY and the Wi-Fi is not working.", ["dirty_bathroom", "poor_wifi"]),
        ("No hot water and the heater is broken.", ["no_hot_water", "heating_failure"]),
        ("There is no leak, but the Wi-Fi is slow.", ["poor_wifi"]),
        ("The bathroom is not dirty.", []),
        ("The Wi-Fi is working again.", []),
        ("The Wi-Fi was slow but it is fixed now.", []),
        ("The Wi-Fi was slow but it's fixed. The heater is broken.", ["heating_failure"]),
        ("The smoke alarm stopped beeping. We need towels.", ["missing_supplies"]),
        ("The leak is not fixed.", ["water_leak"]),
        ("The leak is gone now but the door won't lock.", ["lock_failure"]),
        ("I smell gas.", ["physical_danger"]),
        ("A very unusual request", ["unknown"]),
    ],
)
def test_classifier(message, issues):
    assert [item.issue_type for item in classify_issues(message)] == issues


def test_escalation_when_symptoms_persist_and_evidence_is_required():
    context = ReservationContext(
        reservation_id=1, reference="synthetic-test", unit_id=1, unit_name="Test unit",
        status="confirmed", check_in="2030-01-01", check_out="2030-01-02",
        provenance="database", amenities=[], source_policies=[], conversations=[],
    )
    engine = PlaybookEngine(load_playbook())
    assert engine.get_rule("unmapped").issue_type == "unknown"
    plan = engine.build_action_plan("poor_wifi", context, {Trigger.PERSISTS})
    assert plan.action == "escalate_to_human"
    assert plan.escalation.team == "maintenance"
    assert plan.missing_information == ["amenities"]
    assert not engine.evaluate_resolution("water_leak", {Evidence.GUEST}).ready_for_review
    result = engine.evaluate_resolution("water_leak", {Evidence.SAFETY})
    assert result.ready_for_review and not result.automatic_resolution
