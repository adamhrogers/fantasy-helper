"""`fh brain preview` (M4 A3, A6): it loads in a read-only transaction, saves each attempt to the
attempt log (ADR 0047) and nothing else, shows a draft saved for exactly these inputs for free,
counts earlier previews of the same date against the run limit, and stops calling when an attempt
can't be saved. No real model call: the gateway is real, its executor and tracer are fakes.

Attempts can never be removed, so the runs that save them use a throwaway database."""

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, func, pool, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from fantasy_helper.brain.bad_drafts import GOOD_DAILY, GOOD_WEEKLY
from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.draft import made_up_sheet, made_up_weekly_sheet
from fantasy_helper.brain.gateway import Gateway
from fantasy_helper.cli import brain as brain_cli
from fantasy_helper.cli.main import app
from fantasy_helper.config import Settings
from fantasy_helper.config.settings import role_model
from fantasy_helper.domain.brain_attempts import AttemptPurpose, BrainAttemptRecord
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.facts import FactSheet, SheetKind
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.users import Role, User
from fantasy_helper.pipeline.brain_preview import PreviewError, load_preview
from fantasy_helper.storage import migrate
from fantasy_helper.storage.db import make_engine, normalize_url
from fantasy_helper.storage.repositories import brain_attempts, leagues, read_models, users
from fantasy_helper.storage.tables import Base, BrainAttemptRow, LeagueRow, UserRow
from tests.fake_brain import FakeExecutor, FakeTracer, ok
from tests.integration.test_ingest import setup_owner

pytestmark = pytest.mark.db


@pytest.fixture
def saved(engine: Engine) -> Iterator[tuple[UUID, UUID]]:
    """A committed league of the owner's with one saved weekly sheet; removed afterwards."""
    with Session(engine) as session, session.begin():
        existing: User | None = users.get_owner(session)
        owner = existing or setup_owner(session)
        league, _ = leagues.upsert(
            session,
            League(
                user_id=owner.id, platform=Platform.SLEEPER, external_id=uuid4().hex,
                season=2027, name="Preview test league",
            ),
        )  # fmt: skip
        sheet = made_up_weekly_sheet().model_copy(update={"id": uuid4(), "league_id": league.id})
        read_models.save_fact_sheet(session, sheet)
    try:
        yield league.id, sheet.id
    finally:
        with Session(engine) as session, session.begin():
            session.execute(delete(LeagueRow).where(LeagueRow.id == league.id))  # takes its sheet
            if existing is None:
                session.execute(delete(UserRow).where(UserRow.id == owner.id))


def row_counts(engine: Engine) -> dict[str, int]:
    with Session(engine) as session:
        return {
            table.name: int(session.scalar(select(func.count()).select_from(table)) or 0)
            for table in Base.metadata.sorted_tables
        }


def test_the_loader_reads_the_saved_sheet_and_refuses_any_write(
    engine: Engine, saved: tuple[UUID, UUID]
) -> None:
    league_id, sheet_id = saved
    with Session(engine) as session, session.begin():
        loaded = load_preview(session, league_id)
        assert (loaded.league_id, loaded.sheet_id) == (league_id, sheet_id)
        sheet = made_up_weekly_sheet().model_copy(update={"id": sheet_id, "league_id": league_id})
        assert loaded.sheet_hash == sheet.content_hash
        assert loaded.report_date == sheet.as_of.astimezone(NBA_TIMEZONE).date()
        assert loaded.briefing.subjects["p1"].name == "Hal Madeup"
        with pytest.raises(DBAPIError, match="read-only transaction"):
            session.execute(text("update users set display_name = display_name"))


@pytest.mark.usefixtures("saved")
def test_the_loader_says_what_is_missing(engine: Engine) -> None:
    with (
        Session(engine) as session,
        session.begin(),
        pytest.raises(PreviewError, match="no league"),
    ):
        load_preview(session, uuid4())
    with Session(engine) as session, session.begin():
        bare, _ = leagues.upsert(
            session,
            League(
                user_id=users.get_owner(session).id,  # type: ignore[union-attr]
                platform=Platform.SLEEPER, external_id=uuid4().hex, season=2027, name="Bare",
            ),
        )  # fmt: skip
    try:
        with (
            Session(engine) as session,
            session.begin(),
            pytest.raises(PreviewError, match="no saved weekly sheet"),
        ):
            load_preview(session, bare.id)
        with (
            Session(engine) as session,
            session.begin(),
            pytest.raises(PreviewError, match="pass --league"),
        ):
            load_preview(session, None)  # the owner has more than one league now
    finally:
        with Session(engine) as session, session.begin():
            session.execute(delete(LeagueRow).where(LeagueRow.id == bare.id))


# Whole runs, in a throwaway database

