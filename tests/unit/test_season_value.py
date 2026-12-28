"""The rest of season estimate and the adds that follow (ADR 0061)."""

from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fantasy_helper.domain.league import RosterSlot
from fantasy_helper.domain.player import Position
from fantasy_helper.engine.season_value import (
    GAP_KEPT,
    HALF_LIFE_GAMES,
    MIN_GAP,
    MOST_MOVES,
    PROJECTION_WEIGHT,
    Outlook,
    SeasonAdd,
    fringe,
    rest_of_season,
    season_adds,
)

C, PG = (Position.C,), (Position.PG,)
SLOTS = (RosterSlot.named("C", 1), RosterSlot.named("UTIL", 1), RosterSlot.named("BENCH", 3))
SPREAD = 10.0


def who(n: int, value: float, positions: tuple[Position, ...] = PG) -> Outlook:
    return Outlook(UUID(int=n), positions, {"points": value})


def adds(mine: list[Outlook], free: list[Outlook], keep: tuple[int, ...] = ()) -> list[SeasonAdd]:
    droppable = frozenset(p.player_id for p in mine) - {UUID(int=n) for n in keep}
    return season_adds(mine, free, SLOTS, droppable=droppable, spread=SPREAD)


def pairs(moves: list[SeasonAdd]) -> list[tuple[int, int]]:
    return [(m.add.player_id.int, m.drop.player_id.int) for m in moves]


def test_a_game_one_half_life_ago_counts_half_as_much_as_the_latest() -> None:
    games = [{"points": 40.0}, *[{"points": 0.0}] * int(HALF_LIFE_GAMES)]
    weights = [0.5 ** (i / HALF_LIFE_GAMES) for i in range(len(games))]
    assert rest_of_season(games, None)["points"] == pytest.approx(40 * 0.5 / sum(weights))


def test_the_projection_counts_as_a_few_games() -> None:
    value = rest_of_season([{"points": 50.0}], {"points": 20.0})["points"]
    assert value == pytest.approx((50 + PROJECTION_WEIGHT * 20) / (1 + PROJECTION_WEIGHT))
    assert rest_of_season([], {"points": 20.0}) == {"points": 20.0}
    assert rest_of_season([], None) == {}


def test_a_player_nobody_projects_is_taken_for_a_fringe_player() -> None:
    projections = [{"points": float(p)} for p in (50, 40, 10, 30, 20, 45, 35, 25, 15, 5)]
    assert fringe(projections) == {"points": 7.5}  # the lowest fifth: 5 and 10
    assert fringe([{"points": 12.0}]) == {"points": 12.0}
    assert fringe([]) == {}


def test_recent_games_move_the_estimate_more_than_old_ones() -> None:
    hot = rest_of_season([{"points": p} for p in (10.0,) * 20 + (60.0,) * 3], {"points": 15.0})
    cold = rest_of_season([{"points": p} for p in (60.0,) * 3 + (10.0,) * 20], {"points": 15.0})
    assert hot["points"] > cold["points"] + 4


@given(st.lists(st.floats(-20, 100), min_size=1, max_size=40), st.floats(0, 60))
def test_the_estimate_stays_between_the_lowest_and_highest_number(
    games: list[float], projection: float
) -> None:
    value = rest_of_season([{"points": g} for g in games], {"points": projection})["points"]
    everything = [*games, projection]
    assert min(everything) - 1e-9 <= value <= max(everything) + 1e-9


def test_the_best_free_agent_replaces_my_least_valuable_player() -> None:
    moves = adds([who(1, 40), who(2, 15), who(3, 20)], [who(10, 25), who(11, 30)])
    assert pairs(moves) == [(11, 2), (10, 3)]
    assert moves[0].gain == pytest.approx(GAP_KEPT * 15)
    assert 0.5 < moves[1].ahead < moves[0].ahead < 1


def test_a_small_gap_is_no_reason_to_move() -> None:
    just_under = MIN_GAP * SPREAD - 0.01
    assert adds([who(1, 20)], [who(10, 20 + just_under)]) == []
    assert len(adds([who(1, 20)], [who(10, 20 + just_under + 0.02)])) == 1
    assert season_adds([who(1, 1)], [who(2, 9)], SLOTS, droppable=frozenset(), spread=0) == []


def test_a_player_who_cant_be_judged_is_never_the_drop() -> None:
    assert pairs(adds([who(1, 5), who(2, 20)], [who(10, 40)], keep=(1,))) == [(10, 2)]
    assert adds([who(1, 5)], [who(10, 40)], keep=(1,)) == []


def test_the_only_center_isnt_dropped_for_a_guard() -> None:
    mine = [who(1, 10, C), who(2, 30), who(3, 35)]
    assert pairs(adds(mine, [who(10, 45)])) == [(10, 2)]  # the next lowest goes instead
    assert pairs(adds(mine, [who(10, 45, C)])) == [(10, 1)]


def test_at_most_a_few_moves_and_ties_go_to_the_lower_id() -> None:
    mine = [who(n, 10) for n in range(1, 7)]
    free = [who(n, 40) for n in range(10, 16)]
    assert pairs(adds(mine[::-1], free[::-1])) == [(10, 1), (11, 2), (12, 3)]
    assert MOST_MOVES == 3


values = st.lists(st.floats(0, 60), min_size=0, max_size=8)


@given(values, values)
def test_every_move_gains_and_no_player_is_in_two(mine: list[float], free: list[float]) -> None:
    moves = adds(
        [who(i, v) for i, v in enumerate(mine, 1)], [who(i, v) for i, v in enumerate(free, 100)]
    )
    ids = [p for pair in pairs(moves) for p in pair]
    assert len(ids) == len(set(ids))
    assert all(m.gain >= GAP_KEPT * MIN_GAP * SPREAD - 1e-9 for m in moves)
