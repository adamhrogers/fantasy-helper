"""The daily FactSheet (M4 A5, ADR 0042): one league's facts for one report date, saved for the
writer. No model call.

It holds last night's recap (the same choices and rounding as the recap cards), the lock-or-pass
calls as logged, and today's streaming moves: up to six scored moves and the week's total for
every set of them the adds left allow, so any choice the writer makes can be priced exactly
(`DailyFactSheet.step_gains`).

Everything is put in a fixed order, player id breaking ties, and nothing that changes between
reruns (build times, new ids) is hashed: the same facts give the same hash, so an unchanged rerun
reuses its saved row. Kept apart from `pipeline.daily`, which imports this module.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from uuid import UUID

from pydantic import JsonValue

from fantasy_helper.domain.facts import (
    DailyFactSheet,
    FactAdds,
    FactCategoryStanding,
    FactLockChoice,
    FactMove,
    FactMovePlayer,
    FactMovePlayerGame,
    FactMoveSet,
    FactRecap,
    FactRecapMatchup,
    FactRecapPickup,
    FactRecapPlayer,
    FactRecapSide,
    FactScoredMove,
    FactTotalsDifference,
    FactUpcomingGame,
    MoveStatus,
)
from fantasy_helper.domain.league import NON_STARTING_SLOTS, League, LeagueRules, LineupMode
from fantasy_helper.domain.recommendations import Recommendation
from fantasy_helper.engine.recap import (
    SURPRISE_Z,
    Performance,
    category_standing,
    expected_but_sat,
    pickups_that_did_well,
    standouts,
    surprises,
)
from fantasy_helper.engine.stream_sets import score_moves
from fantasy_helper.engine.streaming import MIN_GAIN
from fantasy_helper.facts.daily import DailySheet, MatchupDay, MatchupMode, Side
from fantasy_helper.facts.lock_in import LockInSheet
from fantasy_helper.facts.weekly import WeeklySheet, WeekPlayer
from fantasy_helper.pipeline.ingest import PLATFORM_NAMES
from fantasy_helper.pipeline.stream_setup import stream_setup
from fantasy_helper.reports.recap import (
    PICKUPS_SHOWN,
    STANDOUTS_SHOWN,
    SURPRISES_SHOWN,
)


@dataclass(frozen=True)
class LoggedLockCall:
    """A lock-or-pass call as the registry holds it, with the key it was logged under."""

    dedupe_key: str
    call: Recommendation


def build_daily_sheet(
    *,
    league: League,
    now: datetime,
    for_date: date,
    recap: DailySheet | None,
    lock_in: LockInSheet | None = None,
    calls: Sequence[LoggedLockCall] = (),
    weekly: WeeklySheet | None = None,
) -> DailyFactSheet:
    """Today's facts come from `lock_in` in a lock-in league and from `weekly` in any other.
    `recap` is None when last night's data isn't loaded yet."""
    if lock_in is not None:
        rules, settings_version, week = lock_in.rules, lock_in.settings_version, lock_in.week
    elif weekly is not None:
        rules, settings_version, week = weekly.rules, weekly.settings_version, weekly.week
    else:
        raise ValueError("a daily sheet needs today's facts: the lock-in sheet or the weekly one")
    is_lock_in = rules.lineup_mode is LineupMode.LOCK_IN
    points = bool(rules.scoring.weights)
    moves = _moves(weekly, rules) if weekly is not None and not is_lock_in else _NoMoves(is_lock_in)

    snapshots: set[UUID] = set()
    if recap is not None:
        snapshots.update(recap.projection_snapshot_ids)
    for c in calls:
        snapshots.update(c.call.inputs.projection_snapshot_ids)
    if weekly is not None and moves.status in (MoveStatus.SCORED, MoveStatus.NONE_FOUND):
        snapshots.update(weekly.projection_snapshot_ids)

    return DailyFactSheet(
        league_id=league.id,
        for_date=for_date,
        week=week,
        as_of=now,
        settings_version=settings_version,
        projection_snapshot_ids=tuple(sorted(snapshots)),
        points_league=points,
        lock_in=is_lock_in,
        first_tip_utc=None if is_lock_in or weekly is None else weekly.first_tip_utc,
        recap=None if recap is None else _recap(recap),
        lock_choices=tuple(
            sorted((_lock_choice(c) for c in calls), key=lambda c: (c.deadline, c.player_id))
        ),
        adds=moves.adds,
        move_status=moves.status,
        min_gain=MIN_GAIN,
        no_move_points=moves.no_move_points,
        moves=moves.moves,
        move_sets=moves.sets,
        engine_plan=moves.engine_plan,
        move_players=moves.players,
    )


# --------------------------------------------------------------------------- moves


@dataclass(frozen=True)
class _Moves:
    status: MoveStatus
    adds: FactAdds | None = None
    no_move_points: float | None = None
    moves: tuple[FactScoredMove, ...] = ()
    sets: tuple[FactMoveSet, ...] = ()
    engine_plan: tuple[FactMove, ...] = ()
    players: tuple[FactMovePlayer, ...] = ()


def _NoMoves(lock_in: bool) -> _Moves:  # noqa: N802 (reads as a constructor)
    return _Moves(status=MoveStatus.LOCK_IN if lock_in else MoveStatus.CATEGORIES)


def _by_id(players: Iterable[WeekPlayer]) -> tuple[WeekPlayer, ...]:
    return tuple(sorted(players, key=lambda p: p.player_id))


def _moves(ws: WeeklySheet, rules: LeagueRules) -> _Moves:
    """The status, the scored moves and every set's total, from a copy of the week sorted by
    player id: database row order isn't fixed and could decide ties (ADR 0042)."""
    adds = (
        FactAdds(allowed=ws.adds_allowed, left=ws.adds_left)
        if ws.adds_allowed is not None and ws.adds_left is not None
        else None
    )
    if rules.lineup_mode is LineupMode.LOCK_IN:
        return _Moves(status=MoveStatus.LOCK_IN, adds=adds)
    if not rules.scoring.weights:
        return _Moves(status=MoveStatus.CATEGORIES, adds=adds)
    if adds is None:
        return _Moves(status=MoveStatus.NO_ADD_LIMIT)
    if adds.left <= 0:
        return _Moves(status=MoveStatus.NO_ADDS_LEFT, adds=adds)

    ordered = replace(
        ws,
        mine=replace(ws.mine, players=_by_id(ws.mine.players)),
        free_agents=_by_id(ws.free_agents),
    )
    setup = stream_setup(ordered)
    scored = score_moves(
        setup.roster,
        setup.free_agents,
        setup.slots,
        adds_left=adds.left,
        keep=setup.keep,
        plan=setup.moves,
        min_gain=MIN_GAIN,
    )
    if not scored.moves:
        return _Moves(status=MoveStatus.NONE_FOUND, adds=adds)

    players = {p.player_id: p for p in (*ordered.mine.players, *ordered.free_agents)}
    named = {m.add for m in scored.moves} | {m.drop for m in scored.moves}
    named |= {m.add for m in setup.moves} | {m.drop for m in setup.moves}

    def name(pid: UUID) -> str:
        return players[pid].name if pid in players else "?"

    return _Moves(
        status=MoveStatus.SCORED,
        adds=adds,
        no_move_points=scored.no_move_points,
        moves=tuple(
            FactScoredMove(
                id=m.id,
                add=m.add,
                add_name=name(m.add),
                drop=m.drop,
                drop_name=name(m.drop),
                gain=m.gain,
                games_added=m.games_added,
            )
            for m in scored.moves
        ),
        sets=tuple(
            sorted(
                (FactMoveSet(move_ids=s.move_ids, points=s.points) for s in scored.sets),
                key=lambda s: (len(s.move_ids), s.move_ids),
            )
        ),
        engine_plan=tuple(
            FactMove(
                add=m.add,
                add_name=name(m.add),
                drop=m.drop,
                drop_name=name(m.drop),
                gain=round(m.gain, 1),
                games_added=m.games_added,
            )
            for m in setup.moves
        ),
        players=tuple(_move_player(players[pid]) for pid in sorted(named) if pid in players),
    )


