"""The weekly overview's points chart, from the hand-built world of the daily recap tests (see
that module's docstring for every box score and lineup).

Week 1 runs Monday 2026-11-02 to Sunday 2026-11-08 and the overview is built on the morning of
Thursday 2026-11-05, so Monday to Wednesday are banked:

    me:        Mon 44, Tue 38, Wed 68 = 150 (A and B start)
    opponent:  Mon 44, Tue 67, Wed 22 = 133 (D and E start)

The rest of the week is two more games, Thursday and Friday. A (mine) and D (the opponent's) are
the only players projected for them, each at 36 and 41 points a game, which blend with their own
games this week (the projection counts as ten games of evidence, engine/distributions.py):

    A: (10 * 36 + (29 + 38 + 54)) / 13 = 37.0 a game, so my rest of the week is 37 + 37 = 74
    D: (10 * 41 + (30 + 45 + 22)) / 13 = 39.0 a game, so theirs is 39 + 39 = 78
"""

from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import League, Platform, ScoringRules, ScoringType
from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.domain.records import ProjectionRecord, ScheduledGameRecord, TeamRecord
from fantasy_helper.domain.stats import Stat
from fantasy_helper.domain.totals import RunningTotals
from fantasy_helper.facts.weekly import load_weekly
from fantasy_helper.pipeline.ingest import IngestReport
from fantasy_helper.pipeline.weekly import (
    LeagueWeekly,
    WeeklyResult,
    _league_week,
    _project,
    _running_totals,
    weekly_summary,
)
from fantasy_helper.storage.repositories import league_data, nba, users
from tests.integration.test_daily_recap import (
    CATEGORY_RULES,
    MON,
    NOW,
    TUE,
    WED,
    World,
    build_world,
    key,
)

pytestmark = pytest.mark.db

SUN_BEFORE = date(2026, 11, 1)
THU, FRI = date(2026, 11, 5), date(2026, 11, 6)


@pytest.fixture
def session(engine: Engine):  # type: ignore[no-untyped-def]
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def add_thursday_and_friday(session: Session, world: World) -> None:
    """Two more games for BOS, and projections for A and D on both days."""
    nba.upsert_games(
        session, 2027,
        [ScheduledGameRecord(external_id=f"g{i}", scoring_period=i + 1, tip_utc=tip,
                             home_team="BOS", away_team="NYK")
         for i, tip in ((3, datetime(2026, 11, 6, 0, 30, tzinfo=UTC)),
                        (4, datetime(2026, 11, 7, 0, 30, tzinfo=UTC)))],
    )  # fmt: skip
    rows = [
        (ProjectionRecord(player=key(name), games=1.0, game_date=day,
                          per_game={Stat.POINTS: pts, Stat.REBOUNDS: reb, Stat.ASSISTS: ast}),
         world.players[name])
        for name, (pts, reb, ast) in (("A", (20, 8, 4)), ("D", (25, 8, 4)))  # 36 and 41 points
        for day in (THU, FRI)
    ]  # fmt: skip
    nba.load_projections(
        session, provider=Provider.SLEEPER, scope=ProjectionScope.WEEK, season=2027, period="1",
        pulled_at=datetime(2026, 11, 5, 9, 0, tzinfo=UTC), raw_key="thursday-friday", rows=rows,
    )  # fmt: skip


def overview(session: Session, league: League, now: datetime = NOW) -> LeagueWeekly:
    user = users.get_by_id(session, league.user_id)
    assert user is not None
    return _league_week(session, league, user, now, nba.box_scores(session, league.season))


def lines(chart: RunningTotals) -> dict[str, list[tuple[float | None, float | None]]]:
    return {t.name: [(p.actual, p.projected) for p in t.points] for t in chart.teams}