KEY = "sk-ant-test-KEY-123456"  # not a real key: the executor is a fake
BAD_WEEKLY = {**GOOD_WEEKLY, "summary": "They are projected for 99 more."}  # an ungrounded number


@pytest.fixture(scope="module")
def scratch(database_url: str) -> Iterator[Engine]:
    base = make_url(normalize_url(database_url))
    name = f"{base.database}_preview"
    admin = make_engine(database_url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = base.set(database=name).render_as_string(hide_password=False)
    migrate.upgrade(url, "head")
    engine = make_engine(url, poolclass=pool.NullPool)
    with Session(engine) as session, session.begin():
        users.create(session, User(
            email="preview@example.com", display_name="Test Owner",
            timezone="America/New_York", role=Role.OWNER,
        ))  # fmt: skip
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def sheet(scratch: Engine, monkeypatch: pytest.MonkeyPatch) -> FactSheet:
    """A new league of the owner's with the made-up weekly sheet, so each test's spending is its
    own. The command reads the throwaway database, with a (fake) key and tracing set."""
    with Session(scratch) as session, session.begin():
        owner = users.get_owner(session)
        assert owner is not None
        league, _ = leagues.upsert(session, League(
            user_id=owner.id, platform=Platform.SLEEPER, external_id=uuid4().hex, season=2027,
            name="Preview test league",
        ))  # fmt: skip
        out = made_up_weekly_sheet().model_copy(update={"id": uuid4(), "league_id": league.id})
        read_models.save_fact_sheet(session, out)
    monkeypatch.setenv("DATABASE_URL", scratch.url.render_as_string(hide_password=False))
    monkeypatch.setenv("FH_ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-test-KEY")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    return out


class _Built:
    """Stands in for `make_gateway`: the real gateway with a scripted executor and tracer, and the
    earlier spending it was handed."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.executor = FakeExecutor(*(ok(answer) for answer in answers))
        self.already_spent: list[Decimal] = []

    def __call__(
        self, settings: Settings, effort: str, *, already_spent: Decimal = Decimal(0)
    ) -> Gateway:
        self.already_spent.append(already_spent)
        return Gateway(
            executor=self.executor,
            tracer=FakeTracer(),
            budget=Budget(settings.brain_run_limit_usd, already_spent=already_spent),
            model=role_model(settings, "writer").model,
            effort=effort,
        )


def no_gateway(*_args: Any, **_kwargs: Any) -> Gateway:
    raise AssertionError("a model call was set up")


def preview(sheet: FactSheet, answer: str = "y\n") -> Any:
    args = ["brain", "preview", "--league", str(sheet.league_id)]
    return CliRunner().invoke(app, args, input=answer)


def saved_attempts(engine: Engine, league_id: UUID) -> list[BrainAttemptRow]:
    with Session(engine) as session:
        query = select(BrainAttemptRow).where(BrainAttemptRow.league_id == league_id)
        return list(session.scalars(query.order_by(BrainAttemptRow.attempt_number)))


def earlier_preview(engine: Engine, sheet: FactSheet, cost: str) -> None:
    """An earlier preview of the same date that was refused: it cost money and saved no draft."""
    with Session(engine) as session, session.begin():
        brain_attempts.save(session, BrainAttemptRecord(
            created_at=datetime.now(UTC), app_run_id=uuid4(), league_id=sheet.league_id,
            purpose=AttemptPurpose.PREVIEW, report_kind=SheetKind.WEEKLY,
            report_date=sheet.as_of.astimezone(NBA_TIMEZONE).date(), fact_sheet_id=sheet.id,
            sheet_hash=sheet.content_hash, attempt_number=1, setup="baseline", model="model-x",
            effort="low", prompt_version="writer-draft-2", trace_id=uuid4(), outcome="refused",
            cost_usd=Decimal(cost), cost_is_estimate=False,
        ))  # fmt: skip


def test_a_preview_saves_each_attempt_and_nothing_else_and_a_rerun_is_free(
    scratch: Engine, sheet: FactSheet, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = _Built(GOOD_WEEKLY)
    asked: list[Decimal] = []
    monkeypatch.setattr(
        brain_cli, "confirm_paid_call", lambda *_a, already_spent, **_k: asked.append(already_spent)
    )
    monkeypatch.setattr(brain_cli, "make_gateway", built)
    before = row_counts(scratch)

    result = preview(sheet)

    assert result.exit_code == 0, result.output
    assert "CHECKED DRAFT: passed the guardrails." in result.output
    assert "Each attempt was saved to the attempt log" in result.output
    assert "No report, no call in the registry, no grade." in result.output
    assert len(built.executor.calls) == 1
    assert asked == built.already_spent == [Decimal(0)]
    after = row_counts(scratch)
    assert after == {**before, "brain_attempts": before["brain_attempts"] + 1}  # nothing else
    (row,) = saved_attempts(scratch, sheet.league_id)
    assert row.purpose == AttemptPurpose.PREVIEW.value
    assert (row.report_kind, row.fact_sheet_id) == (SheetKind.WEEKLY.value, sheet.id)
    assert row.report_date == sheet.as_of.astimezone(NBA_TIMEZONE).date()
    assert (row.sheet_hash, row.setup, row.prompt_version) == (
        sheet.content_hash, "baseline", "writer-draft-2"
    )  # fmt: skip
    assert (row.outcome, row.attempt_number) == ("ok", 1)
    assert row.draft is not None
    assert row.cost_usd > 0

    # The same inputs again: the saved draft, checked again, with no call and no cost.
    monkeypatch.setattr(brain_cli, "confirm_paid_call", no_gateway)
    monkeypatch.setattr(brain_cli, "make_gateway", no_gateway)

    rerun = preview(sheet, "")

    assert rerun.exit_code == 0, rerun.output
    assert f"REUSED: attempt {row.id} (trace {row.trace_id})" in rerun.output
    assert "No call was made; this cost $0." in rerun.output
    assert "CHECKED DRAFT: passed the guardrails." in rerun.output
    assert "Nothing new was saved" in rerun.output
    assert row_counts(scratch) == after


def test_earlier_previews_of_the_same_date_count_against_the_run_limit(
    scratch: Engine, sheet: FactSheet, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier_preview(scratch, sheet, "0.10")
    built = _Built(GOOD_WEEKLY)
    asked: list[Decimal] = []
    monkeypatch.setattr(
        brain_cli, "confirm_paid_call", lambda *_a, already_spent, **_k: asked.append(already_spent)
    )
    monkeypatch.setattr(brain_cli, "make_gateway", built)

    result = preview(sheet)

    assert result.exit_code == 0, result.output
    assert asked == built.already_spent == [Decimal("0.10")]  # the ask and the gateway's limit


def test_too_little_left_of_the_limit_sends_nothing_and_asks_nothing(
    scratch: Engine, sheet: FactSheet, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier_preview(scratch, sheet, "0.99")
    monkeypatch.setattr(brain_cli, "make_gateway", no_gateway)
    before = row_counts(scratch)

    result = preview(sheet, "")  # the real check; no answer is given, and none is needed

    assert result.exit_code != 0
    assert "earlier runs of this report date already cost $0.990000" in result.output
    assert "left after earlier runs" in result.output
    assert "nothing was sent" in result.output
    assert row_counts(scratch) == before


def test_an_attempt_that_cant_be_saved_stops_every_later_call(
    scratch: Engine, sheet: FactSheet, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = _Built(BAD_WEEKLY, GOOD_WEEKLY)  # without the stop, a rewrite would follow
    monkeypatch.setattr(brain_cli, "confirm_paid_call", lambda *_a, **_k: None)
    monkeypatch.setattr(brain_cli, "make_gateway", built)

    def broken(*_args: Any) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(brain_attempts, "save", broken)

    result = preview(sheet)

    assert result.exit_code == 0, result.output
    assert len(built.executor.calls) == 1
    assert "the model call ended: halted" in result.output
    assert "could not be saved to the attempt log, so no more calls were made" in result.output
    assert saved_attempts(scratch, sheet.league_id) == []


def test_a_daily_preview_drafts_the_saved_daily_sheet_and_counts_its_own_spending(
    scratch: Engine, sheet: FactSheet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--daily` (M4 B2): what the morning report would say, tried by hand first."""
    args = ["brain", "preview", "--daily", "--league", str(sheet.league_id)]
    missing = CliRunner().invoke(app, args)
    assert missing.exit_code != 0
    assert "no saved daily sheet" in missing.output

    daily = made_up_sheet().model_copy(update={"id": uuid4(), "league_id": sheet.league_id})
    with Session(scratch) as session, session.begin():
        read_models.save_fact_sheet(session, daily)
    earlier_preview(scratch, sheet, "0.10")  # a weekly one: another report, another limit
    built = _Built(GOOD_DAILY)
    monkeypatch.setattr(brain_cli, "confirm_paid_call", lambda *_a, **_k: None)
    monkeypatch.setattr(brain_cli, "make_gateway", built)
    before = row_counts(scratch)

    result = CliRunner().invoke(app, args)

    assert result.exit_code == 0, result.output
    assert "CHECKED DRAFT: passed the guardrails." in result.output
    assert built.already_spent == [Decimal(0)]
    assert row_counts(scratch) == {**before, "brain_attempts": before["brain_attempts"] + 1}
    row = next(r for r in saved_attempts(scratch, sheet.league_id) if r.draft is not None)
    assert (row.report_kind, row.report_date) == (SheetKind.DAILY.value, daily.for_date)
    assert row.purpose == AttemptPurpose.PREVIEW.value
