"""Every matchup's forecast is saved each morning, and finished weeks widen the next (ADR 0070)."""

from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.league import Platform
from fantasy_helper.facts.weekly import load_weekly
from fantasy_helper.facts.widening import measured_widening
from fantasy_helper.pipeline.daily import LeagueDaily, _save_forecasts
from fantasy_helper.pipeline.weekly import every_matchup, week_forecast
from fantasy_helper.pipeline.what_if import dump_week, load_week
from fantasy_helper.storage.repositories import team_forecasts
from fantasy_helper.storage.repositories.team_forecasts import TeamForecast
from fantasy_helper.storage.tables import MatchupRow, StandingsRow, TeamForecastRow
from tests.integration.test_daily_recap import NOW, build_world
from tests.integration.test_weekly_chart import add_thursday_and_friday

pytestmark = pytest.mark.db
TODAY = NOW.astimezone(NBA_TIMEZONE).date()


@pytest.fixture
def session(engine: Engine):  # type: ignore[no-untyped-def]
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


@pytest.mark.parametrize("lock_in", [False, True])
def test_the_saved_forecast_is_the_one_shown_before_widening(
    session: Session, lock_in: bool
) -> None:
    world = build_world(session, lock_in=lock_in)
    add_thursday_and_friday(session, world)
    ws = load_weekly(session, world.league, now=NOW, all_teams=True)
    out = LeagueDaily(world.league)
    for _ in range(2):  # a rerun replaces the morning's rows
        _save_forecasts(session, out, ws, NOW)
    assert out.forecasts_failure is None
    rows = {r.team_external_id: r for r in session.scalars(select(TeamForecastRow))}
    m = week_forecast(ws).matchup
    assert m is not None
    assert ws.opponent is not None
    mine, theirs = rows[ws.mine.team_external_id], rows[ws.opponent.team_external_id]
    assert (mine.points, theirs.points) == (m.my_points, m.their_points)
    assert ws.widening == pytest.approx(2.0 if lock_in else 1.3)
    assert m.my_sd == pytest.approx(ws.widening * mine.variance**0.5, abs=0.06)
    assert m.their_sd == pytest.approx(ws.widening * theirs.variance**0.5, abs=0.06)
    assert (mine.opponent_external_id, mine.period, mine.for_date) == (
        ws.opponent.team_external_id, ws.week, TODAY
    )  # fmt: skip


def test_loading_every_team_changes_nothing_shown(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    alone = load_weekly(session, world.league, now=NOW)
    everyone = load_weekly(session, world.league, now=NOW, all_teams=True)
    assert week_forecast(alone) == week_forecast(everyone)
    assert every_matchup(alone) == []
    assert dump_week(alone) == dump_week(everyone)


def test_a_big_miss_makes_the_next_forecast_less_sure(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    before = load_weekly(session, world.league, now=NOW)
    assert before.opponent is not None
    a, b = before.mine.team_external_id, before.opponent.team_external_id
    past = before.week - 1
    session.query(MatchupRow).filter_by(league_id=world.league.id, period=past).delete()
    session.add(MatchupRow(
        id=world.league.id, league_id=world.league.id, external_id="past", period=past,
        home_team=a, away_team=b, home_points=900.0, away_points=1100.0, detail={},
    ))  # fmt: skip
    for days in range(7, 11):
        team_forecasts.replace_day(
            session, world.league.id, TODAY - timedelta(days=days), past,
            [TeamForecast(a, b, 1000.0, 50.0), TeamForecast(b, a, 1000.0, 50.0)],
        )  # fmt: skip
    after = load_weekly(session, world.league, now=NOW)
    # 200 off, squared, over a variance of 100, as one matchup beside the 35 it starts from.
    assert after.widening == pytest.approx(((35 * 1.3**2 + 400) / 36) ** 0.5)
    narrow, wide = week_forecast(before).matchup, week_forecast(after).matchup
    assert narrow is not None
    assert wide is not None
    assert narrow.win_probability is not None
    assert wide.win_probability is not None
    assert abs(wide.win_probability - 0.5) < abs(narrow.win_probability - 0.5)
    assert wide.my_points == narrow.my_points


def test_a_recalculation_uses_the_mornings_widening(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    ws = replace(load_weekly(session, world.league, now=NOW), widening=1.7)
    saved = dump_week(ws)
    again = load_week(saved)
    assert again is not None
    assert again.widening == 1.7
    assert week_forecast(again).matchup == week_forecast(ws).matchup
    del saved["widening"]  # saved before this existed
    old = load_week(saved)
    assert old is not None
    assert old.widening == 1.0


def test_a_sleeper_league_learns_from_its_standings_not_its_matchups(session: Session) -> None:
    world = build_world(session, lock_in=True)
    league = world.league.model_copy(update={"platform": Platform.SLEEPER})
    before = load_weekly(session, world.league, now=NOW)
    past = before.week - 1
    for week, mine, theirs in ((past - 1, 1000.0, 1000.0), (past, 1420.0, 1380.0)):
        for team, points in (("1", mine), ("2", theirs)):
            session.add(StandingsRow(
                league_id=world.league.id, week=week, team_external_id=team, points_for=points,
                points_against=0.0,
            ))  # fmt: skip
    for days in range(7, 11):
        team_forecasts.replace_day(
            session, world.league.id, TODAY - timedelta(days=days), past,
            [TeamForecast("1", "2", 400.0, 200.0), TeamForecast("2", "1", 400.0, 200.0)],
        )  # fmt: skip
    # The standings say 420 to 380: 40 off, squared, over a variance of 400.
    after = measured_widening(session, league, before.week, TODAY, lock_in=True)
    assert after == pytest.approx(((35 * 2.0**2 + 4) / 36) ** 0.5)
