"""The attempt log and the AI's calls (M4 A6, ADRs 0046 and 0047), in a throwaway database: both
tables refuse every update and delete, so what these tests write must never reach the others.

No model is called: attempts and drafts are written by hand.

The sheet is `made_up_sheet`: two moves, m1 (gain 9.5 alone) and m2 (5.0 alone, 3.5 after m1),
sets {m1}: 409.5, {m2}: 405.0, {m1, m2}: 413.0 over no move 400.0. The engine's plan is m1 then m2.
A draft keeping m2 then m1 prices them 5.0 (m2 alone) and 8.0 (413.0 - 405.0).
"""

from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import JSON, Engine, func, pool, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from fantasy_helper.brain.draft import made_up_sheet
from fantasy_helper.cli import run as cli_run
from fantasy_helper.cli.main import app
from fantasy_helper.domain.brain_attempts import (
    AttemptMatch,
    AttemptPurpose,
    BrainAttemptRecord,
)
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.drafts import Confidence, DraftItem, ReportDraft
from fantasy_helper.domain.facts import DailyFactSheet, SheetKind
from fantasy_helper.domain.league import League, LeagueFormat, Platform
from fantasy_helper.domain.recommendations import (
    Action,
    CallInputs,
    CallType,
    Claim,
    Move,
    OutcomeWindow,
    Recommendation,
    stream_key,
)
from fantasy_helper.domain.runs import RunKind, RunRecord, RunStatus
from fantasy_helper.domain.users import Role, User
from fantasy_helper.evaluation import grader
from fantasy_helper.pipeline.lock_calls import ENGINE_PRODUCER
from fantasy_helper.registry.ai_calls import AiSource, CallOwner, log_ai_moves
from fantasy_helper.storage import migrate
from fantasy_helper.storage.db import make_engine, normalize_url
from fantasy_helper.storage.repositories import brain_attempts as attempts
from fantasy_helper.storage.repositories import leagues, read_models, users
from fantasy_helper.storage.repositories import recommendations as registry
from fantasy_helper.storage.tables import BrainAttemptRow, RecommendationRow, RunRow

pytestmark = pytest.mark.db

BASE = made_up_sheet()
NOW = BASE.as_of + timedelta(hours=2)  # before the first tip-off
assert BASE.first_tip_utc is not None
FIRST_TIP = BASE.first_tip_utc
WINDOW = OutcomeWindow(start=FIRST_TIP, end=FIRST_TIP + timedelta(days=5))


