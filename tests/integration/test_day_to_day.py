"""A day to day player is good for 76% of his projection in the week ahead (ADR 0063)."""

import math
from datetime import datetime, time, timedelta

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.engine.distributions import normal_cdf
from fantasy_helper.facts.weekly import WeekPlayer, load_weekly
from fantasy_helper.pipeline.league_screen import ScreenParts, build_screen
from fantasy_helper.pipeline.stream_calls import fact_moves, stream_calls
from fantasy_helper.pipeline.stream_setup import by_player_id, stream_setup
from fantasy_helper.storage.repositories import users
from fantasy_helper.storage.tables import InjuryObservationRow
from tests.integration.test_daily_recap import CATEGORY_RULES, NOW, World, build_world
from tests.integration.test_stream_calls import streaming_world
from tests.integration.test_weekly_chart import add_thursday_and_friday, overview

pytestmark = pytest.mark.db


@pytest.fixture
def session(engine: Engine):  # type: ignore[no-untyped-def]
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def report(session: Session, world: World, status: str, hours_ago: int = 1) -> None:
    session.add(InjuryObservationRow(
        player_id=world.players["A"], provider="espn", status=status,
        observed_at=NOW - timedelta(hours=hours_ago), note="",
    ))  # fmt: skip
    session.flush()


def player_a(session: Session, world: World) -> WeekPlayer:
    team = load_weekly(session, world.league, now=NOW).mine
    return next(p for p in team.players if p.player_id == world.players["A"])


def test_only_the_day_to_day_players_team_is_marked_down(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    report(session, world, "day_to_day")
    sheet = overview(session, world.league).sheet
    assert sheet is not None
    assert sheet.matchup is not None
    # Healthy, it is 224 to 211 (see test_weekly_chart): 150 banked and two of A's games at 37.
    assert sheet.matchup.my_points == pytest.approx(150 + 74 * 0.76, abs=0.06)
    assert sheet.matchup.their_points == 211.0


def test_he_keeps_his_games_and_what_he_scores_when_he_plays(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    healthy = player_a(session, world)
    report(session, world, "day_to_day")
    listed = player_a(session, world)
    assert [d for d, _ in listed.week.games] == [d for d, _ in healthy.week.games]
    assert [g.mean for _, g in listed.week.games] == [g.mean for _, g in healthy.week.games]
    assert listed.expected == pytest.approx(healthy.expected * 0.76)


def test_only_his_latest_status_counts(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    healthy = player_a(session, world).expected
    report(session, world, "day_to_day", hours_ago=30)
    report(session, world, "active", hours_ago=2)
    assert player_a(session, world).expected == healthy


def test_a_categories_league_counts_his_games_at_the_same_rate(session: Session) -> None:
    world = build_world(session, scoring=CATEGORY_RULES)
    add_thursday_and_friday(session, world)
    report(session, world, "day_to_day")
    assert player_a(session, world).expected == pytest.approx(2 * 0.76)


def test_adding_a_day_to_day_player_is_a_less_certain_call(session: Session) -> None:
    world = streaming_world(session)
    add = world.players["I"]
    session.add(InjuryObservationRow(
        player_id=add, provider="espn", status="day_to_day",
        observed_at=NOW - timedelta(hours=1), note="",
    ))  # fmt: skip
    session.flush()
    ws = by_player_id(load_weekly(session, world.league, now=NOW))
    user = users.get_by_id(session, world.league.user_id)
    assert user is not None
    moves = fact_moves(ws, stream_setup(ws).moves)
    calls = [c for _, c in stream_calls(ws, moves, user=user, now=NOW)]
    call = next(c for c in calls if c.claim.moves[0].player_id == add)
    games = [g for _, g in next(f for f in ws.free_agents if f.player_id == add).week.games]
    assert {g.play_probability for g in games} == {0.76}
    spread = math.sqrt(sum(g.variance for g in games))
    assert spread > math.sqrt(sum(g.sd**2 for g in games))
    assert call.expected_value is not None
    assert call.confidence == pytest.approx(normal_cdf(call.expected_value / spread), abs=0.001)


def test_the_screen_names_everyone_listed(
    session: Session,
) -> None:
    world = streaming_world(session)
    ws = load_weekly(session, world.league, now=NOW)
    assert ws.opponent is not None
    ids = {
        world.players["A"]: InjuryStatus.OUT,
        world.players["I"]: InjuryStatus.DAY_TO_DAY,
        ws.opponent.players[0].player_id: InjuryStatus.SUSPENDED,
        next(p.player_id for p in ws.mine.players if p.player_id != world.players["A"]): (
            InjuryStatus.ACTIVE
        ),
    }
    assert len(ids) == 4
    session.add_all(InjuryObservationRow(
        player_id=pid, provider="espn", status=status.value,
        observed_at=NOW - timedelta(hours=1), note="",
    ) for pid, status in ids.items())  # fmt: skip
    session.flush()
    ws = load_weekly(session, world.league, now=NOW)
    built = build_screen(ScreenParts(weekly=ws))
    assert built is not None
    shown = {p: s for p, s in built.listed.items() if p in ids}
    assert shown == {p: s for p, s in ids.items() if s is not InjuryStatus.ACTIVE}


def test_a_free_agent_with_no_game_left_this_week_is_still_listed(session: Session) -> None:
    """He can still be a rest of season add, which shows the same label."""
    world = streaming_world(session)
    add = world.players["I"]
    session.add(InjuryObservationRow(
        player_id=add, provider="espn", status="day_to_day",
        observed_at=NOW - timedelta(hours=1), note="",
    ))  # fmt: skip
    session.flush()
    ws = load_weekly(session, world.league, now=NOW)
    late = load_weekly(
        session, world.league, now=datetime.combine(ws.week_end, time(23, 59), NBA_TIMEZONE)
    )
    assert add not in {p.player_id for p in late.free_agents}
    assert late.listed[add] is InjuryStatus.DAY_TO_DAY
