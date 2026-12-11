"""Scoring add/drop moves someone names by hand (M4 A8, ADR 0050). Pure.

The engine proposes its own moves (`engine.streaming`, `engine.stream_sets`). When a writer or
the user wants one the engine didn't propose, code still scores it, here, with the same week
projection (`project_week`) and the same roster order (sorted by player id), so a move the engine
also scored gets exactly the engine's gain.

A move can start on a later day ("drop him on Thursday"): the dropped player keeps his games
before that day, and the added player counts only from that day on.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from fantasy_helper.domain.league import RosterSlot
from fantasy_helper.engine.schedule import PlayerWeek, WeekProjection, project_week


@dataclass(frozen=True)
class Swap:
    add: PlayerWeek  # a free agent's games left this week
    drop: UUID  # a player on the roster; one who isn't (on IR) removes no one
    day: date | None = None  # the first day the move counts; None: every game left


@dataclass(frozen=True)
class SwapScore:
    points: float  # the week's expected started points with the move(s) made
    gain: float  # against making no move; unrounded
    games_added: int  # started games gained


@dataclass(frozen=True)
class SwapCheck:
    no_move_points: float
    each: tuple[SwapScore, ...]  # each move on its own, in the order given
    together: SwapScore  # every move made


def _week(players: Iterable[PlayerWeek], slots: Sequence[RosterSlot]) -> WeekProjection:
    """The same sort `engine.stream_sets` uses, so the same players give exactly the same float."""
    return project_week(sorted(players, key=lambda p: p.player_id), slots)


def _from(week: PlayerWeek, day: date | None, *, before: bool) -> PlayerWeek | None:
    """His games before `day` (`before`), or from `day` on; None when that leaves no game."""
    if day is None:
        return None if before else week
    games = tuple((d, g) for d, g in week.games if (d < day) == before)
    return PlayerWeek(week.player_id, week.positions, games) if games else None


def roster_after(roster: Sequence[PlayerWeek], swaps: Sequence[Swap]) -> list[PlayerWeek]:
    """The roster with every swap made. Raises on a player added twice, dropped twice, or both
    added and on the roster: that is a bug in the caller, never something to skip."""
    adds = [s.add.player_id for s in swaps]
    drops = [s.drop for s in swaps]
    if len(set(adds)) < len(adds) or len(set(drops)) < len(drops):
        raise ValueError("a player is added or dropped twice")
    if any(p.player_id in adds for p in roster):
        raise ValueError("an added player is already on the roster")
    by_drop = {s.drop: s for s in swaps}
    out: list[PlayerWeek] = []
    for p in roster:
        swap = by_drop.get(p.player_id)
        if swap is None:
            out.append(p)
        elif (kept := _from(p, swap.day, before=True)) is not None:
            out.append(kept)
    for s in swaps:
        if (added := _from(s.add, s.day, before=False)) is not None:
            out.append(added)
    return out


def check_swaps(
    roster: Sequence[PlayerWeek], slots: Sequence[RosterSlot], swaps: Sequence[Swap]
) -> SwapCheck:
    """Each swap's gain on its own, and all of them made together, against no move."""
    if not swaps:
        raise ValueError("no swaps to check")
    base = _week(roster, slots)

    def score(chosen: Sequence[Swap]) -> SwapScore:
        after = _week(roster_after(roster, chosen), slots)
        return SwapScore(after.points, after.points - base.points, after.startable - base.startable)

    each = tuple(score([s]) for s in swaps)
    return SwapCheck(base.points, each, each[0] if len(swaps) == 1 else score(swaps))
