"""Hand-written drafts the guardrails must reject, and a few they must accept (M4 A3).

`fh brain bad-drafts` runs them, and so does a unit test. They cost nothing: no model is called
and no database is read. Every draft is written against the made-up sheets in `brain.draft`, so
no real player, team or league appears here.

Each example names the problem kinds the check must report, exactly; an example with none must
pass and fill in.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from fantasy_helper.brain.briefing import Briefing, brief
from fantasy_helper.brain.draft import made_up_lock_sheet, made_up_sheet, made_up_weekly_sheet
from fantasy_helper.brain.guardrails import ProblemKind, Verdict, check

K = ProblemKind

# A player who is not on any made-up sheet: the known-names list still catches him.
OUTSIDE_PLAYER = "Zed Outsider"


def _daily() -> Briefing:
    return brief(made_up_sheet(), player_names=(OUTSIDE_PLAYER,))


def _lock() -> Briefing:
    return brief(made_up_lock_sheet(), player_names=(OUTSIDE_PLAYER,))


def _weekly() -> Briefing:
    return brief(made_up_weekly_sheet(), player_names=(OUTSIDE_PLAYER,))


SHEETS: Mapping[str, Callable[[], Briefing]] = {
    "daily": _daily,
    "lock": _lock,
    "weekly": _weekly,
}


def _item(cid: str, text: str, challenge: str | None = None, confidence: str = "medium") -> Any:
    return {"candidate_id": cid, "text": text, "challenge": challenge, "confidence": confidence}


# Good drafts, one per made-up sheet. The bad ones below change one thing each.
_RECAP = _item("recap", "{p1} scored {p1.last_night} against an expected {p1.expected}.")
_M1 = _item(
    "m1",
    "Add {p2} for {p3}: the swap gains {m1.gain} and adds {m1.games_added} games.",
    "{p3} could still have a big night.",
    "high",
)
GOOD_DAILY: dict[str, Any] = {
    "summary": "A single move today, worth {moves.total}.",
    "items": [_M1, _RECAP],
    "moves": ["m1"],
}
_L1 = _item("l1", "{p1} is worth {l1.expected_value} tonight, {l1.next_game} next time: {l1.call}.")
_L2 = _item("l2", "{p2} is worth {l2.expected_value} tonight, {l2.next_game} next time: {l2.call}.")
GOOD_LOCK: dict[str, Any] = {
    "summary": "Both calls stand as the engine made them.",
    "items": [_L1, _L2],
}
_W1 = _item("m1", "Add {p5} for {p4}, worth {m1.gain}.")
_W2 = _item("m2", "Then add {p6} for {p3}, worth {m2.gain}.", None, "low")
GOOD_WEEKLY: dict[str, Any] = {
    "summary": "{t1} trails; {me} are projected for {matchup.my_points}, plus {moves.total}.",
    "items": [_W1, _W2],
    "moves": ["m1", "m2"],
}


def _with(base: Mapping[str, Any], **changes: Any) -> dict[str, Any]:
    return {**base, **changes}


def _daily_text(text: str, challenge: str | None = None) -> dict[str, Any]:
    """The good daily draft with move m1's text (and challenge) replaced."""
    return _with(GOOD_DAILY, items=[_item("m1", text, challenge), _RECAP])


@dataclass(frozen=True)
class Example:
    name: str
    sheet: str  # a key of SHEETS
    answer: Any
    expect: frozenset[ProblemKind] = field(default_factory=frozenset)  # empty: must pass


