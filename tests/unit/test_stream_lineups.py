"""The lineups saved with each streaming call: hand-worked cases, and the check that they add up
to the gain the planner computed.

Slots in the small cases: one C, one UTIL, three on the bench. A game's expected points are its
mean here (the play probability is 1 unless a test says otherwise).
"""

import json
from datetime import date
from itertools import pairwise
from typing import cast
from uuid import UUID, uuid4

import pytest

from fantasy_helper.domain.league import RosterSlot
from fantasy_helper.domain.player import Position
from fantasy_helper.engine.distributions import GameDistribution
from fantasy_helper.engine.schedule import PlayerWeek, project_week
from fantasy_helper.engine.stream_lineups import MoveLineups, choice_lineups, move_lineups
from fantasy_helper.engine.streaming import plan_streams
from fantasy_helper.pipeline.stream_calls import lineups_json

C, PG, SF = (Position.C,), (Position.PG,), (Position.SF,)
MON, TUE, WED = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 4)
SLOTS = (RosterSlot.named("C", 1), RosterSlot.named("UTIL", 1), RosterSlot.named("BENCH", 3))
WIDE = (RosterSlot.named("UTIL", 3), RosterSlot.named("BENCH", 2))


def week(
    positions: tuple[Position, ...], *games: tuple[date, float], play: float = 1.0
) -> PlayerWeek:
    return PlayerWeek(
        uuid4(), positions, tuple((d, GameDistribution(m, 0.3 * m, play)) for d, m in games)
    )


def points(lineup: dict[UUID, tuple[date, ...]], everyone: list[PlayerWeek]) -> float:
    """Expected points from saved player-days alone."""
    by_id = {p.player_id: dict(p.games) for p in everyone}
    return sum(by_id[pid][day].expected for pid, days in lineup.items() for day in days)


def world() -> tuple[list[PlayerWeek], list[PlayerWeek]]:
    big, guard, idle = week(C, (MON, 40.0)), week(PG, (MON, 30.0)), week(SF)
    w1 = week(SF, (TUE, 26.0), (WED, 24.0))
    w2 = week(PG, (TUE, 22.0))
    top = week(PG, (MON, 50.0))  # the baseline's pick: the best single game
    return [big, guard, idle], [w1, w2, top]


def test_hand_worked_lineups_for_a_move_that_builds_on_an_earlier_one() -> None:
    roster, fas = world()
    big, guard, idle = roster
    w1, w2, top = fas
    # Move 1 adds w1 for idle; move 2 drops w1 (just added) for w2.
    moves = [(w1.player_id, idle.player_id), (w2.player_id, w1.player_id)]
    one, two = move_lineups(roster, fas, SLOTS, moves, baseline_add=top.player_id)
    # Move 1. Monday: big takes C, guard takes UTIL. w1 plays Tuesday and Wednesday, UTIL both.
    assert one.no_move == {big.player_id: (MON,), guard.player_id: (MON,)}
    assert one.engine == {
        big.player_id: (MON,),
        guard.player_id: (MON,),
        w1.player_id: (TUE, WED),
    }
    # Baseline: top (50) for idle: Monday UTIL goes to top over guard (30); nobody plays later.
    assert one.baseline == {big.player_id: (MON,), top.player_id: (MON,)}
    # Move 2 starts from [big, guard, w1]: w1 is dropped, w2 plays Tuesday instead.
    assert two.no_move == one.engine
    assert two.engine == {big.player_id: (MON,), guard.player_id: (MON,), w2.player_id: (TUE,)}
    assert two.baseline == {big.player_id: (MON,), top.player_id: (MON,)}


def test_the_baseline_is_the_engines_own_add() -> None:
    roster, fas = world()
    idle = roster[2]
    w1 = fas[0]
    (one,) = move_lineups(
        roster, fas, SLOTS, [(w1.player_id, idle.player_id)], baseline_add=w1.player_id
    )
    assert one.baseline == one.engine


