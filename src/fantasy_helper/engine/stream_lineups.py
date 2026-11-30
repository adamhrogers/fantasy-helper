"""Which player-days each lineup would start, for every streaming move. Pure functions.

A streaming call is graded later by the real points of the lineup its move would have started,
against the simple baseline's move and against making no move. Those lineups can't be rebuilt
after the fact, so they're saved with the call. Rosters are built in the same order
`plan_streams` builds them, so ties break the same way and the engine lineup minus the no-move
lineup is exactly that move's gain.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from fantasy_helper.domain.league import RosterSlot
from fantasy_helper.engine.schedule import PlayerWeek, project_week

Lineup = dict[UUID, tuple[date, ...]]  # the days each player would be started


@dataclass(frozen=True)
class MoveLineups:
    no_move: Lineup  # the roster after the earlier moves, unchanged
    engine: Lineup  # that roster with this move made
    baseline: Lineup | None  # the same drop, but the baseline's add; None where it can't be built


def move_lineups(
    roster: Sequence[PlayerWeek],
    free_agents: Sequence[PlayerWeek],
    slots: Sequence[RosterSlot],
    moves: Sequence[tuple[UUID, UUID]],
    *,
    baseline_add: UUID | None,
) -> list[MoveLineups]:
    """One `MoveLineups` per (add, drop) move, replayed in order. Raises on an add or drop that
    can't be found: that is a bug in the caller, never something to skip."""
    fa_by_id = {fa.player_id: fa for fa in free_agents}
    baseline_week = fa_by_id.get(baseline_add) if baseline_add is not None else None
    current = list(roster)
    added_before: set[UUID] = set()
    out: list[MoveLineups] = []
    for add, drop in moves:
        if add not in fa_by_id:
            raise ValueError(f"streaming add {add} is not among the free agents")
        if not any(p.player_id == drop for p in current):
            raise ValueError(f"streaming drop {drop} is not on the roster at that point")
        others = [p for p in current if p.player_id != drop]
        engine_roster = [*others, fa_by_id[add]]
        baseline: Lineup | None = None
        if (
            baseline_week is not None
            and baseline_week.player_id not in added_before
            and all(p.player_id != baseline_week.player_id for p in current)
        ):
            baseline = (
                project_week(engine_roster, slots).started
                if baseline_week.player_id == add
                else project_week([*others, baseline_week], slots).started
            )
        out.append(
            MoveLineups(
                no_move=project_week(current, slots).started,
                engine=project_week(engine_roster, slots).started,
                baseline=baseline,
            )
        )
        added_before.add(add)
        current = engine_roster
    return out
