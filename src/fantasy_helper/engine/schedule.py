"""Games and startable games in a matchup week. Pure functions.

A player's game only scores if he's in a starting slot that day. Each day, the players with a
game are placed into the league's starting slots: the best set that can all fill a slot at once,
moving players between the slots they're eligible for to make room (see `fill_day`).
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date
from uuid import UUID

from fantasy_helper.domain.league import RosterSlot
from fantasy_helper.domain.player import Position
from fantasy_helper.engine.distributions import GameDistribution


@dataclass(frozen=True)
class PlayerWeek:
    player_id: UUID
    positions: tuple[Position, ...]
    games: tuple[tuple[date, GameDistribution], ...]  # one per game day, in date order


@dataclass(frozen=True)
class WeekProjection:
    started: dict[UUID, tuple[date, ...]]  # the days each player would be started
    points: float  # expected points from started games
    variance: float  # sum of started games' variances (games treated as independent)
    games: int  # games on the roster this week that his player is expected to play
    startable: int  # of those, games that fit in a starting slot
    # The same expected points, day by day (they sum to `points`): what a running total over the
    # days left is built from. Empty where there are no daily lineups (lock-in leagues).
    points_by_day: dict[date, float] = field(default_factory=dict)

    def started_games(self, player_id: UUID) -> int:
        return len(self.started.get(player_id, ()))


def starting_slots(slots: Sequence[RosterSlot]) -> list[tuple[Position, ...]]:
    """One entry per starting slot, most specific first (fewest eligible positions)."""
    expanded = [s.eligible_positions for s in slots if s.starting for _ in range(s.count)]
    return sorted(expanded, key=len)


def fill_day(
    candidates: Sequence[tuple[UUID, tuple[Position, ...], float]],
    slots: Sequence[tuple[Position, ...]],
    first: Collection[UUID] = (),
) -> set[UUID]:
    """Who starts on one day: the set of players with the most expected points that can all
    fill a slot at once.

    Best expected points first, each is added only if the players already chosen, plus him, can
    still all be given a slot. A chosen player may move to another slot he's eligible for to make
    room, which is what a person does with a lineup (the center-eligible forward goes to C so the
    other forwards have somewhere to play). Placing each player into the first slot that fits,
    without moving anyone, leaves a slot empty and a player on the bench when a full lineup
    exists. `first` names players placed before everyone else (value breaks ties within each
    group): a player already placed may move slots but is never removed, so a `first` player
    who fits at all keeps a slot, whoever is worth more. Because the sets that can start
    together form a matroid, taking players best first and keeping each one that fits gives the
    best possible set, not just a good one."""
    eligible = [set(e) for e in slots]
    owner: list[int | None] = [None] * len(slots)  # the candidate index in each slot

    def place(index: int, tried: set[int]) -> bool:
        for slot, ok in enumerate(eligible):
            if slot in tried or not (set(candidates[index][1]) & ok):
                continue
            tried.add(slot)
            holder = owner[slot]
            if holder is None or place(holder, tried):
                owner[slot] = index
                return True
        return False

    started: set[UUID] = set()
    order = sorted(
        range(len(candidates)), key=lambda i: (candidates[i][0] not in first, -candidates[i][2])
    )
    for index in order:
        if place(index, set()):
            started.add(candidates[index][0])
    return started


def project_week(players: Sequence[PlayerWeek], slots: Sequence[RosterSlot]) -> WeekProjection:
    """Daily lineups: who starts each day, and the expected points and spread that gives."""
    day_slots = starting_slots(slots)
    by_day: dict[date, list[tuple[UUID, tuple[Position, ...], float, GameDistribution]]] = {}
    for p in players:
        for day, dist in p.games:
            by_day.setdefault(day, []).append((p.player_id, p.positions, dist.expected, dist))
    started: dict[UUID, list[date]] = {}
    points = variance = 0.0
    startable = 0
    points_by_day: dict[date, float] = {}
    for day in sorted(by_day):
        entries = by_day[day]
        # A player who isn't expected to play (play probability 0) can't fill a slot: he'd score
        # nothing, and counting him would inflate the startable games.
        playing = [(pid, pos, ev) for pid, pos, ev, dist in entries if dist.play_probability > 0]
        chosen = fill_day(playing, day_slots)
        points_by_day[day] = 0.0
        for pid, _, _, dist in entries:
            if pid in chosen:
                started.setdefault(pid, []).append(day)
                points += dist.expected
                points_by_day[day] += dist.expected
                prob = dist.play_probability
                # variance of a 0-or-Normal game: p * (sd^2 + mean^2) - (p * mean)^2
                variance += prob * (dist.sd**2 + dist.mean**2) - (prob * dist.mean) ** 2
                startable += 1
    return WeekProjection(
        started={pid: tuple(days) for pid, days in started.items()},
        points=points,
        variance=variance,
        games=sum(1 for pw in players for _, dist in pw.games if dist.play_probability > 0),
        startable=startable,
        points_by_day=points_by_day,
    )
