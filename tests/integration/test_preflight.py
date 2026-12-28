"""A league whose data fails a check gets no calls, in either run, and keeps its recap (ADR 0057);
and no advice is ever shown without its logged call (ADR 0005)."""

from collections import Counter
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from fantasy_helper.domain.holds import Hold
from fantasy_helper.domain.league import League
from fantasy_helper.domain.reports import CardKind, ReportDocument
from fantasy_helper.domain.screens import DayStatus
from fantasy_helper.facts import season as season_facts
from fantasy_helper.pipeline import daily as daily_pipeline
from fantasy_helper.pipeline import preflight as preflight_module
from fantasy_helper.pipeline.daily import DailyResult, LeagueDaily, daily_summary
from fantasy_helper.pipeline.ingest import IngestReport, LeagueResult
from fantasy_helper.pipeline.weekly import (
    LeagueWeekly,
    WeeklyResult,
    _league_week,
    run_weekly,
    weekly_summary,
)
from fantasy_helper.reports.held import HELD_ID
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.tables import (
    FactSheetRow,
    NbaGameRow,
    ProjectionValueRow,
    RecommendationRow,
)
from tests.integration.test_daily_recap import MON, NOW, World, build_world
from tests.integration.test_daily_sheets import Recorded, is_lock_in, owner_of
from tests.integration.test_ingest import KEY, FixedClock
from tests.integration.test_stream_calls import streaming_world
from tests.integration.test_weekly_chart import add_thursday_and_friday

pytestmark = pytest.mark.db

type Make = Callable[[Session], World]


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


@pytest.fixture(autouse=True)
def rest_of_season_adds_from_day_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """They start 21 days into a season, and these leagues are days old (ADR 0061)."""
    monkeypatch.setattr(season_facts, "FIRST_DAYS", 0)


def run_both(
    session: Session, league: League, loaded: LeagueResult | None = None
) -> tuple[LeagueDaily, LeagueWeekly]:
    user, box_scores = owner_of(session, league), nba.box_scores(session, league.season)
    daily = daily_pipeline._league_daily(
        session, league, user, NOW, box_scores, lock_in=is_lock_in(session, league), loaded=loaded
    )
    return daily, _league_week(session, league, user, NOW, box_scores, loaded=loaded)


def logged(session: Session) -> int:
    return session.scalar(select(func.count(RecommendationRow.id))) or 0


def assert_held(session: Session, daily: LeagueDaily, weekly: LeagueWeekly, why: Hold) -> None:
    assert (daily.held, weekly.held) == ((why,), (why,))
    assert logged(session) == 0
    assert daily.failure is None
    assert daily.report is not None
    first, *rest = daily.report.cards
    assert first.id == HELD_ID
    assert why.why in first.body
    assert rest  # the recap is still there
    assert not {c.kind for c in rest} & ADVICE
    screen = daily.report.screen
    assert screen is not None
    assert why.why in screen.warnings[0]
    assert screen.season is None
    assert (screen.moves, screen.odds_call_id, screen.matchup, screen.totals) == ((),) + (None,) * 3
    # The roster still says who plays when: no forecast at all would read as "no open slot".
    days = {d.status for p in screen.roster for d in p.days}
    assert DayStatus.STARTS in days or DayStatus.BENCH not in days
    if screen.locks is not None:
        assert all(s.advice is None for s in screen.locks.mine)
    # Claude writes only from a saved daily sheet.
    assert daily.sheet is None
    assert not session.scalar(
        select(func.count(FactSheetRow.id)).where(FactSheetRow.kind == "daily")
    )
    assert weekly.report is not None
    assert weekly.report.cards[0].id == HELD_ID
    assert weekly.sheet is not None
    assert (weekly.sheet.moves, weekly.sheet.matchup) == ((), None)
    # Both runs say so, and neither counts the league as failed.
    for problems in (
        daily_summary(DailyResult(IngestReport(), [daily]), 1)[1],
        weekly_summary(WeeklyResult(IngestReport(), [weekly]), 1)[1],
    ):
        assert [p for p in problems if why.why in p and p.startswith("calls held for 1 ")]