def _move_player(p: WeekPlayer) -> FactMovePlayer:
    return FactMovePlayer(
        player_id=p.player_id,
        name=p.name,
        nba_team=p.nba_team,
        slot=p.slot,
        positions=tuple(str(pos) for pos in p.positions),
        per_game=round(p.per_game, 2),
        games=tuple(
            FactMovePlayerGame(day=day, expected=round(dist.expected, 2))
            for day, dist in sorted(p.week.games, key=lambda g: g[0])
        ),
    )


# --------------------------------------------------------------------------- lock choices


def _num(detail: dict[str, JsonValue], key: str) -> float:
    value = detail[key]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"the logged call's {key} isn't a number")
    return float(value)


def _lock_choice(logged: LoggedLockCall) -> FactLockChoice:
    """The call as logged: a rerun with newer projections never recomputes it. A field the call
    should have but doesn't is an error, never a blank."""
    rec, detail = logged.call, logged.call.detail
    player = detail["player"]
    near_tie = detail["near_tie"]
    upcoming = detail["upcoming"]
    if not isinstance(player, str) or not isinstance(near_tie, bool):
        raise ValueError("the logged call's player or near_tie is missing")
    if not isinstance(upcoming, list):
        raise ValueError("the logged call's upcoming games are missing")
    games = []
    for g in upcoming:
        if not isinstance(g, dict) or not isinstance(g["date"], str):
            raise ValueError("a logged upcoming game is malformed")
        games.append(
            FactUpcomingGame(
                day=date.fromisoformat(g["date"]),
                mean=_num(g, "mean"),
                sd=_num(g, "sd"),
                play_probability=_num(g, "play_probability"),
            )
        )
    return FactLockChoice(
        dedupe_key=logged.dedupe_key,
        player_id=rec.claim.moves[0].player_id,
        player=player,
        action=rec.claim.moves[0].action,
        baseline_action=rec.baseline_call.moves[0].action,
        score=_num(detail, "score"),
        value_of_waiting=_num(detail, "value_of_waiting"),
        margin=_num(detail, "margin"),
        near_tie=near_tie,
        confidence=rec.confidence,
        expected_value=rec.expected_value,
        games_left=int(_num(detail, "games_left")),
        deadline=rec.first_tip_utc,
        upcoming=tuple(games),
    )


