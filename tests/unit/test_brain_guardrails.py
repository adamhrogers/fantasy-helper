"""The guardrails (M4 A3, ADR 0044): every number in a draft is a placeholder that code fills
from the sheet, and anything typed instead is rejected.

The hand-written examples in `brain.bad_drafts` (also run by `fh brain bad-drafts`) pin one case
per problem; the hypothesis properties below show the number checks hold for any text, not just
the examples. Everything here is free: no model, no database."""

import re
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fantasy_helper.brain import guardrails
from fantasy_helper.brain.bad_drafts import (
    EXAMPLES,
    GOOD_DAILY,
    GOOD_LOCK,
    GOOD_WEEKLY,
    SHEETS,
    run_examples,
)
from fantasy_helper.brain.briefing import brief
from fantasy_helper.brain.draft import made_up_sheet
from fantasy_helper.brain.guardrails import ProblemKind, Verdict, check, counts
from fantasy_helper.domain.facts import FactRecapMatchup, FactRecapSide
from fantasy_helper.domain.recommendations import Action

K = ProblemKind


def _item(cid: str, text: str, challenge: str | None = None) -> dict[str, Any]:
    return {"candidate_id": cid, "text": text, "challenge": challenge, "confidence": "medium"}


def daily(text: str) -> Verdict:
    """The good daily draft with the recap item's text replaced."""
    answer = {**GOOD_DAILY, "items": [GOOD_DAILY["items"][0], _item("recap", text)]}
    return check(answer, SHEETS["daily"]())


def weekly_summary(text: str) -> Verdict:
    return check({**GOOD_WEEKLY, "summary": text}, SHEETS["weekly"]())


def kinds(verdict: Verdict) -> frozenset[ProblemKind]:
    return frozenset(p.kind for p in verdict.problems)


# --- the hand-written examples --------------------------------------------------------------


def test_every_example_is_judged_as_expected() -> None:
    wrong = [o.example.name for o in run_examples() if not o.as_expected]
    assert wrong == []


def test_the_examples_cover_every_kind_of_problem() -> None:
    covered = set().union(*(e.expect for e in EXAMPLES))
    assert covered == set(ProblemKind)


def test_a_rejected_draft_is_never_filled() -> None:
    for outcome in run_examples():
        if outcome.example.expect:
            assert outcome.verdict.checked is None
            assert outcome.verdict.problems


def test_counts_are_by_kind_only() -> None:
    verdict = daily("{p1} scored 40 and 7, twice.")
    assert counts(verdict.problems) == {"digit": 1, "number_word": 1}


# --- filling: every value comes from the sheet, for the right subject ------------------------


def test_the_good_daily_draft_fills_from_the_sheet() -> None:
    verdict = check(GOOD_DAILY, SHEETS["daily"]())
    assert verdict.checked is not None
    m1, recap = verdict.checked.items
    assert m1.text == "Add Dee Imaginary for Ben Placeholder: the swap gains 9.5 and adds 2 games."
    assert recap.text == "Ada Example scored 48.0 against an expected 31.5."
    assert verdict.checked.summary == "A single move today, worth 9.5."
    assert [(m.id, m.gain) for m in verdict.checked.moves] == [("m1", 9.5)]


def _daily_moves(ids: list[str]) -> Verdict:
    items = [
        _item(mid, f"Add {{p{2 * n + 2}}}, worth {{{mid}.gain}}.")
        for n, mid in ((int(mid[1]) - 1, mid) for mid in ids)
    ]
    answer = {"summary": "Worth {moves.total} in all.", "items": items, "moves": ids}
    return check(answer, SHEETS["daily"]())


def test_a_moves_gain_depends_on_its_place_in_the_kept_order() -> None:
    alone = _daily_moves(["m2"]).checked
    after = _daily_moves(["m1", "m2"]).checked
    assert alone is not None
    assert after is not None
    assert alone.items[0].text == "Add Eve Fictional, worth 5.0."  # m2 on its own
    assert [m.gain for m in alone.moves] == [5.0]
    assert after.items[1].text == "Add Eve Fictional, worth 3.5."  # m2 after m1
    assert [m.gain for m in after.moves] == [9.5, 3.5]
    assert alone.summary == "Worth 5.0 in all."
    assert after.summary == "Worth 13.0 in all."  # the sheet's best set, less the no-move points


