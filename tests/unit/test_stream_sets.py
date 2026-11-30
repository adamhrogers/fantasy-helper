"""Scored streaming moves and the totals for every allowed set of them (M4 A5, ADR 0042)."""

import random
from datetime import UTC, date, datetime
from itertools import combinations, permutations
from uuid import UUID, uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fantasy_helper.domain.facts import (
    DailyFactSheet,
    FactAdds,
    FactMoveSet,
    FactScoredMove,
    MoveChoiceError,
    MoveStatus,
)
from fantasy_helper.domain.league import RosterSlot
from fantasy_helper.domain.player import Position
from fantasy_helper.engine.distributions import GameDistribution
from fantasy_helper.engine.schedule import PlayerWeek, project_week
from fantasy_helper.engine.stream_sets import MAX_MOVES, ScoredMoves, score_moves
from fantasy_helper.engine.streaming import StreamMove, plan_streams

C, PG, SF = (Position.C,), (Position.PG,), (Position.SF,)
MON, TUE, WED = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 4)
SLOTS = (RosterSlot.named("C", 1), RosterSlot.named("UTIL", 1), RosterSlot.named("BENCH", 3))
NONE: frozenset[UUID] = frozenset()


def week(positions: tuple[Position, ...], *games: tuple[date, float]) -> PlayerWeek:
    return PlayerWeek(
        uuid4(), positions, tuple((d, GameDistribution(m, 0.3 * m)) for d, m in games)
    )


def points(players: list[PlayerWeek]) -> float:
    return project_week(sorted(players, key=lambda p: p.player_id), SLOTS).points


def sheet(scored: ScoredMoves, adds_left: int, min_gain: float = 1.0) -> DailyFactSheet:
    """A daily sheet holding just these moves, to price choices with `step_gains`."""
    return DailyFactSheet(
        league_id=UUID(int=1),
        for_date=TUE,
        week=1,
        as_of=datetime(2026, 11, 3, 12, tzinfo=UTC),
        settings_version=1,
        points_league=True,
        lock_in=False,
        adds=FactAdds(allowed=max(adds_left, 0), left=adds_left),
        move_status=MoveStatus.SCORED if scored.moves else MoveStatus.NONE_FOUND,
        min_gain=min_gain,
        no_move_points=scored.no_move_points if scored.moves else None,
        moves=tuple(
            FactScoredMove(
                id=m.id, add=m.add, add_name="a", drop=m.drop, drop_name="d", gain=m.gain,
                games_added=m.games_added,
            )
            for m in scored.moves
        ),
        move_sets=tuple(FactMoveSet(move_ids=s.move_ids, points=s.points) for s in scored.sets),
    )  # fmt: skip


games = st.lists(
    st.tuples(st.sampled_from([MON, TUE, WED]), st.floats(0.5, 60)),
    max_size=3,
    unique_by=lambda g: g[0],
)
players = st.builds(lambda pos, gs: week(pos, *gs), st.sampled_from([C, PG, SF]), games)
free_agents = st.builds(
    lambda pos, gs: week(pos, *gs),
    st.sampled_from([C, PG, SF]),
    st.lists(
        st.tuples(st.sampled_from([MON, TUE, WED]), st.floats(0.5, 60)),
        min_size=1,
        max_size=3,
        unique_by=lambda g: g[0],
    ),
)
# My roster ends with idle and weak players, so most worlds have moves worth making and sets
# of several of them (the first `kept` players are never dropped).
worlds = st.tuples(
    st.builds(
        lambda mine, n_idle: [*mine, *(week(SF) for _ in range(n_idle))],
        st.lists(players, min_size=1, max_size=3),
        st.integers(1, 3),
    ),
    st.lists(free_agents, min_size=2, max_size=6),
    st.integers(0, 4),
    st.integers(0, 1),  # how many of my players are kept
)


def score(world: tuple[list[PlayerWeek], list[PlayerWeek], int, int]) -> ScoredMoves:
    mine, free, adds_left, kept = world
    keep = frozenset(p.player_id for p in mine[:kept])
    plan = plan_streams(mine, free, SLOTS, adds_left=adds_left, keep=keep)
    return score_moves(mine, free, SLOTS, adds_left=adds_left, keep=keep, plan=plan)


@settings(max_examples=200, deadline=None)
@given(worlds)
def test_every_stored_total_is_that_rosters_own_projection(
    world: tuple[list[PlayerWeek], list[PlayerWeek], int, int],
) -> None:
    mine, free, _, kept = world
    scored = score(world)
    assert scored.no_move_points == pytest.approx(points(mine), abs=1e-9)
    by_id = {p.player_id: p for p in (*mine, *free)}
    moves = {m.id: m for m in scored.moves}
    for m in scored.moves:
        assert m.gain >= 1.0
        assert m.drop not in {p.player_id for p in mine[:kept]}
    for s in scored.sets:
        drops = {moves[i].drop for i in s.move_ids}
        roster = [p for p in mine if p.player_id not in drops]
        roster += [by_id[moves[i].add] for i in s.move_ids]
        assert s.points == pytest.approx(points(roster), abs=1e-9)


