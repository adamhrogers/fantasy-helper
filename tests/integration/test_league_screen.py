"""The main screen the daily run saves with each report (ADR 0054), against Postgres.

The points and categories numbers are the hand-worked ones in `test_daily_recap`'s docstring."""

import dataclasses
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.orm import Session

from fantasy_helper.adapters import _http
from fantasy_helper.domain.league import LineupMode, Platform
from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.domain.recommendations import CallType
from fantasy_helper.domain.records import ProjectionRecord
from fantasy_helper.domain.reports import CardKind, ReportKind
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.domain.screens import (
    DayStatus,
    LeagueScreen,
    Mark,
    MoveSource,
    ScreenMode,
    Standing,
)
from fantasy_helper.domain.stats import Stat
from fantasy_helper.facts.daily import load_daily
from fantasy_helper.facts.weekly import TeamWeek
from fantasy_helper.pipeline import daily as daily_pipeline
from fantasy_helper.pipeline import weekly as weekly_pipeline
from fantasy_helper.pipeline.daily import DailyResult, LeagueDaily, daily_summary
from fantasy_helper.pipeline.ingest import IngestReport
from fantasy_helper.pipeline.league_screen import ScreenParts, _categories, build_screen
from fantasy_helper.pipeline.weekly import week_forecast
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.repositories import recommendations as recs
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import (
    NbaGameRow,
    PlayerGameStatRow,
    ProjectionValueRow,
    RecommendationRow,
    ReportRow,
)
from tests.integration.test_daily_recap import (
    CATEGORY_RULES,
    MON,
    NOW,
    TUE,
    WED,
    World,
    build_world,
    key,
    tap,
)
from tests.integration.test_daily_sheets import Recorded, run_league, weekly_sheet
from tests.integration.test_stream_calls import streaming_world
from tests.integration.test_weekly_chart import FRI, THU, add_thursday_and_friday, overview

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def screen_of(out: LeagueDaily) -> LeagueScreen:
    assert out.failure is None
    assert out.screen_failure is None
    assert out.report is not None
    assert out.report.screen is not None
    return out.report.screen


def nothing_known(session: Session, player_id: UUID, day: date) -> bool:
    """His first game this season, and no season projection: the one case with no usual range."""
    earlier = select(func.count()).where(
        PlayerGameStatRow.player_id == player_id,
        PlayerGameStatRow.game_date < day,
        PlayerGameStatRow.played,
    )
    projected = select(func.count()).where(
        ProjectionValueRow.player_id == player_id, ProjectionValueRow.game_date.is_(None)
    )
    return session.scalar(earlier) == 0 and session.scalar(projected) == 0


def odds_rows(session: Session) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(RecommendationRow)
            .where(RecommendationRow.call_type == CallType.MATCHUP_ODDS.value)
        )
        or 0
    )


# ------------------------------------------------------------------------- a points league


def test_a_points_leagues_screen_holds_the_weekly_overviews_numbers(session: Session) -> None:
    world = streaming_world(session)
    out = run_league(session, world.league, NOW)
    screen = screen_of(out)
    assert screen.mode is ScreenMode.POINTS
    assert (screen.week, screen.opponent) == (1, "Rivals")

    weekly = overview(session, world.league)
    assert weekly.sheet is not None
    assert screen.totals is not None
    assert screen.totals == weekly.sheet.running_totals
    assert screen.matchup is not None
    assert screen.matchup == weekly.sheet.matchup
    assert screen.adds == weekly.sheet.adds
    # The graph ends where the projected final is, so the picture and the odds agree.
    for team, final in zip(
        screen.totals.teams, (screen.matchup.my_points, screen.matchup.their_points), strict=True
    ):
        assert team.points[-1].projected == pytest.approx(final, abs=0.11)

    # Games left: the same days and counts as the weekly card, and now both teams'.
    left = screen.games_left
    assert left is not None
    assert left.slots == 2
    assert left.mine == weekly.sheet.startable
    ours = {d.day: (d.mine, d.mine + d.my_bench) for d in left.days}
    for day in weekly.sheet.days:
        assert ours[day.day] == (day.started, day.games)
    assert left.days[0].day == NOW.date()
    assert len(left.days) == 4  # Thursday to Sunday, the days with no game included


def test_games_left_counts_both_teams_each_day(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)  # A and D are projected on both days
    left = screen_of(run_league(session, world.league, NOW)).games_left
    assert left is not None
    assert [(d.day, d.mine, d.theirs) for d in left.days] == [
        (date(2026, 11, 5), 1, 1), (date(2026, 11, 6), 1, 1),
        (date(2026, 11, 7), 0, 0), (date(2026, 11, 8), 0, 0),
    ]  # fmt: skip
    assert (left.mine, left.theirs) == (2, 2)