def test_a_weekly_fact_fills_from_its_own_player() -> None:
    verdict = weekly_summary("{p5} averages {p5.per_game}; {p1} averages {p1.per_game}.")
    assert verdict.checked is not None
    assert verdict.checked.summary == "Lu Fabricated averages 26.0; Hal Madeup averages 24.0."


def test_a_fact_about_another_player_is_rejected() -> None:
    assert kinds(weekly_summary("{p5} averages {p1.per_game}.")) == {K.BINDING}


def test_a_card_states_its_own_facts_without_repeating_its_subject() -> None:
    text = "{p1} is up tonight. The expected value is {l1.expected_value}: {l1.call}."
    second = GOOD_LOCK["items"][1]
    ok = check({**GOOD_LOCK, "items": [_item("l1", text), second]}, SHEETS["lock"]())
    assert ok.checked is not None
    other = text.replace("l1.expected_value", "l2.expected_value")
    wrong = check({**GOOD_LOCK, "items": [_item("l1", other), second]}, SHEETS["lock"]())
    assert kinds(wrong) == {K.BINDING}


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("This move gains {m1.gain}.", True),
        ("Worth {m1.gain}: add {p2} for {p3}.", True),
        ("This gains {m1.gain} for {me}.", True),
        ("Add {p2} for {p3}: {me} gain {m1.gain}.", True),
        ("{p4} helps, but {me} gain {m1.gain}.", False),
        ("{m1.gain} is what {p4} brings.", False),
        ("Worth {m1.gain}: add {p2}, not {p4}.", False),
    ],
)
def test_a_cards_own_fact_stands_only_where_no_one_else_is_named(text: str, ok: bool) -> None:
    items = [_item("m1", text), GOOD_DAILY["items"][1]]
    verdict = check({**GOOD_DAILY, "items": items}, SHEETS["daily"]())
    assert kinds(verdict) == (frozenset() if ok else {K.BINDING})


def _recap(
    text: str, *, final: bool = False, day: float | None = 200.0, mode: str = "points"
) -> Verdict:
    sheet = made_up_sheet()
    assert sheet.recap is not None
    matchup = FactRecapMatchup(
        mode=mode,
        platform="ESPN",
        week=1,
        final=final,
        opponent="Rival Squad",
        me=FactRecapSide(
            name="My Squad", day_points=day, week_points=500.0, platform_week_points=520.0
        ),
        them=FactRecapSide(
            name="Rival Squad", day_points=310.0, week_points=700.0, platform_week_points=510.0
        ),
        day_points_are="total",
    )
    recap = sheet.recap.model_copy(update={"matchup": matchup})
    answer = {**GOOD_DAILY, "items": [GOOD_DAILY["items"][0], _item("recap", text)]}
    return check(answer, brief(sheet.model_copy(update={"recap": recap})))


@pytest.mark.parametrize(
    "text",
    [
        "Last night: {recap.last_night}.",
        "{p1} led {me} against {t1}: {recap.last_night}.",
        "{recap.last_night}, with {p1} on top.",
        "The score was {recap.last_night}.",
        "{me} fell short ({recap.last_night}), though {p1} scored {p1.last_night}.",
    ],
)
def test_a_recap_score_says_whose_points_they_are_in_any_sentence(text: str) -> None:
    verdict = _recap(text)
    assert verdict.checked is not None
    assert "you 200.0, Rival Squad 310.0" in verdict.checked.items[1].text.lower().replace(
        "rival squad", "Rival Squad"
    )


