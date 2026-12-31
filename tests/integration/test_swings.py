"""Who may not play and what it would change, and the range around the projection (ADR 0066)."""

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from fantasy_helper.facts.weekly import load_weekly
from fantasy_helper.pipeline.league_screen import ScreenParts, build_screen
from fantasy_helper.pipeline.weekly import LoggedOdds, WeekForecast, log_odds, week_forecast
from fantasy_helper.storage.repositories import users
from fantasy_helper.storage.tables import PlayerGameStatRow
from tests.integration.test_daily_recap import CATEGORY_RULES, NOW, TUE, WED, World, build_world
from tests.integration.test_day_to_day import report
from tests.integration.test_weekly_chart import add_thursday_and_friday

pytestmark = pytest.mark.db


@pytest.fixture
def session(engine: Engine):  # type: ignore[no-untyped-def]
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def forecast(session: Session, world: World) -> WeekForecast:
    return week_forecast(load_weekly(session, world.league, now=NOW))


def test_nobody_listed_means_nobody_who_may_not_play(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    assert forecast(session, world).swings == ()


def test_if_he_plays_if_he_sits_and_what_is_counted(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    healthy = forecast(session, world).matchup
    report(session, world, "out")
    listed = forecast(session, world)
    (swing,) = listed.swings
    # Two games at 37, each counted at 60%, and nobody on the bench to take his slot.
    assert swing.player_id == world.players["A"]
    assert (swing.mine, swing.games) == (True, 2)
    assert swing.chance == pytest.approx(0.60)
    assert swing.gain == pytest.approx(74, abs=0.06)
    assert swing.counted == pytest.approx(74 * 0.60, abs=0.06)
    # If he plays, the week is the one a healthy player gives.
    assert healthy is not None
    assert listed.matchup is not None
    assert swing.win_if_plays == healthy.win_probability
    now = listed.matchup.win_probability
    assert swing.win_if_sits is not None
    assert now is not None
    assert swing.win_if_plays is not None
    assert swing.win_if_sits < now < swing.win_if_plays


def test_an_opponents_player_helps_when_he_sits(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    report(session, World(world.league, {"A": world.players["D"]}, {}, ""), "day_to_day")
    (swing,) = forecast(session, world).swings
    assert not swing.mine
    assert swing.gain > swing.counted > 0
    assert swing.win_if_plays is not None
    assert swing.win_if_sits is not None
    assert swing.win_if_sits > swing.win_if_plays


def test_a_lock_in_week_counts_his_played_game_if_he_sits(session: Session) -> None:
    world = build_world(session, lock_in=True)
    add_thursday_and_friday(session, world)
    report(session, world, "out")
    # His best game so far is 54, so whether he plays again changes too little to show.
    assert forecast(session, world).swings == ()
    for row in session.query(PlayerGameStatRow).filter_by(player_id=world.players["A"]):
        row.pts, row.reb, row.ast = 20.0, 0.0, 0.0
    session.flush()
    listed = forecast(session, world)
    (swing,) = listed.swings
    assert listed.matchup is not None
    # Sitting leaves him the 20 he has already, and B's last game was worth 14.
    assert listed.matchup.my_points - swing.counted == pytest.approx(34, abs=0.11)
    assert 0 < swing.counted < swing.gain


def test_the_range_is_around_the_projection_and_never_below_what_is_banked(
    session: Session,
) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    report(session, world, "out")
    ws = load_weekly(session, world.league, now=NOW)
    built = week_forecast(ws)
    screen = build_screen(ScreenParts(weekly=ws, forecast=built))
    assert screen is not None
    assert screen.matchup is not None
    assert screen.my_range is not None
    assert screen.their_range is not None
    # No chance to win was logged, so the list shows none either.
    assert [(s.gain, s.win_if_plays, s.win_if_sits) for s in screen.swings] == [
        (s.gain, None, None) for s in built.swings
    ]
    m = screen.matchup
    assert m.my_banked is not None
    assert screen.my_range.low >= m.my_banked
    assert screen.my_range.low < m.my_points < screen.my_range.high
    assert screen.my_range.high == pytest.approx(m.my_points + 1.2816 * m.my_sd, abs=0.2)


def test_a_second_run_keeps_the_range_around_the_logged_totals(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    user = users.get_by_id(session, world.league.user_id)
    assert user is not None

    def logged() -> LoggedOdds:
        ws = load_weekly(session, world.league, now=NOW)
        odds = log_odds(session, ws, week_forecast(ws), user=user, now=NOW)
        assert odds is not None
        return odds

    first = logged().forecast
    report(session, world, "out")
    second = logged().forecast
    assert second.matchup == first.matchup
    assert second.ranges == first.ranges
    assert second.swings == ()


def test_a_missing_lineup_means_no_range(session: Session) -> None:
    world = build_world(session, lineups_on=(TUE, WED))
    add_thursday_and_friday(session, world)
    report(session, world, "out")
    built = forecast(session, world)
    assert built.matchup is not None
    assert built.matchup.win_probability is None
    assert (built.ranges, built.swings) == (None, ())


def test_a_categories_league_has_neither(session: Session) -> None:
    world = build_world(session, scoring=CATEGORY_RULES)
    add_thursday_and_friday(session, world)
    report(session, world, "out")
    built = forecast(session, world)
    assert built.swings == ()
    assert built.ranges is None