@settings(max_examples=200, deadline=None)
@given(worlds)
def test_the_table_holds_exactly_the_allowed_sets(
    world: tuple[list[PlayerWeek], list[PlayerWeek], int, int],
) -> None:
    scored = score(world)
    adds_left = world[2]
    assert len(scored.moves) <= MAX_MOVES
    assert len(scored.sets) <= 63
    brute = set()
    for size in range(1, len(scored.moves) + 1):
        for combo in combinations(scored.moves, size):
            shares = len({m.add for m in combo}) < size or len({m.drop for m in combo}) < size
            if size <= adds_left and not shares:
                brute.add(tuple(sorted(m.id for m in combo)))
    keys = [s.move_ids for s in scored.sets]
    assert len(keys) == len(set(keys))
    assert set(keys) == brute


@settings(max_examples=150, deadline=None)
@given(worlds, st.randoms(use_true_random=False))
def test_shuffled_inputs_give_exactly_the_same_result(
    world: tuple[list[PlayerWeek], list[PlayerWeek], int, int], rnd: random.Random
) -> None:
    mine, free, adds_left, kept = world
    keep = frozenset(p.player_id for p in mine[:kept])
    plan = plan_streams(mine, free, SLOTS, adds_left=adds_left, keep=keep)
    first = score_moves(mine, free, SLOTS, adds_left=adds_left, keep=keep, plan=plan)
    mine2, free2 = list(mine), list(free)
    rnd.shuffle(mine2)
    rnd.shuffle(free2)
    again = score_moves(mine2, free2, SLOTS, adds_left=adds_left, keep=keep, plan=plan)
    assert again == first  # exactly: same floats, same ids


def test_ties_at_the_shortlist_cutoff_fall_the_same_way_whatever_the_order() -> None:
    mine = [week(C, (MON, 40.0)), week(PG, (MON, 30.0)), week(SF)]
    tied = [week(SF, (TUE, 20.0)) for _ in range(5)]  # all equal: only 2 make the shortlist
    results = set()
    for seed in range(10):
        order = list(tied)
        random.Random(seed).shuffle(order)  # noqa: S311
        scored = score_moves(mine, order, SLOTS, adds_left=2, keep=NONE, plan=(), shortlist=2)
        results.add(tuple((m.add, m.drop) for m in scored.moves))
    assert len(results) == 1


@settings(max_examples=150, deadline=None)
@given(worlds)
def test_every_order_of_every_set_is_priced_or_rejected_correctly(
    world: tuple[list[PlayerWeek], list[PlayerWeek], int, int],
) -> None:
    mine, free, adds_left, _ = world
    scored = score(world)
    if not scored.moves:
        return
    fs = sheet(scored, adds_left)
    by_id = {p.player_id: p for p in (*mine, *free)}
    moves = {m.id: m for m in scored.moves}
    totals = {s.move_ids: s.points for s in scored.sets}
    for key in totals:
        for order in permutations(key):
            roster = list(mine)
            direct = []
            for mid in order:
                before = points(roster)
                roster = [p for p in roster if p.player_id != moves[mid].drop]
                roster.append(by_id[moves[mid].add])
                direct.append(points(roster) - before)
            try:
                gains = fs.step_gains(order)
            except MoveChoiceError:
                # Rejected only for a step below the minimum, after steps that weren't.
                low = next(i for i, g in enumerate(direct) if g < 1.0 + 1e-9)
                assert direct[low] < 1.0 + 1e-9
                continue
            assert gains == pytest.approx(direct, abs=1e-9)
            assert all(g >= 1.0 for g in gains)
            assert sum(gains) == pytest.approx(totals[key] - scored.no_move_points, abs=1e-9)


def test_a_gain_of_exactly_the_minimum_is_allowed() -> None:
    idle = week(SF)
    mine = [week(C, (MON, 40.0)), week(PG, (MON, 30.0)), idle]
    one_point = week(SF, (TUE, 1.0))
    scored = score_moves(mine, [one_point], SLOTS, adds_left=1, keep=NONE, plan=())
    (m,) = scored.moves
    assert (m.add, m.drop, m.gain) == (one_point.player_id, idle.player_id, 1.0)
    assert sheet(scored, 1).step_gains(["m1"]) == (1.0,)