def test_no_baseline_given() -> None:
    roster, fas = world()
    (one,) = move_lineups(
        roster, fas, SLOTS, [(fas[0].player_id, roster[2].player_id)], baseline_add=None
    )
    assert one.baseline is None
    assert one.engine
    assert one.no_move


def test_a_baseline_added_by_an_earlier_move_is_none_even_if_dropped_again() -> None:
    roster, fas = world()
    _, guard, idle = roster
    w1, w2, _ = fas
    moves = [(w1.player_id, idle.player_id), (w2.player_id, w1.player_id)]
    one, two = move_lineups(roster, fas, SLOTS, moves, baseline_add=w1.player_id)
    assert one.baseline == one.engine  # his own add
    assert two.baseline is None  # added by move 1 (then dropped by move 2)
    # Added earlier and still on the roster: also None.
    three = move_lineups(
        roster, fas, SLOTS,
        [(w1.player_id, idle.player_id), (w2.player_id, guard.player_id)],
        baseline_add=w1.player_id,
    )[1]  # fmt: skip
    assert three.baseline is None


def test_a_baseline_already_on_the_roster_is_none_not_a_duplicate() -> None:
    roster, fas = world()
    _, guard, idle = roster
    twin = PlayerWeek(guard.player_id, guard.positions, guard.games)  # also in the free list
    (one,) = move_lineups(
        roster, [*fas, twin], SLOTS, [(fas[0].player_id, idle.player_id)],
        baseline_add=guard.player_id,
    )  # fmt: skip
    assert one.baseline is None


def test_the_baseline_comes_from_the_whole_free_agent_list_not_a_shortlist() -> None:
    # plan_streams only tries the 40 best; the baseline's pick can be outside them.
    roster, fas = world()
    pool = [week(PG, (TUE, 5.0 + i)) for i in range(45)]
    (one,) = move_lineups(
        roster, [*fas, *pool], SLOTS, [(fas[0].player_id, roster[2].player_id)],
        baseline_add=pool[0].player_id,
    )  # fmt: skip
    assert one.baseline is not None
    assert pool[0].player_id in one.baseline


def test_a_player_who_will_not_play_is_never_in_a_lineup() -> None:
    roster, fas = world()
    out = week(C, (MON, 99.0), play=0.0)
    (one,) = move_lineups(
        roster, [*fas, out], SLOTS, [(out.player_id, roster[2].player_id)],
        baseline_add=out.player_id,
    )  # fmt: skip
    for lineup in (one.no_move, one.engine, one.baseline):
        assert lineup is not None
        assert out.player_id not in lineup


def test_a_move_that_cannot_be_replayed_is_an_error() -> None:
    roster, fas = world()
    with pytest.raises(ValueError, match="free agents"):
        move_lineups(roster, fas, SLOTS, [(uuid4(), roster[2].player_id)], baseline_add=None)
    with pytest.raises(ValueError, match="roster"):
        move_lineups(roster, fas, SLOTS, [(fas[0].player_id, uuid4())], baseline_add=None)
    # A drop that an earlier move already dropped is gone from the roster.
    with pytest.raises(ValueError, match="roster"):
        move_lineups(
            roster, fas, SLOTS,
            [(fas[0].player_id, roster[2].player_id), (fas[1].player_id, roster[2].player_id)],
            baseline_add=None,
        )  # fmt: skip


def test_no_moves_no_lineups() -> None:
    roster, fas = world()
    assert move_lineups(roster, fas, SLOTS, [], baseline_add=None) == []


def test_the_saved_lineups_add_up_to_the_planned_gain_for_every_move() -> None:
    idle = [week(SF), week(PG), week(C)]
    star = week(C, (MON, 40.0))
    roster = [star, *idle]
    f1 = week(SF, (TUE, 30.0), (WED, 28.0))
    f2 = week(PG, (TUE, 25.0), (MON, 5.0))
    f3 = week(C, (WED, 20.0))
    fas = [f1, f2, f3]
    plan = plan_streams(roster, fas, WIDE, adds_left=3)
    assert len(plan) >= 2
    lines = move_lineups(roster, fas, WIDE, [(m.add, m.drop) for m in plan], baseline_add=None)
    everyone = [*roster, *fas]
    for move, lineup in zip(plan, lines, strict=True):
        gain = points(lineup.engine, everyone) - points(lineup.no_move, everyone)
        assert gain == pytest.approx(move.gain, abs=1e-9)
    # Each move builds on the one before: its no-move lineup is the previous engine lineup.
    for before, after in pairwise(lines):
        assert after.no_move == before.engine


