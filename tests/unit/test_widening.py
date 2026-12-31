"""How far finals land from the projection, and what that does to the spread (ADR 0070)."""

from datetime import date, timedelta
from uuid import uuid4

import pytest

from fantasy_helper.engine.win_probability import spread_widening
from fantasy_helper.facts.widening import misses
from fantasy_helper.storage.tables import TeamForecastRow

LEAGUE = uuid4()
MONDAY = date(2026, 12, 7)


def morning(
    day: date, team: str, opponent: str, points: float, *, period: int = 8,
    variance: float = 50.0,
) -> TeamForecastRow:  # fmt: skip
    return TeamForecastRow(
        league_id=LEAGUE, for_date=day, team_external_id=team, opponent_external_id=opponent,
        period=period, points=points, variance=variance,
    )  # fmt: skip


def test_a_league_starts_at_the_measured_number() -> None:
    assert spread_widening([], lock_in=False) == pytest.approx(1.3)
    assert spread_widening([], lock_in=True) == pytest.approx(2.0)


def test_its_own_weeks_move_it_a_little_at_a_time() -> None:
    # 35 matchups that missed by exactly the games' own spread pull it half way, in variance.
    assert spread_widening([1.0] * 35, lock_in=True) == pytest.approx(2.5**0.5)
    assert 1.3 < spread_widening([4.0] * 5, lock_in=False) < 1.5
    assert 1.0 < spread_widening([0.0] * 5, lock_in=False) < 1.3


def test_a_matchup_counts_once_over_all_its_mornings() -> None:
    days = (MONDAY, MONDAY + timedelta(days=1))
    rows = [r for d in days for r in (morning(d, "1", "2", 110), morning(d, "2", "1", 100))]
    # The margin was projected at 10 and ended at 30: 20 off, squared, over a variance of 100.
    assert misses(rows, {(8, "1"): 130.0, (8, "2"): 100.0}) == [pytest.approx(4.0)]


def test_a_matchup_without_both_finals_is_left_out() -> None:
    rows = [morning(MONDAY, "1", "2", 110), morning(MONDAY, "2", "1", 100)]
    assert misses(rows, {(8, "1"): 130.0}) == []
    assert misses(rows, {(8, "1"): 130.0, (8, "2"): 0.0}) == []
    assert misses(rows[:1], {(8, "1"): 130.0, (8, "2"): 100.0}) == []


def test_a_forecast_with_no_spread_is_left_out() -> None:
    rows = [morning(MONDAY, "1", "2", 9, variance=0), morning(MONDAY, "2", "1", 8, variance=0)]
    assert misses(rows, {(8, "1"): 9.0, (8, "2"): 9.0}) == []
