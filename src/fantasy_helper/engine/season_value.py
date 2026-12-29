"""What a player is worth for the rest of the season, and the adds that follow. Pure functions.

The streaming plan (`engine.streaming`) asks who adds the most points this week. This asks who is
the better player to own from now on, so a breakout shows up even in a week with one game left.

The estimate weighs a player's recent games more than his old ones and leans a little on his
season projection. The numbers below were chosen on the 2014-15 to 2020-21 seasons, checked on
2021-22 to 2025-26, and then checked on this season's saved mornings (ADR 0061).

Values are per game, in the league's own value (`recap.GameValue`: fantasy points, or a categories
league's index). Thresholds are in spreads (the typical player's game-to-game standard deviation),
so one rule fits every league.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from fantasy_helper.domain.league import RosterSlot
from fantasy_helper.domain.player import Position
from fantasy_helper.engine.distributions import normal_cdf
from fantasy_helper.engine.schedule import fill_day, starting_slots

HALF_LIFE_GAMES = 15.0  # a game this many games ago counts half as much as his latest
PROJECTION_WEIGHT = 4.0  # how many games of evidence his season projection is
GAP_KEPT = 0.5  # of the gap we estimate between two players, about half has lasted
MIN_GAP = 0.18  # spreads (2 points a game when the spread is 11): smaller gaps aren't a reason
GAP_ERROR = 0.7  # spreads: how far the real gap lands from the one we show
MOST_MOVES = 3
LOWEST_SHARE = 0.2  # the projected players a player without a projection is taken to be like


@dataclass(frozen=True)
class Outlook:
    """One player from here on. `parts` add up to his value: one entry a category, or points."""

    player_id: UUID
    positions: tuple[Position, ...]
    parts: Mapping[str, float]

    @property
    def value(self) -> float:
        return sum(self.parts.values())


@dataclass(frozen=True)
class SeasonAdd:
    add: Outlook
    drop: Outlook
    gain: float  # a game, after `GAP_KEPT`
    ahead: float  # the chance the add really is the better player from here on


def rest_of_season(
    games: Sequence[Mapping[str, float]], projection: Mapping[str, float] | None
) -> dict[str, float]:
    """`games` oldest first, each split into the same parts. Empty with nothing to go on."""
    weights = [0.5 ** ((len(games) - 1 - i) / HALF_LIFE_GAMES) for i in range(len(games))]
    lines = list(zip(games, weights, strict=True))
    if projection:
        lines.append((projection, PROJECTION_WEIGHT))
    total = sum(weight for _, weight in lines)
    names = {name for line, _ in lines for name in line}
    return {
        name: sum(line.get(name, 0.0) * weight for line, weight in lines) / total
        for name in sorted(names)
    }


def fringe(projections: Sequence[Mapping[str, float]]) -> dict[str, float]:
    """The projection to give a player who has none: the average of the lowest `LOWEST_SHARE`.
    A projection list leaves out the players it expects little from, so having none says
    something, and a few big games alone would overrate him."""
    if not projections:
        return {}
    ranked = sorted(projections, key=lambda p: sum(p.values()))
    lowest = ranked[: max(1, round(len(ranked) * LOWEST_SHARE))]
    return {
        name: sum(p.get(name, 0.0) for p in lowest) / len(lowest)
        for name in sorted({name for p in lowest for name in p})
    }


def season_adds(
    roster: Sequence[Outlook],
    free_agents: Sequence[Outlook],
    slots: Sequence[RosterSlot],
    *,
    droppable: frozenset[UUID],
    spread: float,
    most: int = MOST_MOVES,
) -> list[SeasonAdd]:
    """The best free agent for my least valuable player, then the next best for the next, each
    player in one move at most. Every free agent is ranked, with no shortlist.

    A drop must leave as many starting slots fillable as before, by itself and with the moves
    above it, so trading a spare guard for a center is fine and losing the only center isn't.
    Ties go to the lower player id."""
    if spread <= 0:
        return []
    day_slots = starting_slots(slots)

    def filled(players: Sequence[Outlook]) -> int:
        return len(fill_day([(p.player_id, p.positions, p.value) for p in players], day_slots))

    def swap(players: Sequence[Outlook], add: Outlook, drop: Outlook) -> list[Outlook]:
        return [*(p for p in players if p.player_id != drop.player_id), add]

    needed = filled(roster)
    current = list(roster)
    drops = sorted(
        (p for p in roster if p.player_id in droppable), key=lambda p: (p.value, p.player_id)
    )
    adds: list[SeasonAdd] = []
    for add in sorted(free_agents, key=lambda p: (-p.value, p.player_id)):
        if len(adds) == most or not drops or add.value - drops[0].value < MIN_GAP * spread:
            break
        for drop in drops:
            gap = add.value - drop.value
            if gap < MIN_GAP * spread:
                break
            after = swap(current, add, drop)
            if filled(after) < needed or filled(swap(roster, add, drop)) < needed:
                continue
            gain = GAP_KEPT * gap
            adds.append(SeasonAdd(add, drop, gain, normal_cdf(gain / (GAP_ERROR * spread))))
            current = after
            drops.remove(drop)
            break
    return adds