def test_a_hand_built_plan_that_drops_an_earlier_add_matches_project_week() -> None:
    roster, fas = world()
    big, guard, idle = roster
    w1, w2, _ = fas
    moves = [(w1.player_id, idle.player_id), (w2.player_id, w1.player_id)]
    lines = move_lineups(roster, fas, SLOTS, moves, baseline_add=None)
    # The same rosters, built the way plan_streams builds them.
    after_one = [big, guard, w1]
    after_two = [big, guard, w2]
    assert lines[0].engine == project_week(after_one, SLOTS).started
    assert lines[1].no_move == project_week(after_one, SLOTS).started
    assert lines[1].engine == project_week(after_two, SLOTS).started
    everyone = [*roster, *fas]
    for line, move_gain in zip(lines, (50.0, 22.0 - 50.0), strict=True):
        got = points(line.engine, everyone) - points(line.no_move, everyone)
        assert got == pytest.approx(move_gain)


def test_json_is_sorted_and_the_same_every_time() -> None:
    a, b = UUID(int=2), UUID(int=1)
    forward = MoveLineups(
        no_move={a: (WED, MON), b: (TUE,)}, engine={b: (TUE,), a: (MON,)}, baseline=None
    )
    backward = MoveLineups(
        no_move={b: (TUE,), a: (WED, MON)}, engine={a: (MON,), b: (TUE,)}, baseline=None
    )
    out = lineups_json(forward)
    assert out == {
        "no_move": {str(b): ["2026-11-03"], str(a): ["2026-11-02", "2026-11-04"]},
        "engine": {str(b): ["2026-11-03"], str(a): ["2026-11-02"]},
        "baseline": None,
    }
    assert json.dumps(out) == json.dumps(lineups_json(backward))
    assert list(cast(dict[str, object], out["no_move"])) == [str(b), str(a)]


def test_a_baseline_added_then_dropped_by_earlier_moves_is_none() -> None:
    # Three moves: w1 comes in, goes out again, and is then the baseline's pick. At move 3 he is
    # not on the roster, so only the "added by an earlier move" rule can return None.
    roster, fas = world()
    idle = roster[2]
    w1, w2, top = fas
    moves = [
        (w1.player_id, idle.player_id),
        (w2.player_id, w1.player_id),
        (top.player_id, w2.player_id),
    ]
    lines = move_lineups(roster, fas, SLOTS, moves, baseline_add=w1.player_id)
    assert lines[0].baseline == lines[0].engine  # his own add
    assert lines[1].baseline is None
    assert lines[2].baseline is None
    # Sanity: w1 is not on the roster before move 3, so this is not the on-roster rule.
    assert w1.player_id not in lines[2].no_move


UTIL_ONE = (RosterSlot.named("UTIL", 1), RosterSlot.named("BENCH", 2))


def test_a_tie_goes_to_the_player_already_on_the_roster() -> None:
    # Saved calls are never edited, so a tie must break the way plan_streams broke it: rostered
    # players come first, the added player last. One UTIL slot, three 30-point guards on Monday.
    rostered = week(PG, (MON, 30.0))
    idle = week(SF)
    added = week(PG, (MON, 30.0))
    other = week(PG, (MON, 30.0))
    roster = [rostered, idle]
    fas = [added, other]
    (engine_move,) = move_lineups(
        roster, fas, UTIL_ONE, [(added.player_id, idle.player_id)], baseline_add=other.player_id
    )
    assert engine_move.no_move == {rostered.player_id: (MON,)}
    assert engine_move.engine == {rostered.player_id: (MON,)}  # the tie stays with him
    assert engine_move.baseline == {rostered.player_id: (MON,)}
    # The same order as the planner's: it computes the gain from `[*others, fa]`.
    assert engine_move.engine == project_week([rostered, added], UTIL_ONE).started
    # And when the baseline's pick is the engine's add, both lineups agree.
    (same,) = move_lineups(
        roster, fas, UTIL_ONE, [(added.player_id, idle.player_id)], baseline_add=added.player_id
    )
    assert same.baseline == same.engine == {rostered.player_id: (MON,)}