# --------------------------------------------------------------------------- recap


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 2)


def _who(sheet: DailySheet, owner: str | None) -> str:
    if owner is None:
        return "free agent"
    if owner == sheet.my_team:
        return "yours"
    return sheet.team_names.get(owner, f"team {owner}").strip()


def _player(sheet: DailySheet, p: Performance) -> FactRecapPlayer:
    """A player's night with the cards' values and rounding (`reports.recap._entry`)."""
    return FactRecapPlayer(
        player_id=p.player_id,
        name=p.name,
        nba_team=p.nba_team,
        value=round(p.value, 2),
        played=p.played,
        expected=_round(p.expected.mean) if p.expected and p.expected_to_play else None,
        z=_round(p.z),
        owner=_who(sheet, p.owner) if sheet.lineup_known else None,
        slot=p.slot,
        line={str(k): round(v, 2) for k, v in sorted(p.line.items())},
    )


def _recap(raw: DailySheet) -> FactRecap:
    """The recap cards' choices, from inputs sorted by player id so ties always fall the same
    way. Never all of the night's performances."""
    sheet = replace(
        raw,
        performances=tuple(sorted(raw.performances, key=lambda p: p.player_id)),
        pickups=tuple(sorted(raw.pickups, key=lambda k: (k.performance.player_id, k.added_day))),
    )
    matchup = None if sheet.matchup is None else _matchup(sheet, sheet.matchup)
    base = FactRecap(
        game_day=sheet.game_day,
        week=sheet.week,
        games=sheet.games,
        lineup_known=sheet.lineup_known,
        unit=sheet.value.unit,
        good_line=_round(sheet.good_line),
        matchup=matchup,
    )
    if sheet.games == 0:
        return base  # the no-games card: nothing else to say

    def players(perfs: Iterable[Performance]) -> tuple[FactRecapPlayer, ...]:
        return tuple(_player(sheet, p) for p in perfs)

    starters: list[Performance] = []
    bench: list[Performance] = []
    if sheet.lineup_known:
        mine = sheet.mine
        starters = [p for p in mine if p.slot is not None and p.slot not in NON_STARTING_SLOTS]
        bench = [p for p in mine if p.slot is not None and p.slot in NON_STARTING_SLOTS]
    beat, missed = surprises(
        sheet.performances, SURPRISES_SHOWN, min_z=SURPRISE_Z, good_line=sheet.good_line
    )
    pickups = (
        pickups_that_did_well(sheet.pickups, sheet.good_line, PICKUPS_SHOWN)
        if sheet.good_line is not None
        else []
    )
    return base.model_copy(
        update={
            "my_starters": players(starters),
            "my_bench": players(p for p in bench if p.played),
            "standouts": players(standouts(sheet.performances, STANDOUTS_SHOWN)),
            "beat": players(beat),
            "missed": players(missed),
            "expected_but_sat": players(expected_but_sat(sheet.performances)[:SURPRISES_SHOWN]),
            "pickups": tuple(
                FactRecapPickup(
                    player=_player(sheet, k.performance),
                    added_by=_who(sheet, k.team),
                    added_on=date.fromisoformat(k.added_day),
                    kind=k.kind,
                )
                for k in pickups
            ),
        }
    )


