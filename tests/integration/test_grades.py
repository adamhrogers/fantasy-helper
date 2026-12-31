"""`fh report grades` end to end on a closed week, in its own throwaway database (the registry
can't be emptied, so what this commits must never reach the other tests).

The world: an ESPN league, week 4 (Monday 2026-11-09 to Sunday 2026-11-15, scoring periods 20 to 26
because opening night was 2026-10-21), one point per point scored. Every number is worked out here.

Lock or pass, player P: the engine said LOCK the Tuesday game (25 points), the baseline said PASS.
  The forecasts: Thursday mean 20, Saturday mean 10, no spread, always played.
  V(Saturday) = 10, V(Thursday) = max(20, 10) = 20 = the saved value of waiting.
  The replay: Thursday he scores 12 >= 10, so it locks: waiting = 12. Lift = 25 - 12 = +13.
  Waiting (12) scored no more than the locked game (25): LOCK was right, y = 1.
Streaming (add F, drop B), two days Tue and Wed, A shared by all three lineups:
  engine alone F: 30 + 20 = 50. Baseline alone G (Tue only): 12. No move alone B: 5 + 10 = 15.
  Lift = 50 - 12 = +38. Confidence: 50 > 15, y = 1.
Odds: p = 0.7, my side won: lift = 0.25 - (0.7 - 1)^2 = 0.25 - 0.09 = +0.16. y = 1.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, pool, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from fantasy_helper.cli import _common
from fantasy_helper.cli import report as report_cli
from fantasy_helper.cli.main import app
from fantasy_helper.domain.league import (
    CategoryRule,
    League,
    LeagueFormat,
    LeagueRules,
    LineupMode,
    Platform,
    RosterSlot,
    ScoringRules,
    ScoringType,
)
from fantasy_helper.domain.recommendations import (
    Action,
    CallInputs,
    CallType,
    Claim,
    Move,
    OutcomeWindow,
    Recommendation,
)
from fantasy_helper.domain.records import MatchupRecord, MatchupSide, RulesRecord
from fantasy_helper.domain.stats import Stat
from fantasy_helper.domain.users import Role, User
from fantasy_helper.evaluation import grader
from fantasy_helper.evaluation.metrics import Reason, Status
from fantasy_helper.pipeline.lock_calls import ENGINE_PRODUCER
from fantasy_helper.storage import migrate
from fantasy_helper.storage.db import make_engine, normalize_url
from fantasy_helper.storage.repositories import league_data, leagues, users
from fantasy_helper.storage.repositories import recommendations as registry
from fantasy_helper.storage.tables import NbaGameRow, PlayerGameStatRow, PlayerRow

pytestmark = pytest.mark.db

CREATED = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
FIRST_TIP = datetime(2026, 11, 10, 23, 0, tzinfo=UTC)
WINDOW_END = datetime(2026, 11, 16, 13, 0, tzinfo=UTC)
CLOCK_NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
OPENING = date(2026, 10, 21)
TUE, WED, THU, SAT = date(2026, 11, 10), date(2026, 11, 11), date(2026, 11, 12), date(2026, 11, 14)


class _Clock:
    def now(self) -> datetime:
        return CLOCK_NOW


@pytest.fixture
def scratch(database_url: str) -> Iterator[tuple[str, Engine]]:
    base = make_url(normalize_url(database_url))
    name = f"{base.database}_grades"
    admin = make_engine(database_url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = base.set(database=name).render_as_string(hide_password=False)
    migrate.upgrade(url, "head")
    engine = make_engine(url, poolclass=pool.NullPool)
    try:
        yield url, engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def game(session: Session, day: date, period: int, n: int, gid: UUID | None = None) -> UUID:
    row = NbaGameRow(
        id=gid or uuid4(), season=2027, espn_game_id=f"g{n}", scoring_period=period,
        tip_utc=datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=23),
        home_team="AAA", away_team="BBB",
    )  # fmt: skip
    session.add(row)
    return row.id


def player(session: Session, name: str) -> UUID:
    row = PlayerRow(id=uuid4(), full_name=name, nba_team="AAA")
    session.add(row)
    return row.id


def line(session: Session, pid: UUID, gid: UUID, day: date, period: int, pts: float) -> None:
    session.add(PlayerGameStatRow(
        player_id=pid, game_id=gid, season=2027, game_date=day, scoring_period=period,
        team="AAA", played=True, pts=pts,
    ))  # fmt: skip


def rec(
    owner: UUID,
    league: UUID,
    kind: CallType,
    version: int,
    *,
    p: float,
    claim: Claim,
    baseline: Claim,
    detail: dict[str, Any],
) -> Recommendation:
    return Recommendation(
        created_at=CREATED, league_id=league, user_id=owner, platform=Platform.ESPN,
        format=LeagueFormat.POINTS, call_type=kind, claim=claim, expected_value=1.0,
        confidence=p, baseline_call=baseline,
        inputs=CallInputs(projection_snapshot_ids=(), settings_version=version),
        producer=ENGINE_PRODUCER, outcome_window=OutcomeWindow(start=FIRST_TIP, end=WINDOW_END),
        first_tip_utc=FIRST_TIP, detail=detail,
    )  # fmt: skip


def forecast(day: date, mean: float) -> dict[str, Any]:
    return {"date": day.isoformat(), "tip_utc": f"{day.isoformat()}T23:00:00+00:00",
            "mean": mean, "sd": 0.0, "play_probability": 1.0, "source": "x"}  # fmt: skip


def pending_matchup() -> MatchupRecord:
    """A second matchup for the owner's team in week 4, still undecided."""
    return MatchupRecord(
        external_id="m4x", period=4, winner=None,
        home=MatchupSide(team_external_id="T3", total_points=1.0,
                         points_by_period={n: 1.0 for n in range(20, 27)}),
        away=MatchupSide(team_external_id="T1", total_points=1.0,
                         points_by_period={n: 1.0 for n in range(20, 27)}),
    )  # fmt: skip


