"""The engine's rest of season adds, as the daily run logs them (ADR 0061).

One move is one `CallType.ADD_DROP` recommendation under `season_add_key(day, add, drop)`. The
baseline is what sorting the free agents by season average gives: the best average, for the same
drop. Nothing scores these calls yet: the players and dates they need are all in the row.
"""

from datetime import UTC, datetime, time, timedelta

from pydantic import JsonValue

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.recommendations import (
    Action,
    CallInputs,
    CallType,
    Claim,
    Move,
    OutcomeWindow,
    Recommendation,
    season_add_key,
)
from fantasy_helper.domain.users import User
from fantasy_helper.engine.season_value import SeasonAdd, season_adds
from fantasy_helper.facts.season import LAST_SHOWN, SeasonPlayer, SeasonSheet
from fantasy_helper.facts.weekly import WeeklySheet
from fantasy_helper.pipeline.lock_calls import ENGINE_PRODUCER

MIN_CATEGORY_CHANGE = 0.1  # a category's change a game, in its own spreads, worth naming


def season_calls(
    ws: WeeklySheet, sheet: SeasonSheet, *, user: User, now: datetime
) -> list[tuple[str, Recommendation]]:
    """Each move worth logging, best first, with its dedupe key. Needs `ws.first_tip_utc` (the
    caller checks it is ahead)."""
    if ws.first_tip_utc is None:
        raise ValueError("no game is left this week: there is nothing to log a call before")
    moves = season_adds(
        [p.outlook for p in sheet.mine],
        [p.outlook for p in sheet.free_agents],
        ws.rules.roster_slots,
        droppable=sheet.droppable,
        spread=sheet.spread,
    )
    by_id = {p.outlook.player_id: p for p in (*sheet.mine, *sheet.free_agents)}
    top = max(
        sheet.free_agents, key=lambda p: (p.average, p.outlook.player_id), default=None
    )  # fmt: skip
    last_day = sheet.last_tip_utc.astimezone(NBA_TIMEZONE).date()
    over = datetime.combine(last_day + timedelta(days=1), time(8), NBA_TIMEZONE).astimezone(UTC)
    calls = []
    for move in moves:
        add, drop = by_id[move.add.player_id], by_id[move.drop.player_id]
        worth = f"about +{move.gain:.1f} points a game" if sheet.points else _in_words(move)
        rec = Recommendation(
            created_at=now,
            league_id=ws.league.id,
            user_id=user.id,
            platform=ws.league.platform,
            format=ws.rules.format,
            call_type=CallType.ADD_DROP,
            claim=Claim(
                text=f"Add {add.name}, drop {drop.name} for the rest of the season: {worth}",
                moves=(_move(Action.ADD, add), _move(Action.DROP, drop)),
            ),
            expected_value=round(move.gain, 2),
            confidence=round(move.ahead, 3),
            baseline_call=Claim(
                text="Add the free agent with the best season average",
                moves=() if top is None else (_move(Action.ADD, top), _move(Action.DROP, drop)),
            ),
            inputs=CallInputs(
                projection_snapshot_ids=(sheet.projection_snapshot_id,),
                settings_version=ws.settings_version,
            ),
            producer=ENGINE_PRODUCER,
            outcome_window=OutcomeWindow(start=ws.first_tip_utc, end=over),
            first_tip_utc=ws.first_tip_utc,
            detail=_detail(sheet, move, add, drop) | {"week": ws.week},
        )
        key = season_add_key(sheet.day, move.add.player_id, move.drop.player_id)
        calls.append((key, rec))
    return calls


def _move(action: Action, player: SeasonPlayer) -> Move:
    return Move(action=action, player_id=player.outlook.player_id)


def _changes(move: SeasonAdd) -> tuple[list[str], list[str]]:
    """The categories the move helps and costs, the biggest change first."""
    change = {k: v - move.drop.parts.get(k, 0.0) for k, v in move.add.parts.items()}
    ranked = sorted(change, key=lambda k: (-abs(change[k]), k))
    return (
        [k for k in ranked if change[k] >= MIN_CATEGORY_CHANGE],
        [k for k in ranked if change[k] <= -MIN_CATEGORY_CHANGE],
    )


def _in_words(move: SeasonAdd) -> str:
    helps, costs = _changes(move)
    text = f"helps {', '.join(helps)}" if helps else "a little better all round"
    return f"{text}, costs {', '.join(costs)}" if costs else text


def _detail(
    sheet: SeasonSheet, move: SeasonAdd, add: SeasonPlayer, drop: SeasonPlayer
) -> dict[str, JsonValue]:
    helps, costs = ([], []) if sheet.points else _changes(move)
    return {
        "add": str(move.add.player_id),
        "add_name": add.name,
        "drop": str(move.drop.player_id),
        "drop_name": drop.name,
        "points": sheet.points,
        "gain": round(move.gain, 2),
        "add_value": round(move.add.value, 2),
        "drop_value": round(move.drop.value, 2),
        "add_average": round(add.average, 2),
        "drop_average": round(drop.average, 2),
        "add_last": [round(g, 1) for g in add.games[-LAST_SHOWN:]],
        "helps": [*helps],
        "costs": [*costs],
        "spread": round(sheet.spread, 2),
    }