def test_the_chart_is_banked_so_far_then_projected_to_sunday_for_both_teams(
    session: Session,
) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    built = overview(session, world.league)
    assert built.sheet is not None
    chart = built.sheet.running_totals
    assert chart is not None
    assert chart.measure == "points"
    # The origin is the day before the week, so both lines start at zero; the solid line runs
    # through Wednesday, and the dotted one starts exactly there and runs to Sunday.
    assert [p.day for p in chart.teams[0].points] == [SUN_BEFORE] + [
        date(2026, 11, d) for d in range(2, 9)
    ]
    assert lines(chart) == {
        "My Team": [
            (0.0, None), (44.0, None), (82.0, None), (150.0, 150.0),
            (None, 187.0), (None, 224.0), (None, 224.0), (None, 224.0),
        ],
        "Rivals": [
            (0.0, None), (44.0, None), (111.0, None), (133.0, 133.0),
            (None, 172.0), (None, 211.0), (None, 211.0), (None, 211.0),
        ],
    }  # fmt: skip
    assert [t.mine for t in chart.teams] == [True, False]

    # Every point is the card's own number: the dotted line ends at the projected final, and
    # the solid one at "so far".
    matchup = built.sheet.matchup
    assert matchup is not None
    assert (matchup.my_banked, matchup.their_banked) == (150.0, 133.0)
    assert (matchup.my_points, matchup.their_points) == (224.0, 211.0)
    assert chart.teams[0].points[-1].projected == matchup.my_points
    assert chart.teams[1].points[-1].projected == matchup.their_points

    # The report carries it on the matchup card and nowhere else, and the saved report reads
    # back the same.
    assert built.report is not None
    cards_with_a_chart = [c.id for c in built.report.cards if c.chart is not None]
    assert cards_with_a_chart == ["weekly-matchup"]
    assert built.report.cards[0].chart == chart


