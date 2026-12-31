"""Logging what Carter calls in the chat (ADR 0071): an add, or standing pat on one, before the
next tip and never edited. Carter's first call gets a row, and a change of mind gets another
beside it. The baseline is what the numbers alone would do with the same players.

Every number comes from code: the expected value is the rest of season gain a game of the player
coming in over the one going, and the confidence is the fixed number for Carter's word.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy.orm import Session

from fantasy_helper.domain.brain_attempts import CONFIDENCE_VALUES
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.chat import STAND_PAT, ChatKind, ChatPlayer, ChatQuestion
from fantasy_helper.domain.drafts import Confidence
from fantasy_helper.domain.recommendations import (
    Action,
    CallInputs,
    CallType,
    Claim,
    Move,
    OutcomeWindow,
    Producer,
    Recommendation,
    ai_key,
)
from fantasy_helper.registry.ai_calls import AiSource, CallOwner
from fantasy_helper.registry.calls import log_call

GRADED = frozenset({ChatKind.ADD, ChatKind.WHO_TO_ADD})
DAYS = 7
Stage = Literal["first", "changed"]


@dataclass(frozen=True)
class CallBasis:
    """What the call was made on."""

    owner: CallOwner
    settings_version: int
    projection_snapshot_ids: tuple[UUID, ...]
    first_tip_utc: datetime | None  # the next game of anyone on offer


def worth_logging(question: ChatQuestion, basis: CallBasis, now: datetime) -> str | None:
    """Why a call on this question can't be graded, or None when it can."""
    if question.kind not in GRADED or not question.choices:
        return "not an add"
    if not question.drops:
        return "nobody to drop is known, so the gain can't be worked out"
    compared = [p for p in question.players if p.id in {*question.choices, *question.drops}]
    if any(p.expected is None for p in compared):
        return "a player's rest of season number isn't known"
    if basis.first_tip_utc is None or now >= basis.first_tip_utc:
        return "no game in the next seven days"
    return None


def numbers_choice(question: ChatQuestion) -> tuple[ChatPlayer | None, ChatPlayer | None]:
    """The best add for the least drop, when that gains anything; otherwise nobody."""
    coming = [p for p in question.players if p.id in question.choices]
    going = [p for p in question.players if p.id in question.drops]
    best = max(coming, key=lambda p: (p.expected or 0, p.id))
    least = min(going, key=lambda p: (p.expected or 0, p.id))
    return (best, least) if gain(best, least) > 0 else (None, None)


def gain(add: ChatPlayer | None, drop: ChatPlayer | None) -> float:
    """What the swap is worth a game from here on. Standing pat is worth nothing."""
    if add is None or drop is None:
        return 0.0
    return (add.expected or 0) - (drop.expected or 0)


def log_chat_call(
    session: Session,
    *,
    league_id: UUID,
    topic_id: UUID,
    turn_id: UUID,
    stage: Stage,
    day: date,
    question: ChatQuestion,
    choice: str,
    drop: str | None,
    confidence: Confidence,
    basis: CallBasis,
    source: AiSource,
    now: datetime,
) -> Recommendation:
    """The call as the registry holds it. Only for a question `worth_logging`."""
    if basis.first_tip_utc is None:
        raise ValueError("a call needs a game to come before")
    add, going = question.player(choice), question.player(drop)
    numbers_add, numbers_drop = numbers_choice(question)
    over = datetime.combine(day + timedelta(days=DAYS), time(8), NBA_TIMEZONE).astimezone(UTC)
    detail: dict[str, JsonValue] = {
        "kind": question.kind.value,
        "stage": stage,
        "topic_id": str(topic_id),
        "turn_id": str(turn_id),
        "attempt_id": str(source.attempt_id),
        "confidence_word": confidence.value,
        "points": question.points,
        "stood_pat": choice == STAND_PAT,
        "offered": [_offered(p) for p in question.players if p.id in question.choices],
        "drops": [_offered(p) for p in question.players if p.id in question.drops],
    }
    rec = Recommendation(
        created_at=now,
        league_id=league_id,
        user_id=basis.owner.user_id,
        platform=basis.owner.platform,
        format=basis.owner.format,
        call_type=CallType.ADD_DROP,
        claim=_claim("Carter", add, going),
        expected_value=round(gain(add, going), 2),
        confidence=CONFIDENCE_VALUES[confidence],
        baseline_call=_claim("The numbers", numbers_add, numbers_drop),
        inputs=CallInputs(
            projection_snapshot_ids=basis.projection_snapshot_ids,
            settings_version=basis.settings_version,
        ),
        producer=Producer(
            agent_setup=source.setup,
            models=(source.model,),
            prompt_version=source.prompt_version,
            trace_id=str(source.trace_id),
        ),
        outcome_window=OutcomeWindow(start=basis.first_tip_utc, end=over),
        first_tip_utc=basis.first_tip_utc,
        detail=detail,
    )
    key = ai_key(source.setup, day, f"{turn_id}:{stage}")
    return log_call(session, rec, key, now=now)[0]


def _claim(who: str, add: ChatPlayer | None, drop: ChatPlayer | None) -> Claim:
    if add is None:
        return Claim(text=f"{who}: stand pat")
    moves = [Move(action=Action.ADD, player_id=add.player_id)]
    text = f"{who}: add {add.name}"
    if drop is not None:
        moves.append(Move(action=Action.DROP, player_id=drop.player_id))
        text += f", drop {drop.name}"
    return Claim(text=text, moves=tuple(moves))


def _offered(player: ChatPlayer) -> dict[str, JsonValue]:
    return {
        "player_id": str(player.player_id),
        "name": player.name,
        "expected": player.expected,
    }
