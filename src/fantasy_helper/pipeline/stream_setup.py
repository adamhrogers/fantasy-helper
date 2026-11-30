"""The streaming setup both the weekly plan and the daily sheet use (M4 A5).

From one `WeeklySheet`: whether it's a points league, whether lineups lock in, the starting
slots, each of my players' value over replacement, who is never dropped, the active roster and
free agents as `PlayerWeek`s, and the engine's greedy plan. Kept apart from `pipeline.weekly`
and `pipeline.daily` so neither imports the other.

The inputs are used in the order the sheet holds them. Weekly passes its sheet as loaded, so its
results don't change; the daily sheet passes a copy sorted by player id (ADR 0042).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fantasy_helper.domain.league import LineupMode, RosterSlot
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.engine.streaming import StreamMove, plan_streams
from fantasy_helper.engine.valuation import replacement_levels, value_over_replacement
from fantasy_helper.facts.weekly import WeeklySheet, WeekPlayer


@dataclass(frozen=True)
class StreamSetup:
    points: bool
    lock_in: bool
    slots: tuple[RosterSlot, ...]
    vor: dict[UUID, float]  # empty in categories leagues
    keep: frozenset[UUID]  # never suggested as drops
    roster: tuple[PlayerWeek, ...]  # my active players (not on IR)
    free_agents: tuple[PlayerWeek, ...]
    moves: tuple[StreamMove, ...]  # the engine's greedy plan; empty unless moves are allowed

    @property
    def moves_allowed(self) -> bool:
        """Streaming moves are planned only in daily-lineup points leagues."""
        return self.points and not self.lock_in


def protected_from_drops(players: Sequence[WeekPlayer], vor: dict[UUID, float]) -> frozenset[UUID]:
    """Players never suggested as drops: anyone above replacement on his season average, and
    anyone without one yet (fewer than 3 games: back from injury, a rookie), whose value can't
    be judged from a week with no games."""
    return frozenset(
        p.player_id for p in players if p.season_per_game is None or vor.get(p.player_id, 0) > 0
    )


def stream_setup(ws: WeeklySheet) -> StreamSetup:
    points = bool(ws.rules.scoring.weights)
    lock_in = ws.rules.lineup_mode is LineupMode.LOCK_IN
    slots = ws.rules.roster_slots
    levels = replacement_levels([(fa.positions, fa.per_game) for fa in ws.free_agents], slots)

    def season(p: WeekPlayer) -> float:
        return p.season_per_game if p.season_per_game is not None else p.per_game

    # Value over replacement means points: categories leagues get none (P9).
    vor = (
        {
            p.player_id: value_over_replacement(season(p), p.positions, slots, levels)
            for p in ws.mine.players
        }
        if points
        else {}
    )
    keep = protected_from_drops(ws.mine.players, vor)
    roster = tuple(p.week for p in ws.mine.active)
    free_agents = tuple(fa.week for fa in ws.free_agents)
    moves: list[StreamMove] = []
    if points and not lock_in and ws.adds_left:
        moves = plan_streams(roster, free_agents, slots, adds_left=ws.adds_left, keep=keep)
    return StreamSetup(
        points=points,
        lock_in=lock_in,
        slots=tuple(slots),
        vor=vor,
        keep=keep,
        roster=roster,
        free_agents=free_agents,
        moves=tuple(moves),
    )
