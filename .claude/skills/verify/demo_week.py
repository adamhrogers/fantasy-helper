"""The weeks behind the made-up screens, so the demo app can recalculate them (ADR 0064). Built from
the same made-up players as the screen, and the screen takes its totals, graph, ranges and chance
from the real forecast of that week, so the two agree. Every player and number is invented.
"""
# ruff: noqa: S101

from datetime import date, timedelta
from itertools import pairwise
from typing import Any

from demo_points import RIVALS, pid

from fantasy_helper.domain._base import utc_now
from fantasy_helper.domain.league import League, LeagueRules
from fantasy_helper.domain.player import Position
from fantasy_helper.domain.reports import ReportDocument
from fantasy_helper.domain.screens import LockStarter
from fantasy_helper.engine.distributions import GameDistribution
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.facts.weekly import TeamWeek, WeeklySheet, WeekPlayer
from fantasy_helper.pipeline.weekly import week_forecast
from fantasy_helper.pipeline.what_if import dump_week

ANYWHERE = tuple(Position)
# Listed players who may still play, and how likely (ADRs 0063 and 0065).
UNSURE = {"Tyler Hartley": 0.20, "Devonte Bookman": 0.76, "Donovan Mitchum": 0.60,
          "Jason Tatham": 0.45, "Jaylen Bruntson": 0.76, "Brandon Millerton": 0.76}  # fmt: skip
# (name, his average, the days from today he plays); 0 for an average is a player listed out.
MINE = (
    ("Tyrell Maxwell", 38.2, (1, 3)), ("Cass Cunningsworth", 36.8, (0, 2)),
    ("Scott Barnaby", 36.0, (1,)), ("Alp Sengurian", 35.4, (0, 3)),
    ("Pasqual Siakamoto", 31.4, (2,)), ("Tyler Hartley", 30.1, (1, 3)),
    ("Nico Clayborn", 24.6, (1, 3)), ("Evan Mobleyson", 0.0, (0, 2)),
    ("Devonte Bookman", 39.0, (0, 3)), ("Joey Embleton", 39.5, (1,)),
)  # fmt: skip
THEIRS = (
    ("Donovan Mitchum", 39.0, (0, 2)), ("Brandon Millerton", 30.0, (1, 3)),
    ("Jalen Willingham", 33.1, (0, 2)), ("Jaylen Brownfield", 34.5, (1, 3)),
    ("Darius Garlander", 29.0, (0, 3)), ("Lauri Markkanova", 33.0, (0, 2)),
    ("Myles Turnbull", 28.0, (1,)), ("Josh Hartwell", 31.0, (2, 3)),
)  # fmt: skip


def games(name: str, mean: float, days: list[date]) -> PlayerWeek:
    game = GameDistribution(mean, mean * 0.25, UNSURE.get(name, 1.0) if mean > 0 else 0.0)
    return PlayerWeek(pid(name), ANYWHERE, tuple((day, game) for day in days))


def sheet(doc: ReportDocument, league: League, rules: LeagueRules, mine: TeamWeek,
          theirs: TeamWeek, **extra: Any) -> WeeklySheet:  # fmt: skip
    screen = doc.screen
    assert screen is not None
    return WeeklySheet(
        league=league, rules=rules, settings_version=1, week=screen.week,
        week_start=screen.week_start, week_end=screen.week_end, calendar_week=screen.week,
        from_day=doc.for_date, as_of=utc_now(), mine=mine, opponent=theirs, free_agents=(),
        adds_left=None, adds_allowed=None, projection_snapshot_ids=(), first_tip_utc=None, **extra,
    )  # fmt: skip


def points_week(doc: ReportDocument, league: League, rules: LeagueRules) -> WeeklySheet:
    """The busy points league: its graph's points so far, then these players' games."""
    assert doc.screen is not None
    assert doc.screen.totals is not None

    def team(name: str, rows: tuple[tuple[str, float, tuple[int, ...]], ...]) -> TeamWeek:
        return TeamWeek(name, name, tuple(
            WeekPlayer(pid(who), who, "DEN", ANYWHERE, "UTIL",
                       games(who, mean, [doc.for_date + timedelta(days=n) for n in days]))
            for who, mean, days in rows
        ))  # fmt: skip

    def banked(line: int) -> dict[date, float]:
        assert doc.screen is not None
        assert doc.screen.totals is not None
        points = [p for p in doc.screen.totals.teams[line].points if p.actual is not None]
        return {b.day: round((b.actual or 0) - (a.actual or 0), 1) for a, b in pairwise(points)}

    me, them = banked(0), banked(1)
    return sheet(
        doc, league, rules, team("My Team", MINE), team(RIVALS, THEIRS),
        my_banked=sum(me.values()), their_banked=sum(them.values()),
        my_banked_by_day=me, their_banked_by_day=them,
    )  # fmt: skip


def lock_week(doc: ReportDocument, league: League, rules: LeagueRules) -> WeeklySheet:
    """The lock-in league: every starter on its board, with 36 a game expected."""
    assert doc.screen is not None
    assert doc.screen.locks is not None

    def player(s: LockStarter) -> WeekPlayer:
        by_id = {g.game_id: g.points for g in s.games}
        return WeekPlayer(
            s.player_id, s.name, "DEN", ANYWHERE, "UTIL", games(s.name, 36.0, list(s.days_left)),
            None, s.games[-1].points if s.games else None,
            locked_points=None if s.locked_game_id is None else by_id[s.locked_game_id],
            played_points=tuple(g.points for g in s.games),
            played_days=tuple(g.day for g in s.games),
        )  # fmt: skip

    def team(name: str, starters: tuple[LockStarter, ...]) -> TeamWeek:
        return TeamWeek(name, name, tuple(player(s) for s in starters))

    board = doc.screen.locks
    return sheet(doc, league, rules, team("My Team", board.mine), team(RIVALS, board.theirs))


def with_week(doc: ReportDocument, ws: WeeklySheet) -> tuple[ReportDocument, dict[str, Any]]:
    """The report with its screen's totals, graph and chance worked out from the week, and the
    week to save beside it."""
    assert doc.screen is not None
    forecast = week_forecast(ws)
    screen = doc.screen.model_copy(update={
        "matchup": forecast.matchup, "totals": forecast.totals, "can_recalculate": True,
        "my_range": forecast.ranges[0] if forecast.ranges else None,
        "their_range": forecast.ranges[1] if forecast.ranges else None,
        "swings": forecast.swings,
    })  # fmt: skip
    return doc.model_copy(update={"screen": screen}), dump_week(ws)
