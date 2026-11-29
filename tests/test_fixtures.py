from backend.config import DATA_DIR
from backend.schemas import KnowledgeBase, StayFixture


def test_stay_fixture():
    fixture = StayFixture.model_validate_json(
        (DATA_DIR / "mock-stay.json").read_text(encoding="utf-8")
    )
    assert fixture.unit.city == "Berlin"
    assert fixture.reservation.guest_count == 2
    assert (fixture.reservation.check_out - fixture.reservation.check_in).days == 3


def test_knowledge_base_fixture():
    knowledge_base = KnowledgeBase.model_validate_json(
        (DATA_DIR / "knowledge-base.json").read_text(encoding="utf-8")
    )
    assert len(knowledge_base.entries) == 9
    assert len({entry.question for entry in knowledge_base.entries}) == 9