def test_variety_brings_in_a_second_drop_when_the_top_six_share_one() -> None:
    big, guard = week(C, (MON, 40.0)), week(PG, (MON, 30.0))
    idle, weak = week(SF), week(SF, (WED, 30.0))
    free = [week(SF, (TUE, 100.0 - i)) for i in range(8)]
    keep = frozenset({big.player_id, guard.player_id})
    mine = [big, guard, idle, weak]
    plan = plan_streams(mine, free, SLOTS, adds_left=2, keep=keep)
    scored = score_moves(mine, free, SLOTS, adds_left=2, keep=keep, plan=plan)
    assert len(scored.moves) == MAX_MOVES
    assert {m.drop for m in scored.moves} == {idle.player_id, weak.player_id}
    # By gain alone, the top six would all drop the idle player and none could be combined.
    assert any(len(s.move_ids) == 2 for s in scored.sets)


def test_an_engine_plan_that_drops_its_own_add_keeps_only_what_can_be_scored() -> None:
    idle = week(SF)
    mine = [week(C, (MON, 40.0)), week(PG, (MON, 30.0)), idle]
    a, b = week(SF, (TUE, 20.0)), week(SF, (TUE, 30.0), (WED, 30.0))
    plan = [
        StreamMove(a.player_id, idle.player_id, 20.0, 1),
        StreamMove(b.player_id, a.player_id, 40.0, 1),
    ]
    scored = score_moves(mine, [a, b], SLOTS, adds_left=2, keep=NONE, plan=plan)
    pairs = {(m.add, m.drop) for m in scored.moves}
    assert (a.player_id, idle.player_id) in pairs
    assert (b.player_id, a.player_id) not in pairs  # a isn't on today's roster
    assert {(b.player_id, idle.player_id)} <= pairs


def test_one_add_left_gives_only_single_moves() -> None:
    mine = [week(C, (MON, 40.0)), week(PG, (MON, 30.0)), week(SF), week(SF)]
    free = [week(SF, (TUE, 20.0 + i)) for i in range(4)]
    scored = score_moves(mine, free, SLOTS, adds_left=1, keep=NONE, plan=())
    assert scored.moves
    assert all(len(s.move_ids) == 1 for s in scored.sets)
    assert len(scored.sets) == len(scored.moves)


def test_more_than_six_adds_left_still_stops_at_six_moves() -> None:
    mine = [week(C, (MON, 40.0)), week(PG, (MON, 30.0)), *(week(SF) for _ in range(3))]
    days = [MON, TUE, WED]
    free = [week(C, (days[i % 3], 10.0 + i)) for i in range(10)]
    scored = score_moves(mine, free, SLOTS, adds_left=9, keep=NONE, plan=())
    assert len(scored.moves) <= MAX_MOVES
    assert len(scored.sets) <= 63
    assert max(len(s.move_ids) for s in scored.sets) <= MAX_MOVES
    assert score_moves(mine, free, SLOTS, adds_left=0, keep=NONE, plan=()).moves == ()


def test_each_kind_of_invalid_choice_is_rejected() -> None:
    big, guard = week(C, (MON, 40.0)), week(PG, (MON, 30.0))
    idle, idle2 = week(SF), week(SF)
    x, y = week(SF, (TUE, 30.0)), week(C, (WED, 25.0))
    mine = [big, guard, idle, idle2]
    keep = frozenset({big.player_id, guard.player_id})
    scored = score_moves(mine, [x, y], SLOTS, adds_left=1, keep=keep, plan=())
    fs = sheet(scored, 1)
    by_pair = {(m.add, m.drop): m.id for m in scored.moves}
    first, second = by_pair[(x.player_id, idle.player_id)], by_pair[(y.player_id, idle2.player_id)]
    with pytest.raises(MoveChoiceError, match="unknown"):
        fs.step_gains(["m9"])
    with pytest.raises(MoveChoiceError, match="twice"):
        fs.step_gains([first, first])
    with pytest.raises(MoveChoiceError, match="can't all be made"):
        fs.step_gains([first, second])  # one add left
    shared = by_pair[(x.player_id, idle2.player_id)]
    two = sheet(score_moves(mine, [x, y], SLOTS, adds_left=2, keep=keep, plan=()), 2)
    with pytest.raises(MoveChoiceError, match="can't all be made"):
        two.step_gains([first, shared])  # both add the same player
    assert two.step_gains([first, second]) == pytest.approx((30.0, 25.0))
    # A step that falls below the minimum after another move is rejected.
    z = week(SF, (TUE, 30.5))
    low = sheet(score_moves(mine, [x, z], SLOTS, adds_left=2, keep=keep, plan=()), 2)
    ids = {(m.add, m.drop): m.id for m in low.moves}
    with pytest.raises(MoveChoiceError, match="less than"):
        low.step_gains([ids[(z.player_id, idle.player_id)], ids[(x.player_id, idle2.player_id)]])