def test_the_moves_are_the_logged_ones_in_order(session: Session) -> None:
    world = streaming_world(session)
    out = run_league(session, world.league, NOW)
    screen = screen_of(out)
    assert out.report is not None
    cards = [c for c in out.report.cards if c.kind is CardKind.MOVE]
    assert [m.recommendation_id for m in screen.moves] == [c.recommendation_id for c in cards]
    logged = {c.id: c for c in recs.for_league(session, world.league.id)}
    for move in screen.moves:
        call = logged[move.recommendation_id]
        assert move.source is MoveSource.ENGINE
        assert (move.gain, move.games_added) == (call.detail["gain"], call.detail["games_added"])
        assert move.ahead == call.confidence
        assert move.add_days  # the days he'd start, from the lineup the call is graded on
        assert (move.why, move.against, move.confidence) == (None, None, None)


def test_last_night_has_both_teams_with_expected_and_usual_range(session: Session) -> None:
    world = streaming_world(session)
    night = screen_of(run_league(session, world.league, NOW)).night
    assert night is not None
    assert (night.day, night.opponent) == (WED, "Rivals")
    assert (night.my_points, night.their_points) == (68.0, 22.0)
    mine = {p.name: p for p in night.mine}
    theirs = {p.name: p for p in night.theirs}
    assert {n: (p.value, p.started) for n, p in mine.items()} == {
        "Player A": (54.0, True), "Player B": (14.0, True), "Player C": (40.0, False),
    }  # fmt: skip
    assert {n: (p.value, p.started) for n, p in theirs.items()} == {
        "Player D": (22.0, True), "Player E": (None, True), "Player F": (20.0, False),
    }  # fmt: skip
    # The totals are the starters', so the rows on screen add up to the score above them.
    for rows, total in ((mine, 68.0), (theirs, 22.0)):
        assert sum(p.value or 0 for p in rows.values() if p.started) == total

    a = mine["Player A"]
    assert a.expected == pytest.approx(35.58, abs=0.01)
    assert a.expected is not None
    assert a.low is not None
    assert a.high is not None
    assert a.expected - a.low == pytest.approx(a.high - a.expected, abs=0.02)
    assert a.mark is (Mark.ABOVE if a.value is not None and a.value >= a.high else Mark.NORMAL)
    assert mine["Player B"].mark is Mark.BELOW
    e = theirs["Player E"]  # expected to play, and sat out
    assert e.expected is not None
    assert e.mark is None
    # Nobody projected Player C, but he played: his own games give him a range all the same.
    c = mine["Player C"]
    assert c.expected is None
    assert c.usual is not None
    assert c.mark is not None
    assert c.low is not None
    assert c.high is not None
    assert c.low < c.usual < c.high
    assert c.mark is not None
    # Everyone who played has a range and a mark, unless it was his first game and nobody
    # projected him.
    for p in night.players():
        if p.value is not None and p.name != "Player I":
            assert None not in (p.usual, p.low, p.high, p.mark), p.name
    assert [p.name for p in night.sat_out] == ["Player E"]
    assert night.top[0].name == "Player G"
    assert night.top[0].owner == "Third Team"
    (pickup,) = night.pickups
    assert (pickup.name, pickup.added_by, pickup.added_on) == ("Player H", "Third Team", TUE)


def test_the_roster_says_when_each_player_starts(session: Session) -> None:
    world = streaming_world(session)
    screen = screen_of(run_league(session, world.league, NOW))
    assert screen.games_left is not None
    assert {p.name for p in screen.roster} == {"Player A", "Player B", "Player C"}
    for status, per_day in (
        (DayStatus.STARTS, {d.day: d.mine for d in screen.games_left.days}),
        (DayStatus.BENCH, {d.day: d.my_bench for d in screen.games_left.days}),
    ):
        for day, n in per_day.items():
            days = [d for p in screen.roster for d in p.days if d.day == day]
            # The roster and the games-left bars can't disagree.
            assert sum(d.status is status for d in days) == n
    assert all(p.over_replacement is not None for p in screen.roster)


# ------------------------------------------------------------------------- the odds