def loaded(world: World, **changes: object) -> LeagueResult:
    result = LeagueResult(league=world.league)
    for name, value in changes.items():
        setattr(result, name, value)
    return result


def lock_in_world(session: Session) -> World:
    world = build_world(session, lock_in=True)
    add_thursday_and_friday(session, world)
    return world


@pytest.mark.parametrize("make", [streaming_world, lock_in_world])
def test_good_data_gets_its_calls(session: Session, make: Make) -> None:
    world = make(session)
    # A player on a team that isn't in this matchup doesn't matter to its calls.
    daily, weekly = run_both(
        session, world.league, loaded(world, unresolved_by_team=Counter({"3": 1}))
    )
    assert (daily.held, weekly.held) == ((), ())
    assert logged(session) > 0


@pytest.mark.parametrize("make", [streaming_world, lock_in_world])
@pytest.mark.parametrize("team", ["1", "2"])
def test_an_unmatched_player_on_either_team_holds_the_calls(
    session: Session,
    make: Make,
    team: str,
) -> None:
    world = make(session)
    result = loaded(world, unresolved_by_team=Counter({team: 1}))
    assert_held(session, *run_both(session, world.league, result), Hold.PLAYERS_UNMATCHED)


@pytest.mark.parametrize("make", [streaming_world, lock_in_world])
def test_a_scoring_rule_the_app_cant_count_holds_the_calls(session: Session, make: Make) -> None:
    world = make(session)
    result = loaded(world, unmapped_scoring=("plus_minus (+1)",))
    assert_held(session, *run_both(session, world.league, result), Hold.SCORING_UNKNOWN)


@pytest.mark.parametrize("make", [streaming_world, lock_in_world])
def test_a_check_that_breaks_holds_the_calls(
    session: Session,
    make: Make,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_args: object) -> None:
        raise OperationalError("select 1", {}, Exception("boom"))

    monkeypatch.setattr(preflight_module, "_check", broken)
    world = make(session)
    daily, weekly = run_both(session, world.league)
    assert_held(session, daily, weekly, Hold.CHECK_FAILED)
    # A brief database error: the run tries again.
    assert DailyResult(IngestReport(), [daily]).retryable_failures() == 1
    assert WeeklyResult(IngestReport(), [weekly]).retryable_failures() == 1