def build(engine: Engine, extra_matchup: str | None = None) -> dict[str, Any]:
    """`extra_matchup` ("before" or "after") adds a second week-4 matchup for T1 on either side of
    the decided one in insertion order."""
    with Session(engine) as session, session.begin():
        owner = users.create(session, User(
            email="grader@example.com", display_name="Test Owner",
            timezone="America/New_York", role=Role.OWNER,
        ))  # fmt: skip
        mine, _ = leagues.upsert(session, League(
            user_id=owner.id, platform=Platform.ESPN, external_id="L1", season=2027,
            name="Grade league", my_team_external_id="T1",
        ))  # fmt: skip
        rules = LeagueRules(
            team_count=2, lineup_mode=LineupMode.DAILY,
            scoring=ScoringRules(scoring_type=ScoringType.POINTS, weights={Stat.POINTS: 1.0}),
            roster_slots=(RosterSlot.named("UTIL", 2),),
        )  # fmt: skip
        version, _ = league_data.save_rules(session, mine.id, RulesRecord(rules=rules), CREATED)
        if extra_matchup == "before":
            league_data.upsert_matchups(session, mine.id, [pending_matchup()])
        league_data.upsert_matchups(session, mine.id, [MatchupRecord(
            external_id="m4", period=4, winner="home",
            home=MatchupSide(team_external_id="T1", total_points=300.0,
                             points_by_period={n: 10.0 for n in range(20, 27)}),
            away=MatchupSide(team_external_id="T2", total_points=250.0,
                             points_by_period={n: 9.0 for n in range(20, 27)}),
        )])  # fmt: skip
        if extra_matchup == "after":
            league_data.upsert_matchups(session, mine.id, [pending_matchup()])
        game(session, OPENING, 1, 0)  # opening night: week 4 starts at period 20
        g_tue, g_wed = game(session, TUE, 21, 1), game(session, WED, 22, 2)
        g_thu, g_sat = game(session, THU, 23, 3), game(session, SAT, 25, 4)
        session.flush()
        p, f, b, g = (player(session, n) for n in ("Lock Pat", "Stream Fay", "Drop Bo", "Base Gus"))
        session.flush()
        for pid, gid, day, period, pts in (
            (p, g_tue, TUE, 21, 25.0),
            (p, g_thu, THU, 23, 12.0),
            (p, g_sat, SAT, 25, 40.0),
            (f, g_tue, TUE, 21, 30.0),
            (f, g_wed, WED, 22, 20.0),
            (b, g_tue, TUE, 21, 5.0),
            (b, g_wed, WED, 22, 10.0),
            (g, g_tue, TUE, 21, 12.0),
        ):
            line(session, pid, gid, day, period, pts)
        session.flush()
        out = {"owner": owner.id, "league": mine.id, "p": p, "f": f, "g_tue": g_tue,
               "version": version}  # fmt: skip
        lock = rec(
            owner.id, mine.id, CallType.LOCK_OR_PASS, version, p=0.7,
            claim=Claim(text="lock", moves=(Move(action=Action.LOCK, player_id=p),)),
            baseline=Claim(text="pass", moves=(Move(action=Action.PASS, player_id=p),)),
            detail={"week": 4, "latest_game_date": TUE.isoformat(), "value_of_waiting": 20.0,
                    "upcoming": [forecast(THU, 20.0), forecast(SAT, 10.0)]},
        )  # fmt: skip
        registry.record(session, lock, f"lock_or_pass:{p}:{g_tue}")
        a = uuid4()
        both, one = [TUE, WED], [TUE]
        stream = rec(
            owner.id, mine.id, CallType.STREAM, version, p=0.6,
            claim=Claim(text="add", moves=(Move(action=Action.ADD, player_id=f),
                                           Move(action=Action.DROP, player_id=b))),
            baseline=Claim(text="add", moves=(Move(action=Action.ADD, player_id=g),
                                              Move(action=Action.DROP, player_id=b))),
            detail={"week": 4, "lineups": {
                "no_move": lines(**{str(a): both, str(b): both}),
                "engine": lines(**{str(a): both, str(f): both}),
                "baseline": lines(**{str(a): both, str(g): one}),
            }},
        )  # fmt: skip
        registry.record(session, stream, f"stream:4:{f}:{b}")
        odds = rec(owner.id, mine.id, CallType.MATCHUP_ODDS, version, p=0.7,
                   claim=Claim(text="win"), baseline=Claim(text="coin flip"),
                   detail={"week": 4})  # fmt: skip
        registry.record(session, odds, "matchup_odds:4:2026-11-09")
        # The league later doubles its points: the calls above were made under version 1, so they
        # are still scored at one point a point (the numbers in the header).
        doubled = rules.model_copy(update={"scoring": ScoringRules(
            scoring_type=ScoringType.POINTS, weights={Stat.POINTS: 2.0})})  # fmt: skip
        later, created = league_data.save_rules(
            session, mine.id, RulesRecord(rules=doubled), CREATED + timedelta(days=3)
        )
        assert (version, later, created) == (1, 2, True)
    return out