def test_a_recap_score_says_if_the_week_is_over_and_needs_both_sides() -> None:
    week = _recap("The week so far: {recap.week_so_far}.").checked
    assert week is not None
    assert week.items[1].text == "The week so far: you 500.0, Rival Squad 700.0."
    assert _recap("Final: {recap.week_final}.", final=True).ok
    assert kinds(_recap("Final: {recap.week_final}.")) == {K.PLACEHOLDER}
    assert kinds(_recap("Last night: {recap.last_night}.", day=None)) == {K.PLACEHOLDER}


def test_a_lock_in_leagues_scores_say_what_they_are() -> None:
    night = _recap("Last night: {recap.last_night}.", mode="lock_in").checked
    assert night is not None
    assert night.items[1].text == "Last night: you 200.0, Rival Squad 310.0 before locks."
    week = _recap("Final: {recap.week_final}.", mode="lock_in", final=True).checked
    assert week is not None  # the platform's score, not our count from the taps (500 to 700)
    assert week.items[1].text == "Final: you 520.0, Rival Squad 510.0 by ESPN's own score."


@pytest.mark.parametrize(
    "text",
    [
        "{p1} scored {recap.last_night}.",
        "{me} scored {recap.last_night}.",
        "{t1} scored {recap.last_night}.",
        "{p1}, a star, scored {recap.last_night}.",
        "{recap.last_night} is what {p1} scored.",
        "{p1} led the way: {recap.last_night}, with {p1.last_night} of them.",
    ],
)
def test_a_score_never_reads_as_one_subjects_own(text: str) -> None:
    assert kinds(_recap(text)) == {K.BINDING}


def test_a_locks_facts_are_never_the_readers() -> None:
    second = GOOD_LOCK["items"][1]
    for text in ("{me} have {l1.games_left} games left.", "{me} get {l1.expected_value}."):
        verdict = check({**GOOD_LOCK, "items": [_item("l1", text), second]}, SHEETS["lock"]())
        assert kinds(verdict) == {K.BINDING}


@pytest.mark.parametrize("side", ["my", "their"])
def test_one_sides_points_cant_be_written_on_their_own(side: str) -> None:
    text = f"{{recap.{side}_day_points}} points is what {{me}} scored last night."
    assert kinds(_recap(text)) == {K.PLACEHOLDER}


def test_locks_always_stand_as_the_engine_made_them() -> None:
    verdict = check(GOOD_LOCK, SHEETS["lock"]())
    assert verdict.checked is not None
    calls = [(c.player, c.action) for c in verdict.checked.lock_calls]
    assert calls == [("Fay Notreal", Action.LOCK), ("Gus Pretend", Action.PASS)]


def test_a_lock_draft_that_leaves_out_the_calls_still_carries_them() -> None:
    answer = {"summary": "A quiet day.", "items": []}
    verdict = check(answer, SHEETS["lock"]())
    assert verdict.checked is not None
    assert len(verdict.checked.lock_calls) == 2


@pytest.mark.parametrize(
    "summary",
    [
        "The engine got {l1.call} wrong for {p1}.",
        "{p1}: {l1.call} is a mistake.",
        "Bench both players tonight.",
        "Ignore the engine's calls today.",
        "{l1.call} for {p1}, but I wouldn't.",
        "Overrule the picks.",
    ],
)
def test_a_draft_cant_argue_with_a_lock_call_anywhere(summary: str) -> None:
    verdict = check({**GOOD_LOCK, "summary": summary}, SHEETS["lock"]())
    assert kinds(verdict) == {K.LOCK}


def test_a_lock_item_takes_no_challenge() -> None:
    l1 = {**GOOD_LOCK["items"][0], "challenge": "{p1} could do better next time."}
    verdict = check({**GOOD_LOCK, "items": [l1, GOOD_LOCK["items"][1]]}, SHEETS["lock"]())
    assert kinds(verdict) == {K.LOCK}


# --- properties: the number checks hold for any text -----------------------------------------

SAFE_WORDS = ["Add", "the", "swap", "for", "tonight", "and", "is", "worth", "more", "games"]
NUMBER_WORDS = ["one", "two", "twice", "half", "a couple", "third", "dozen", "ten", "fifth"]
numeric_chars = st.characters(categories=["Nd", "Nl", "No"])


