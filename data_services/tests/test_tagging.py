import logging

import pytest

from src.schema_registry.tagging import fill_missing_tags, rule_tags


def _columns(*names):
    return [{"name": name} for name in names]


def test_rule_tags_uses_privacy_and_naming_rules():
    assert rule_tags(_columns("owner_aadhaar_no", "total_cost", "room_name")) == {
        "owner_aadhaar_no": "PII",
        "total_cost": "Financial",
    }


def test_fill_missing_tags_keeps_given_tags_and_fills_blanks():
    assert fill_missing_tags(_columns("total_cost", "fee_amount"), {"total_cost": "Quantity"}, {}) == {
        "fee_amount": "Financial",
    }


def test_fill_missing_tags_rejects_an_unknown_submitted_tag():
    with pytest.raises(ValueError, match="unknown tag"):
        fill_missing_tags(_columns("total_cost"), {"total_cost": "Money"}, {})


def test_fill_missing_tags_falls_back_to_rules_when_the_model_fails(monkeypatch, caplog):
    def offline(_columns):
        raise RuntimeError("offline")

    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: True)
    monkeypatch.setattr("src.schema_registry.ai_metadata.draft_tags", offline)

    with caplog.at_level(logging.WARNING):
        assert fill_missing_tags(_columns("total_cost"), {}, {}) == {"total_cost": "Financial"}

    assert "offline" in caplog.text


@pytest.mark.parametrize(
    "answer",
    [
        [{"name": "total_cost", "tag": "financial"}],          # outside the vocabulary
        [{"name": "TOTAL_COST", "tag": "Financial"}],          # a field we did not ask about
        [{"name": "total_cost", "tag": "Quantity"}, {"name": "total_cost", "tag": "Financial"}],  # twice
    ],
)
def test_fill_missing_tags_falls_back_to_rules_on_a_bad_model_answer(monkeypatch, caplog, answer):
    monkeypatch.setattr("src.schema_registry.ai_metadata.has_model_provider", lambda: True)
    monkeypatch.setattr("src.schema_registry.ai_metadata.draft_tags", lambda _columns: answer)

    with caplog.at_level(logging.WARNING):
        assert fill_missing_tags(_columns("total_cost"), {}, {}) == {"total_cost": "Financial"}

    assert "Tag model" in caplog.text