@pytest.fixture(scope="module")
def scratch(database_url: str) -> Iterator[Engine]:
    base = make_url(normalize_url(database_url))
    name = f"{base.database}_attempts"
    admin = make_engine(database_url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = base.set(database=name).render_as_string(hide_password=False)
    migrate.upgrade(url, "head")
    engine = make_engine(url, poolclass=pool.NullPool)
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(scope="module")
def owner(scratch: Engine) -> UUID:
    with Session(scratch) as session, session.begin():
        user = users.create(session, User(
            email="attempts@example.com", display_name="Test Owner",
            timezone="America/New_York", role=Role.OWNER,
        ))  # fmt: skip
    return user.id


@pytest.fixture
def sheet(scratch: Engine, owner: UUID) -> DailyFactSheet:
    """A new league of the owner's with the made-up daily sheet saved in it."""
    with Session(scratch) as session, session.begin():
        league, _ = leagues.upsert(session, League(
            user_id=owner, platform=Platform.ESPN, external_id=uuid4().hex, season=2027,
            name="Attempt test league",
        ))  # fmt: skip
        out = BASE.model_copy(update={"id": uuid4(), "league_id": league.id})
        saved_id = read_models.save_fact_sheet(session, out)
    assert saved_id == out.id
    return out


def draft(*moves: str) -> ReportDraft:
    return ReportDraft(
        summary="A made-up draft.",
        items=(
            DraftItem(candidate_id="m1", text="Move one.", confidence=Confidence.HIGH),
            DraftItem(candidate_id="m2", text="Move two.", confidence=Confidence.LOW),
        ),
        moves=moves,
    )


def attempt(sheet: DailyFactSheet, **changes: Any) -> BrainAttemptRecord:
    fields: dict[str, Any] = {
        "created_at": NOW, "app_run_id": uuid4(), "league_id": sheet.league_id,
        "purpose": AttemptPurpose.REPORT, "report_kind": SheetKind.DAILY,
        "report_date": sheet.for_date, "fact_sheet_id": sheet.id,
        "sheet_hash": sheet.content_hash, "attempt_number": 1, "setup": "writer-a",
        "model": "model-x", "effort": "low", "prompt_version": "p1", "trace_id": uuid4(),
        "outcome": "ok", "input_tokens": 1000, "output_tokens": 200,
        "cost_usd": Decimal("0.012345"), "cost_is_estimate": False, "draft": None,
    }  # fmt: skip
    fields.update(changes)
    return BrainAttemptRecord.model_validate(fields)


def save(engine: Engine, *records: BrainAttemptRecord) -> None:
    for record in records:  # each in its own short transaction, as the pipeline saves them
        with Session(engine) as session, session.begin():
            attempts.save(session, record)


def match(sheet: DailyFactSheet, **changes: Any) -> AttemptMatch:
    fields: dict[str, Any] = {
        "league_id": sheet.league_id, "report_kind": SheetKind.DAILY,
        "report_date": sheet.for_date, "fact_sheet_id": sheet.id,
        "sheet_hash": sheet.content_hash, "setup": "writer-a", "model": "model-x",
        "effort": "low", "prompt_version": "p1",
    }  # fmt: skip
    fields.update(changes)
    return AttemptMatch.model_validate(fields)


# The attempt log


@pytest.mark.parametrize("statement", ["update brain_attempts set outcome = 'x'",
                                       "delete from brain_attempts"])  # fmt: skip
def test_a_saved_attempt_can_never_be_edited_or_removed(
    scratch: Engine, sheet: DailyFactSheet, statement: str
) -> None:
    save(scratch, attempt(sheet))
    with (
        pytest.raises(DBAPIError, match="append-only"),
        Session(scratch) as session,
        session.begin(),
    ):
        session.execute(text(statement))


def test_a_saved_attempt_reads_back_as_it_was_written(
    scratch: Engine, sheet: DailyFactSheet
) -> None:
    record = attempt(sheet, draft=draft("m1"), request_id="req_1", cache_read_tokens=5)
    save(scratch, record)
    with Session(scratch) as session:
        row = session.get(BrainAttemptRow, record.id)
        assert row is not None
        assert attempts.to_domain(row) == record


def test_a_missing_draft_is_always_sql_null_never_json_null(
    scratch: Engine, sheet: DailyFactSheet
) -> None:
    """A backup reads both back as None, so only SQL NULL may ever be stored (ADR 0031)."""
    plain = attempt(sheet)
    save(scratch, plain)
    with Session(scratch) as session:
        stored = session.execute(
            text("select draft is null from brain_attempts where id = :id"), {"id": plain.id}
        ).scalar_one()
        assert stored is True
    with (
        pytest.raises(DBAPIError, match="draft_is_object"),
        Session(scratch) as session,
        session.begin(),
    ):
        session.add(BrainAttemptRow(
            id=uuid4(), created_at=NOW, app_run_id=uuid4(), league_id=sheet.league_id,
            purpose="report", report_kind="daily", report_date=sheet.for_date,
            fact_sheet_id=sheet.id, sheet_hash="h", attempt_number=1, setup="s", model="m",
            effort="low", prompt_version="p", trace_id=uuid4(), outcome="ok",
            cost_usd=Decimal(0), cost_is_estimate=True, draft=JSON.NULL,
        ))  # fmt: skip


def test_the_database_refuses_a_draft_from_an_attempt_that_failed(
    scratch: Engine, sheet: DailyFactSheet
) -> None:
    with (
        pytest.raises(DBAPIError, match="draft_only_when_ok"),
        Session(scratch) as session,
        session.begin(),
    ):
        session.add(BrainAttemptRow(
            id=uuid4(), created_at=NOW, app_run_id=uuid4(), league_id=sheet.league_id,
            purpose="report", report_kind="daily", report_date=sheet.for_date,
            fact_sheet_id=sheet.id, sheet_hash="h", attempt_number=1, setup="s", model="m",
            effort="low", prompt_version="p", trace_id=uuid4(), outcome="timeout",
            cost_usd=Decimal(0), cost_is_estimate=True, draft={"summary": "x", "items": []},
        ))  # fmt: skip


def test_spending_counts_every_run_of_the_same_report_date_and_nothing_else(
    scratch: Engine, sheet: DailyFactSheet
) -> None:
    day = sheet.for_date
    save(
        scratch,
        attempt(sheet, cost_usd=Decimal("0.30")),  # first run
        attempt(sheet, cost_usd=Decimal("0.25"), outcome="timeout"),  # a failed retry still costs
        attempt(sheet, cost_usd=Decimal("0.40")),  # a rerun, later
        # Not this date, kind or purpose:
        attempt(sheet, cost_usd=Decimal("5"), report_date=day + timedelta(days=1)),
        attempt(sheet, cost_usd=Decimal("5"), report_kind=SheetKind.WEEKLY),
        attempt(sheet, cost_usd=Decimal("5"), purpose=AttemptPurpose.PREVIEW),
    )
    with Session(scratch) as session:
        spent = attempts.spent_on(
            session, purpose=AttemptPurpose.REPORT, report_kind=SheetKind.DAILY,
            report_date=day, league_ids=[sheet.league_id],
        )  # fmt: skip
        assert spent == Decimal("0.95")
        assert attempts.spent_on(
            session, purpose=AttemptPurpose.REPORT, report_kind=SheetKind.DAILY,
            report_date=day, league_ids=[uuid4()],
        ) == Decimal(0)  # fmt: skip


def test_a_logged_run_costs_the_sum_of_its_attempts_and_nothing_when_it_made_none(
    scratch: Engine, sheet: DailyFactSheet
) -> None:
    run_id = uuid4()
    save(
        scratch,
        attempt(sheet, app_run_id=run_id, cost_usd=Decimal("0.200001")),
        attempt(sheet, app_run_id=run_id, attempt_number=2, cost_usd=Decimal("0.3")),
        attempt(sheet, app_run_id=uuid4(), cost_usd=Decimal("5")),  # another run's
    )
    url = scratch.url.render_as_string(hide_password=False)
    started = NOW - timedelta(minutes=5)
    with_ai = RunRecord(
        id=run_id, kind=RunKind.DAILY, status=RunStatus.SUCCEEDED, started_at=started
    )
    without_ai = RunRecord(kind=RunKind.DAILY, status=RunStatus.FAILED, started_at=started)
    cli_run.record_run_safely(url, with_ai)
    cli_run.record_run_safely(url, without_ai)
    with Session(scratch) as session:
        assert session.get(RunRow, run_id).model_cost_usd == Decimal("0.500001")  # type: ignore[union-attr]
        assert session.get(RunRow, without_ai.id).model_cost_usd == Decimal(0)  # type: ignore[union-attr]


def test_a_runs_cost_is_the_sum_of_its_own_attempts(scratch: Engine, sheet: DailyFactSheet) -> None:
    run, other = uuid4(), uuid4()
    save(
        scratch,
        attempt(sheet, app_run_id=run, cost_usd=Decimal("0.123456")),
        attempt(sheet, app_run_id=run, attempt_number=2, cost_usd=Decimal("0.000001")),
        attempt(sheet, app_run_id=other, cost_usd=Decimal("1")),
    )
    with Session(scratch) as session:
        assert attempts.run_cost(session, run) == Decimal("0.123457")
        assert attempts.run_cost(session, uuid4()) == Decimal(0)


# Reusing a draft


def test_the_first_accepted_draft_for_the_same_inputs_is_reused(
    scratch: Engine, sheet: DailyFactSheet
) -> None:
    failed = attempt(sheet, outcome="timeout", created_at=NOW)
    first = attempt(sheet, draft=draft("m1"), created_at=NOW + timedelta(minutes=1))
    later = attempt(sheet, draft=draft("m2"), created_at=NOW + timedelta(minutes=2))
    save(scratch, later, failed, first)
    with Session(scratch) as session:
        found = attempts.reusable_draft(session, match(sheet))
    assert found is not None
    assert (found.attempt_id, found.trace_id, found.draft) == (
        first.id,
        first.trace_id,
        first.draft,
    )


@pytest.mark.parametrize(
    "field",
    ["fact_sheet_id", "sheet_hash", "setup", "model", "effort", "prompt_version",
     "report_date", "report_kind", "league_id"],
)  # fmt: skip
def test_a_draft_is_never_reused_when_any_input_differs(
    scratch: Engine, sheet: DailyFactSheet, field: str
) -> None:
    save(scratch, attempt(sheet, draft=draft("m1")))
    other: dict[str, Any] = {
        "fact_sheet_id": uuid4(), "sheet_hash": "another", "setup": "writer-b",
        "model": "model-y", "effort": "high", "prompt_version": "p2",
        "report_date": sheet.for_date + timedelta(days=1), "report_kind": SheetKind.WEEKLY,
        "league_id": uuid4(),
    }  # fmt: skip
    with Session(scratch) as session:
        assert attempts.reusable_draft(session, match(sheet)) is not None
        assert attempts.reusable_draft(session, match(sheet, **{field: other[field]})) is None


def test_a_failed_attempt_is_never_reused(scratch: Engine, sheet: DailyFactSheet) -> None:
    save(scratch, attempt(sheet, outcome="invalid_output"))
    with Session(scratch) as session:
        assert attempts.reusable_draft(session, match(sheet)) is None


# The AI's calls


SOURCE = AiSource(
    attempt_id=uuid4(), trace_id=uuid4(), setup="writer-a", model="model-x", prompt_version="p1"
)


def ai_calls(
    engine: Engine, sheet: DailyFactSheet, owner: UUID, the_draft: ReportDraft, now: datetime
) -> list[Recommendation]:
    with Session(engine) as session, session.begin():
        return log_ai_moves(
            session, sheet=sheet, draft=the_draft, source=SOURCE,
            owner=CallOwner(owner, Platform.ESPN, LeagueFormat.POINTS), window=WINDOW,
            calendar_week=sheet.week, now=now,
        )  # fmt: skip


def engine_call(engine: Engine, sheet: DailyFactSheet, owner: UUID) -> UUID:
    """Log the engine's own call for move m1, as the weekly run would."""
    m1 = sheet.moves[0]
    rec = Recommendation(
        created_at=NOW, league_id=sheet.league_id, user_id=owner, platform=Platform.ESPN,
        format=LeagueFormat.POINTS, call_type=CallType.STREAM,
        claim=Claim(text="add", moves=(Move(action=Action.ADD, player_id=m1.add),
                                       Move(action=Action.DROP, player_id=m1.drop))),
        expected_value=9.5, confidence=0.6, baseline_call=Claim(text="best per game"),
        inputs=CallInputs(projection_snapshot_ids=(), settings_version=1),
        producer=ENGINE_PRODUCER, outcome_window=WINDOW, first_tip_utc=FIRST_TIP,
        detail={"week": sheet.week},
    )  # fmt: skip
    with Session(engine) as session, session.begin():
        saved = registry.record(session, rec, stream_key(sheet.week, m1.add, m1.drop))
    return saved[0].id


def rows(engine: Engine, league_id: UUID) -> list[RecommendationRow]:
    with Session(engine) as session:
        return list(session.scalars(
            select(RecommendationRow).where(RecommendationRow.league_id == league_id)
            .order_by(RecommendationRow.dedupe_key)
        ))  # fmt: skip


def test_each_kept_move_is_its_own_call_with_numbers_from_code(
    scratch: Engine, sheet: DailyFactSheet, owner: UUID
) -> None:
    engine_id = engine_call(scratch, sheet, owner)
    m1, m2 = sheet.moves
    calls = ai_calls(scratch, sheet, owner, draft("m2", "m1"), NOW)
    day = sheet.for_date.isoformat()
    assert [c.expected_value for c in calls] == [5.0, 8.0]  # the step gains of m2, then m1
    assert [c.confidence for c in calls] == [0.55, 0.85]  # low, high
    # The baseline is the engine's own move at the same rank: m1 first, then m2.
    assert [[m.player_id for m in c.baseline_call.moves] for c in calls] == [
        [m1.add, m1.drop], [m2.add, m2.drop],
    ]  # fmt: skip
    assert all(c.inputs.fact_sheet_id == sheet.id for c in calls)
    assert all(c.producer.agent_setup == "writer-a" for c in calls)
    assert all(c.producer.trace_id == str(SOURCE.trace_id) for c in calls)
    assert [c.detail["ai_rank"] for c in calls] == [1, 2]
    assert all(c.detail["attempt_id"] == str(SOURCE.attempt_id) for c in calls)
    # Only m1 has an engine call to point at.
    assert [c.detail["engine_call_id"] for c in calls] == [None, str(engine_id)]
    saved = {r.dedupe_key for r in rows(scratch, sheet.league_id)}
    assert saved == {
        stream_key(sheet.week, m1.add, m1.drop),
        f"ai:writer-a:{day}:{stream_key(sheet.week, m2.add, m2.drop)}",
        f"ai:writer-a:{day}:{stream_key(sheet.week, m1.add, m1.drop)}",
    }


def test_a_move_the_engine_didnt_reach_has_no_move_as_its_baseline(
    scratch: Engine, sheet: DailyFactSheet, owner: UUID
) -> None:
    one_move = sheet.model_copy(update={"engine_plan": sheet.engine_plan[:1]})
    calls = ai_calls(scratch, one_move, owner, draft("m2", "m1"), NOW)
    assert [c.baseline_call.text for c in calls][1] == "No move"
    assert calls[1].baseline_call.moves == ()


def test_a_repeated_call_comes_back_as_first_logged(
    scratch: Engine, sheet: DailyFactSheet, owner: UUID
) -> None:
    first = ai_calls(scratch, sheet, owner, draft("m1"), NOW)
    # A later draft for the same date ranks m1 second and is less sure: the saved row stands.
    again = ai_calls(scratch, sheet, owner, draft("m2", "m1"), NOW + timedelta(minutes=5))
    assert again[1] == first[0]
    assert again[1].confidence == 0.85
    assert again[1].detail["ai_rank"] == 1
    assert len(rows(scratch, sheet.league_id)) == 2


def test_after_tip_off_nothing_new_is_logged_even_for_a_reused_draft(
    scratch: Engine, sheet: DailyFactSheet, owner: UUID
) -> None:
    first = ai_calls(scratch, sheet, owner, draft("m1"), NOW)
    late = ai_calls(scratch, sheet, owner, draft("m2", "m1"), FIRST_TIP)
    assert late == first  # m1's saved row; m2 is left out, never logged late
    assert len(rows(scratch, sheet.league_id)) == 1
    assert ai_calls(scratch, sheet, owner, draft("m2"), FIRST_TIP + timedelta(hours=1)) == []
    assert len(rows(scratch, sheet.league_id)) == 1


def test_a_draft_that_keeps_no_moves_logs_nothing(
    scratch: Engine, sheet: DailyFactSheet, owner: UUID
) -> None:
    assert ai_calls(scratch, sheet, owner, draft(), NOW) == []
    assert rows(scratch, sheet.league_id) == []


def test_the_engines_own_name_is_never_an_ai_setup(
    scratch: Engine, sheet: DailyFactSheet, owner: UUID
) -> None:
    with Session(scratch) as session, pytest.raises(ValueError, match="engine"):
        log_ai_moves(
            session, sheet=sheet, draft=draft("m1"),
            source=AiSource(uuid4(), uuid4(), "engine", "model-x", "p1"),
            owner=CallOwner(owner, Platform.ESPN, LeagueFormat.POINTS), window=WINDOW,
            calendar_week=sheet.week, now=NOW,
        )  # fmt: skip


def test_the_grader_counts_each_producers_move_once_a_week(
    scratch: Engine, sheet: DailyFactSheet, owner: UUID
) -> None:
    """ADR 0046: the engine's call and the AI's twin are graded in separate passes, and the
    AI's same move from a later report date of the same week is a repeat, not a second call."""
    engine_call(scratch, sheet, owner)
    ai_calls(scratch, sheet, owner, draft("m1"), NOW)
    next_day = sheet.model_copy(update={"for_date": sheet.for_date + timedelta(days=1)})
    ai_calls(scratch, next_day, owner, draft("m1"), NOW + timedelta(minutes=5))
    assert len(rows(scratch, sheet.league_id)) == 3
    after = WINDOW.end + timedelta(days=1)

    def headline_keys(setup: str) -> list[str]:
        with Session(scratch) as session:
            report = grader.grade_calls(session, owner, after, agent_setup=setup)
        return [g.call.key for g in report.grades if g.call.league_id == sheet.league_id]

    m1 = sheet.moves[0]
    engine_key = stream_key(sheet.week, m1.add, m1.drop)
    assert headline_keys(ENGINE_PRODUCER.agent_setup) == [engine_key]
    assert headline_keys("writer-a") == [
        f"ai:writer-a:{sheet.for_date.isoformat()}:{engine_key}"
    ]  # the first row only
    assert headline_keys("writer-b") == []


def test_fh_brain_costs_lists_each_attempt_and_the_totals_and_saves_nothing(
    scratch: Engine,
    sheet: DailyFactSheet,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    newest = NOW + timedelta(days=30)  # newer than every other test's attempts
    accepted = attempt(
        sheet, created_at=newest, purpose=AttemptPurpose.PREVIEW, setup="writer-costs",
        cost_usd=Decimal("0.250001"), draft=draft("m1"),
    )  # fmt: skip
    estimated = attempt(
        sheet, created_at=newest - timedelta(minutes=1), setup="writer-costs",
        outcome="no_usage", input_tokens=None, output_tokens=None,
        cost_usd=Decimal("0.5"), cost_is_estimate=True,
    )  # fmt: skip
    save(scratch, accepted, estimated)
    with Session(scratch) as session:
        before = session.scalar(select(func.count()).select_from(BrainAttemptRow))
        owned = [league.id for league in leagues.list_for_user(session, sheet_owner(session))]
        totals = attempts.totals_by_purpose(session, owned)
    monkeypatch.setenv("DATABASE_URL", scratch.url.render_as_string(hide_password=False))
    monkeypatch.setenv("FH_DATA_DIR", str(tmp_path))

    result = CliRunner().invoke(app, ["brain", "costs", "--limit", "2"])

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert "Newest 2 attempt(s), newest first:" in lines
    listed = [line for line in lines if "writer-costs" in line]
    assert len(listed) == 2
    assert listed[0].endswith("$0.250001  draft saved")  # newest first
    assert "preview" in listed[0]
    assert listed[1].endswith("~$0.500000")  # an estimate is marked
    assert "in ? / out ?" in listed[1]
    assert f"  report   ${totals[AttemptPurpose.REPORT]:.6f}" in lines
    assert f"  preview  ${totals[AttemptPurpose.PREVIEW]:.6f}" in lines
    assert f"  all      ${sum(totals.values(), Decimal(0)):.6f}" in lines
    with Session(scratch) as session:
        assert session.scalar(select(func.count()).select_from(BrainAttemptRow)) == before


def test_fh_report_rewrites_counts_reports_and_not_previews(
    scratch: Engine, sheet: DailyFactSheet, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run, at = uuid4(), NOW + timedelta(days=60)  # the newest version in the shared database
    # The command reads the real clock, so the report's date has to follow it.
    today = datetime.now(NBA_TIMEZONE).date()
    new = {
        "created_at": at, "report_date": today, "setup": "writer-rates",
        "rules_version": "rules-9",
    }  # fmt: skip
    save(
        scratch,
        attempt(sheet, app_run_id=run, rejections={"lock": 2}, **new),
        attempt(sheet, app_run_id=run, attempt_number=2, prompt_version="p1-rewrite",
                rejections={}, draft=draft("m1"), **new),
        attempt(sheet, purpose=AttemptPurpose.PREVIEW, rejections={"name": 1}, **new),
    )  # fmt: skip
    monkeypatch.setenv("DATABASE_URL", scratch.url.render_as_string(hide_password=False))
    monkeypatch.setenv("FH_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(app, ["report", "rewrites", "--weeks", "1"])
    assert result.exit_code == 0, result.output
    assert "Now: the last 1 reports" in result.output
    assert "  rewritten 1 of 1 (100%), alert at 11" in result.output
    assert "  fell back 0 of 1 (0%), alert at 3" in result.output
    assert "checked by rules-9" in result.output
    assert "  lock: 1" in result.output.splitlines()  # one report, however many times
    assert "name:" not in result.output


def sheet_owner(session: Session) -> UUID:
    owner = users.get_owner(session)
    assert owner is not None
    return owner.id