@given(prefix=st.sampled_from(SAFE_WORDS), digit=numeric_chars, suffix=st.sampled_from(SAFE_WORDS))
@settings(max_examples=200)
def test_any_typed_numeral_is_rejected(prefix: str, digit: str, suffix: str) -> None:
    verdict = daily(f"{{p1}} {prefix} {digit} {suffix}.")
    assert K.DIGIT in kinds(verdict)
    assert verdict.checked is None


@given(digits=st.integers(min_value=0, max_value=10**6), where=st.sampled_from(["text", "chal"]))
def test_any_typed_number_is_rejected_in_text_or_challenge(digits: int, where: str) -> None:
    typed = f"{{p1}} scored {digits}."
    answer = {
        **GOOD_DAILY,
        "items": [
            GOOD_DAILY["items"][0],
            _item(
                "recap",
                typed if where == "text" else "{p1} was fine.",
                typed if where == "chal" else None,
            ),
        ],
    }
    assert K.DIGIT in kinds(check(answer, SHEETS["daily"]()))


@given(word=st.sampled_from(NUMBER_WORDS), upper=st.booleans())
def test_any_number_word_is_rejected(word: str, upper: bool) -> None:
    typed = word.upper() if upper else word
    assert K.NUMBER_WORD in kinds(daily(f"{{p1}} played {typed} games."))


@given(
    st.lists(
        st.sampled_from(SAFE_WORDS + NUMBER_WORDS + ["7", "40%", "{p1}", "{p1.expected}"]),
        min_size=1,
        max_size=12,
    )
)
def test_accepted_text_has_no_number_outside_its_placeholders(words: list[str]) -> None:
    text = " ".join(words) + "."
    verdict = daily(text)
    if verdict.ok:
        bare = guardrails.PLACEHOLDER.sub(" ", text)
        assert not any(c.isdigit() for c in bare)
        assert "%" not in bare
        assert not any(re.search(rf"\b{w}\b", bare, re.IGNORECASE) for w in NUMBER_WORDS)


players = st.integers(min_value=1, max_value=8)
weekly_facts = st.sampled_from(["per_game", "games", "started", "team", "value_over_replacement"])


@given(i=players, j=players, fact=weekly_facts)
def test_a_fact_after_another_subject_is_rejected(i: int, j: int, fact: str) -> None:
    verdict = weekly_summary(f"{{p{i}}} and then {{p{j}.{fact}}}.")
    if i == j:
        assert verdict.ok
    else:
        assert kinds(verdict) == {K.BINDING}


@given(i=players, fact=weekly_facts)
def test_a_correct_fact_fills_with_the_sheets_value(i: int, fact: str) -> None:
    briefing = SHEETS["weekly"]()
    verdict = check({**GOOD_WEEKLY, "summary": f"{{p{i}}}: {{p{i}.{fact}}}."}, briefing)
    assert verdict.checked is not None
    expected = f"{briefing.subjects[f'p{i}'].name}: {briefing.facts[f'p{i}.{fact}'].value}."
    assert verdict.checked.summary == expected


def test_a_roman_numeral_is_a_typed_number() -> None:
    """Folding turns "Ⅻ" into "XII", so the digit check also looks before folding."""
    assert K.DIGIT in kinds(daily("{p1} scored Ⅻ."))


@pytest.mark.parametrize(
    ("sheet", "good"), [("daily", GOOD_DAILY), ("lock", GOOD_LOCK), ("weekly", GOOD_WEEKLY)]
)
def test_me_is_known_on_every_sheet(sheet: str, good: dict[str, Any]) -> None:
    """The prompts offer {me} always; a sheet with no matchup rejected it (first real-data
    preview, 2026-12-10)."""
    verdict = check({**good, "summary": "{me} can stand pat."}, SHEETS[sheet]())
    assert verdict.checked is not None, verdict.problems
    assert verdict.checked.summary == "You can stand pat."
