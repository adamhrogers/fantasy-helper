"""Recalculate a matchup when the user asks (ADR 0064): after tapping locks, or without the games
they say a player will miss.

The daily run saves the week it worked from beside its report (`save_week`). A recalculation reads
that week back, applies the taps and the missed games, and runs the morning's own `week_forecast` on
it. So it loads no box scores or projections, and it differs from the morning only by what changed.
Nothing here is logged: the graded chance to win is still the one the morning logged (ADR 0054).
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from fantasy_helper.domain.league import LineupMode
from fantasy_helper.domain.locks import first_locked_game
from fantasy_helper.domain.screens import LeagueScreen, LockBoard, LockStarter
from fantasy_helper.facts.weekly import TeamWeek, WeeklySheet, WeekPlayer
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.weekly import WeekForecast, week_forecast

log = get_logger(__name__)
_WEEK = TypeAdapter(WeeklySheet)

Missed = tuple[UUID, date]  # a player, and a day he won't play


class UnknownGameError(ValueError):
    """The player has no such game left in the saved week."""


def can_recalculate(screen: LeagueScreen | None) -> bool:
    """Only a morning that showed a chance to win. Without one (calls on hold, a day's lineup
    missing, a categories league, the last game tipped) there is a reason not to give one later."""
    return (
        screen is not None
        and screen.matchup is not None
        and screen.matchup.win_probability is not None
    )


def dump_week(ws: WeeklySheet) -> dict[str, Any]:
    """The part of the week `week_forecast` reads: both teams, and no free agents."""
    dumped: dict[str, Any] = _WEEK.dump_python(
        replace(ws, free_agents=(), others=()), mode="json", exclude_computed_fields=True
    )
    return dumped


def load_week(saved: dict[str, Any] | None) -> WeeklySheet | None:
    """None when there is none, or this version of the code can't read it (the API and the jobs
    update separately)."""
    if saved is None:
        return None
    try:
        return _WEEK.validate_python(saved)
    except ValidationError as exc:
        log.warning("saved_week_unreadable", errors=exc.error_count())
        return None


@dataclass(frozen=True)
class Recalculated:
    before: WeekForecast  # the saved week as it was
    after: WeekForecast
    week: WeeklySheet  # with the taps and without the missed games


def recalculate(
    ws: WeeklySheet,
    board: LockBoard | None,
    taps: Mapping[UUID, Sequence[UUID]],
    missed: Collection[Missed],
) -> Recalculated:
    """`taps` is each player's tapped games in tap order, as they stand now."""
    changed = _without(ws if board is None else _with_locks(ws, board, taps), set(missed))
    return Recalculated(before=week_forecast(ws), after=week_forecast(changed), week=changed)


def _with_locks(
    ws: WeeklySheet, board: LockBoard, taps: Mapping[UUID, Sequence[UUID]]
) -> WeeklySheet:
    """Each starter's lock is what the taps say now, a lock undone since the morning included. The
    board holds every game a tap can name, with its points."""

    def team(week: TeamWeek, starters: Sequence[LockStarter]) -> TeamWeek:
        by_id = {s.player_id: s for s in starters}

        def player(p: WeekPlayer) -> WeekPlayer:
            starter = by_id.get(p.player_id)
            if starter is None:
                return p
            games = {g.game_id: g for g in starter.games}
            chosen = first_locked_game(taps.get(p.player_id, ()), games)
            if chosen == starter.locked_game_id:
                return p  # as the morning had it, to the last decimal
            game = None if chosen is None else games[chosen]
            return replace(
                p,
                locked_points=None if game is None else game.points,
                locked_day=None if game is None else game.day,
            )

        return replace(week, players=tuple(player(p) for p in week.players))

    return replace(
        ws,
        mine=team(ws.mine, board.mine),
        opponent=None if ws.opponent is None else team(ws.opponent, board.theirs),
    )


def _without(ws: WeeklySheet, missed: set[Missed]) -> WeeklySheet:
    """A missed game keeps its place in the week with no chance of playing, exactly like a game a
    provider expects him to sit, so whoever is next in line gets the slot. In a lock-in league a
    player with no game left to play is done for the week instead: a game he already played counts,
    not a 0 for the one he misses."""
    lock_in = ws.rules.lineup_mode is LineupMode.LOCK_IN
    found: set[Missed] = set()

    def player(p: WeekPlayer) -> WeekPlayer:
        out = {day for day, _ in p.week.games if (p.player_id, day) in missed}
        if not out:
            return p
        found.update((p.player_id, day) for day in out)
        games = tuple(
            (day, replace(game, play_probability=0.0) if day in out else game)
            for day, game in p.week.games
        )
        if lock_in and not any(game.play_probability > 0 for _, game in games):
            games = ()
        return replace(p, week=replace(p.week, games=games))

    def team(week: TeamWeek) -> TeamWeek:
        return replace(week, players=tuple(player(p) for p in week.players))

    changed = replace(
        ws, mine=team(ws.mine), opponent=None if ws.opponent is None else team(ws.opponent)
    )
    if found != missed:
        raise UnknownGameError("no such game left this week")
    return changed
