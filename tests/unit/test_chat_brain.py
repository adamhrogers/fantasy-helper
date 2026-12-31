"""Carter's requests and the checks of its answers (ADR 0071)."""

from dataclasses import replace
from datetime import date
from typing import Any
from uuid import UUID

import pytest

from fantasy_helper.brain.chat import (
    Exchange,
    TheirSide,
    check_own,
    check_reply,
    own_request,
    read_request,
    reply_request,
)
from fantasy_helper.domain.chat import (
    ChatFact,
    ChatKind,
    ChatPlayer,
    ChatQuestion,
    ChatReply,
    OwnCall,
    OwnCallAnswer,
    ReplyAnswer,
    Verdict,
)

DAY = date(2026, 1, 6)
QUESTION = ChatQuestion(
    kind=ChatKind.ADD,
    text="Compare adding Ada Example with standing pat.",
    players=(
        ChatPlayer("P1", UUID(int=1), "Ada Example", 31.5),
        ChatPlayer("P2", UUID(int=2), "José Pretend", 19.0),
    ),
    choices=("P1", "stay"),
    drops=("P2",),
    facts=(
        ChatFact("F1", "Ada Example for the rest of the season: 31.5 fantasy points a game."),
        ChatFact("F2", "José Pretend for the rest of the season: 19 fantasy points a game."),
        ChatFact("F3", "Ada Example's teammate Dee Imaginary: out (Knee)."),
    ),
    missing=("news and injuries (it broke)",),
)
KNOWN = ("Ada Example", "Jose Pretend", "Dee Imaginary", "Eve Fictional")
THEIRS = TheirSide(
    message="She is a fluke, 44 points once.\nDrop it.",
    takes=("Your take on Ada Example from January 2: overrated",),
    earlier=(Exchange("Is Ada worth it?", "I'd add Ada Example."),),
)


def said(text: str, *facts: str) -> dict[str, Any]:
    return {"text": text, "facts": facts or ("F1",)}


def own(**changes: Any) -> Verdict[OwnCall]:
    given = {
        "choice": "P1",
        "drop": "P2",
        "view": said("Add Ada Example: 31.5 against 19.", "F1", "F2"),
        "reasons": [said("Dee Imaginary is out.", "F3")],
        "against": said("It rests on a few games."),
        "confidence": "medium",
    }
    prompt = own_request(QUESTION, day=DAY, run_id="r", league="l").prompt
    answer = OwnCallAnswer.model_validate(given | changes)
    return check_own(answer, QUESTION, prompt, known_players=KNOWN)


def first_call() -> OwnCall:
    call = own().checked
    assert call is not None
    return call


def reply(
    first: OwnCall | None = None, theirs: TheirSide = THEIRS, **changes: Any
) -> Verdict[ChatReply]:
    given = {
        "case_for": said("31.5 a game."),
        "case_against": said("You told me about the 44.", "U2"),
        "answer": said("I disagree: add Ada Example."),
        "choice": "P1",
        "drop": "P2",
        "confidence": "medium",
        "changed_because": None,
        "agrees": "no",
        "take": None,
    }
    first = first or first_call()
    prompt = reply_request(QUESTION, first, theirs, day=DAY, run_id="r", league="l").prompt
    answer = ReplyAnswer.model_validate(given | changes)
    return check_reply(answer, QUESTION, first, theirs, prompt, known_players=KNOWN)


def test_the_first_call_is_asked_for_without_a_word_of_the_users() -> None:
    prompt = own_request(QUESTION, day=DAY, run_id="r", league="l").prompt
    assert "Compare adding Ada Example with standing pat." in prompt
    assert "Not known: news and injuries (it broke)." in prompt
    assert "P2: José Pretend" in prompt
    for theirs in ("fluke", "overrated", "44", "Is Ada worth it?"):
        assert theirs not in prompt


