"""Which matchup a day belongs to. The expected weeks are the platforms' own, read on 2026-12-25:
ESPN's public season data (the "Weekly" period type, by scoring day), and the weeks on the games
of Sleeper's schedule."""

from datetime import date, timedelta

import pytest

from fantasy_helper.domain.calendar import MatchupCalendar, espn_calendar

OPENING = date(2026, 10, 20)
LAST_GAMES = date(2027, 4, 11)


def days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


# 2026-27 without its All-Star break: no games February 19 to 24.
SEASON = [d for d in days(OPENING, LAST_GAMES) if not date(2027, 2, 19) <= d <= date(2027, 2, 24)]
ESPN = espn_calendar(OPENING, SEASON)
SLEEPER = MatchupCalendar(OPENING)


@pytest.mark.parametrize(
    ("week", "first", "last"),
    [
        (1, date(2026, 10, 20), date(2026, 10, 25)),
        (2, date(2026, 10, 26), date(2026, 11, 1)),
        (17, date(2027, 2, 8), date(2027, 2, 14)),
        (18, date(2027, 2, 15), date(2027, 2, 28)),  # the All-Star break
        (19, date(2027, 3, 1), date(2027, 3, 7)),
        (21, date(2027, 3, 15), date(2027, 3, 21)),  # the last matchup in both ESPN leagues
        (24, date(2027, 4, 5), date(2027, 4, 11)),
    ],
)
def test_espn_plays_the_all_star_break_as_one_matchup(week: int, first: date, last: date) -> None:
    assert ESPN.bounds(week) == (first, last)
    assert {ESPN.week_of(d) for d in days(first, last)} == {week}


@pytest.mark.parametrize(
    ("week", "first", "last"),
    [
        (18, date(2027, 2, 15), date(2027, 2, 21)),
        (19, date(2027, 2, 22), date(2027, 2, 28)),
        (20, date(2027, 3, 1), date(2027, 3, 7)),
    ],
)
def test_sleeper_plays_it_as_two(week: int, first: date, last: date) -> None:
    assert SLEEPER.bounds(week) == (first, last)
    assert {SLEEPER.week_of(d) for d in days(first, last)} == {week}


@pytest.mark.parametrize("calendar", [ESPN, SLEEPER])
def test_the_matchups_cover_every_day_once(calendar: MatchupCalendar) -> None:
    covered = [
        d for w in range(1, calendar.week_of(LAST_GAMES) + 1) for d in days(*calendar.bounds(w))
    ]
    assert covered == days(OPENING, LAST_GAMES)


def test_last_seasons_break_was_matchup_17() -> None:
    opening = date(2025, 10, 21)
    played = [d for d in days(opening, date(2026, 4, 12))
              if not date(2026, 2, 13) <= d <= date(2026, 2, 18)]  # fmt: skip
    calendar = espn_calendar(opening, played)
    assert calendar.bounds(17) == (date(2026, 2, 9), date(2026, 2, 22))
    assert calendar.bounds(18) == (date(2026, 2, 23), date(2026, 3, 1))


def test_only_the_all_star_break_joins_weeks() -> None:
    gap = {date(2026, 12, n) for n in range(9, 17)}  # a long gap in another month
    short = {date(2027, 2, n) for n in range(7, 11)}  # a few postponed days in February
    for missing in (gap, short):
        played = [d for d in days(OPENING, date(2027, 2, 14)) if d not in missing]
        assert espn_calendar(OPENING, played).joined_week is None
    assert espn_calendar(OPENING, []).joined_week is None  # no schedule for February yet
