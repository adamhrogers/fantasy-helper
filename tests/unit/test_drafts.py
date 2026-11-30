"""`ReportDraft`: the schema sent to Claude carries no limits; code checks the shape after."""

import json
from collections.abc import Iterator

import pytest

from fantasy_helper.domain.drafts import (
    MAX_CHALLENGE_CHARS,
    MAX_ITEMS,
    MAX_SUMMARY_CHARS,
    MAX_TEXT_CHARS,
    Confidence,
    DraftItem,
    ReportDraft,
)

LIMIT_KEYWORDS = {
    "maxLength",
    "minLength",
    "maxItems",
    "minItems",
    "maximum",
    "minimum",
    "exclusiveMaximum",
    "exclusiveMinimum",
    "pattern",
    "uniqueItems",
}


def _keys(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _keys(value)
    elif isinstance(node, list):
        for value in node:
            yield from _keys(value)


def item(cid: str = "m1", text: str = "Add him.", challenge: str | None = None) -> DraftItem:
    return DraftItem(candidate_id=cid, text=text, challenge=challenge, confidence=Confidence.HIGH)


def test_the_schema_has_no_lengths_ranges_or_recursion() -> None:
    schema = ReportDraft.model_json_schema()
    assert not LIMIT_KEYWORDS & set(_keys(schema))
    # No recursion: no definition refers to itself or to the top-level model.
    for name, definition in schema.get("$defs", {}).items():
        assert f"#/$defs/{name}" not in json.dumps(definition)
    assert "ReportDraft" not in schema.get("$defs", {})


def test_a_fine_draft_has_no_problems() -> None:
    draft = ReportDraft(summary="A quiet day.", items=(item("m1"), item("recap")))
    assert draft.shape_problems() == ()
    assert draft.unknown_candidates(frozenset({"m1", "recap"})) == ()


def test_unknown_fields_and_confidence_values_are_rejected() -> None:
    with pytest.raises(ValueError, match="extra"):
        ReportDraft.model_validate({"summary": "s", "items": [], "extra": 1})
    with pytest.raises(ValueError, match="confidence"):
        DraftItem.model_validate({"candidate_id": "m1", "text": "t", "confidence": "sure"})


@pytest.mark.parametrize(
    ("draft", "expected"),
    [
        (ReportDraft(summary="  ", items=()), "summary"),
        (ReportDraft(summary="x" * (MAX_SUMMARY_CHARS + 1), items=()), "summary"),
        (
            ReportDraft(summary="s", items=tuple(item(f"m{n}") for n in range(MAX_ITEMS + 1))),
            "items",
        ),
        (ReportDraft(summary="s", items=(item(" "),)), "candidate"),
        (ReportDraft(summary="s", items=(item("x" * 65),)), "candidate"),
        (ReportDraft(summary="s", items=(item("m1"), item("m1"))), "m1"),
        (ReportDraft(summary="s", items=(item(text=""),)), "text"),
        (ReportDraft(summary="s", items=(item(text="x" * (MAX_TEXT_CHARS + 1)),)), "text"),
        (
            ReportDraft(summary="s", items=(item(challenge="x" * (MAX_CHALLENGE_CHARS + 1)),)),
            "challenge",
        ),
    ],
)
def test_each_shape_problem_is_named(draft: ReportDraft, expected: str) -> None:
    problems = draft.shape_problems()
    assert problems
    assert any(expected in p for p in problems), problems


def test_ids_not_on_the_sheet_are_reported() -> None:
    draft = ReportDraft(summary="s", items=(item("m1"), item("m9")))
    assert draft.unknown_candidates(frozenset({"m1"})) == ("m9",)
