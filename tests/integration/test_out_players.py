"""A game projected for a player who is out counts at his chance of playing it (ADR 0065)."""

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from fantasy_helper.facts.lock_in import load_lock_in
from fantasy_helper.facts.weekly import load_weekly
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.tables import PlayerGameStatRow
from tests.integration.test_daily_recap import NOW, World, build_world
from tests.integration.test_day_to_day import player_a, report
from tests.integration.test_weekly_chart import add_thursday_and_friday, overview

pytestmark = pytest.mark.db


@pytest.fixture
def session(engine: Engine):  # type: ignore[no-untyped-def]
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def missed_all_week(session: Session, world: World) -> None:
    """A sat all of his team's games so far instead of playing them."""
    rows = session.query(PlayerGameStatRow).filter_by(player_id=world.players["A"]).all()
    for row in rows:
        row.played = False
        row.pts = row.reb = row.ast = None
    session.flush()


def test_a_game_projected_for_an_out_player_counts_at_his_chance(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    healthy = player_a(session, world)
    report(session, world, "out")
    listed = player_a(session, world)
    # He played his last game, so this is his first morning out.
    assert [g.play_probability for _, g in listed.week.games] == [0.60, 0.60]
    assert [g.mean for _, g in listed.week.games] == [g.mean for _, g in healthy.week.games]
    sheet = overview(session, world.league).sheet
    assert sheet is not None
    assert sheet.matchup is not None
    # 150 banked and two games at 37, as in test_day_to_day.
    assert sheet.matchup.my_points == pytest.approx(150 + 74 * 0.60, abs=0.06)
    assert sheet.matchup.their_points == 211.0


def test_the_games_he_has_missed_lower_it(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    missed_all_week(session, world)
    report(session, world, "out")
    missed = sum(1 for r in nba.box_scores(session, 2027) if r.player_id == world.players["A"])
    assert missed in (2, 3)
    assert {g.play_probability for _, g in player_a(session, world).week.games} == {0.45}


def test_the_loaded_box_scores_give_the_same_answer(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    report(session, world, "out")
    rows = nba.box_scores(session, world.league.season)
    team = load_weekly(session, world.league, now=NOW, box_scores=rows).mine
    given = next(p for p in team.players if p.player_id == world.players["A"])
    assert given.week == player_a(session, world).week


def test_lock_or_pass_counts_an_out_players_next_game_at_his_chance(session: Session) -> None:
    world = build_world(session, lock_in=True)
    add_thursday_and_friday(session, world)

    def chances() -> set[float]:
        week = load_lock_in(session, world.league, now=NOW)
        player = next(p for p in week.starters if p.player_id == world.players["A"])
        return {g.distribution.play_probability for g in player.upcoming}

    assert chances() == {1.0}
    report(session, world, "day_to_day", hours_ago=2)
    assert chances() == {1.0}  # ADR 0063 leaves lock or pass alone
    report(session, world, "out")
    assert chances() == {0.60}
