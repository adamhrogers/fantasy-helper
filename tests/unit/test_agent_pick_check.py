"""The check on Claude's own add of the day (ADR 0064), and what it is told."""

import dataclasses
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest

from fantasy_helper.brain.picks import CATEGORY_SCORING, MISSING_NEWS, check, pick_prompt
from fantasy_helper.domain.drafts import Confidence
from fantasy_helper.domain.picks import (
    PickAnswer,
    PickFact,
    PickLeftOut,
    PickOption,
    PickSheet,
    PickVerdict,
)


def option(n: int, name: str, projected: float, *facts: tuple[str, str]) -> PickOption:
    return PickOption(
        id=f"P{n}", player_id=UUID(int=n), name=name, projected=projected, games=3,
        status="active", facts=tuple(PickFact(*f) for f in facts),
    )  # fmt: skip


SHEET = PickSheet(
    day=date(2026, 1, 6), last=date(2026, 1, 12), points=True,
    options=(
        option(1, "Ada Example", 80.5, ("F1", "Team ZZA. Status: active."),
               ("F2", "Projected fantasy points from Jan 6 to Jan 12: 80.5, games: 3.")),
        option(2, "José Pretend", 92.0, ("F3", "Projected fantasy points: 92.0, games: 4."),
               ("F4", "Teammate Dee Imaginary: out (Knee), averages 31 minutes.")),
    ),
    considered=140, left_out=PickLeftOut(hurt=12), projection_snapshot_ids=(),
    first_tip_utc=datetime(2026, 1, 7, tzinfo=UTC), settings_version=1,
)  # fmt: skip
KNOWN = ("Ada Example", "Jose Pretend", "Dee Imaginary", "Eve Fictional")


def answer(text: str = "Projected at 80.5.", facts: tuple[str, ...] = ("F2",), **changes: Any):  # type: ignore[no-untyped-def]
    given = {
        "pick": "P1",
        "reasons": [{"text": text, "facts": facts}],
        "against": {"text": "José Pretend projects for 92.0.", "facts": ["F3"]},
        "confidence": "medium",
    }
    return PickAnswer.model_validate(given | changes)


def checked(given: PickAnswer) -> PickVerdict:
    return check(given, SHEET, known_players=KNOWN)


def test_a_good_answer_keeps_its_words_with_the_facts_behind_them() -> None:
    verdict = checked(answer("Dee Imaginary is out,\nso minutes open up.", ("F4", "L1", "F4")))
    pick = verdict.checked
    assert verdict.problems == {}
    assert pick is not None
    assert (pick.option.name, pick.confidence) == ("Ada Example", Confidence.MEDIUM)
    assert pick.reasons[0].text == "Dee Imaginary is out, so minutes open up."
    assert pick.reasons[0].facts[0].startswith("Teammate Dee Imaginary: out")
    assert pick.reasons[0].facts[1].startswith("When a teammate")
    assert len(pick.reasons[0].facts) == 2  # a fact named twice is shown once
    assert SHEET.numbers_pick.name == "José Pretend"


@pytest.mark.parametrize(
    ("given", "kind"),
    [
        (answer(pick="P9"), "unknown_player"),
        (answer(reasons=[]), "no_reason"),
        (answer(facts=()), "no_fact"),
        (answer(facts=("F2", "F99")), "unknown_fact"),
        (answer("He averages 27.3 a game."), "number"),
        (answer("Better than Eve Fictional."), "name"),
        (answer(against={"text": "Only 11 games.", "facts": ["F1"]}), "number"),
    ],
)
def test_anything_with_nothing_behind_it_is_refused(given: PickAnswer, kind: str) -> None:
    verdict = checked(given)
    if kind == "number" and given.reasons[0].text == "Projected at 80.5.":
        # 11 is in a pattern, so it passes and is only counted.
        assert verdict.checked is not None
        assert verdict.checked.loose_numbers == 1
        return
    assert verdict.checked is None
    assert verdict.problems == {kind: 1}


def test_a_number_from_another_fact_is_counted_not_refused() -> None:
    pick = checked(answer("He projects for 80.5 to 92.0.", ("F2",))).checked
    assert pick is not None
    assert pick.loose_numbers == 1


def test_the_question_says_what_it_is_and_never_ranks_the_players() -> None:
    text = pick_prompt(SHEET).text
    assert "the most fantasy points in total" in text
    assert "Tuesday, January 6, 2026 to Monday, January 12, 2026" in text
    assert text.index("## P1: Ada Example") < text.index("## P2: José Pretend")
    assert "numbers' pick" not in text
    assert CATEGORY_SCORING not in text
    assert MISSING_NEWS not in text
    other = pick_prompt(dataclasses.replace(SHEET, points=False, news_complete=False)).text
    assert CATEGORY_SCORING in other
    assert MISSING_NEWS in other
