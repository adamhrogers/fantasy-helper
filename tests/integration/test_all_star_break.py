"""ESPN's two-week All-Star matchup through the real loaders: matchup 18 is February 15 to 28,
2027, and the next is 19, while Sleeper has two matchups, 18 and 19, over the same days.

One game a day (BOS hosts NYK) from February 8 to March 7, with the break February 19 to 24. My
only starter scores 20 a game and the opponent's 10, and every finished day has its lineup."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.facts import FactMove
from fantasy_helper.domain.league import (
    AcquisitionLimits,
    League,
    LeagueRules,
    LineupMode,
    Platform,
    RosterSlot,
    ScoringRules,
    ScoringType,
)
from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.domain.records import (
    MatchupRecord,
    MatchupSide,
    ProjectionRecord,
    RosterEntryRecord,
    RulesRecord,
    ScheduledGameRecord,
    TeamRecord,
)
from fantasy_helper.domain.stats import Stat
from fantasy_helper.domain.users import Role, User
from fantasy_helper.facts.daily import load_daily
from fantasy_helper.facts.weekly import WeeklySheet, load_weekly
from fantasy_helper.pipeline.ingest import _finished_days
from fantasy_helper.pipeline.stream_calls import stream_calls
from fantasy_helper.pipeline.weekly import LeagueWeekly, _league_week
from fantasy_helper.storage.repositories import league_data, leagues, nba, users
from fantasy_helper.storage.tables import NbaGameRow, PlayerGameStatRow, PlayerRow
from tests.integration.test_daily_recap import key

pytestmark = pytest.mark.db

OPENING = date(2026, 10, 20)
BREAK = {date(2027, 2, n) for n in range(19, 25)}
PLAYED = [d for d in (date(2027, 2, 8) + timedelta(days=n) for n in range(28)) if d not in BREAK]
POINTS = {"Mine": 20.0, "Theirs": 10.0}


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def morning(day: date) -> datetime:
    return datetime.combine(day, time(7), NBA_TIMEZONE).astimezone(UTC)


def period(day: date) -> int:
    return (day - OPENING).days + 1


def build(session: Session, today: date, platform: Platform = Platform.ESPN) -> League:
    """The league as it stands on the morning of `today`."""
    owner = users.create(
        session,
        User(email=f"{uuid4().hex[:8]}@example.com", display_name="Owner",
             timezone="America/New_York", role=Role.OWNER),
    )  # fmt: skip
    league = League(user_id=owner.id, platform=platform, external_id="L1", season=2027,
                    name="Test League", my_team_external_id="1")  # fmt: skip
    leagues.upsert(session, league)
    rules = LeagueRules(
        team_count=4, lineup_mode=LineupMode.DAILY,
        scoring=ScoringRules(scoring_type=ScoringType.POINTS, weights={Stat.POINTS: 1.0}),
        roster_slots=(RosterSlot.named("UTIL", 1), RosterSlot.named("BENCH", 1)),
        acquisition_limits=AcquisitionLimits(per_matchup_per_day=1.0),
    )  # fmt: skip
    league_data.save_rules(session, league.id, RulesRecord(rules=rules), morning(today))
    league_data.upsert_teams(session, league.id, [
        TeamRecord(external_id=n, name=f"Team {n}") for n in ("1", "2", "3", "4")
    ])  # fmt: skip
    nba.upsert_games(session, 2027, [
        ScheduledGameRecord(
            external_id=d.isoformat(), scoring_period=period(d), home_team="BOS", away_team="NYK",
            tip_utc=datetime.combine(d, time(19, 30), NBA_TIMEZONE).astimezone(UTC),
        )
        for d in (OPENING, *PLAYED)
    ])  # fmt: skip
    games = nba.game_index(session, 2027)
    ids: dict[str, UUID] = {name: uuid4() for name in POINTS}
    for name, pid in ids.items():
        session.add(PlayerRow(id=pid, full_name=name, nba_team="BOS", positions=["PG"]))
    session.flush()
    before = [d for d in PLAYED if d < today]
    for name, points in POINTS.items():
        for d in before:
            session.add(PlayerGameStatRow(
                player_id=ids[name], game_id=games[d.isoformat()][0], season=2027, game_date=d,
                scoring_period=period(d), team="BOS", played=True, pts=points,
            ))  # fmt: skip
    roster = [
        (RosterEntryRecord(team_external_id=team, player=key(name), slot="UTIL"), ids[name])
        for team, name in (("1", "Mine"), ("2", "Theirs"))
    ]
    for d in (*before, today):
        league_data.replace_roster(session, league.id, d, roster)

    def side(team: str, points: float, first: date, last: date) -> MatchupSide:
        by_day = {period(d): points for d in before if first <= d <= last}
        return MatchupSide(team_external_id=team, total_points=sum(by_day.values()),
                           points_by_period=by_day)  # fmt: skip

    # A different opponent each matchup, so reading the wrong one shows. The long one is Team 2's.
    long = (date(2027, 2, 15), date(2027, 2, 28))
    after = (date(2027, 3, 1), date(2027, 3, 7))
    league_data.upsert_matchups(session, league.id, [
        MatchupRecord(external_id="m18", period=18,
                      home=side("1", 20.0, *long), away=side("2", 10.0, *long)),
        MatchupRecord(external_id="m19", period=19,
                      home=side("1", 20.0, *after), away=side("3", 0.0, *after)),
        MatchupRecord(external_id="m20", period=20, home=MatchupSide(team_external_id="1"),
                      away=MatchupSide(team_external_id="4")),
    ])  # fmt: skip
    nba.load_projections(
        session, provider=Provider.SLEEPER, scope=ProjectionScope.SEASON, season=2027, period=None,
        pulled_at=morning(date(2027, 2, 8)), raw_key="season",
        rows=[(ProjectionRecord(player=key(n), games=1.0, per_game={Stat.POINTS: p}), ids[n])
              for n, p in POINTS.items()],
    )  # fmt: skip
    session.flush()
    return league


def weekly(session: Session, today: date, platform: Platform = Platform.ESPN) -> WeeklySheet:
    return load_weekly(session, build(session, today, platform), now=morning(today))


def overview(session: Session, today: date) -> LeagueWeekly:
    league = build(session, today)
    user = users.get_by_id(session, league.user_id)
    assert user is not None
    return _league_week(session, league, user, morning(today), nba.box_scores(session, 2027))


@pytest.mark.parametrize("day", [15, 17, 20, 22, 26, 28])
def test_every_day_of_the_break_is_the_same_matchup(session: Session, day: int) -> None:
    today = date(2027, 2, day)
    ws = weekly(session, today)
    assert (ws.week, ws.week_start, ws.week_end) == (18, date(2027, 2, 15), date(2027, 2, 28))
    assert ws.opponent is not None
    assert ws.opponent.name == "Team 2"
    assert not ws.period_mismatch
    done = sum(1 for d in PLAYED if date(2027, 2, 15) <= d < today)
    assert (ws.my_banked, ws.their_banked) == (20.0 * done, 10.0 * done)
    if done:
        assert (ws.my_banked_reported, ws.their_banked_reported) == (20.0 * done, 10.0 * done)
    left = [d for d in PLAYED if today <= d <= date(2027, 2, 28)]
    assert [d for d, _ in ws.mine.players[0].week.games] == left
    assert ws.adds_allowed == 8  # February 15 to 18 and 25 to 28


def test_the_matchup_after_the_break_is_one_lower_than_the_calendar_week(session: Session) -> None:
    ws = weekly(session, date(2027, 3, 3))
    assert (ws.week, ws.week_start, ws.week_end) == (19, date(2027, 3, 1), date(2027, 3, 7))
    assert ws.opponent is not None
    assert ws.opponent.name == "Team 3"
    assert ws.my_banked == 40.0


def test_a_sleeper_league_has_two_matchups_over_the_break(session: Session) -> None:
    ws = weekly(session, date(2027, 2, 24), Platform.SLEEPER)
    assert (ws.week, ws.week_start, ws.week_end) == (19, date(2027, 2, 22), date(2027, 2, 28))


@pytest.mark.parametrize(
    ("today", "sleeper_week"), [(date(2027, 2, 26), 19), (date(2027, 3, 3), 20)]
)
def test_espn_leagues_still_use_sleepers_own_week_of_projections(
    session: Session, today: date, sleeper_week: int
) -> None:
    league = build(session, today)
    for week, points in ((sleeper_week - 1, 1.0), (sleeper_week, 33.0)):
        nba.load_projections(
            session, provider=Provider.SLEEPER, scope=ProjectionScope.WEEK, season=2027,
            period=str(week), pulled_at=morning(today) - timedelta(hours=1), raw_key=f"week-{week}",
            rows=[(ProjectionRecord(player=key("Mine"), games=1.0, game_date=today,
                                    per_game={Stat.POINTS: points}),
                   load_weekly(session, league, now=morning(today)).mine.players[0].player_id)],
        )  # fmt: skip
    ws = load_weekly(session, league, now=morning(today))
    assert ws.mine.players[0].week.games[0][1].mean > 20.0


def test_the_daily_recap_counts_the_whole_long_matchup(session: Session) -> None:
    s = load_daily(session, build(session, date(2027, 2, 27)), now=morning(date(2027, 2, 27)))
    assert s.matchup is not None
    assert (s.matchup.week, s.matchup.final) == (18, False)
    assert (s.matchup.me.week_points, s.matchup.them.week_points) == (120.0, 60.0)  # 6 game days


def test_the_first_sunday_of_the_break_is_not_the_end_and_the_second_is(session: Session) -> None:
    s = load_daily(session, build(session, date(2027, 3, 1)), now=morning(date(2027, 3, 1)))
    assert s.matchup is not None
    assert (s.matchup.week, s.matchup.final) == (18, True)
    assert (s.matchup.me.week_points, s.matchup.them.week_points) == (160.0, 80.0)


def test_lineups_are_fetched_from_the_long_matchups_first_day(session: Session) -> None:
    build(session, date(2027, 2, 23))
    fetched = [d for d, _ in _finished_days(session, 2027, date(2027, 2, 23))]
    assert (fetched[0], fetched[-1], len(fetched)) == (date(2027, 2, 15), date(2027, 2, 22), 8)


def test_the_weekly_report_says_which_week_a_day_is_in(session: Session) -> None:
    built = overview(session, date(2027, 2, 17))
    assert built.report is not None
    assert built.sheet is not None
    assert built.sheet.matchup is not None
    assert built.sheet.matchup.win_probability is not None
    assert built.sheet.running_totals is not None
    assert len(built.sheet.running_totals.teams[0].points) == 15  # the start, then 14 days
    cards = {c.id: c for c in built.report.cards}
    assert "Wed Feb 17 to Sun Feb 28" in cards["weekly-matchup"].body
    items = " ".join(cards["weekly-games"].items)
    assert "Wed: 1 of 1" in items
    assert "Thu: 1 of 1" in items
    assert "Thu 25: 1 of 1" in items


def test_the_report_names_the_last_day_even_when_i_have_no_game_on_it(session: Session) -> None:
    # On the first Sunday, with my last game on February 27, the matchup still ends on the 28th.
    today = date(2027, 2, 21)
    league = build(session, today)
    user = users.get_by_id(session, league.user_id)
    assert user is not None
    last = nba.game_index(session, 2027)["2027-02-28"][0]
    session.execute(delete(NbaGameRow).where(NbaGameRow.id == last))
    built = _league_week(session, league, user, morning(today), nba.box_scores(session, 2027))
    assert built.report is not None
    (card,) = [c for c in built.report.cards if c.id == "weekly-matchup"]
    assert "Sun Feb 21 to Sun Feb 28" in card.body


def test_a_move_suggested_again_in_the_second_week_is_a_new_call(session: Session) -> None:
    league = build(session, date(2027, 3, 2))
    user = users.get_by_id(session, league.user_id)
    assert user is not None

    added = uuid4()

    def call(day: date) -> tuple[str, JsonValue]:
        """The key and saved week of the same made-up move, suggested that morning."""
        now = morning(day)
        ws = load_weekly(session, league, now=now)
        (out,) = ws.mine.players
        free = replace(out, player_id=added, name="Free",
                       week=replace(out.week, player_id=added))  # fmt: skip
        move = FactMove(add=free.player_id, add_name="Free", drop=out.player_id, drop_name="Mine",
                        gain=9.0, games_added=1)  # fmt: skip
        ws = replace(ws, free_agents=(free,))
        ((key, rec),) = stream_calls(ws, [move], user=user, now=now)
        return key, rec.detail["week"]

    first, first_week = call(date(2027, 2, 15))
    assert call(date(2027, 2, 18)) == (first, first_week)  # the same week: the same call
    second, second_week = call(date(2027, 2, 25))
    after, after_week = call(date(2027, 3, 2))
    assert len({first, second, after}) == 3
    assert (first_week, second_week, after_week) == (18, 18, 19)  # the matchup, for the grader