def lines(**days: list[date]) -> dict[str, list[str]]:
    return {k: [d.isoformat() for d in v] for k, v in days.items()}


def table_counts(engine: Engine) -> dict[str, int]:
    with Session(engine) as session:
        names = session.execute(text("select tablename from pg_tables where schemaname='public'"))
        return {
            n: session.execute(text(f'select count(*) from "{n}"')).scalar_one()  # noqa: S608
            for (n,) in names.all()
        }


def table_fingerprint(engine: Engine) -> dict[str, str]:
    with Session(engine) as session:
        names = session.execute(text("select tablename from pg_tables where schemaname='public'"))
        return {
            n: session.execute(
                text(
                    "select coalesce(md5(string_agg(t::text, '|' order by t::text)), '') "  # noqa: S608
                    f'from "{n}" t'
                )
            ).scalar_one()
            for (n,) in names.all()
        }


@pytest.fixture
def world(
    scratch: tuple[str, Engine], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[Engine, Path]:
    url, engine = scratch
    build(engine)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("FH_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(report_cli, "SystemClock", _Clock)
    return engine, tmp_path


def run(*args: str) -> str:
    result = CliRunner().invoke(app, ["report", "grades", *args])
    assert result.exit_code == 0, result.output
    return result.output


def test_the_command_scores_all_three_call_types_and_writes_nothing(
    world: tuple[Engine, Path],
) -> None:
    engine, data_dir = world
    before = table_fingerprint(engine)
    counts = table_counts(engine)
    out = run()
    # The three hand-worked results.
    assert "LOCK OR PASS" in out
    assert "STREAMING" in out
    assert "MATCHUP ODDS" in out
    assert "+13.00 over 1 calls" in out
    assert "+38.00 over 1 calls" in out
    assert "+0.16 over 1 calls" in out
    assert "INCOMPLETE" in out
    # ADR 0041 "The summary": 20 calls with differing choices from 5 league-weeks; odds need 20.
    assert (
        "Incomplete means too few headline calls have a scored lift in the main result. Lock or "
        "pass and streaming need 20 whose choices differ, from at least 5 league-weeks. Odds "
        "need 20 with a scored lift (each is its own league-week)."
    ) in out
    # Confidence: lock y = 1 with p = 0.7: (0.7 - 1)^2 = 0.09 -> Brier 0.090.
    assert "Brier score: 0.090 over 1 scored confidence results" in out
    # Stream p = 0.6, y = 1: (0.6 - 1)^2 = 0.16 -> 0.160.
    assert "Brier score: 0.160 over 1 scored confidence results" in out
    # The limits are printed, and there is never an "everything matches" line.
    assert "Limits (ADR 0041):" in out
    assert "not official grades" in out
    assert "match" not in out.lower().replace("matchup", "")
    assert "HEADLINE CALLS" not in out
    # Nothing written: every table byte for byte the same, and no file made.
    assert table_fingerprint(engine) == before
    assert table_counts(engine) == counts
    assert list(data_dir.iterdir()) == []


def test_the_calls_flag_lists_each_headline_call(world: tuple[Engine, Path]) -> None:
    out = run("--calls")
    assert "HEADLINE CALLS" in out
    assert "lock_or_pass | Grade league | week 4" in out
    # Lock: current game 25 points, replayed waiting 12 -> lift 25 - 12 = 13; LOCK was right, y = 1.
    assert "lift: scored 13.000 (current game 25.00 vs replayed waiting 12.00)" in out
    assert "confidence event: scored 1.000 (current game 25.00 vs replayed waiting 12.00)" in out
    # Stream: engine-only days 50, baseline-only days 12 -> 38; versus no move 15 -> engine wins.
    assert "lift: scored 38.000 (engine-only days 50.00 vs baseline-only days 12.00)" in out
    assert (
        "confidence event: scored 1.000 (engine-only days 50.00 vs no-move-only days 15.00)" in out
    )
    # Odds: official winner, my side, p = 0.7, y = 1 -> 0.25 - (0.7 - 1)^2 = 0.16.
    assert "official winner: home, my side home; saved chance to win 0.7" in out
    assert "lift: scored 0.160 | confidence event (a win): scored 1.000" in out
    assert "engine: lock Lock Pat; baseline: pass Lock Pat" in out
    assert "add Stream Fay" in out


def test_the_live_flag_leaves_the_mornings_calls_out(world: tuple[Engine, Path]) -> None:
    """The world's calls are all the morning's; those made during the day are graded apart."""
    out = run("--live", "--calls")
    assert "made during the day" in out
    assert "lock_or_pass | Grade league" not in out


def test_a_write_inside_the_commands_transaction_is_refused(
    world: tuple[Engine, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, _ = world
    seen: list[str] = []
    refused: list[str] = []
    real_grade = grader.grade_calls

    def listen(session: Session) -> None:
        @event.listens_for(session.get_bind(), "before_cursor_execute")
        def record(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
            seen.append(statement)

    def probing(session: Session, owner_id: UUID, now: datetime, **how: Any) -> Any:
        report = real_grade(session, owner_id, now, **how)
        for write in ("update users set display_name = 'x'", "delete from nba_games"):
            try:
                with session.begin_nested():
                    session.execute(text(write))
            except DBAPIError as exc:
                refused.append(str(exc.orig))
        return report

    real_tx = _common.transaction

    from contextlib import contextmanager

    @contextmanager
    def watched(url: str) -> Iterator[Session]:
        with real_tx(url) as session:
            listen(session)
            yield session

    monkeypatch.setattr(report_cli, "transaction", watched)
    monkeypatch.setattr(grader, "grade_calls", probing)
    run()
    # The first statement the command sent is the read-only switch...
    assert seen[0].strip().upper() == "SET TRANSACTION READ ONLY"
    # ...so Postgres refuses both writes.
    assert len(refused) == 2
    assert all("read-only transaction" in r for r in refused)
    with Session(engine) as session:
        assert session.execute(text("select display_name from users")).scalar_one() == "Test Owner"


def test_a_missing_owner_stops_with_a_message(
    scratch: tuple[str, Engine], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    url, _ = scratch
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("FH_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(app, ["report", "grades"])
    assert result.exit_code == 1
    assert "no user yet" in result.output


# =================================================================================== NEW
# Added for the rules on several rows a date, matchups that aren't one, two leagues, and rules
# that can't be read. Every number is worked out here; the world is the one in the header.


def graded(engine: Engine, owner: UUID) -> grader.GradeReport:
    with Session(engine) as session:
        return grader.grade_calls(session, owner, CLOCK_NOW)


def of_type(report: grader.GradeReport, call_type: str, league: UUID | None = None) -> Any:
    found = [
        g
        for g in report.grades
        if g.call.call_type == call_type and (league is None or g.call.league_id == league)
    ]
    assert len(found) == 1
    return found[0]


LOW_IDS = (UUID(int=1), UUID(int=2))  # sort before any random game ID
HIGH_IDS = (UUID(int=2**128 - 1), UUID(int=2**128 - 2))  # and after


@pytest.mark.parametrize("ids", [LOW_IDS, HIGH_IDS], ids=["lower game id", "higher game id"])
@pytest.mark.parametrize("extra", ["sat out", "played"])
def test_several_rows_on_one_date_through_the_real_loading(
    scratch: tuple[str, Engine], ids: tuple[UUID, UUID], extra: str
) -> None:
    _, engine = scratch
    made = build(engine)
    with Session(engine) as session, session.begin():
        thu_extra = game(session, THU, 23, 10, ids[0])  # a second game for P on Thursday
        tue_extra = game(session, TUE, 21, 11, ids[1])  # and one for F on Tuesday
        session.flush()
        played = extra == "played"
        for pid, gid, day, period, pts in (
            (made["p"], thu_extra, THU, 23, 8.0),
            (made["f"], tue_extra, TUE, 21, 4.0),
        ):
            session.add(PlayerGameStatRow(
                player_id=pid, game_id=gid, season=2027, game_date=day, scoring_period=period,
                team="AAA", played=played, pts=pts if played else None,
            ))  # fmt: skip
    report = graded(engine, made["owner"])
    lock = of_type(report, "lock_or_pass")
    stream = of_type(report, "stream")
    # Played: P Thursday 12 + 8 = 20 >= V(Saturday) = 10, so the replay locks it: waiting 20,
    # lift 25 - 20 = 5. F Tuesday 30 + 4 = 34, plus Wednesday 20 = 54; lift 54 - 12 = 42.
    # Sat out: the extra rows add nothing, whatever their game ID: the header's 13 and 38.
    expected = (5.0, 20.0, 42.0, 54.0) if played else (13.0, 12.0, 38.0, 50.0)
    got = (lock.lift.value, lock.lift.other, stream.lift.value, stream.lift.engine)
    assert got == expected
    assert (lock.confidence.value, stream.confidence.value) == (1.0, 1.0)


@pytest.mark.parametrize("order", ["before", "after"])
def test_two_matchups_for_the_owners_team_are_no_matchup_in_either_row_order(
    scratch: tuple[str, Engine],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    order: str,
) -> None:
    # Week 4 has the decided matchup (T1 beat T2) and a second one for T1 with no winner yet,
    # inserted before or after it. Neither decides: both orders give "no matchup found" (never
    # "no official winner yet", never the decided win), and no matchup is shown.
    url, engine = scratch
    made = build(engine, extra_matchup=order)
    report = graded(engine, made["owner"])
    odds = of_type(report, "matchup_odds")
    assert (odds.lift.status.value, odds.lift.reason.value) == (
        "can't be graded",
        "no matchup found",
    )
    assert (odds.confidence.status.value, odds.confidence.reason.value) == (
        "can't be graded", "no matchup found"
    )  # fmt: skip
    assert report.matchups[odds.call.id] is None
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("FH_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(report_cli, "SystemClock", _Clock)
    out = run("--calls")
    assert "official winner: not shown (no single matchup for this week was found)" in out
    assert "official winner: home" not in out


def test_each_league_is_scored_by_its_own_rules_for_the_same_player_and_game(
    scratch: tuple[str, Engine],
) -> None:
    _, engine = scratch
    made = build(engine)
    with Session(engine) as session, session.begin():
        other, _ = leagues.upsert(session, League(
            user_id=made["owner"], platform=Platform.ESPN, external_id="L2", season=2027,
            name="Triple league", my_team_external_id="T9",
        ))  # fmt: skip
        triple = LeagueRules(
            team_count=2, lineup_mode=LineupMode.DAILY,
            scoring=ScoringRules(scoring_type=ScoringType.POINTS, weights={Stat.POINTS: 3.0}),
            roster_slots=(RosterSlot.named("UTIL", 2),),
        )  # fmt: skip
        version, _ = league_data.save_rules(session, other.id, RulesRecord(rules=triple), CREATED)
        lock = rec(
            made["owner"], other.id, CallType.LOCK_OR_PASS, version, p=0.7,
            claim=Claim(text="lock", moves=(Move(action=Action.LOCK, player_id=made["p"]),)),
            baseline=Claim(text="pass", moves=(Move(action=Action.PASS, player_id=made["p"]),)),
            detail={"week": 4, "latest_game_date": TUE.isoformat(), "value_of_waiting": 20.0,
                    "upcoming": [forecast(THU, 20.0), forecast(SAT, 10.0)]},
        )  # fmt: skip
        registry.record(session, lock, f"lock_or_pass:{made['p']}:{made['g_tue']}")
    report = graded(engine, made["owner"])
    first = of_type(report, "lock_or_pass", made["league"])
    second = of_type(report, "lock_or_pass", other.id)
    # League 1 (1 point a point): current 25, replay locks Thursday's 12: lift 25 - 12 = 13.
    assert (first.lift.engine, first.lift.other, first.lift.value) == (25.0, 12.0, 13.0)
    # League 2 (3 points a point), same player and games: current 3 * 25 = 75, Thursday
    # 3 * 12 = 36 >= V(Saturday) = 10 so it locks: lift 75 - 36 = 39.
    assert (second.lift.engine, second.lift.other, second.lift.value) == (75.0, 36.0, 39.0)


def test_rules_that_cant_be_read_are_missing_rules(scratch: tuple[str, Engine]) -> None:
    _, engine = scratch
    made = build(engine)
    with Session(engine) as session, session.begin():
        session.execute(text(
            "update league_settings_versions set rules = '{\"not\": \"rules\"}'::jsonb "
            "where version = 1"
        ))  # fmt: skip
    report = graded(engine, made["owner"])
    for call_type in ("lock_or_pass", "stream"):
        g = of_type(report, call_type)
        assert (g.lift.status.value, g.lift.reason.value) == ("can't be graded", "missing rules")
        assert g.confidence.reason is not None
        assert g.confidence.reason.value == "missing rules"


# ========================================================================= REVIEW FIXES


def cli_env(url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("FH_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(report_cli, "SystemClock", _Clock)


def add_second_player(
    engine: Engine,
    made: dict[str, Any],
    *,
    action: str = "pass",
    week: int = 4,
    thursday: float = 30.0,
) -> UUID:
    """Player Q in the same league, with his own games: Tuesday 25 (the current game), Thursday
    `thursday`, Saturday 40, and a saved lock-or-pass call (engine `action`, the baseline the
    other one). Same forecasts as P: V(Saturday) = 10, V(Thursday) = 20 = the saved value.
    Thursday 30 >= 10, so the replay locks it: waiting 30. Lock: 25 vs 30."""
    other = "lock" if action == "pass" else "pass"
    acts = {"lock": Action.LOCK, "pass": Action.PASS}
    with Session(engine) as session, session.begin():
        q = player(session, "Pass Quinn")
        g_tue, g_thu, g_sat = (game(session, d, per, n) for d, per, n in (
            (TUE, 21, 20), (THU, 23, 21), (SAT, 25, 22)))  # fmt: skip
        session.flush()
        for gid, day, period, pts in (
            (g_tue, TUE, 21, 25.0),
            (g_thu, THU, 23, thursday),
            (g_sat, SAT, 25, 40.0),
        ):
            line(session, q, gid, day, period, pts)
        session.flush()
        call = rec(
            made["owner"], made["league"], CallType.LOCK_OR_PASS, made["version"], p=0.7,
            claim=Claim(text=action, moves=(Move(action=acts[action], player_id=q),)),
            baseline=Claim(text=other, moves=(Move(action=acts[other], player_id=q),)),
            detail={"week": week, "latest_game_date": TUE.isoformat(), "value_of_waiting": 20.0,
                    "upcoming": [forecast(THU, 20.0), forecast(SAT, 10.0)]},
        )  # fmt: skip
        registry.record(session, call, f"lock_or_pass:{q}:{g_tue}")
    return q


def test_a_pass_call_labels_each_figure_with_its_own_points(
    scratch: tuple[str, Engine], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Q: current game 25, replayed waiting 30. The engine said PASS, the baseline LOCK.
    # Lift = the engine's choice minus the baseline's = PASS (waiting 30) - LOCK (current 25)
    # = +5, so the pair is printed waiting first. Confidence: PASS is right when waiting scored
    # more than the current game: 30 > 25, y = 1, printed current game first.
    url, engine = scratch
    made = build(engine)
    add_second_player(engine, made)
    cli_env(url, monkeypatch, tmp_path)
    out = run("--calls")
    assert "lift: scored 5.000 (replayed waiting 30.00 vs current game 25.00)" in out
    assert "confidence event: scored 1.000 (current game 25.00 vs replayed waiting 30.00)" in out
    assert "lift: scored 13.000 (current game 25.00 vs replayed waiting 12.00)" in out  # P's LOCK


@pytest.mark.parametrize("saved", ["[]", "null", '"x"'])
def test_saved_rules_that_are_not_an_object_are_missing_rules(
    scratch: tuple[str, Engine], saved: str
) -> None:
    _, engine = scratch
    made = build(engine)
    with Session(engine) as session, session.begin():
        session.execute(text(
            f"update league_settings_versions set rules = '{saved}'::jsonb where version = 1"  # noqa: S608
        ))  # fmt: skip
    report = graded(engine, made["owner"])
    for call_type in ("lock_or_pass", "stream"):
        g = of_type(report, call_type)
        assert (g.lift.status.value, g.lift.reason.value) == ("can't be graded", "missing rules")
        assert g.confidence.reason is not None
        assert g.confidence.reason.value == "missing rules"


def test_a_categories_league_is_not_a_points_league_and_never_crashes_the_report(
    scratch: tuple[str, Engine], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    url, engine = scratch
    made = build(engine)
    p, f = made["p"], made["f"]
    a, b, g = uuid4(), uuid4(), uuid4()
    both = [TUE, WED]
    with Session(engine) as session, session.begin():
        cat, _ = leagues.upsert(session, League(
            user_id=made["owner"], platform=Platform.ESPN, external_id="L3", season=2027,
            name="Category league", my_team_external_id="T7",
        ))  # fmt: skip
        categories = ScoringRules(
            scoring_type=ScoringType.CATEGORIES,
            categories=(CategoryRule(name="PTS", stat=Stat.POINTS),),
        )
        rules = LeagueRules(
            team_count=2, lineup_mode=LineupMode.DAILY, scoring=categories,
            roster_slots=(RosterSlot.named("UTIL", 2),),
        )  # fmt: skip
        version, _ = league_data.save_rules(session, cat.id, RulesRecord(rules=rules), CREATED)
        detail = {"week": 4, "latest_game_date": TUE.isoformat(), "value_of_waiting": 20.0,
                  "upcoming": [forecast(THU, 20.0), forecast(SAT, 10.0)]}  # fmt: skip
        g_thu = session.execute(
            text("select id from nba_games where espn_game_id = 'g3'")
        ).scalar_one()
        # Different choices on one game, matching choices (LOCK and LOCK) on another.
        for game_id, other in ((made["g_tue"], Action.PASS), (g_thu, Action.LOCK)):
            call = rec(
                made["owner"], cat.id, CallType.LOCK_OR_PASS, version, p=0.7,
                claim=Claim(text="x", moves=(Move(action=Action.LOCK, player_id=p),)),
                baseline=Claim(text="x", moves=(Move(action=other, player_id=p),)),
                detail=detail,
            )  # fmt: skip
            registry.record(session, call, f"lock_or_pass:{p}:{game_id}")
        # Streaming: different lineups for F, and identical ones for G (nothing to score).
        for add, lineups in (
            (f, {"no_move": lines(**{str(a): both, str(b): both}),
                 "engine": lines(**{str(a): both, str(f): both}),
                 "baseline": lines(**{str(a): both, str(g): [TUE]})}),
            (g, {"no_move": lines(**{str(a): both}), "engine": lines(**{str(a): both}),
                 "baseline": lines(**{str(a): both})}),
        ):  # fmt: skip
            call = rec(
                made["owner"], cat.id, CallType.STREAM, version, p=0.6,
                claim=Claim(text="add", moves=(Move(action=Action.ADD, player_id=add),)),
                baseline=Claim(text="add", moves=(Move(action=Action.ADD, player_id=add),)),
                detail={"week": 4, "lineups": lineups},
            )  # fmt: skip
            registry.record(session, call, f"stream:4:{add}:{b}")
    report = graded(engine, made["owner"])  # used to raise inside game_points
    by_key = {gr.call.key: gr for gr in report.grades if gr.call.league_id == cat.id}
    assert len(by_key) == 4
    # Needs points: not a points league, in both results (rules were found).
    for key in (f"lock_or_pass:{p}:{made['g_tue']}", f"stream:4:{f}:{b}"):
        assert (by_key[key].lift.reason, by_key[key].confidence.reason) == (
            Reason.NOT_POINTS,
            Reason.NOT_POINTS,
        ), key
    # Matching choices: lift 0 needs no points, confidence does.
    matching = by_key[f"lock_or_pass:{p}:{g_thu}"]
    assert (matching.lift.status, matching.lift.value) == (Status.SCORED, 0.0)
    assert matching.confidence.reason is Reason.NOT_POINTS
    # Identical lineups need no rules, so both results are 0 even here.
    same = by_key[f"stream:4:{g}:{b}"]
    assert (same.lift.status, same.lift.value) == (Status.SCORED, 0.0)
    assert (same.confidence.status, same.confidence.value) == (Status.SCORED, 0.0)
    # The points league's own calls are unaffected.
    assert of_type(report, "lock_or_pass", made["league"]).lift.value == 13.0
    cli_env(url, monkeypatch, tmp_path)
    run("--calls")  # the whole command runs too


def test_numbers_too_big_for_an_integer_column_never_crash(
    scratch: tuple[str, Engine], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    url, engine = scratch
    made = build(engine)
    huge = 10**12
    q = add_second_player(engine, made, week=huge)
    with Session(engine) as session, session.begin():
        # A settings version that can't exist: a result needing points is "missing rules".
        call = rec(
            made["owner"], made["league"], CallType.LOCK_OR_PASS, huge, p=0.7,
            claim=Claim(text="x", moves=(Move(action=Action.LOCK, player_id=made["p"]),)),
            baseline=Claim(text="x", moves=(Move(action=Action.PASS, player_id=made["p"]),)),
            detail={"week": 4, "latest_game_date": TUE.isoformat(), "value_of_waiting": 20.0,
                    "upcoming": [forecast(THU, 20.0), forecast(SAT, 10.0)]},
        )  # fmt: skip
        registry.record(session, call, f"lock_or_pass:{made['p']}:{uuid4()}")
        sbad = rec(
            made["owner"], made["league"], CallType.STREAM, huge, p=0.6,
            claim=Claim(text="add", moves=(Move(action=Action.ADD, player_id=made["f"]),)),
            baseline=Claim(text="add", moves=(Move(action=Action.ADD, player_id=made["f"]),)),
            detail={"week": 5, "lineups": {
                "no_move": lines(**{str(q): [TUE]}), "engine": lines(**{str(made["f"]): [TUE]}),
                "baseline": lines(**{str(q): [TUE]}),
            }},
        )  # fmt: skip
        registry.record(session, sbad, f"stream:5:{made['f']}:{q}")
        # A week too big to be a matchup period: the week can be read, so "no matchup found".
        odds = rec(made["owner"], made["league"], CallType.MATCHUP_ODDS, made["version"], p=0.7,
                   claim=Claim(text="win"), baseline=Claim(text="coin flip"),
                   detail={"week": huge})  # fmt: skip
        registry.record(session, odds, "matchup_odds:5:2026-11-16")
    report = graded(engine, made["owner"])
    big_odds = next(
        g
        for g in report.grades
        if g.call.call_type == "matchup_odds" and g.call.key.startswith("matchup_odds:5")
    )
    assert (big_odds.lift.reason, big_odds.confidence.reason) == (Reason.NO_MATCHUP,) * 2
    assert big_odds.week == huge
    bad_version = next(
        g
        for g in report.grades
        if g.call.call_type == "lock_or_pass" and g.call.inputs["settings_version"] == huge
    )
    assert (bad_version.lift.reason, bad_version.confidence.reason) == (Reason.MISSING_RULES,) * 2
    stream = next(g for g in report.grades if g.call.key.startswith("stream:5"))
    assert (stream.lift.reason, stream.confidence.reason) == (Reason.MISSING_RULES,) * 2
    # The same week on a lock call is still read: Q's PASS call is scored. Waiting 30 against
    # the current game's 25: lift = 30 - 25 = +5.
    lock_q = next(g for g in report.grades if g.call.key.startswith(f"lock_or_pass:{q}"))
    assert lock_q.week == huge
    assert (lock_q.lift.status, lock_q.lift.value) == (Status.SCORED, 5.0)
    # A week below 1 can't be a matchup period either: unreadable before any query.
    with Session(engine) as session, session.begin():
        low = rec(made["owner"], made["league"], CallType.MATCHUP_ODDS, made["version"], p=0.7,
                  claim=Claim(text="win"), baseline=Claim(text="coin flip"),
                  detail={"week": -(10**12)})  # fmt: skip
        registry.record(session, low, "matchup_odds:6:2026-11-23")
    report = graded(engine, made["owner"])
    neg = next(g for g in report.grades if g.call.key.startswith("matchup_odds:6"))
    assert (neg.lift.reason, neg.confidence.reason) == (Reason.UNREADABLE,) * 2
    cli_env(url, monkeypatch, tmp_path)
    run("--calls")


def test_a_matchup_detail_that_is_not_an_object_lists_no_periods(
    scratch: tuple[str, Engine],
) -> None:
    _, engine = scratch
    made = build(engine)
    with Session(engine) as session, session.begin():
        session.execute(text("update matchups set detail = '[1]'::jsonb where external_id = 'm4'"))
    odds = of_type(graded(engine, made["owner"]), "matchup_odds")
    assert (odds.lift.reason, odds.confidence.reason) == (Reason.WRONG_PERIODS,) * 2
