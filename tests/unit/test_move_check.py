"""Scoring moves named by hand (M4 A8, ADR 0050): the same numbers as the engine's own moves."""

from datetime import date
from uuid import uuid4

import pytest
from hypothesis import given, settings
from mcp.server.fastmcp.exceptions import ToolError

from fantasy_helper.domain.league import (
    CategoryRule,
    LeagueRules,
    LineupMode,
    RosterSlot,
    ScoringRules,
    ScoringType,
)
from fantasy_helper.domain.stats import Stat
from fantasy_helper.engine.move_check import Swap, check_swaps, roster_after
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.mcp_server.scope import LeagueScope, ToolScope
from fantasy_helper.mcp_server.server import MoveIn, ToolServer
from tests.unit.test_stream_sets import MON, PG, SF, SLOTS, TUE, WED, points, score, week, worlds


@settings(max_examples=200, deadline=None)
@given(worlds)
def test_every_engine_move_and_set_scores_exactly_the_engines_numbers(
    world: tuple[list[PlayerWeek], list[PlayerWeek], int, int],
) -> None:
    mine, free, _, _ = world
    scored = score(world)
    by_id = {p.player_id: p for p in free}
    moves = {m.id: m for m in scored.moves}
    for m in scored.moves:
        (alone,) = check_swaps(mine, SLOTS, [Swap(by_id[m.add], m.drop)]).each
        assert (alone.gain, alone.games_added, alone.points) == (m.gain, m.games_added, m.points)
    for s in scored.sets:
        swaps = [Swap(by_id[moves[i].add], moves[i].drop) for i in s.move_ids]
        check = check_swaps(mine, SLOTS, swaps)
        assert check.no_move_points == scored.no_move_points
        assert check.together.points == s.points  # exactly: same players, same order, same float


def test_a_later_day_keeps_the_drops_earlier_games_and_the_adds_later_ones() -> None:
    # One UTIL slot that matters (C is empty: nobody here is a C). Mine plays Mon to Wed for 10;
    # the free agent plays Mon to Wed for 25. Dropping on Tuesday: Mon is mine, Tue and Wed his.
    slots = (RosterSlot.named("UTIL", 1), RosterSlot.named("BENCH", 3))
    mine = week(PG, (MON, 10.0), (TUE, 10.0), (WED, 10.0))
    fa = week(SF, (MON, 25.0), (TUE, 25.0), (WED, 25.0))
    today = check_swaps([mine], slots, [Swap(fa, mine.player_id)])
    tuesday = check_swaps([mine], slots, [Swap(fa, mine.player_id, TUE)])
    assert today.no_move_points == pytest.approx(30.0)
    assert today.each[0].gain == pytest.approx(45.0)
    assert tuesday.each[0].gain == pytest.approx(30.0)
    assert tuesday.each[0].games_added == 0  # three started games either way
    after = roster_after([mine], [Swap(fa, mine.player_id, TUE)])
    assert {p.player_id: [d for d, _ in p.games] for p in after} == {
        mine.player_id: [MON],
        fa.player_id: [TUE, WED],
    }


def test_a_drop_with_no_game_before_the_day_leaves_the_roster() -> None:
    mine = week(PG, (WED, 10.0))
    fa = week(SF, (TUE, 5.0))
    assert [p.player_id for p in roster_after([mine], [Swap(fa, mine.player_id, TUE)])] == [
        fa.player_id
    ]


def test_dropping_someone_off_the_roster_only_adds() -> None:
    mine = week(PG, (MON, 10.0))
    fa = week(SF, (MON, 5.0))
    check = check_swaps([mine], SLOTS, [Swap(fa, uuid4())])
    assert check.each[0].points == pytest.approx(points([mine, fa]))


def test_a_player_added_twice_or_already_rostered_is_a_bug() -> None:
    a, b = week(PG, (MON, 10.0)), week(SF, (MON, 5.0))
    with pytest.raises(ValueError, match="twice"):
        roster_after([a], [Swap(b, a.player_id), Swap(b, uuid4())])
    with pytest.raises(ValueError, match="already on the roster"):
        roster_after([a], [Swap(a, uuid4())])


def scope(rules: LeagueRules | None) -> tuple[ToolServer, str]:
    league = LeagueScope(id=uuid4(), name="L", platform="espn", my_team_external_id="1",
                         settings_version=None if rules is None else 1, rules=rules)  # fmt: skip
    return ToolServer(None, ToolScope(user_id=uuid4(), leagues={league.id: league})), str(league.id)


POINTS = ScoringRules(scoring_type=ScoringType.POINTS, weights={Stat.POINTS: 1})
CATEGORIES = ScoringRules(
    scoring_type=ScoringType.CATEGORIES, categories=(CategoryRule(name="PTS", stat=Stat.POINTS),)
)


def rules(scoring: ScoringRules, mode: LineupMode) -> LeagueRules:
    return LeagueRules(team_count=10, scoring=scoring, lineup_mode=mode, roster_slots=SLOTS)


MOVE = [MoveIn(add_id=str(uuid4()), drop_id=str(uuid4()))]


@pytest.mark.parametrize(
    ("rules", "message"),
    [
        (None, "settings aren't loaded"),
        (rules(POINTS, LineupMode.LOCK_IN), "lock in"),
        (rules(CATEGORIES, LineupMode.DAILY), "categories league"),
    ],
)
def test_leagues_the_engine_makes_no_moves_in_are_refused_before_any_read(
    rules: LeagueRules | None, message: str
) -> None:
    tools, league_id = scope(rules)
    with pytest.raises(ToolError, match=message):
        tools.evaluate_move(MOVE, league_id)


def test_bad_move_lists_are_refused_before_any_read() -> None:
    tools, league_id = scope(None)
    with pytest.raises(ToolError, match="1 to 3"):
        tools.evaluate_move([], league_id)
    with pytest.raises(ToolError, match="1 to 3"):
        tools.evaluate_move(MOVE * 4, league_id)


def test_the_move_day_is_a_date() -> None:
    move = MoveIn.model_validate({"add_id": "a", "drop_id": "b", "day": "2026-11-03"})
    assert move.day == date(2026, 11, 3)
