"""Logging the AI's calls (M4 A6, ADR 0046): each move the AI keeps gets its own registry row,
beside the engine's, through `log_call`, so it is logged once, before tip-off, and never edited.

Every number comes from code: the expected value is the step gain the daily sheet stores for
the AI's order, and the confidence is the fixed number for the AI's word. The baseline is the
engine's own move at the same rank, or no move when the engine made fewer.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy.orm import Session

from fantasy_helper.domain.brain_attempts import CONFIDENCE_VALUES
from fantasy_helper.domain.drafts import ReportDraft
from fantasy_helper.domain.facts import DailyFactSheet, FactMove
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
    ai_key,
    stream_key,
)
from fantasy_helper.registry.calls import log_call
from fantasy_helper.storage.repositories import recommendations

ENGINE_SETUP = "engine"  # the engine's own producer name: never an AI setup's


@dataclass(frozen=True)
class AiSource:
    """Which attempt wrote the draft, and with what."""

    attempt_id: UUID
    trace_id: UUID
    setup: str
    model: str
    prompt_version: str


@dataclass(frozen=True)
class CallOwner:
    user_id: UUID
    platform: Platform
    format: LeagueFormat


def _baseline(engine_move: FactMove | None) -> Claim:
    if engine_move is None:
        return Claim(text="No move")
    return Claim(
        text=f"The engine's move: add {engine_move.add_name}, drop {engine_move.drop_name}",
        moves=(
            Move(action=Action.ADD, player_id=engine_move.add),
            Move(action=Action.DROP, player_id=engine_move.drop),
        ),
    )


def log_ai_moves(
    session: Session,
    *,
    sheet: DailyFactSheet,
    draft: ReportDraft,
    source: AiSource,
    owner: CallOwner,
    window: OutcomeWindow,
    calendar_week: int,
    now: datetime,
    lineups: Mapping[str, JsonValue] | None = None,
) -> list[Recommendation]:
    """One call per move the AI kept, in its order, as the registry holds them: a row already
    logged under the same key comes back with its own values, never this draft's.

    `calendar_week` is the weekly sheet's, so the key holds the engine's own key for the move.

    At or after tip-off nothing new is logged, whether the draft is new or reused: a move whose
    row already exists comes back as saved, and any other is left out. `lineups`, by move id,
    is saved as `detail.lineups` when the caller has worked them out (the AI's choice under
    `engine`, the engine's move at the same rank under `baseline`)."""
    if source.setup == ENGINE_SETUP:
        raise ValueError(f"an AI setup can't be called {ENGINE_SETUP!r}")
    if not draft.moves:
        return []
    if sheet.first_tip_utc is None:
        raise ValueError("a sheet with moves has a first tip-off")
    gains = sheet.step_gains(draft.moves)  # raises for a choice the sheet can't price
    by_id = {m.id: m for m in sheet.moves}
    words = {item.candidate_id: item.confidence for item in draft.items}
    before_tip = now < sheet.first_tip_utc
    out: list[Recommendation] = []
    for rank, (move_id, gain) in enumerate(zip(draft.moves, gains, strict=True), start=1):
        move = by_id[move_id]
        engine_key = stream_key(calendar_week, move.add, move.drop)
        key = ai_key(source.setup, sheet.for_date, engine_key)
        if not before_tip:
            saved = recommendations.by_key(session, sheet.league_id, key)
            if saved is not None:
                out.append(recommendations.to_domain(saved))
            continue
        if move_id not in words:
            raise ValueError(f"the draft keeps move {move_id!r} without explaining it")
        engine_row = recommendations.by_key(session, sheet.league_id, engine_key)
        engine_move = sheet.engine_plan[rank - 1] if rank <= len(sheet.engine_plan) else None
        detail: dict[str, JsonValue] = {
            "week": sheet.week,
            "ai_rank": rank,
            "attempt_id": str(source.attempt_id),
            "engine_call_id": str(engine_row.id) if engine_row is not None else None,
            "move": move.model_dump(mode="json"),
            "confidence_word": words[move_id].value,
        }
        if lineups is not None and move_id in lineups:
            detail["lineups"] = lineups[move_id]
        rec = Recommendation(
            created_at=now,
            league_id=sheet.league_id,
            user_id=owner.user_id,
            platform=owner.platform,
            format=owner.format,
            call_type=CallType.STREAM,
            claim=Claim(
                text=f"Add {move.add_name}, drop {move.drop_name}",
                moves=(
                    Move(action=Action.ADD, player_id=move.add),
                    Move(action=Action.DROP, player_id=move.drop),
                ),
            ),
            expected_value=gain,
            confidence=CONFIDENCE_VALUES[words[move_id]],
            baseline_call=_baseline(engine_move),
            inputs=CallInputs(
                projection_snapshot_ids=sheet.projection_snapshot_ids,
                settings_version=sheet.settings_version,
                fact_sheet_id=sheet.id,
            ),
            producer=Producer(
                agent_setup=source.setup,
                models=(source.model,),
                prompt_version=source.prompt_version,
                trace_id=str(source.trace_id),
            ),
            outcome_window=window,
            first_tip_utc=sheet.first_tip_utc,
            detail=detail,
        )
        logged, _ = log_call(session, rec, key, now=now)
        out.append(logged)
    return out