def _side(s: Side, lock_in: bool) -> FactRecapSide:
    return FactRecapSide(
        name=s.name,
        day_points=_round(s.day_points),
        week_points=_round(s.week_points),
        platform_week_points=_round(s.reported_week) if lock_in else None,
    )


def _matchup(sheet: DailySheet, m: MatchupDay) -> FactRecapMatchup:
    """The matchup card's meanings: an unknown total stays None (never the platform's number),
    a lock-in league's day value is game scores before locks and its platform score is labelled
    the platform's, categories leagues get the standing, and differences appear only when our
    totals and the platform's disagree."""
    lock_in = m.mode is MatchupMode.LOCK_IN
    categories = None
    if (
        m.mode is MatchupMode.CATEGORIES
        and m.me.week_categories is not None
        and m.them.week_categories is not None
    ):
        st = category_standing(
            m.me.week_categories, m.them.week_categories, sheet.rules.scoring.categories
        )
        categories = FactCategoryStanding(leading=st.leading, trailing=st.trailing, tied=st.tied)
    differences = (
        tuple(
            FactTotalsDifference(
                side=d.side, what=d.what, ours=round(d.ours, 2), theirs=round(d.theirs, 2)
            )
            for d in m.differences
        )
        if m.checked.matched != m.checked.total
        else ()
    )
    return FactRecapMatchup(
        mode=m.mode.value,
        week=m.week,
        final=m.final,
        opponent=m.them.name,
        me=_side(m.me, lock_in),
        them=_side(m.them, lock_in),
        day_points_are="game scores before locks, not a total" if lock_in else "the lineup's total",
        platform=PLATFORM_NAMES[sheet.league.platform] if lock_in else None,
        categories=categories,
        differences=differences,
    )