def test_the_charts_ends_are_the_cards_numbers_when_they_need_rounding(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Mine add up to 193.45000000000002: without the card's own rounding steps, the chart would
    # end its solid line at 193.5 (shown as 194) beside a card that says 193.
    world = build_world(session)
    add_thursday_and_friday(session, world)
    days = {MON: 69.9, TUE: 69.9, WED: 53.65}

    def with_my_days(*args: Any, **kwargs: Any) -> Any:
        ws = load_weekly(*args, **kwargs)
        assert ws is not None
        return replace(ws, my_banked_by_day=days, my_banked=round(sum(days.values()), 2))

    monkeypatch.setattr("fantasy_helper.pipeline.weekly.load_weekly", with_my_days)
    built = overview(session, world.league)
    assert built.sheet is not None
    assert built.report is not None
    chart, matchup = built.sheet.running_totals, built.sheet.matchup
    assert chart is not None
    assert matchup is not None
    points = chart.teams[0].points
    assert (points[3].actual, points[-1].projected) == (matchup.my_banked, matchup.my_points)
    assert points[3].actual == 193.4
    so_far, final = built.report.cards[0].items
    assert so_far.startswith(f"So far: you {points[3].actual:.0f},")
    assert final.startswith(f"Projected final: you {points[-1].projected:.0f} ")


def test_a_monday_morning_chart_is_all_dotted_from_the_origin(session: Session) -> None:
    world = build_world(session)
    # What was projected for the week, pulled before Monday's games.
    rows = [
        (ProjectionRecord(player=key("A"), games=1.0, game_date=day,
                          per_game={Stat.POINTS: 20, Stat.REBOUNDS: 8, Stat.ASSISTS: 4}),
         world.players["A"])
        for day in (MON, TUE, WED)
    ]  # fmt: skip
    nba.load_projections(
        session, provider=Provider.SLEEPER, scope=ProjectionScope.WEEK, season=2027, period="1",
        pulled_at=datetime(2026, 11, 2, 9, 0, tzinfo=UTC), raw_key="monday", rows=rows,
    )  # fmt: skip
    monday = datetime(2026, 11, 2, 11, 20, tzinfo=UTC)
    user = users.get_by_id(session, world.league.user_id)
    assert user is not None
    built = _league_week(session, world.league, user, monday, nba.box_scores(session, 2027))
    assert built.sheet is not None
    chart = built.sheet.running_totals
    assert chart is not None
    for team in chart.teams:
        first, *rest = team.points
        assert (first.day, first.actual, first.projected) == (SUN_BEFORE, 0.0, 0.0)
        assert all(p.actual is None for p in rest)  # nothing is banked yet
        assert all(p.projected is not None for p in rest)
    assert built.sheet.matchup is not None
    assert built.sheet.matchup.my_banked is None  # a whole-week forecast
    mine = chart.teams[0].points
    assert mine[-1].projected == built.sheet.matchup.my_points
    assert mine[-1].projected > 0
    assert built.sheet.banked_checks == ()  # nothing banked, nothing to check


def test_a_finished_day_with_no_stored_lineup_means_no_chart_and_no_guess(
    session: Session,
) -> None:
    world = build_world(session, lineups_on=(MON, WED))  # Tuesday's lineup was never stored
    add_thursday_and_friday(session, world)
    built = overview(session, world.league)
    assert built.sheet is not None
    assert built.sheet.running_totals is None
    assert built.sheet.matchup is not None
    assert built.sheet.matchup.my_banked is None  # unknown, never zero
    assert built.report is not None
    assert all(c.chart is None for c in built.report.cards)
    assert "the finished days' lineups can't be counted" in built.report.cards[0].body


def test_a_categories_league_has_no_points_chart(session: Session) -> None:
    world = build_world(session, scoring=CATEGORY_RULES)
    add_thursday_and_friday(session, world)
    built = overview(session, world.league)
    assert built.sheet is not None
    assert built.sheet.points_league is False
    assert built.sheet.running_totals is None
    assert built.report is not None
    assert all(c.chart is None for c in built.report.cards)


def test_a_lock_in_league_has_no_chart_because_its_totals_are_not_visible(
    session: Session,
) -> None:
    world = build_world(session, platform=Platform.SLEEPER, lock_in=True)
    add_thursday_and_friday(session, world)
    weekly = load_weekly(session, world.league, now=NOW)
    mine = _project(weekly, weekly.mine, True)
    theirs = _project(weekly, weekly.opponent, True) if weekly.opponent else None
    assert weekly.my_banked is None  # nothing of ours: it would be a guess at locks
    assert _running_totals(weekly, mine, theirs) is None


def test_totals_that_match_espns_say_nothing_and_a_mismatch_is_its_own_card(
    session: Session,
) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    built = overview(session, world.league)
    assert built.sheet is not None
    checks = {c.name: (c.ours, c.reported) for c in built.sheet.banked_checks}
    assert checks == {"My Team": (150.0, 150.0), "Rivals": (133.0, 133.0)}
    assert built.report is not None
    assert [c.id for c in built.report.cards if "mismatch" in c.id] == []
    assert "espn" not in built.report.model_dump_json().lower()


def test_a_week_total_that_differs_from_espns_shows_both_numbers(session: Session) -> None:
    # ESPN says my Wednesday was 80, not 68: its week so far is 162, ours 150.
    reported = {"1": {1: 44.0, 2: 38.0, 3: 80.0}, "2": {1: 44.0, 2: 67.0, 3: 22.0}}
    world = build_world(session, reported=reported)
    add_thursday_and_friday(session, world)
    built = overview(session, world.league)
    assert built.report is not None
    matchup, mismatch, *_ = built.report.cards
    assert matchup.chart is not None  # the chart still shows our numbers; the card says they differ
    assert mismatch.id == "weekly-mismatch"
    assert mismatch.items == ("Week 1 so far (you): ours 150.0, ESPN 162.0",)


def test_no_check_when_espn_reported_nothing_for_the_days(session: Session) -> None:
    world = build_world(session, reported={"1": {}, "2": {}})
    add_thursday_and_friday(session, world)
    built = overview(session, world.league)
    assert built.sheet is not None
    assert built.sheet.banked_checks == ()  # unknown, not a mismatch against zero
    assert built.report is not None
    assert all(c.id != "weekly-mismatch" for c in built.report.cards)


def gap_warnings(built: LeagueWeekly) -> list[str]:
    _, problems = weekly_summary(WeeklyResult(ingest=IngestReport(), leagues=[built]), 1)
    return [p for p in problems if "differ from the platform's" in p]


def test_days_espn_only_partly_reported_are_unknown_not_zero(session: Session) -> None:
    # Wednesday is missing for both teams: a missing day is not a zero, so nothing is compared
    # (before the fix, ours 150 against a partial 82 raised a false mismatch).
    reported = {"1": {1: 44.0, 2: 38.0}, "2": {1: 44.0, 2: 67.0}}
    world = build_world(session, reported=reported)
    add_thursday_and_friday(session, world)
    built = overview(session, world.league)
    assert built.sheet is not None
    assert built.sheet.banked_checks == ()
    assert built.report is not None
    assert all(c.id != "weekly-mismatch" for c in built.report.cards)
    assert built.banked_gap is None
    assert gap_warnings(built) == []


def test_an_explicit_reported_zero_still_counts_as_reported(session: Session) -> None:
    reported = {"1": {1: 44.0, 2: 38.0, 3: 0.0}, "2": {1: 44.0, 2: 67.0, 3: 22.0}}
    world = build_world(session, reported=reported)
    add_thursday_and_friday(session, world)
    built = overview(session, world.league)
    assert built.sheet is not None
    checks = {c.name: (c.ours, c.reported) for c in built.sheet.banked_checks}
    assert checks == {"My Team": (150.0, 82.0), "Rivals": (133.0, 133.0)}
    assert built.report is not None
    assert built.report.cards[1].id == "weekly-mismatch"


def test_a_gap_just_over_the_tolerance_shows_the_card_and_warns(session: Session) -> None:
    # 0.52 apart: it rounds to 0.5 for display, but the card compares the real numbers.
    reported = {"1": {1: 44.0, 2: 38.0, 3: 68.52}, "2": {1: 44.0, 2: 67.0, 3: 22.0}}
    world = build_world(session, reported=reported)
    add_thursday_and_friday(session, world)
    built = overview(session, world.league)
    assert built.report is not None
    assert built.report.cards[1].id == "weekly-mismatch"
    assert built.banked_gap is not None
    assert built.banked_gap == pytest.approx(-0.52)
    assert len(gap_warnings(built)) == 1


def test_an_opponent_only_gap_shows_the_card_and_warns(session: Session) -> None:
    reported = {"1": {1: 44.0, 2: 38.0, 3: 68.0}, "2": {1: 44.0, 2: 67.0, 3: 25.0}}
    world = build_world(session, reported=reported)
    add_thursday_and_friday(session, world)
    built = overview(session, world.league)
    assert built.report is not None
    assert built.report.cards[1].id == "weekly-mismatch"
    assert built.banked_gap == pytest.approx(-3.0)
    assert len(gap_warnings(built)) == 1


def test_a_monday_morning_where_nobody_is_projected_to_play_has_no_chart(
    session: Session,
) -> None:
    world = build_world(session)
    # Empty projections: the provider doesn't expect any of them to play (probability 0).
    rows = [
        (ProjectionRecord(player=key(name), games=1.0, game_date=day, per_game={}),
         world.players[name])
        for name in world.players
        for day in (MON, TUE, WED)
    ]  # fmt: skip
    nba.load_projections(
        session, provider=Provider.SLEEPER, scope=ProjectionScope.WEEK, season=2027, period="1",
        pulled_at=datetime(2026, 11, 2, 9, 0, tzinfo=UTC), raw_key="monday-empty", rows=rows,
    )  # fmt: skip
    monday = datetime(2026, 11, 2, 11, 20, tzinfo=UTC)
    user = users.get_by_id(session, world.league.user_id)
    assert user is not None
    built = _league_week(session, world.league, user, monday, nba.box_scores(session, 2027))
    assert built.sheet is not None
    assert built.sheet.running_totals is None
    assert built.report is not None  # the report is still built


def test_a_week_of_banked_zeros_and_nothing_projected_has_no_chart(session: Session) -> None:
    # Scoring on steals, which nobody had: every banked day is 0.0, and no projections are loaded.
    nothing = ScoringRules(scoring_type=ScoringType.POINTS, weights={Stat.STEALS: 1.0})
    world = build_world(session, scoring=nothing)
    banked = load_weekly(session, world.league, now=NOW).my_banked_by_day
    assert banked  # real entries, all zero
    assert set(banked.values()) == {0.0}
    built = overview(session, world.league)
    assert built.sheet is not None
    assert built.sheet.running_totals is None
    assert built.report is not None


def test_a_blank_team_name_falls_back_to_the_team_id(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    league_data.upsert_teams(session, world.league.id, [TeamRecord(external_id="2", name=" ")])
    built = overview(session, world.league)
    assert built.report is not None  # a blank name no longer fails the league's whole report
    assert built.sheet is not None
    chart = built.sheet.running_totals
    assert chart is not None
    assert [t.name for t in chart.teams] == ["My Team", "2"]