@pytest.mark.parametrize("make", [streaming_world, lock_in_world])
@pytest.mark.parametrize("unmatched", [False, True])
def test_a_week_that_cant_be_loaded_holds_the_calls_and_is_retried(
    session: Session, make: Make, unmatched: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise OperationalError("select 1", {}, Exception("boom"))

    monkeypatch.setattr(daily_pipeline, "load_weekly", broken)
    world = make(session)
    result = loaded(world, unresolved_by_team=Counter({"1": 1} if unmatched else {}))
    league, user = world.league, owner_of(session, world.league)
    daily = daily_pipeline._league_daily(
        session, league, user, NOW, nba.box_scores(session, league.season),
        lock_in=is_lock_in(session, league), loaded=result,
    )  # fmt: skip
    first = (Hold.PLAYERS_UNMATCHED,) if unmatched else ()
    assert daily.held == (*first, Hold.CHECK_FAILED)
    assert logged(session) == 0
    assert daily.report is not None
    assert DailyResult(IngestReport(), [daily]).retryable_failures() == 1


@pytest.mark.parametrize(
    ("team", "day", "held"),
    [
        ("2", MON, (Hold.PLAYERS_UNMATCHED,)),
        ("2", MON - timedelta(days=1), ()),  # last week's matchup
        ("3", MON, ()),  # not in this matchup
    ],
)
def test_an_unmatched_player_who_started_and_was_dropped_holds_the_calls(
    session: Session, team: str, day: date, held: tuple[Hold, ...]
) -> None:
    world = streaming_world(session)
    daily, weekly = run_both(session, world.league, loaded(world, unresolved_starts={(team, day)}))
    assert (daily.held, weekly.held) == (held, held)


def without_projections(session: Session) -> World:
    world = streaming_world(session)
    mine = [world.players[n] for n in "ABC"]
    session.execute(delete(ProjectionValueRow).where(ProjectionValueRow.player_id.in_(mine)))
    return world


def test_a_few_players_without_projections_are_only_mentioned(session: Session) -> None:
    daily, _ = run_both(session, without_projections(session).league)
    assert daily.held == ()
    assert daily.projection_gaps >= 3
    detail, _ = daily_summary(DailyResult(IngestReport(), [daily]), 1)
    assert f"No projection for {daily.projection_gaps} players in your matchups." in detail


def test_too_many_players_without_projections_hold_the_calls(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preflight_module, "MIN_MISSING", 3)  # the made-up teams are small
    world = without_projections(session)
    assert_held(session, *run_both(session, world.league), Hold.PROJECTIONS_MISSING)


def test_a_week_missing_from_the_schedule_holds_the_calls_until_the_season_ends(
    session: Session,
) -> None:
    world = build_world(session)
    ws = daily_pipeline._load_week(session, world.league, NOW + timedelta(days=7), []).sheet
    assert ws is not None  # next week: no game stored

    def check() -> tuple[Hold, ...]:
        return preflight_module.preflight(session, world.league, None, ws).held

    assert check() == ()  # nothing later either: the season is over
    game = session.get_one(NbaGameRow, world.game_ids[MON])
    game.tip_utc = NOW + timedelta(days=16)
    session.flush()
    assert check() == (Hold.GAMES_MISSING,)


# ------------------------------------------------------------- advice is always a logged call

ADVICE = {CardKind.MOVE, CardKind.SEASON_MOVE, CardKind.LOCK_OR_PASS}
NOT_ADVICE = {
    CardKind.RECAP, CardKind.LEAGUE_MOVES, CardKind.NEWS, CardKind.MATCHUP, CardKind.SELF_REVIEW,
    CardKind.REPORT_CARD, CardKind.OPPONENT_LOCKS, CardKind.HEAD_TO_HEAD,
}  # fmt: skip
NOT_BUILT = {CardKind.SIGNAL}  # M5: it's advice, so move it to ADVICE when it ships


def assert_advice_is_logged(session: Session, report: ReportDocument) -> int:
    """How many pieces of advice the report holds, each checked against the registry."""
    shown: list[UUID | None] = [c.recommendation_id for c in report.cards if c.kind in ADVICE]
    assert not [c for c in report.cards if c.kind in NOT_BUILT]
    screen = report.screen
    if screen is not None:
        shown += [m.recommendation_id for m in screen.moves]
        if screen.season is not None:
            shown += [m.recommendation_id for m in screen.season.moves]
        if screen.locks is not None:
            shown += [s.advice.recommendation_id for s in screen.locks.mine if s.advice]
        if screen.matchup is not None and screen.matchup.win_probability is not None:
            shown.append(screen.odds_call_id)
    rows = set(session.scalars(select(RecommendationRow.id)))
    assert None not in shown
    assert set(shown) <= rows
    return len(shown)


def test_every_kind_of_card_is_sorted_into_advice_or_not() -> None:
    """A new kind of card fails here until someone says whether it gives advice."""
    assert set(CardKind) == ADVICE | NOT_ADVICE | NOT_BUILT


def test_no_report_shows_advice_without_its_logged_call(session: Session, tmp_path: Path) -> None:
    recorded = Recorded(session, tmp_path)
    reports = list(recorded.run().reports)
    reports += run_weekly(
        session, recorded.client, store=recorded.store, user=recorded.owner, key=KEY,
        clock=FixedClock(),
    ).reports  # fmt: skip
    assert sum(assert_advice_is_logged(session, r) for r in reports) > 0


@pytest.mark.parametrize("make", [streaming_world, lock_in_world])
def test_no_made_up_report_shows_advice_without_its_logged_call(
    session: Session, make: Make
) -> None:
    reports = [built.report for built in run_both(session, make(session).league)]
    assert None not in reports
    assert sum(assert_advice_is_logged(session, r) for r in reports if r) > 0