@pytest.mark.parametrize("first", ["daily", "weekly"])
def test_the_chance_to_win_is_logged_once_whichever_run_comes_first(
    session: Session, first: str
) -> None:
    world = streaming_world(session)
    if first == "weekly":
        weekly = overview(session, world.league)
        out = run_league(session, world.league, NOW)
    else:
        out = run_league(session, world.league, NOW)
        weekly = overview(session, world.league)
    assert odds_rows(session) == 1
    screen = screen_of(out)
    assert weekly.report is not None
    card = next(c for c in weekly.report.cards if c.id == "weekly-matchup")
    assert screen.odds_call_id is not None
    assert screen.odds_call_id == card.recommendation_id
    (call,) = [
        c for c in recs.for_league(session, world.league.id)
        if c.call_type is CallType.MATCHUP_ODDS
    ]  # fmt: skip
    assert screen.matchup is not None
    assert call.confidence == screen.matchup.win_probability
    assert call.first_tip_utc > NOW


def test_a_later_run_shows_the_chance_that_was_logged_not_its_own(session: Session) -> None:
    world = streaming_world(session)
    first = screen_of(run_league(session, world.league, NOW))
    # Fresher projections before the second run: my starter A is now worth far less.
    nba.load_projections(
        session, provider=Provider.SLEEPER, scope=ProjectionScope.WEEK, season=2027, period="1",
        pulled_at=NOW + timedelta(minutes=5), raw_key="fresher",
        rows=[(ProjectionRecord(player=key(n), games=1.0, game_date=day,
                                per_game={Stat.POINTS: pts}), world.players[n])
              for n, pts in (("A", 5.0), ("I", 30.0)) for day in (THU, FRI)],
    )  # fmt: skip
    later = NOW + timedelta(minutes=30)
    fresh = week_forecast(weekly_sheet(session, world.league, later)).matchup
    assert fresh is not None
    assert first.matchup is not None
    assert fresh.my_points != first.matchup.my_points  # it really would differ

    again = screen_of(run_league(session, world.league, later))
    weekly = overview(session, world.league, later)
    assert (again.matchup, again.totals) == (first.matchup, first.totals)
    assert again.odds_call_id == first.odds_call_id
    assert weekly.report is not None
    card = next(c for c in weekly.report.cards if c.id == "weekly-matchup")
    assert card.recommendation_id == first.odds_call_id
    assert card.data == first.matchup.model_dump(mode="json")
    assert card.chart == first.totals
    assert odds_rows(session) == 1


def test_no_chance_is_logged_once_the_weeks_last_game_has_tipped(session: Session) -> None:
    world = streaming_world(session)
    out = run_league(session, world.league, NOW + timedelta(days=2))
    assert odds_rows(session) == 0
    assert out.odds is None
    assert out.odds_failure is None
    matchup = screen_of(out).matchup
    assert matchup is not None
    assert matchup.win_probability is None  # nobody will grade it, so it isn't shown


def test_a_rerun_after_the_last_tip_keeps_the_logged_chance(session: Session) -> None:
    world = streaming_world(session)
    session.execute(delete(NbaGameRow).where(NbaGameRow.scoring_period == 5))  # Friday
    first = screen_of(run_league(session, world.league, NOW))
    assert first.odds_call_id is not None
    again = screen_of(run_league(session, world.league, datetime(2026, 11, 6, 2, 0, tzinfo=UTC)))
    assert (again.matchup, again.totals) == (first.matchup, first.totals)
    assert again.odds_call_id == first.odds_call_id
    assert odds_rows(session) == 1


