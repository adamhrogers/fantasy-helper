"""The engine's streaming calls, as both the daily report and the weekly overview log them (M4 B1).

One move becomes one `CallType.STREAM` recommendation under `stream_key(week, add, drop)`, with
its claim, the simple baseline (add the free agent with the best projection per game), how often
it comes out ahead, and the three lineups it will be graded against (`detail.lineups`: no move,
the engine's plan, the baseline; ADR 0041). The daily run logs first each morning, so its row is
usually the one the weekly run finds: both build the call here, from the same sorted copy of the
week (`stream_setup.by_player_id`), so the two never disagree on a tie (ADR 0048).

Kept apart from `pipeline.weekly` and `pipeline.daily` so neither imports the other.
"""

import math
from collections.abc import Sequence
from datetime import datetime, time, timedelta
from typing import Any

from pydantic import JsonValue

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.facts import FactMove
from fantasy_helper.domain.recommendations import (
    Action,
    CallInputs,
    CallType,
    Claim,
    Move,
    OutcomeWindow,
    Recommendation,
    stream_key,
)
from fantasy_helper.domain.users import User
from fantasy_helper.engine.baselines import top_projected_free_agent
from fantasy_helper.engine.distributions import normal_cdf
from fantasy_helper.engine.stream_lineups import Lineup, MoveLineups, move_lineups
from fantasy_helper.engine.streaming import StreamMove
from fantasy_helper.facts.weekly import WeeklySheet
from fantasy_helper.pipeline.lock_calls import ENGINE_PRODUCER


def fact_moves(ws: WeeklySheet, moves: Sequence[StreamMove]) -> tuple[FactMove, ...]:
    """The plan as the FactSheet and the calls hold it: names looked up, gains to one decimal."""
    names = {p.player_id: p.name for p in (*ws.mine.players, *ws.free_agents)}
    return tuple(
        FactMove(
            add=m.add,
            add_name=names.get(m.add, "?"),
            drop=m.drop,
            drop_name=names.get(m.drop, "?"),
            gain=round(m.gain, 1),
            games_added=m.games_added,
        )
        for m in moves
    )


def call_base(ws: WeeklySheet, user: User, now: datetime) -> dict[str, Any]:
    """What every engine call about this week shares: graded from the week's first game left to
    the morning after it ends. Needs `ws.first_tip_utc` (the caller checks it is ahead)."""
    window = week_window(ws)
    return {
        "created_at": now,
        "league_id": ws.league.id,
        "user_id": user.id,
        "platform": ws.league.platform,
        "format": ws.rules.format,
        "inputs": CallInputs(
            projection_snapshot_ids=ws.projection_snapshot_ids,
            settings_version=ws.settings_version,
        ),
        "producer": ENGINE_PRODUCER,
        "outcome_window": window,
        "first_tip_utc": window.start,
    }


def week_window(ws: WeeklySheet) -> OutcomeWindow:
    """When a call about this week is graded: from its first game left to the morning after."""
    if ws.first_tip_utc is None:
        raise ValueError("no game is left this week: there is nothing to log a call before")
    week_over = datetime.combine(ws.week_end + timedelta(days=1), time(8), NBA_TIMEZONE)
    return OutcomeWindow(start=ws.first_tip_utc, end=week_over)


def stream_calls(
    ws: WeeklySheet, moves: Sequence[FactMove], *, user: User, now: datetime
) -> list[tuple[str, Recommendation]]:
    """One call per move of the engine's plan, in its order, each with its dedupe key. `ws` is the
    sorted copy the plan came from, so the lineups break ties the same way the plan did."""
    if not moves:
        return []
    base = call_base(ws, user, now)
    baseline_add = top_projected_free_agent([fa.week for fa in ws.free_agents])
    fa_by_id = {fa.player_id: fa for fa in ws.free_agents}
    lineups = move_lineups(
        [p.week for p in ws.mine.active],
        [fa.week for fa in ws.free_agents],
        ws.rules.roster_slots,
        [(m.add, m.drop) for m in moves],
        baseline_add=baseline_add,
    )
    calls: list[tuple[str, Recommendation]] = []
    for move, move_lines in zip(moves, lineups, strict=True):
        added = fa_by_id.get(move.add)
        sd = math.sqrt(sum(d.variance for _, d in added.week.games)) if added else 0.0
        confidence = normal_cdf(move.gain / sd) if sd > 0 else 1.0
        claim = Claim(
            text=f"Add {move.add_name}, drop {move.drop_name}: +{move.gain:.1f} expected points "
            f"this week ({move.games_added} more games started)",
            moves=(
                Move(action=Action.ADD, player_id=move.add),
                Move(action=Action.DROP, player_id=move.drop),
            ),
        )
        baseline = Claim(
            text="Add the free agent with the best projection per game",
            moves=(
                (
                    Move(action=Action.ADD, player_id=baseline_add),
                    Move(action=Action.DROP, player_id=move.drop),
                )
                if baseline_add
                else ()
            ),
        )
        calls.append(
            (
                stream_key(ws.calendar_week, move.add, move.drop),
                Recommendation.model_validate(
                    base
                    | {
                        "call_type": CallType.STREAM,
                        "claim": claim,
                        "expected_value": move.gain,
                        "confidence": round(confidence, 3),
                        "baseline_call": baseline,
                        "detail": move.model_dump(mode="json")
                        | {"week": ws.week, "lineups": lineups_json(move_lines)},
                    }
                ),
            )
        )
    return calls


def lineups_json(lines: MoveLineups) -> dict[str, JsonValue]:
    """A call's lineups as `detail.lineups` saves them, for the grader (ADR 0041)."""

    def one(lineup: Lineup | None) -> JsonValue:
        if lineup is None:
            return None
        return {
            str(pid): [d.isoformat() for d in sorted(days)]
            for pid, days in sorted(lineup.items(), key=lambda kv: str(kv[0]))
        }

    return {
        "no_move": one(lines.no_move),
        "engine": one(lines.engine),
        "baseline": one(lines.baseline),
    }
