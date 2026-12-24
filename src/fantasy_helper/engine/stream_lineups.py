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


def choice_lineups(
    roster: Sequence[PlayerWeek],
    free_agents: Sequence[PlayerWeek],
    slots: Sequence[RosterSlot],
    moves: Sequence[tuple[UUID, UUID]],
    plan: Sequence[tuple[UUID, UUID]],
) -> list[MoveLineups]:
    """The lineups for another chooser's moves (the AI's), each graded against the engine's own
    move at the same rank (ADR 0046). `moves` is replayed in order, as in `move_lineups`; `engine`
    is the lineup with the chooser's move made, the name every graded call uses for its own.

    `baseline` is the same roster with the engine's move at that rank instead. Where the engine
    made fewer moves it is the no-move lineup. It is None where the engine's move can't be made
    from that roster: the chooser already made it, added its player or dropped its drop."""
    fa_by_id = {fa.player_id: fa for fa in free_agents}
    current = list(roster)
    out: list[MoveLineups] = []
    for rank, (add, drop) in enumerate(moves):
        after = _swap(current, fa_by_id, add, drop)
        if after is None:
            raise ValueError(f"the move add {add}, drop {drop} can't be made at that point")
        no_move = project_week(current, slots).started
        engine = project_week(after, slots).started
        baseline: Lineup | None
        if rank >= len(plan):
            baseline = no_move
        elif plan[rank] == (add, drop):
            baseline = engine
        else:
            instead = _swap(current, fa_by_id, *plan[rank])
            baseline = None if instead is None else project_week(instead, slots).started
        out.append(MoveLineups(no_move=no_move, engine=engine, baseline=baseline))
        current = after
    return out


def _swap(
    roster: Sequence[PlayerWeek], fa_by_id: dict[UUID, PlayerWeek], add: UUID, drop: UUID
) -> list[PlayerWeek] | None:
    """The roster with `drop` out and `add` in at the end, or None when that can't be done."""
    held = {p.player_id for p in roster}
    if add not in fa_by_id or add in held or drop not in held:
        return None
    return [*(p for p in roster if p.player_id != drop), fa_by_id[add]]