def test_a_chance_that_cant_be_logged_isnt_shown(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(weekly_pipeline, "log_call", broken)
    screen = screen_of(run_league(session, streaming_world(session).league, NOW))
    assert screen.matchup is not None
    assert screen.matchup.win_probability is None
    assert screen.odds_call_id is None
    assert screen.totals is not None  # the graph doesn't depend on the call
    assert screen.warnings == ("The chance to win couldn't be worked out today.",)


def test_a_player_whose_value_isnt_known_has_none(session: Session) -> None:
    world = streaming_world(session)
    ws = weekly_sheet(session, world.league, NOW)
    hurt = dataclasses.replace(
        ws.mine.players[0], season_per_game=None,
        week=dataclasses.replace(ws.mine.players[0].week, games=()),
    )  # fmt: skip
    mine = dataclasses.replace(ws.mine, players=(hurt, *ws.mine.players[1:]))
    built = build_screen(ScreenParts(weekly=dataclasses.replace(ws, mine=mine)))
    assert built is not None
    values = {p.player_id: p.over_replacement for p in built.roster}
    assert values.pop(hurt.player_id) is None
    assert values
    assert None not in values.values()


def test_the_order_players_load_in_never_changes_the_forecast(session: Session) -> None:
    ws = weekly_sheet(session, streaming_world(session).league, NOW)
    assert ws.opponent is not None

    def flipped(team: TeamWeek) -> TeamWeek:
        return dataclasses.replace(team, players=team.players[::-1])

    other = dataclasses.replace(ws, mine=flipped(ws.mine), opponent=flipped(ws.opponent))
    assert week_forecast(other) == week_forecast(ws)


# ------------------------------------------------------------------------- categories


def test_a_categories_leagues_bars_lean_the_way_each_category_stands(session: Session) -> None:
    world = build_world(session, scoring=CATEGORY_RULES)
    screen = screen_of(run_league(session, world.league, NOW))
    assert screen.mode is ScreenMode.CATEGORIES
    assert screen.matchup is None  # no points, so no chance to win and no graph
    assert screen.totals is None
    assert screen.odds_call_id is None
    assert odds_rows(session) == 0
    board = screen.categories
    assert board is not None
    assert (board.through, board.opponent, board.final) == (WED, "Rivals", False)
    bars = {b.name: b for b in board.bars}
    assert {n: (b.mine, b.theirs, b.standing) for n, b in bars.items()} == {
        "PTS": (91, 79, Standing.WINNING),
        "REB": (27, 32, Standing.LOSING),
        "AST": (16, 11, Standing.WINNING),
        "TO": (7, 7, Standing.TIED),
        "FG%": (0.5, round(32 / 66, 4), Standing.WINNING),
    }
    assert bars["TO"].lean == 0
    assert not bars["TO"].higher_is_better
    assert [n for n, b in bars.items() if b.ratio] == ["FG%"]
    counts = [board.count(s) for s in (Standing.WINNING, Standing.LOSING, Standing.TIED)]
    assert counts == [3, 1, 1]
    assert screen.night is not None
    assert (screen.night.my_points, screen.night.their_points) == (None, None)


@pytest.mark.parametrize(
    ("days_later", "through", "final"), [(1, THU, False), (4, WED + timedelta(days=4), True)]
)
def test_an_off_night_keeps_the_category_bars(
    session: Session, days_later: int, through: date, final: bool
) -> None:
    world = build_world(session, scoring=CATEGORY_RULES)
    before = screen_of(run_league(session, world.league, NOW)).categories
    sheet = load_daily(session, world.league, now=NOW + timedelta(days=days_later))
    assert (sheet.games, sheet.matchup) == (0, None)  # nothing for the recap to tell
    after = _categories(sheet)
    assert before is not None
    assert after is not None
    totals = [[(b.name, b.mine, b.theirs, b.standing) for b in c.bars] for c in (before, after)]
    assert totals[0] == totals[1]
    assert (after.through, after.final) == (through, final)


# ------------------------------------------------------------------------- lock-in


def lock_world(session: Session) -> World:
    return build_world(session, platform=Platform.SLEEPER, lock_in=True)


def test_a_lock_in_leagues_screen_gives_every_lockable_game_its_points(session: Session) -> None:
    world = lock_world(session)
    tap(session, world, "A", TUE)
    tap(session, world, "D", MON)
    screen = screen_of(run_league(session, world.league, NOW))
    assert screen.mode is ScreenMode.LOCK_IN
    assert screen.totals is None  # one game a player counts, so there is no running total
    assert screen.locks is not None
    mine = {p.name: p for p in screen.locks.mine}
    theirs = {p.name: p for p in screen.locks.theirs}
    assert [(g.day, g.points) for g in mine["Player A"].games] == [(MON, 29), (TUE, 38), (WED, 54)]
    # Tapped on Tuesday's game: that one counts, and nothing is left to lock.
    assert mine["Player A"].locked_game_id == world.game_ids[TUE]
    assert mine["Player A"].lockable_game_id is None
    assert mine["Player B"].locked_game_id is None
    assert mine["Player B"].lockable_game_id == world.game_ids[WED]
    d = theirs["Player D"]
    assert [(g.day, g.points) for g in d.games] == [(MON, 30), (TUE, 45), (WED, 22)]
    assert d.locked_game_id == world.game_ids[MON]
    assert [g.points for g in theirs["Player E"].games] == [14, 22]  # the night he sat isn't one
    assert all(p.advice is None and p.lockable_game_id is None for p in theirs.values())


# ------------------------------------------------------------------------- recorded leagues


def test_every_recorded_league_saves_a_screen_that_reads_back_the_same(
    session: Session, tmp_path: Path
) -> None:
    result = Recorded(session, tmp_path).run()
    modes = set()
    for lg in result.leagues:
        screen = screen_of(lg)
        modes.add(screen.mode)
        row = session.scalars(select(ReportRow).where(ReportRow.league_id == lg.league.id)).one()
        assert saved_reports.to_domain(row).screen == screen
        assert len(json.dumps(row.screen)) < 60_000  # it goes to a phone on every open
        assert screen.night is not None
        # Nobody who played is shown without a usual range, unless there was nothing to go on.
        for seen in screen.night.players():
            if seen.value is not None and seen.low is None:
                assert nothing_known(session, seen.player_id, screen.night.day), seen.name
    assert any(screen_of(lg).roster for lg in result.leagues)
    assert ScreenMode.LOCK_IN in modes
    assert len(modes) > 1

    (lock,) = [lg for lg in result.leagues if lg.lock_in]
    screen = screen_of(lock)
    assert screen.locks is not None
    assert lock.report is not None
    cards = {c.id: c for c in lock.report.cards if c.kind is CardKind.LOCK_OR_PASS}
    advised = [p for p in screen.locks.mine if p.advice is not None]
    assert len(advised) == len(cards) == lock.calls
    for p in advised:
        card = cards[f"lock-{p.player_id}"]
        assert p.advice is not None
        assert p.advice.recommendation_id == card.recommendation_id
        assert card.title.startswith("Lock " if p.advice.lock else "Pass on ")
        assert str(p.lockable_game_id) == card.data["game_id"]
        assert next(g.points for g in p.games if g.game_id == p.lockable_game_id) == p.advice.score
    # The players the screen names get their photos, like the ones on the cards.
    found = saved_reports.for_phone(session, lock.league.user_id, ReportKind.DAILY)
    named = {p.player_id for lg in result.leagues for p in screen_of(lg).roster}
    assert named & set(found.espn_ids)
    espn = next(lg for lg in result.leagues if not lg.lock_in)
    assert {p.player_id for p in screen_of(espn).roster} <= set(found.espn_ids)


# ------------------------------------------------------------------------- failures


def test_a_screen_that_wont_build_is_a_warning_and_the_report_ships_without_it(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("detail that must never be shown")

    monkeypatch.setattr(daily_pipeline, "build_screen", broken)
    out = run_league(session, streaming_world(session).league, NOW)
    assert out.failure is None
    assert out.screen_failure is FailureKind.BUG
    assert out.moves == 2
    assert out.report is not None
    assert out.report.screen is None
    assert out.report.cards
    _, problems = daily_summary(DailyResult(ingest=IngestReport(), leagues=[out]), attempts=1)
    (line,) = problems
    assert line.startswith("the main screen's data failed for 1 ESPN league (the report is")
    assert "detail" not in line


def test_a_broken_recap_leaves_the_rest_of_the_screen_and_says_so(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_args: object, **_kwargs: object) -> None:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(daily_pipeline, "load_daily", down)
    out = run_league(session, streaming_world(session).league, NOW)
    screen = screen_of(out)
    assert screen.night is None
    assert screen.totals is not None
    assert len(screen.moves) == 2
    assert screen.warnings == ("Last night couldn't be worked out today.",)


def test_a_total_that_disagrees_with_the_platforms_is_one_line(session: Session) -> None:
    world = build_world(session, reported={"1": {1: 44.0, 2: 38.0, 3: 99.0}, "2": {3: 22.0}})
    screen = screen_of(run_league(session, world.league, NOW))
    assert screen.warnings == ("Our totals don't match ESPN's, so treat them with care.",)


@pytest.mark.parametrize(
    ("mode", "line"),
    [
        (LineupMode.DAILY, "A day's lineup is missing, so the score so far isn't known."),
        (
            LineupMode.WEEKLY,
            "The score so far isn't counted for weekly lineups yet, so no chance to win.",
        ),
    ],
)
def test_no_chance_to_win_says_why(session: Session, mode: LineupMode, line: str) -> None:
    world = streaming_world(session)
    ws = weekly_sheet(session, world.league, NOW)
    ws = dataclasses.replace(
        ws,
        rules=ws.rules.model_copy(update={"lineup_mode": mode}),
        my_banked=None, my_banked_by_day=None,
    )  # fmt: skip
    built = build_screen(ScreenParts(weekly=ws, forecast=week_forecast(ws)))
    assert built is not None
    assert built.matchup is not None
    assert built.matchup.win_probability is None
    assert built.warnings == (line,)


def test_a_saved_report_with_no_screen_or_one_this_code_cant_read_still_opens(
    session: Session,
) -> None:
    out = run_league(session, streaming_world(session).league, NOW)
    assert out.report is not None
    user = out.report.user_id
    for stored in (None, {"mode": "points", "a_later_version": True}):
        session.execute(update(ReportRow).values(screen=stored))
        session.expire_all()
        found = saved_reports.for_phone(session, user, ReportKind.DAILY)
        (report,) = found.reports
        assert report.screen is None
        assert report.cards == out.report.cards