def test_a_tie_goes_to_the_roster_for_a_later_move_too() -> None:
    # Move 2's roster is move 1's: [others..., first add]. A second 30-point add ties with him
    # and comes after him, so the earlier add keeps the slot.
    rostered = week(C, (TUE, 50.0))
    idle1, idle2 = week(SF), week(SF)
    first_add = week(PG, (MON, 30.0))
    second_add = week(PG, (MON, 30.0))
    roster = [rostered, idle1, idle2]
    fas = [first_add, second_add]
    one, two = move_lineups(
        roster, fas, UTIL_ONE,
        [(first_add.player_id, idle1.player_id), (second_add.player_id, idle2.player_id)],
        baseline_add=second_add.player_id,
    )  # fmt: skip
    assert one.engine == {rostered.player_id: (TUE,), first_add.player_id: (MON,)}
    assert two.no_move == one.engine
    assert two.engine == {rostered.player_id: (TUE,), first_add.player_id: (MON,)}
    assert two.baseline == two.engine


# --- another chooser's moves, against the engine's plan (ADR 0046) ------------------------------


def test_a_choice_that_matches_the_plan_has_the_plan_as_its_baseline() -> None:
    roster, fas = world()
    move = (fas[0].player_id, roster[2].player_id)
    (one,) = choice_lineups(roster, fas, SLOTS, [move], [move])
    (engine,) = move_lineups(roster, fas, SLOTS, [move], baseline_add=None)
    assert (one.no_move, one.engine) == (engine.no_move, engine.engine)
    assert one.baseline == one.engine


def test_a_different_choice_is_compared_with_the_engines_move_from_the_same_roster() -> None:
    roster, fas = world()
    big, guard, idle = roster
    w1, w2, _ = fas
    plan = [(w1.player_id, idle.player_id), (w2.player_id, guard.player_id)]
    # The chooser takes w2 first, for the same drop; then w1 for guard.
    one, two = choice_lineups(
        roster, fas, SLOTS, [(w2.player_id, idle.player_id), (w1.player_id, guard.player_id)], plan
    )
    monday = {big.player_id: (MON,), guard.player_id: (MON,)}
    assert one.no_move == monday
    assert one.engine == monday | {w2.player_id: (TUE,)}
    assert one.baseline == monday | {w1.player_id: (TUE, WED)}
    # Move 2 starts from the chooser's own first move. The plan's second move adds w2, who is
    # already there, so there is nothing to compare with.
    assert two.no_move == one.engine
    assert two.engine[w1.player_id] in ((TUE, WED), (WED,))
    assert two.baseline is None


def test_where_the_engine_stopped_the_baseline_is_making_no_move() -> None:
    roster, fas = world()
    (one,) = choice_lineups(roster, fas, SLOTS, [(fas[0].player_id, roster[2].player_id)], [])
    assert one.baseline == one.no_move
    assert one.engine != one.no_move


def test_a_choice_that_cannot_be_made_is_an_error_never_a_missing_lineup() -> None:
    roster, fas = world()
    with pytest.raises(ValueError, match="can't be made"):
        choice_lineups(roster, fas, SLOTS, [(uuid4(), roster[2].player_id)], [])
    move = (fas[0].player_id, roster[2].player_id)
    with pytest.raises(ValueError, match="can't be made"):
        choice_lineups(roster, fas, SLOTS, [move, move], [])
