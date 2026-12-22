"""The daily report with the AI's words (M4 B2, ADR 0052): what's added, and what never moves."""

from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from fantasy_helper.domain.drafts import Confidence
from fantasy_helper.domain.facts import FactAdds
from fantasy_helper.domain.league import LeagueFormat, Platform
from fantasy_helper.domain.recommendations import (
    Action,
    CallInputs,
    CallType,
    Claim,
    Move,
    OutcomeWindow,
    Producer,
    Recommendation,
)
from fantasy_helper.domain.reports import Card, CardKind, ReportDocument, ReportKind
from fantasy_helper.reports.ai import AiPick, AiWords, ai_report

NOW = datetime(2026, 12, 22, 11, 30, tzinfo=UTC)
TIP = datetime(2026, 12, 23, 0, 0, tzinfo=UTC)
PLAYER = uuid4()


def card(cid: str, kind: CardKind = CardKind.RECAP, **more: object) -> Card:
    return Card.model_validate({"id": cid, "kind": kind, "title": cid, "body": "As made."} | more)


def report(*cards: Card) -> ReportDocument:
    return ReportDocument(
        user_id=uuid4(), league_id=uuid4(), kind=ReportKind.DAILY, for_date=date(2026, 12, 22),
        generated_at=NOW, cards=cards, engine_only=True,
    )  # fmt: skip


def call(add: UUID, drop: UUID, gain: float, word: str) -> Recommendation:
    claim = Claim(text="x", moves=(Move(action=Action.ADD, player_id=add),
                                   Move(action=Action.DROP, player_id=drop)))  # fmt: skip
    return Recommendation(
        created_at=NOW, league_id=uuid4(), user_id=uuid4(), platform=Platform.ESPN,
        format=LeagueFormat.POINTS, call_type=CallType.STREAM, claim=claim, expected_value=gain,
        confidence=0.7, baseline_call=Claim(text="No move"),
        inputs=CallInputs(projection_snapshot_ids=(), settings_version=1),
        producer=Producer(agent_setup="baseline", models=("m",), prompt_version="p", trace_id="t"),
        outcome_window=OutcomeWindow(start=TIP, end=TIP.replace(day=28)), first_tip_utc=TIP,
        detail={"move": {"games_added": 2}, "confidence_word": word},
    )  # fmt: skip


def pick(gain: float = 9.5, logged: float = 9.5, word: str = "high") -> AiPick:
    return AiPick(
        call=call(uuid4(), uuid4(), logged, word), add_name="Dee Imaginary",
        drop_name="Ben Placeholder", gain=gain, games_added=2, text="He plays often.",
        challenge="He may sit.", confidence=Confidence.HIGH,
    )  # fmt: skip


def test_a_lock_in_report_keeps_every_card_and_adds_words_only() -> None:
    lock = card(f"lock-{PLAYER}", CardKind.LOCK_OR_PASS, title="Lock Ada: 48.0",
                items=("a",), reason="r", recommendation_id=uuid4())  # fmt: skip
    other = card(f"lock-{uuid4()}", CardKind.LOCK_OR_PASS)
    engine = report(
        lock, other, card("lock-in-recap"), card("head-to-head", CardKind.HEAD_TO_HEAD),
        card("daily-matchup", CardKind.MATCHUP), card("daily-my-team"),
    )  # fmt: skip
    out = ai_report(engine, AiWords("Short.", recap="Quiet.", locks={PLAYER: "Strong."}), None)
    assert [c.id for c in out.cards] == [
        "ai-summary", lock.id, other.id, "lock-in-recap", "head-to-head", "ai-recap",
        "daily-matchup", "daily-my-team",
    ]  # fmt: skip
    assert out.cards[1] == lock.model_copy(update={"body": "As made. Claude: Strong."})
    assert out.cards[2] == other
    assert not out.engine_only
    assert out.id == engine.id


def test_a_pick_shows_the_logged_numbers_even_when_a_rerun_wrote_new_words() -> None:
    engine = report(card("daily-my-team"))
    out = ai_report(
        engine, AiWords("S.", picks=(pick(9.5, 8.0, "low"),)), FactAdds(allowed=4, left=1)
    )
    shown = out.cards[1]
    assert shown.body == "AI pick. 1 of 4 adds left this week. He plays often."
    assert shown.items == (
        "+8.0 expected points this week",
        "2 more games in a starting slot",
        "Logged earlier today, and graded on the numbers here",
    )
    assert shown.reason == "The case against: He may sit. Confidence: low."


def test_the_engines_other_moves_are_listed_only_when_the_ai_left_some_out() -> None:
    kept = pick()
    claim = kept.call.claim.moves
    same = {"add": str(claim[0].player_id), "drop": str(claim[1].player_id)}
    first = card("daily-move-0", CardKind.MOVE, data=same)
    second = card("daily-move-1", CardKind.MOVE, title="Add X, drop Y",
                  items=("+5.0 expected points this week",),
                  data={"add": "x", "drop": "y"})  # fmt: skip
    words = AiWords("S.", picks=(kept,))
    assert "engine-plan" not in [c.id for c in ai_report(report(first), words, None).cards]
    left = ai_report(report(first, second), words, None).cards[2]
    assert left.title == "The engine also had one more move"
    assert left.body.startswith("Engine plan. ")
    assert left.items == ("Add X, drop Y: +5.0 expected points this week",)


def test_long_words_are_shortened_never_a_failed_report() -> None:
    out = ai_report(report(), AiWords("a" * 1500), None)
    assert len(out.cards[0].body) == 1000
