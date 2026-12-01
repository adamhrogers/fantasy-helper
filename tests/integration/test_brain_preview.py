"""`fh brain preview` saves nothing (M4 A3): it loads in a read-only transaction, and a whole run
with a stand-in model leaves every table's row count as it was. No real model call."""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from fantasy_helper.brain.bad_drafts import GOOD_WEEKLY
from fantasy_helper.brain.draft import made_up_weekly_sheet
from fantasy_helper.brain.gateway import BrainRequest, GatewayResult, Outcome
from fantasy_helper.cli import _common
from fantasy_helper.cli import brain as brain_cli
from fantasy_helper.cli.main import app
from fantasy_helper.domain.drafts import ReportDraft
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.users import User
from fantasy_helper.pipeline.brain_preview import PreviewError, load_preview
from fantasy_helper.storage.repositories import leagues, read_models, users
from fantasy_helper.storage.tables import Base, LeagueRow, UserRow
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


class _Answers:
    """A stand-in model that answers every request with the good weekly draft."""

    def __init__(self) -> None:
        self.requests: list[BrainRequest] = []

    def run(self, request: BrainRequest, *, max_attempts: int = 2) -> GatewayResult:
        self.requests.append(request)
        answer: BaseModel = ReportDraft.model_validate(GOOD_WEEKLY)
        return GatewayResult(Outcome.OK, answer, (), Decimal("0.01"), None)


def test_a_whole_preview_run_saves_nothing(
    engine: Engine,
    database_url: str,
    saved: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    league_id, _ = saved
    model = _Answers()
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(brain_cli, "confirm_paid_call", lambda *_a, **_k: None)
    monkeypatch.setattr(brain_cli, "make_gateway", lambda *_a, **_k: model)

    before = row_counts(engine)
    real_transaction = _common.transaction
    opened: list[str] = []

    def once(url: str) -> Any:
        opened.append(url)
        assert len(opened) == 1, "the run opened a second database transaction"
        return real_transaction(url)

    monkeypatch.setattr(brain_cli, "transaction", once)
    result = CliRunner().invoke(app, ["brain", "preview", "--league", str(league_id)])

    assert result.exit_code == 0, result.output
    assert "CHECKED DRAFT: passed the guardrails." in result.output
    assert "Nothing was saved" in result.output
    assert "setup: baseline   prompts: writer-draft-2\n" in result.output  # what was sent
    assert len(model.requests) == 1
    assert len(opened) == 1
    assert row_counts(engine) == before
