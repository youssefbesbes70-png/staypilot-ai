import pytest

from backend.services.issue_classifier import classify_issues


@pytest.mark.parametrize(("message", "expected"), [
    ("I've just arrived at the apartment. The access code doesn't work, and I'm standing outside with my luggage. I cannot get inside. Please help me urgently.", {"unable_to_enter"}),
    ("I can't unlock the door. The lock is broken and I cannot enter.", {"unable_to_enter"}),
    ("The smart lock is not opening.", {"unable_to_enter"}),
    ("I found the backup key box. Can you help me with access?", {"unable_to_enter"}),
    ("I cannot secure the window.", {"lock_failure"}),
    ("The access code is invalid. The balcony door won't lock.", {"unable_to_enter", "lock_failure"}),
])
def test_entry_and_security_require_distinct_evidence(message, expected):
    assert {item.issue_type for item in classify_issues(message)} == expected