def test_the_reply_gets_the_message_the_takes_and_the_first_call() -> None:
    prompt = reply_request(QUESTION, first_call(), THEIRS, day=DAY, run_id="r", league="l").prompt
    assert "U1: You said: Is Ada worth it?" in prompt
    assert "U2: You said: She is a fluke, 44 points once. Drop it." in prompt  # on one line
    assert "T1: Your take on Ada Example from January 2: overrated" in prompt
    assert "You answered U1: I'd add Ada Example." in prompt
    assert "- choice: P1, drop: P2" in prompt


def test_sorting_a_message_shows_what_is_being_discussed() -> None:
    prompt = read_request("and him?", subject="Compare X", run_id="r", league="l").prompt
    assert "Being discussed: Compare X" in prompt
    assert "\nand him?\n" in prompt


def test_a_good_call_keeps_its_words_with_the_facts_behind_them() -> None:
    call = first_call()
    assert (call.choice, call.drop) == ("P1", "P2")
    assert call.view.facts == (QUESTION.facts[0].text, QUESTION.facts[1].text)


@pytest.mark.parametrize(
    ("changes", "kind"),
    [
        ({"choice": "P2"}, "choice"),  # who may go isn't one to add
        ({"choice": None}, "choice"),
        ({"drop": None}, "drop"),
        ({"reasons": []}, "no_reason"),
        ({"view": said("Worth 32.5 a game.")}, "number"),
        ({"view": said("Better than Eve Fictional.")}, "name"),
        ({"against": said("Few games.", "F9")}, "unknown_fact"),
        ({"view": said("As you said.", "U1")}, "unknown_fact"),  # it hasn't read that yet
    ],
)
def test_a_call_that_does_not_hold_up_is_not_used(changes: dict[str, Any], kind: str) -> None:
    verdict = own(**changes)
    assert verdict.checked is None
    assert kind in verdict.problems
    assert verdict.words  # said to Claude for its second try


def test_standing_pat_drops_nobody() -> None:
    call = own(choice="stay", drop="P2").checked
    assert call is not None
    assert (call.choice, call.drop) == ("stay", None)


def test_a_reply_may_rest_on_what_the_user_said() -> None:
    checked = reply().checked
    assert checked is not None
    assert checked.case_against is not None
    assert checked.case_against.facts == ("You said: She is a fluke, 44 points once. Drop it.",)
    assert not checked.changed


def test_a_change_of_mind_has_to_say_why() -> None:
    assert reply(choice="stay", drop=None).problems == {"silent_change": 1}
    changed = reply(choice="stay", drop=None, changed_because=said("The 44.", "U2")).checked
    assert changed is not None
    assert changed.changed


def test_going_back_to_the_first_call_is_a_change_too() -> None:
    stood_pat = reply(choice="stay", drop=None, changed_because=said("The 44.", "U2")).checked
    theirs = replace(THEIRS, latest=stood_pat)
    prompt = reply_request(
        QUESTION, first_call(), theirs, day=DAY, run_id="r", league="l"
    ).prompt  # fmt: skip
    assert "Your choice as it stands: choice: stay" in prompt
    assert reply(theirs=theirs).problems == {"silent_change": 1}
    still = reply(theirs=theirs, choice="stay", drop=None).checked
    assert still is not None
    assert not still.changed


def test_a_message_that_got_no_answer_is_still_heard() -> None:
    theirs = TheirSide(message="Try again", earlier=(Exchange("He starts now", None),))
    prompt = reply_request(QUESTION, first_call(), theirs, day=DAY, run_id="r", league="l").prompt
    assert "U1: You said: He starts now" in prompt
    assert "You answered" not in prompt


def test_a_reason_to_change_without_a_change_is_left_out() -> None:
    checked = reply(changed_because=said("Nothing.")).checked
    assert checked is not None
    assert not checked.changed


def test_a_decision_needs_both_sides() -> None:
    assert reply(case_against=None).problems == {"one_sided": 1}


def test_a_take_about_nobody_in_the_question_is_not_offered() -> None:
    for player, kept in (("P2", True), ("P7", False)):
        checked = reply(take={"player": player, "text": "He is done."}).checked
        assert checked is not None
        assert (checked.take is not None) is kept
