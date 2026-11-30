"""Scored streaming moves and every allowed combination of them (M4 A5, ADR 0042). Pure.

The greedy plan (`engine.streaming`) gives each move's gain assuming the earlier moves were made.
A writer that skips or reorders them needs other numbers, so this scores up to six single moves
and the week's expected started points for every set of them the league's adds allow. Any
choice's gain is then a difference between two stored totals.

Every total comes from one helper that sorts the roster by player id before projecting it, so
the same players always give exactly the same float, whatever order they came in.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import combinations
from uuid import UUID

from fantasy_helper.domain.league import RosterSlot
from fantasy_helper.engine.schedule import PlayerWeek, WeekProjection, project_week
from fantasy_helper.engine.streaming import MIN_GAIN, SHORTLIST, StreamMove, stream_pool

MAX_MOVES = 6  # scored moves kept: at most 2**6 - 1 = 63 sets


@dataclass(frozen=True)
class ScoredMove:
    id: str  # "m1" .. "m6", in ranked order
    add: UUID
    drop: UUID
    gain: float  # unrounded: this move alone, against no moves
    games_added: int  # started games gained by this move alone
    points: float  # the week's expected started points with only this move made


@dataclass(frozen=True)
class MoveSet:
    move_ids: tuple[str, ...]  # sorted
    points: float  # the week's expected started points with all of these moves made


@dataclass(frozen=True)
class ScoredMoves:
    no_move_points: float
    moves: tuple[ScoredMove, ...]
    sets: tuple[MoveSet, ...]  # every non-empty set of at most `adds_left` moves, no shared player


def _by_id(players: Iterable[PlayerWeek]) -> list[PlayerWeek]:
    return sorted(players, key=lambda p: p.player_id)


def score_moves(
    roster: Sequence[PlayerWeek],
    free_agents: Sequence[PlayerWeek],
    slots: Sequence[RosterSlot],
    *,
    adds_left: int,
    keep: frozenset[UUID],
    plan: Sequence[StreamMove],
    min_gain: float = MIN_GAIN,
    shortlist: int = SHORTLIST,
    max_moves: int = MAX_MOVES,
) -> ScoredMoves:
    """Up to `max_moves` single moves, each dropping a player on `roster` who isn't in `keep` for
    one of the `shortlist` best free agents and adding at least `min_gain`, chosen so they can be
    combined (see `_choose`); and the total for every set of them `adds_left` allows."""
    mine = _by_id(roster)
    pool = stream_pool(_by_id(free_agents), shortlist)

    def week(players: Iterable[PlayerWeek]) -> WeekProjection:
        return project_week(_by_id(players), slots)

    base = week(mine)
    if adds_left <= 0 or max_moves <= 0:
        return ScoredMoves(no_move_points=base.points, moves=(), sets=())

    valid: dict[tuple[UUID, UUID], tuple[float, int, float]] = {}
    for drop in mine:
        if drop.player_id in keep:
            continue
        others = [p for p in mine if p.player_id != drop.player_id]
        for fa in pool:
            after = week([*others, fa])
            gain = after.points - base.points
            if gain >= min_gain:
                valid[(fa.player_id, drop.player_id)] = (
                    gain,
                    after.startable - base.startable,
                    after.points,
                )

    ranked = sorted(valid, key=lambda k: (-valid[k][0], k[0], k[1]))
    chosen = _choose(ranked, [(m.add, m.drop) for m in plan if (m.add, m.drop) in valid], max_moves)
    in_rank = [k for k in ranked if k in chosen]
    moves = tuple(
        ScoredMove(
            id=f"m{i}",
            add=add,
            drop=drop,
            gain=valid[(add, drop)][0],
            games_added=valid[(add, drop)][1],
            points=valid[(add, drop)][2],
        )
        for i, (add, drop) in enumerate(in_rank, start=1)
    )

    by_id = {p.player_id: p for p in (*mine, *pool)}
    sets: list[MoveSet] = []
    for size in range(1, min(adds_left, len(moves)) + 1):
        for combo in combinations(moves, size):
            adds = {m.add for m in combo}
            drops = {m.drop for m in combo}
            if len(adds) < size or len(drops) < size:
                continue
            players = [p for p in mine if p.player_id not in drops] + [by_id[a] for a in adds]
            sets.append(
                MoveSet(move_ids=tuple(sorted(m.id for m in combo)), points=week(players).points)
            )
    return ScoredMoves(no_move_points=base.points, moves=moves, sets=tuple(sets))


def _choose(
    ranked: Sequence[tuple[UUID, UUID]],
    plan: Sequence[tuple[UUID, UUID]],
    max_moves: int,
) -> set[tuple[UUID, UUID]]:
    """Up to `max_moves` (add, drop) pairs, for variety: the engine plan's own moves first, then
    ranked moves sharing no player with those chosen, then ranked moves with an unused add, then
    any left. The top six by gain alone could all share one drop, so none could be combined."""
    chosen: list[tuple[UUID, UUID]] = []

    def take(pairs: Iterable[tuple[UUID, UUID]], fresh_add: bool, fresh_drop: bool) -> None:
        for pair in pairs:
            if len(chosen) >= max_moves:
                return
            if pair in chosen:
                continue
            if fresh_add and any(c[0] == pair[0] for c in chosen):
                continue
            if fresh_drop and any(c[1] == pair[1] for c in chosen):
                continue
            chosen.append(pair)

    take(plan, fresh_add=False, fresh_drop=False)
    take(ranked, fresh_add=True, fresh_drop=True)
    take(ranked, fresh_add=True, fresh_drop=False)
    take(ranked, fresh_add=False, fresh_drop=False)
    return set(chosen)
