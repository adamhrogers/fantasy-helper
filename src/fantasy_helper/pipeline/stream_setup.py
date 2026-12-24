"""The streaming setup both the weekly plan and the daily sheet use (M4 A5).

From one `WeeklySheet`: whether it's a points league, whether lineups lock in, the starting
slots, each of my players' value over replacement, who is never dropped, the active roster and
free agents as `PlayerWeek`s, and the engine's greedy plan. Kept apart from `pipeline.weekly`
and `pipeline.daily` so neither imports the other.

The inputs are used in the order the sheet holds them. Both the weekly plan and the daily sheet
pass a copy sorted by player id (`by_player_id`), so an exact tie names the same move in both
and the daily run's logged call is the one the weekly run finds (ADRs 0042 and 0048).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from fantasy_helper.domain.league import LineupMode, RosterSlot
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.engine.streaming import StreamMove, plan_streams
from fantasy_helper.engine.valuation import replacement_levels, value_over_replacement
from fantasy_helper.facts.weekly import TeamWeek, WeeklySheet, WeekPlayer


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
    levels: dict[str, float]  # each starting slot's replacement level, from the free agents

    def vor_of(self, players: Iterable[WeekPlayer]) -> dict[UUID, float]:
        """Anyone's value over replacement on his season average, against the same free agent
        baseline as mine (ADR 0051 values rival players with it). Empty in categories leagues."""
        if not self.points:
            return {}
        return {
            p.player_id: value_over_replacement(_season(p), p.positions, self.slots, self.levels)
            for p in players
        }

    @property
    def moves_allowed(self) -> bool:
        """Streaming moves are planned only in daily-lineup points leagues."""
        return self.points and not self.lock_in


def _season(p: WeekPlayer) -> float:
    return p.season_per_game if p.season_per_game is not None else p.per_game


def _sorted(players: Iterable[WeekPlayer]) -> tuple[WeekPlayer, ...]:
    return tuple(sorted(players, key=lambda p: p.player_id))


def by_player_id(ws: WeeklySheet) -> WeeklySheet:
    """A copy of the week with my players and the free agents sorted by player id: database row
    order isn't fixed and could decide ties (ADR 0042). The streaming plan and the lineups its
    calls are graded against come from this copy, in the weekly run and the daily one alike."""
    return replace(
        ws,
        mine=team_by_player_id(ws.mine),
        free_agents=_sorted(ws.free_agents),
    )


def team_by_player_id(team: TeamWeek) -> TeamWeek:
    return replace(team, players=_sorted(team.players))


def protected_from_drops(players: Sequence[WeekPlayer], vor: dict[UUID, float]) -> frozenset[UUID]:
    """Players never suggested as drops: anyone above replacement on his season average, and
    anyone without one yet (fewer than 3 games: back from injury, a rookie), whose value can't
    be judged from a week with no games."""
    return frozenset(
        p.player_id for p in players if p.season_per_game is None or vor.get(p.player_id, 0) > 0
    )


def my_values(ws: WeeklySheet) -> tuple[dict[UUID, float], dict[str, float]]:
    """Each of my players' value over replacement on his season average, and each starting slot's
    replacement level. Value over replacement means points: categories leagues get none (P9)."""
    slots = ws.rules.roster_slots
    levels = replacement_levels([(fa.positions, fa.per_game) for fa in ws.free_agents], slots)
    if not ws.rules.scoring.weights:
        return {}, levels
    return {
        p.player_id: value_over_replacement(_season(p), p.positions, slots, levels)
        for p in ws.mine.players
    }, levels


def stream_setup(ws: WeeklySheet) -> StreamSetup:
    points = bool(ws.rules.scoring.weights)
    lock_in = ws.rules.lineup_mode is LineupMode.LOCK_IN
    slots = ws.rules.roster_slots
    vor, levels = my_values(ws)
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
        levels=levels,
    )
