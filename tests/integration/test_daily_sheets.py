"""The saved daily sheet through the real daily run, against Postgres (M4 A5, ADR 0042).

Two worlds: the recorded leagues (points, categories and lock-in, as test_daily runs them) and the
hand-built streaming world of test_stream_calls, where moves are scored. The sheet is a warning
when it fails: the calls, cards and report never depend on it.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from fantasy_helper.adapters import _http
from fantasy_helper.cli import run as cli_run
from fantasy_helper.domain.facts import (
    TOKEN_BUDGET,
    DailyFactSheet,
    MoveStatus,
    SheetKind,
)
from fantasy_helper.domain.league import AcquisitionLimits, League, LineupMode, Platform
from fantasy_helper.domain.recommendations import CallType
from fantasy_helper.domain.records import RulesRecord
from fantasy_helper.domain.reports import CardKind
from fantasy_helper.domain.runs import FailureKind, RunKind
from fantasy_helper.domain.users import User
from fantasy_helper.engine.streaming import plan_streams
from fantasy_helper.engine.valuation import replacement_levels, value_over_replacement
from fantasy_helper.facts.daily import load_daily
from fantasy_helper.facts.lock_in import MissingFactsError
from fantasy_helper.facts.weekly import WeeklySheet, WeekPlayer, load_weekly
from fantasy_helper.observability.events import RunEvents
from fantasy_helper.pipeline import daily as daily_pipeline
from fantasy_helper.pipeline import lock_calls
from fantasy_helper.pipeline.daily import LeagueDaily, daily_summary, run_daily
from fantasy_helper.pipeline.daily_sheet import build_daily_sheet
from fantasy_helper.pipeline.stream_setup import protected_from_drops, stream_setup
from fantasy_helper.storage.repositories import league_data, leagues, nba, read_models, users
from fantasy_helper.storage.repositories import recommendations as recs
from fantasy_helper.storage.tables import FactSheetRow, RecommendationRow
from tests.integration.test_daily_recap import NOW as WORLD_NOW
from tests.integration.test_daily_recap import World, build_world
from tests.integration.test_ingest import (
    KEY,
    NOW,
    FixedClock,
    seed_snapshots,
    serve_fixtures,
    setup_owner,
)
from tests.integration.test_stream_calls import projections, streaming_world
from tests.integration.test_weekly_chart import overview

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


# --------------------------------------------------------------------------- helpers


class Recorded:
    """The recorded leagues, set up once, run as often as a test likes."""

    def __init__(self, session: Session, tmp_path: Path) -> None:
        self.session = session
        self.owner = setup_owner(session)
        for lg in leagues.list_for_user(session, self.owner.id):
            team = "1" if lg.platform is Platform.SLEEPER else "13"
            leagues.upsert(session, lg.model_copy(update={"my_team_external_id": team}))
        self.store = seed_snapshots(tmp_path / "raw")
        self.client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))

    def run(self) -> daily_pipeline.DailyResult:
        return run_daily(
            self.session, self.client, store=self.store, user=self.owner, key=KEY,
            clock=FixedClock(),
        )  # fmt: skip


def daily_rows(session: Session, league_id: UUID | None = None) -> int:
    query = select(func.count(FactSheetRow.id)).where(FactSheetRow.kind == SheetKind.DAILY.value)
    if league_id is not None:
        query = query.where(FactSheetRow.league_id == league_id)
    return session.scalar(query) or 0


def stream_count(session: Session) -> int:
    return (
        session.scalar(
            select(func.count(RecommendationRow.id)).where(
                RecommendationRow.call_type == CallType.STREAM.value
            )
        )
        or 0
    )


def sheet_lines(result: daily_pipeline.DailyResult, attempts: int) -> list[str]:
    _, problems = daily_summary(result, attempts)
    return [p for p in problems if "the writer's daily facts" in p]


def owner_of(session: Session, league: League) -> User:
    user = users.get_by_id(session, league.user_id)
    assert user is not None
    return user


def run_league(session: Session, league: League, now: datetime) -> LeagueDaily:
    """One league's daily run, as `run_daily` makes it."""
    return daily_pipeline._league_daily(
        session, league, owner_of(session, league), now, nba.box_scores(session, league.season),
        lock_in=is_lock_in(session, league),
    )  # fmt: skip


def is_lock_in(session: Session, league: League) -> bool:
    rules = league_data.latest_rules(session, league.id)
    return rules is not None and rules[1].lineup_mode is LineupMode.LOCK_IN


def weekly_sheet(session: Session, league: League, now: datetime) -> WeeklySheet:
    return load_weekly(session, league, now=now, box_scores=nba.box_scores(session, league.season))


