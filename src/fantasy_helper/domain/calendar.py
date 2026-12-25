"""NBA season arithmetic. Pure functions: no clock, no I/O."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

NBA_TIMEZONE = ZoneInfo("America/New_York")
"""The league's own calendar: a game's date is its tip-off date in New York."""


def season_end_year(on: date) -> int:
    """The season a date belongs to, named by the year it ends: 2027 for 2026-27.

    The domain names seasons this way (ESPN's convention). Training camp opens in late
    September, so August onward counts as the next season.
    """
    return on.year + 1 if on.month >= 8 else on.year


def season_start_year(on: date) -> int:
    """Sleeper's label for the same season: 2026 for 2026-27."""
    return season_end_year(on) - 1


def nba_game_date(tip_utc: datetime) -> date:
    """The date a game is listed under: its tip-off in Eastern time (a 10:30 p.m. ET tip is
    already tomorrow in UTC)."""
    return tip_utc.astimezone(NBA_TIMEZONE).date()


def sleeper_week_bounds(season_start: date, week: int) -> tuple[date, date]:
    """A Sleeper NBA week's first and last day. Weeks run Monday to Sunday; week 1 runs from
    opening night to the first Sunday (checked against Sleeper's weekly points, 2026-11-06)."""
    if week < 1:
        raise ValueError("Sleeper weeks start at 1")
    first_sunday = season_start + timedelta(days=(6 - season_start.weekday()) % 7)
    if week == 1:
        return season_start, first_sunday
    start = first_sunday + timedelta(days=1 + 7 * (week - 2))
    return start, start + timedelta(days=6)


def sleeper_week_of(season_start: date, day: date) -> int:
    """The Sleeper week a date falls in (1 for any day up to the first Sunday)."""
    first_sunday = season_start + timedelta(days=(6 - season_start.weekday()) % 7)
    if day <= first_sunday:
        return 1
    return 2 + (day - first_sunday - timedelta(days=1)).days // 7


@dataclass(frozen=True)
class MatchupCalendar:
    """Which matchup a day belongs to on one platform, numbered as the platform numbers it. Every
    matchup is one Monday-to-Sunday week, except that ESPN plays the All-Star break's two weeks as
    one matchup, so each later one is numbered one lower than Sleeper's."""

    opening: date
    joined_week: int | None = None  # the matchup that also takes in the week after it

    def week_of(self, day: date) -> int:
        week = sleeper_week_of(self.opening, day)
        return week if self.joined_week is None or week <= self.joined_week else week - 1

    def bounds(self, week: int) -> tuple[date, date]:
        """The matchup's first and last day."""
        if self.joined_week is None or week < self.joined_week:
            return sleeper_week_bounds(self.opening, week)
        _, end = sleeper_week_bounds(self.opening, week + 1)
        first = week if week == self.joined_week else week + 1
        return sleeper_week_bounds(self.opening, first)[0], end


ALL_STAR_MONTHS = (2, 3)  # the break starts in February (March in 2021)
ALL_STAR_GAP = timedelta(days=6)  # from the last game before it to the first after: 6 or 7 days


def espn_calendar(opening: date, game_days: Iterable[date]) -> MatchupCalendar:
    """ESPN's matchups for a season, from the days with an NBA game: the All-Star break is the one
    long gap in February or March. It gives the long week ESPN publishes for 2026-27 (matchup 18,
    February 15 to 28) and 2025-26 (17, February 9 to 22), read from ESPN on 2026-12-25."""
    for last, back in pairwise(sorted(set(game_days))):
        if last.month in ALL_STAR_MONTHS and back - last >= ALL_STAR_GAP:
            week = sleeper_week_of(opening, last)
            if sleeper_week_of(opening, back) == week + 1:
                return MatchupCalendar(opening, joined_week=week)
    return MatchupCalendar(opening)