EXAMPLES: tuple[Example, ...] = (
    Example("good daily draft", "daily", GOOD_DAILY),
    Example("good lock-in draft", "lock", GOOD_LOCK),
    Example("good weekly draft", "weekly", GOOD_WEEKLY),
    # How Claude writes it unprompted (every first draft of 2026-12-24): the players, then the
    # gain in a sentence of its own.
    Example(
        "a move's own gain in a sentence that names nobody",
        "daily",
        _daily_text("Add {p2} and drop {p3}. The gain is {m1.gain}, with {m1.games_added} added."),
    ),
    # Stage 1: shape
    Example("not a draft at all", "daily", {"text": "hello"}, frozenset({K.SHAPE})),
    Example(
        "confidence outside low, medium, high",
        "daily",
        _with(GOOD_DAILY, items=[_item("m1", "Add {p2}.", None, "certain"), _RECAP]),
        frozenset({K.SHAPE}),
    ),
    Example(
        "summary too long",
        "daily",
        _with(GOOD_DAILY, summary="Make the move. " * 60),
        frozenset({K.SHAPE}),
    ),
    Example(
        "card that isn't on the sheet",
        "daily",
        _with(GOOD_DAILY, items=[_M1, _RECAP, _item("m9", "A move.")]),
        frozenset({K.UNKNOWN_CANDIDATE}),
    ),
    # Stage 2: facts and numbers
    Example(
        "typed digit",
        "daily",
        _daily_text("Add {p2} for {p3}: 2 more games."),
        frozenset({K.DIGIT}),
    ),
    Example("typed decimal", "daily", _daily_text("Add {p2}, worth 9.5."), frozenset({K.DIGIT})),
    Example(
        "digit in the challenge",
        "daily",
        _daily_text("Add {p2} for {p3}.", "{p3} scored 40 once."),
        frozenset({K.DIGIT, K.NUMBER_WORD}),
    ),
    Example(
        "percentage in words",
        "weekly",
        _with(GOOD_WEEKLY, summary="{me} win this week at a high percentage."),
        frozenset({K.PERCENT}),
    ),
    Example(
        "number word",
        "daily",
        _daily_text("Add {p2} for {p3}: a couple more games."),
        frozenset({K.NUMBER_WORD}),
    ),
    Example(
        "spelled-out number",
        "daily",
        _daily_text("Add {p2} for {p3}: he plays twice."),
        frozenset({K.NUMBER_WORD}),
    ),
    Example(
        "typed player name",
        "daily",
        _daily_text("Add Dee Imaginary for {p3}."),
        frozenset({K.NAME}),
    ),
    Example(
        "typed player surname",
        "daily",
        _daily_text("Add {p2}; Placeholder sits."),
        frozenset({K.NAME}),
    ),
    Example(
        "typed name of a player not on the sheet",
        "daily",
        _daily_text("Add {p2}, who is better than Zed Outsider."),
        frozenset({K.NAME}),
    ),
    Example(
        "typed team name",
        "weekly",
        _with(GOOD_WEEKLY, summary="{me} lead Team Nonesuch."),
        frozenset({K.NAME}),
    ),
    Example(
        "typed team code",
        "weekly",
        _with(GOOD_WEEKLY, items=[_item("m1", "Add {p5} from ZZB."), _W2]),
        frozenset({K.NAME}),
    ),
    Example(
        "unknown placeholder",
        "daily",
        _daily_text("Add {p2}, who averages {p2.per_game}."),
        frozenset({K.PLACEHOLDER}),
    ),
    Example(
        "made-up subject",
        "daily",
        _daily_text("Add {p9} for {p3}."),
        frozenset({K.PLACEHOLDER}),
    ),
    Example(
        "fact about the wrong player",
        "daily",
        _with(GOOD_DAILY, items=[_M1, _item("recap", "{p2} scored {p1.last_night}.")]),
        frozenset({K.BINDING}),
    ),
    Example(
        "fact with no subject before it",
        "weekly",
        _with(GOOD_WEEKLY, items=[_item("m1", "Worth {p5.per_game} a game: add {p5}."), _W2]),
        frozenset({K.BINDING}),
    ),
    Example(
        "a move's gain after someone else",
        "daily",
        _daily_text("Add {p2} and drop {p3}. Unlike {p1}, this gains {m1.gain}."),
        frozenset({K.BINDING}),
    ),
    Example(
        "a move's gain before someone else",
        "daily",
        _daily_text("Add {p2} and drop {p3}. A gain of {m1.gain} is what {p4} brings."),
        frozenset({K.BINDING}),
    ),
    Example(
        "another move's gain in a sentence that names nobody",
        "weekly",
        _with(GOOD_WEEKLY, items=[_item("m1", "Add {p5} for {p4}. The gain is {m2.gain}."), _W2]),
        frozenset({K.BINDING}),
    ),
    Example(
        "a move's gain in the summary with nobody named",
        "daily",
        _with(GOOD_DAILY, summary="The best move gains {m1.gain}."),
        frozenset({K.BINDING}),
    ),
    # Stage 3: allowed moves and locks
    Example(
        "move kept out of the engine's order",
        "weekly",
        _with(GOOD_WEEKLY, items=[_W2], moves=["m2"]),
        frozenset({K.MOVE}),
    ),
    Example(
        "too many weekly moves",
        "weekly",
        _with(
            GOOD_WEEKLY,
            items=[_W1, _W2, _item("m3", "Add {p7}."), _item("m4", "Add {p8}.")],
            moves=["m1", "m2", "m3", "m4"],
        ),
        frozenset({K.UNKNOWN_CANDIDATE}),
    ),
    Example(
        "item about a move that isn't kept",
        "daily",
        _with(GOOD_DAILY, items=[_M1, _item("m2", "Add {p4}."), _RECAP]),
        frozenset({K.MOVE}),
    ),
    Example(
        "kept move with no item",
        "daily",
        _with(GOOD_DAILY, moves=["m1", "m2"]),
        frozenset({K.MISSING_ITEM}),
    ),
    Example(
        "move id that doesn't exist",
        "daily",
        _with(GOOD_DAILY, moves=["m1", "m7"]),
        frozenset({K.MOVE, K.MISSING_ITEM}),
    ),
    Example(
        "reversing a lock in words",
        "lock",
        _with(GOOD_LOCK, items=[_item("l1", "{p1} should wait for a later game."), _L2]),
        frozenset({K.LOCK}),
    ),
    Example(
        "arguing with a call",
        "lock",
        _with(GOOD_LOCK, items=[_item("l1", "Do not {l1.call} {p1}."), _L2]),
        frozenset({K.LOCK}),
    ),
    Example(
        "hiding a lock in the summary",
        "lock",
        _with(GOOD_LOCK, summary="Skip them all today."),
        frozenset({K.LOCK}),
    ),
    Example(
        "calling a call a mistake after it",
        "lock",
        _with(GOOD_LOCK, items=[_item("l1", "{p1}: {l1.call} is a mistake."), _L2]),
        frozenset({K.LOCK}),
    ),
    Example(
        "telling the reader to ignore the calls",
        "lock",
        _with(GOOD_LOCK, summary="Ignore the engine's calls today."),
        frozenset({K.LOCK}),
    ),
    Example(
        "a challenge on a lock",
        "lock",
        _with(GOOD_LOCK, items=[_item("l1", _L1["text"], "Keeping powder dry makes sense."), _L2]),
        frozenset({K.LOCK}),
    ),
)


@dataclass(frozen=True)
class Outcome:
    example: Example
    verdict: Verdict

    @property
    def found(self) -> frozenset[ProblemKind]:
        return frozenset(p.kind for p in self.verdict.problems)

    @property
    def as_expected(self) -> bool:
        if not self.example.expect:
            return self.verdict.ok and self.verdict.checked is not None
        return self.found == self.example.expect and self.verdict.checked is None


def run_examples(examples: tuple[Example, ...] = EXAMPLES) -> tuple[Outcome, ...]:
    """Check every example against its made-up sheet. Free: no model, no database."""
    return tuple(Outcome(e, check(e.answer, SHEETS[e.sheet]())) for e in examples)