# --------------------------------------------------------------------------- recorded leagues


def test_every_recorded_league_gets_a_sheet_and_a_rerun_reuses_it(
    session: Session, tmp_path: Path
) -> None:
    world = Recorded(session, tmp_path)
    first = world.run()
    assert all(lg.failure is None and lg.sheet_failure is None for lg in first.leagues)
    sheets: dict[UUID, DailyFactSheet] = {}
    for lg in first.leagues:
        assert lg.sheet is not None
        sheets[lg.league.id] = lg.sheet
        size = f"about {lg.sheet.approx_tokens()} tokens, {lg.sheet.saved_bytes()} B"
        print(f"{lg.league.platform.value} {lg.sheet.move_status.value}: {size}")  # noqa: T201
        assert lg.sheet.approx_tokens() <= TOKEN_BUDGET
        assert read_models.fact_sheet_by_id(session, lg.sheet.id) == lg.sheet
    by_status = {lg.sheet.move_status: lg for lg in first.leagues if lg.sheet is not None}
    assert set(by_status) == {MoveStatus.LOCK_IN, MoveStatus.CATEGORIES, MoveStatus.NONE_FOUND}
    assert by_status[MoveStatus.LOCK_IN].league.platform is Platform.SLEEPER
    assert daily_rows(session) == 3

    # A5 logs no streaming calls and adds no cards: the reports are what they were.
    assert stream_count(session) == 0
    for lg in first.leagues:
        assert lg.report is not None
        assert CardKind.MOVE not in {c.kind for c in lg.report.cards}

    # The lock choices are the logged calls, one for one.
    lock = by_status[MoveStatus.LOCK_IN]
    assert lock.sheet is not None
    assert lock.report is not None
    logged = {c.id: c for c in recs.for_league(session, lock.league.id)}
    card_players = {
        logged[c.recommendation_id].claim.moves[0].player_id
        for c in lock.report.cards
        if c.kind is CardKind.LOCK_OR_PASS and c.recommendation_id is not None
    }
    assert lock.calls > 0
    assert {c.player_id for c in lock.sheet.lock_choices} == card_players
    assert len(lock.sheet.lock_choices) == lock.calls

    again = world.run()
    assert daily_rows(session) == 3  # the same facts store nothing new
    for lg in again.leagues:
        assert lg.sheet is not None
        assert lg.sheet.id == sheets[lg.league.id].id
        assert lg.sheet.content_hash == sheets[lg.league.id].content_hash


def test_a_lock_in_rerun_keeps_the_logged_numbers_whatever_it_would_decide_now(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = Recorded(session, tmp_path)
    first = world.run()
    (lock,) = [lg for lg in first.leagues if lg.lock_in]
    assert lock.sheet is not None
    assert lock.sheet.lock_choices

    real = lock_calls.lock_or_pass_call

    def changed_mind(*args, **kwargs):  # type: ignore[no-untyped-def]
        rec = real(*args, **kwargs)
        detail = {**rec.detail, "score": 999.0, "value_of_waiting": 1.0, "margin": 998.0}
        return rec.model_copy(update={"detail": detail, "confidence": 0.01})

    monkeypatch.setattr(daily_pipeline, "lock_or_pass_call", changed_mind)
    again = world.run()
    (lock_again,) = [lg for lg in again.leagues if lg.lock_in]
    assert lock_again.new_calls == 0
    assert lock_again.sheet is not None
    assert lock_again.sheet.lock_choices == lock.sheet.lock_choices
    assert lock_again.sheet.id == lock.sheet.id


def test_the_shared_streaming_setup_matches_the_old_one_on_the_recorded_leagues(
    session: Session, tmp_path: Path
) -> None:
    """The weekly plan's setup moved into `stream_setup`: the same inputs give the same vor, the
    same protected players and the same moves as the code it replaced."""
    world = Recorded(session, tmp_path)
    world.run()
    for lg in leagues.list_for_user(session, world.owner.id):
        assert_same_setup(weekly_sheet(session, lg, NOW))


def test_the_shared_streaming_setup_matches_the_old_one_where_moves_are_planned(
    session: Session,
) -> None:
    world = streaming_world(session)
    moves = assert_same_setup(weekly_sheet(session, world.league, WORLD_NOW))
    assert moves > 0  # moves are planned here, so the comparison means something


def assert_same_setup(ws: WeeklySheet) -> int:
    old_vor, old_keep, old_moves = _old_setup(ws)
    new = stream_setup(ws)
    assert new.vor == old_vor
    assert new.moves == tuple(old_moves)
    if old_keep is not None:
        assert new.keep == old_keep
    return len(old_moves)


def _old_setup(ws: WeeklySheet) -> tuple[dict[UUID, float], frozenset[UUID] | None, list]:  # type: ignore[type-arg]
    """The weekly setup as it was before A5 (pipeline/weekly.py at 288c2e9), copied."""
    points = bool(ws.rules.scoring.weights)
    lock_in = ws.rules.lineup_mode is LineupMode.LOCK_IN
    slots = ws.rules.roster_slots
    levels = replacement_levels([(fa.positions, fa.per_game) for fa in ws.free_agents], slots)

    def season(p: WeekPlayer) -> float:
        return p.season_per_game if p.season_per_game is not None else p.per_game

    vor = (
        {
            p.player_id: value_over_replacement(season(p), p.positions, slots, levels)
            for p in ws.mine.players
        }
        if points
        else {}
    )
    moves = []
    keep = None
    if points and not lock_in and ws.adds_left:
        keep = protected_from_drops(ws.mine.players, vor)
        moves = plan_streams(
            [p.week for p in ws.mine.active],
            [fa.week for fa in ws.free_agents],
            slots,
            adds_left=ws.adds_left,
            keep=keep,
        )
    return vor, keep, moves


# --------------------------------------------------------------------------- scored moves


def test_a_points_league_gets_scored_moves_matching_the_weekly_plan(session: Session) -> None:
    world = streaming_world(session)
    out = run_league(session, world.league, WORLD_NOW)
    assert out.failure is None
    assert out.sheet_failure is None
    sheet = out.sheet
    assert sheet is not None
    assert sheet.move_status is MoveStatus.SCORED
    assert sheet.moves
    assert sheet.move_sets
    assert sheet.no_move_points is not None
    assert sheet.adds is not None
    assert sheet.adds.left > 0
    # The daily run logs the engine's plan (M4 B1): one streaming call per move.
    assert out.moves == len(sheet.engine_plan) == stream_count(session)

    # Saved as JSONB and read back exactly: every total, unrounded, and the hash.
    stored = read_models.fact_sheet_by_id(session, sheet.id)
    assert isinstance(stored, DailyFactSheet)
    assert stored == sheet
    assert stored.content_hash == sheet.content_hash
    assert [s.points for s in stored.move_sets] == [s.points for s in sheet.move_sets]

    # The engine's greedy plan is the weekly plan, move for move.
    weekly = overview(session, world.league)
    assert weekly.sheet is not None
    assert [(m.add, m.drop, m.gain, m.games_added) for m in sheet.engine_plan] == [
        (m.add, m.drop, m.gain, m.games_added) for m in weekly.sheet.moves
    ]
    assert sheet.engine_plan
    assert stream_count(session) == len(sheet.engine_plan)  # the weekly run added none


def test_changed_facts_add_a_row_and_the_first_facts_again_reuse_theirs(session: Session) -> None:
    world = streaming_world(session)
    a = run_league(session, world.league, WORLD_NOW).sheet
    assert a is not None
    rerun = run_league(session, world.league, WORLD_NOW).sheet
    assert rerun is not None
    assert rerun.id == a.id
    assert daily_rows(session, world.league.id) == 1

    # Newer projections are new facts: a new row.
    projections(session, world, {"Filler 1": 75.0, "Filler 2": 25.0},
                WORLD_NOW - timedelta(minutes=30), "newer")  # fmt: skip
    b = run_league(session, world.league, WORLD_NOW).sheet
    assert b is not None
    assert b.content_hash != a.content_hash
    assert b.id != a.id
    assert daily_rows(session, world.league.id) == 2

    # A's facts again (say the newer projections were withdrawn) are A's row, not a third one.
    again = a.model_copy(update={"id": uuid4(), "as_of": WORLD_NOW + timedelta(hours=1)})
    assert read_models.save_fact_sheet(session, again) == a.id
    assert daily_rows(session, world.league.id) == 2


def test_each_reason_for_no_moves_gets_its_own_status(session: Session) -> None:
    world = streaming_world(session)
    ws = weekly_sheet(session, world.league, WORLD_NOW)

    def build(ws: WeeklySheet) -> DailyFactSheet:
        return build_daily_sheet(
            league=world.league, now=WORLD_NOW, for_date=WORLD_NOW.date(), recap=None, weekly=ws
        )

    assert build(ws).move_status is MoveStatus.SCORED
    no_limit = build(replace(ws, adds_allowed=None, adds_left=None))
    assert no_limit.move_status is MoveStatus.NO_ADD_LIMIT
    assert no_limit.adds is None
    assert not no_limit.moves
    spent = build(replace(ws, adds_left=0))
    assert spent.move_status is MoveStatus.NO_ADDS_LEFT
    assert spent.adds is not None
    assert spent.adds.left == 0
    assert build(replace(ws, free_agents=())).move_status is MoveStatus.NONE_FOUND
    alone = build(replace(ws, opponent=None))  # no opponent this week: the moves still count
    assert alone.move_status is MoveStatus.SCORED
    categories = build(replace(ws, rules=ws.rules.model_copy(
        update={"scoring": ws.rules.scoring.model_copy(update={"weights": {}})})))  # fmt: skip
    assert categories.move_status is MoveStatus.CATEGORIES
    for sheet in (no_limit, spent, categories):
        assert sheet.no_move_points is None
        assert not sheet.move_sets
        assert not sheet.move_players


def test_rules_without_an_add_limit_or_with_none_left_reach_the_saved_sheet(
    session: Session,
) -> None:
    world = streaming_world(session)
    ws = weekly_sheet(session, world.league, WORLD_NOW)
    assert ws.adds_left is not None
    assert ws.adds_allowed is not None
    unlimited = ws.rules.model_copy(update={"acquisition_limits": AcquisitionLimits()})
    league_data.save_rules(session, world.league.id, RulesRecord(rules=unlimited), WORLD_NOW)
    session.flush()
    out = run_league(session, world.league, WORLD_NOW)
    assert out.sheet is not None
    assert out.sheet.move_status is MoveStatus.NO_ADD_LIMIT

    used = ws.adds_allowed - ws.adds_left
    spent = ws.rules.model_copy(update={"acquisition_limits": AcquisitionLimits(per_matchup=used)})
    league_data.save_rules(session, world.league.id, RulesRecord(rules=spent), WORLD_NOW)
    session.flush()
    out = run_league(session, world.league, WORLD_NOW)
    assert out.sheet is not None
    assert out.sheet.move_status is MoveStatus.NO_ADDS_LEFT
    assert daily_rows(session, world.league.id) == 2


def test_a_per_day_add_limit_counts_only_the_weeks_days_with_a_game(session: Session) -> None:
    world = streaming_world(session)  # games Monday to Friday, none at the weekend
    ws = weekly_sheet(session, world.league, WORLD_NOW)
    limits = AcquisitionLimits(per_matchup_per_day=1.0)
    rules = ws.rules.model_copy(update={"acquisition_limits": limits})
    league_data.save_rules(session, world.league.id, RulesRecord(rules=rules), WORLD_NOW)
    session.flush()
    assert weekly_sheet(session, world.league, WORLD_NOW).adds_allowed == 5


# --------------------------------------------------------------------------- odd days


def test_a_run_after_the_first_tip_off_still_saves_a_sheet(session: Session) -> None:
    world = streaming_world(session)
    ws = weekly_sheet(session, world.league, WORLD_NOW)
    assert ws.first_tip_utc is not None
    out = run_league(session, world.league, ws.first_tip_utc + timedelta(minutes=5))
    assert out.failure is None
    assert out.sheet_failure is None
    assert out.sheet is not None


def test_a_night_with_no_games_still_saves_the_days_facts(session: Session) -> None:
    world = build_world(session)
    out = run_league(session, world.league, datetime(2026, 11, 8, 11, 20, tzinfo=WORLD_NOW.tzinfo))
    assert out.failure is None
    assert out.recap_failure is None
    assert out.sheet_failure is None
    assert out.sheet is not None
    assert out.sheet.recap is None or out.sheet.recap.games == 0


def test_an_unknown_lineup_is_saved_as_unknown(session: Session) -> None:
    world = build_world(session, lineups_on=())
    out = run_league(session, world.league, WORLD_NOW)
    assert out.sheet is not None
    assert out.sheet.recap is not None
    assert out.sheet.recap.lineup_known is False


def test_a_missing_recap_still_saves_todays_facts(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = streaming_world(session)

    def missing(*_args: object, **_kwargs: object) -> None:
        raise MissingFactsError("last night isn't loaded")

    monkeypatch.setattr("fantasy_helper.pipeline.daily.load_daily", missing)
    out = run_league(session, world.league, WORLD_NOW)
    assert out.recap_skipped
    assert out.sheet_failure is None
    assert out.sheet is not None
    assert out.sheet.recap is None
    assert out.sheet.move_status is MoveStatus.SCORED


def test_a_new_matchup_week_keeps_last_nights_week_in_the_recap(session: Session) -> None:
    world: World = streaming_world(session)
    monday = datetime(2026, 11, 9, 11, 20, tzinfo=WORLD_NOW.tzinfo)
    out = run_league(session, world.league, monday)
    assert out.failure is None, out.failure
    assert out.sheet_failure is None, out.sheet_failure
    assert out.sheet is not None
    if out.sheet.recap is not None:
        assert out.sheet.recap.week != out.sheet.week


# --------------------------------------------------------------------------- failures


@pytest.mark.parametrize(
    ("target", "error", "kind"),
    [
        ("fantasy_helper.pipeline.daily.load_weekly", httpx.ConnectError("down"),
         FailureKind.NETWORK),
        ("fantasy_helper.pipeline.daily.build_daily_sheet", ValueError("boom"), FailureKind.BUG),
        ("fantasy_helper.storage.repositories.read_models.save_fact_sheet",
         OperationalError("insert", {}, Exception("gone")), FailureKind.DATABASE),
    ],
)  # fmt: skip
def test_a_broken_sheet_is_a_warning_and_never_costs_the_report(
    session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    error: Exception,
    kind: FailureKind,
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(target, broken)
    world = Recorded(session, tmp_path)
    result = world.run()
    # load_weekly is only used where lineups don't lock in: the lock-in league loads its own.
    hit = [lg for lg in result.leagues if not (kind is FailureKind.NETWORK and lg.lock_in)]
    assert hit
    for lg in result.leagues:
        assert lg.failure is None
        assert lg.recap_failure is None
        assert lg.report is not None  # the report and its cards are saved
        if lg in hit:
            assert lg.sheet_failure is kind
            assert lg.sheet is None
        else:
            assert lg.sheet_failure is None
            assert lg.sheet is not None
    (lock,) = [lg for lg in result.leagues if lg.lock_in]
    assert lock.calls > 0
    locks = RecommendationRow.call_type == CallType.LOCK_OR_PASS.value
    assert session.scalar(select(func.count(RecommendationRow.id)).where(locks)) == lock.calls
    assert daily_rows(session) == len(result.leagues) - len(hit)
    # A load that fails also costs the lock-in league its matchup forecast.
    forecasts = [lg for lg in result.leagues if lg.odds_failure is not None]
    assert forecasts == ([lock] if kind is FailureKind.NETWORK else [])
    assert result.retryable_failures() == (len(hit) + len(forecasts) if kind.retryable else 0)

    lines = sheet_lines(result, attempts=1)  # one per platform and kind
    assert len(lines) == len({lg.league.platform for lg in hit})
    for line in lines:  # counts and platforms only, never a league's name
        assert re.fullmatch(
            r"the writer's daily facts failed for \d+ (ESPN|Sleeper) leagues? "
            r"\(the report is unaffected\): .+",
            line,
        ), line


def test_a_league_whose_lock_calls_or_recap_break_has_no_sheet(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(daily_pipeline, "_lock_in_cards", broken)
    real = load_daily

    def recap_down(session: Session, league: League, **kwargs):  # type: ignore[no-untyped-def]
        if not is_lock_in(session, league):
            raise httpx.ConnectError("down")
        return real(session, league, **kwargs)

    monkeypatch.setattr("fantasy_helper.pipeline.daily.load_daily", recap_down)
    result = Recorded(session, tmp_path).run()
    for lg in result.leagues:
        assert lg.failure is not None or lg.recap_failure is not None
        assert lg.sheet is None
        assert lg.sheet_failure is None
    assert daily_rows(session) == 0
    assert sheet_lines(result, attempts=1) == []


def test_a_dry_run_leaves_no_sheet(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = Recorded(session, tmp_path)

    @contextmanager
    def in_a_savepoint(_url: str) -> Iterator[Session]:
        with session.begin_nested():  # an exception rolls it back, as the real transaction does
            yield session

    monkeypatch.setattr(cli_run, "pipeline_transaction", in_a_savepoint)
    monkeypatch.setattr(cli_run, "make_client", lambda: world.client)
    monkeypatch.setattr(cli_run, "run_daily", partial(run_daily, clock=FixedClock()))

    class Phone:
        def send(self, _alert: object) -> None:
            pass

    result = cli_run._run_once(
        "unused", KEY, world.store, RunEvents(RunKind.DAILY, Phone(), label="Daily run"),
        dry_run=True,
    )  # fmt: skip
    assert [lg.sheet for lg in result.leagues if lg.sheet is not None]  # sheets were built
    assert daily_rows(session) == 0  # and none was kept
    assert session.scalar(select(func.count(RecommendationRow.id))) == 0
