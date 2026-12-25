"""The daily run's AI step (M4 B2, ADR 0052), against Postgres. The gateway is real; its executor
and tracer are fakes, so no model is called.

The engine's daily run is committed first, as in production. Then: an accepted draft replaces the
report and logs its picks with lineups the grader can score; anything that goes wrong leaves the
engine's report exactly as it was. Attempts can never be removed, so each test gets its own copy of
a migrated database.
"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, pool, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.gateway import ErrorKind, Gateway
from fantasy_helper.brain.guardrails import RULES_VERSION
from fantasy_helper.domain.brain_attempts import AttemptPurpose
from fantasy_helper.domain.facts import DailyFactSheet, MoveChoiceError, SheetKind
from fantasy_helper.domain.ports import Clock
from fantasy_helper.domain.reports import CardKind, ReportDocument, ReportKind
from fantasy_helper.domain.screens import MoveSource
from fantasy_helper.evaluation import rewrites
from fantasy_helper.evaluation.metrics import _stream_lineup
from fantasy_helper.pipeline.brain_report import TIP_OFF_PASSED, AiStep, add_ai_words
from fantasy_helper.pipeline.daily import DailyResult, LeagueDaily
from fantasy_helper.pipeline.ingest import IngestReport
from fantasy_helper.pipeline.writer_runs import writer_input
from fantasy_helper.storage import migrate
from fantasy_helper.storage.db import make_engine, normalize_url
from fantasy_helper.storage.repositories import brain_attempts, players
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import BrainAttemptRow, RecommendationRow
from tests.fake_brain import FakeExecutor, FakeTracer, err, ok
from tests.integration.test_daily_recap import NOW
from tests.integration.test_daily_sheets import run_league
from tests.integration.test_stream_calls import streaming_world

pytestmark = pytest.mark.db

MODEL = "claude-sonnet-5-6"


@pytest.fixture(scope="module")
def template(database_url: str) -> Iterator[tuple[Engine, str]]:
    """A migrated, empty database that each test copies: far quicker than migrating each time."""
    base = make_url(normalize_url(database_url))
    name = f"{base.database}_ai_template"
    admin = make_engine(database_url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    migrate.upgrade(base.set(database=name).render_as_string(hide_password=False), "head")
    try:
        yield admin, name
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def db(template: tuple[Engine, str], database_url: str) -> Iterator[Engine]:
    admin, source = template
    name = source.replace("_template", "_run")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{name}" TEMPLATE "{source}"'))
    url = make_url(normalize_url(database_url)).set(database=name)
    engine = make_engine(url.render_as_string(hide_password=False), poolclass=pool.NullPool)
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


class At(Clock):
    def __init__(self, now: Any = NOW) -> None:
        self.at = now

    def now(self) -> Any:
        return self.at


class Morning:
    """A committed engine run of the streaming world, and the AI step on top of it."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        with Session(engine) as session, session.begin():
            self.world = streaming_world(session)
            self.out: LeagueDaily = run_league(session, self.world.league, NOW)
            session.expunge_all()
        assert self.out.report is not None
        assert self.out.sheet is not None
        self.engine_report: ReportDocument = self.out.report
        self.sheet: DailyFactSheet = self.out.sheet
        self.spent: list[Decimal] = []

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        with Session(self.engine) as session, session.begin():
            yield session

    def pair(self) -> tuple[str, str]:
        """Two moves that can be made together, in either order."""
        for one in self.sheet.move_sets:
            if len(one.move_ids) == 2:
                first, second = one.move_ids
                try:
                    self.sheet.step_gains((second, first))
                    self.sheet.step_gains((first, second))
                except MoveChoiceError:
                    continue
                return second, first
        raise AssertionError("the world has no two moves that go together")

    def draft(self, *moves: str, **changes: Any) -> dict[str, Any]:
        """A draft that passes the guardrails, keeping these moves."""
        with Session(self.engine) as session:
            briefing = writer_input(self.sheet, players.known_names(session)).briefing
        cards = {m.id: m for m in briefing.moves}
        items: list[dict[str, Any]] = [
            {
                "candidate_id": mid,
                "text": f"Add {{{cards[mid].add}}}, worth {{{mid}.gain}}.",
                "challenge": f"{{{cards[mid].add}}} may sit.",
                "confidence": "high" if n == 0 else "low",
            }
            for n, mid in enumerate(moves)
        ]
        items.append({"candidate_id": "recap", "text": "A quiet night for {me}.",
                      "challenge": None, "confidence": "medium"})  # fmt: skip
        return {"summary": "A calm morning.", "items": items, "moves": list(moves)} | changes

    def step(
        self,
        *script: Any,
        tracer: FakeTracer | None = None,
        clock: Clock | None = None,
        limit: str = "1.00",
        run_id: UUID | None = None,
        transaction: Callable[[], AbstractContextManager[Session]] | None = None,
    ) -> tuple[AiStep, FakeExecutor]:
        executor = FakeExecutor(*(ok(s) if isinstance(s, dict) else s for s in script))

        def gateway(spent: Decimal) -> Gateway:
            self.spent.append(spent)
            return Gateway(
                executor=executor, tracer=tracer or FakeTracer(),
                budget=Budget(Decimal(limit), already_spent=spent), model=MODEL, effort="medium",
                sleep=lambda _s: None,
            )  # fmt: skip

        step = add_ai_words(
            DailyResult(ingest=IngestReport(), leagues=[self.out]), run_id=run_id or uuid4(),
            model=MODEL, effort="medium", transaction=transaction or self.transaction,
            make_gateway=gateway, clock=clock or At(),
        )  # fmt: skip
        return step, executor

    def saved(self) -> ReportDocument:
        with Session(self.engine) as session:
            user = self.world.league.user_id
            (report,) = saved_reports.for_user(session, user, ReportKind.DAILY)
            return report

    def ai_rows(self) -> list[RecommendationRow]:
        with Session(self.engine) as session:
            return sorted(
                session.scalars(
                    select(RecommendationRow).where(RecommendationRow.dedupe_key.like("ai:%"))
                ),
                key=lambda r: r.detail["ai_rank"],
            )

    def attempts(self) -> list[BrainAttemptRow]:
        with Session(self.engine) as session:
            return list(session.scalars(select(BrainAttemptRow)))

    def assert_engine_report_stands(self) -> None:
        assert self.saved().cards == self.engine_report.cards
        assert self.saved().engine_only
        assert self.out.report == self.engine_report  # the page and the push get it too
        assert self.ai_rows() == []


@pytest.fixture
def morning(db: Engine) -> Morning:
    return Morning(db)


def test_an_accepted_draft_replaces_the_report_and_logs_its_picks(morning: Morning) -> None:
    run_id, pair = uuid4(), morning.pair()
    step, executor = morning.step(morning.draft(*pair), run_id=run_id)

    assert step.problems() == []
    assert (step.due, step.written, step.picks, step.reused) == (1, 1, 2, 0)
    assert len(executor.calls) == 1
    report = morning.saved()
    assert not report.engine_only
    assert report.id == morning.engine_report.id  # the same report, with new cards
    assert morning.out.report == report  # what the page and the push are built from

    ids = [c.id for c in report.cards]
    assert ids[:3] == ["ai-summary", "ai-move-0", "ai-move-1"]
    assert ids.count("ai-recap") == 1
    # Everything the engine showed that isn't a move is still there, word for word, in order.
    kept = [c for c in morning.engine_report.cards if c.kind is not CardKind.MOVE]
    assert [c for c in report.cards if not c.id.startswith(("ai-", "engine-plan"))] == kept

    # Each pick is its own row, and its card shows that row's numbers.
    rows = morning.ai_rows()
    assert [r.detail["move"]["id"] for r in rows] == list(pair)
    gains = morning.sheet.step_gains(pair)
    for row, card, gain in zip(rows, report.cards[1:3], gains, strict=True):
        assert card.recommendation_id == row.id
        assert row.expected_value == pytest.approx(gain)
        assert card.items[0] == f"+{gain:.1f} expected points this week"
        assert "lineups" not in card.data
    first = report.cards[1]
    assert first.body.startswith("AI pick, move 1 of 2. 3 of 3 adds left this week. Add ")
    assert first.reason is not None
    assert first.reason.startswith("The case against: ")
    assert first.reason.endswith("Confidence: high.")

    # The main screen has the same picks and words, each on its own (ADR 0053).
    screen = report.screen
    assert screen is not None
    assert screen.summary == report.cards[0].body
    assert screen.recap is not None
    picks = [m for m in screen.moves if m.source is MoveSource.CLAUDE]
    assert [(m.recommendation_id, m.gain) for m in picks] == [
        (row.id, round(row.expected_value, 1)) for row in rows
    ]
    assert [m.confidence for m in picks] == ["high", "low"]
    assert all(m.why and m.against and m.add_days for m in picks)
    before = morning.engine_report.screen
    assert before is not None
    assert (screen.totals, screen.night) == (before.totals, before.night)  # the engine's, untouched

    # The attempt carries the run's id, so the run's cost adds up.
    (attempt,) = morning.attempts()
    assert (attempt.app_run_id, attempt.purpose) == (run_id, AttemptPurpose.REPORT.value)
    assert step.cost == attempt.cost_usd > 0
    assert {r.detail["attempt_id"] for r in rows} == {str(attempt.id)}


def test_every_pick_is_saved_with_lineups_the_grader_can_read(morning: Morning) -> None:
    """A call saved without them can never be graded, and can never be fixed (ADR 0041)."""
    morning.step(morning.draft(*morning.pair()))
    rows = morning.ai_rows()
    assert len(rows) == 2
    for row in rows:
        for name in ("no_move", "engine", "baseline"):
            assert _stream_lineup(row, name, nullable=name == "baseline") is not None or (  # type: ignore[arg-type]
                name == "baseline"
            )
        assert row.detail["week"] == morning.sheet.week
    # Move 2 starts from the roster move 1 leaves.
    assert rows[1].detail["lineups"]["no_move"] == rows[0].detail["lineups"]["engine"]


def test_moves_left_out_are_listed_as_the_engines(morning: Morning) -> None:
    plan = morning.sheet.engine_plan
    morning.step(morning.draft())
    card = next(c for c in morning.saved().cards if c.id == "engine-plan")
    assert card.title == "The engine's moves, not picked"
    assert len(card.items) == len(plan)
    assert plan[0].add_name in card.items[0]
    assert morning.ai_rows() == []


def test_a_rerun_reuses_the_draft_for_free_and_logs_nothing_new(morning: Morning) -> None:
    morning.step(morning.draft("m1"))
    first, rows = morning.saved(), [r.id for r in morning.ai_rows()]
    # The rerun's engine run saves the engine-only report again, then the step restores the words.
    with morning.transaction() as session:
        saved_reports.save(session, morning.engine_report)
    morning.out.report = morning.engine_report

    step, executor = morning.step()  # nothing scripted: a call would fail

    assert (step.written, step.reused, step.cost, executor.calls) == (1, 1, Decimal(0), [])
    assert morning.saved().cards == first.cards
    assert [r.id for r in morning.ai_rows()] == rows
    assert len(morning.attempts()) == 1
    assert morning.spent[1] == morning.attempts()[0].cost_usd  # it counts against the limit


@pytest.mark.parametrize(
    ("script", "why"),
    [
        ([ok({}, stop="refusal")], "the model call ended: refusal"),
        ([err(ErrorKind.TIMEOUT)], "the model call ended: timeout"),
        ([err(ErrorKind.SERVER, 500), err(ErrorKind.SERVER, 500)], "server_error"),
        (["bad", "bad"], "still failed the guardrails after the rewrite"),
    ],
    ids=["refusal", "timeout", "server error", "bad draft twice"],
)
def test_a_draft_that_never_comes_leaves_the_engines_report(
    morning: Morning, script: list[Any], why: str
) -> None:
    bad = morning.draft("m1", summary="They are up 99 points.")
    step, executor = morning.step(*(bad if s == "bad" else s for s in script))
    morning.assert_engine_report_stands()
    (problem,) = step.problems()
    assert why in problem
    assert "99" not in problem
    assert len(morning.attempts()) == len(executor.calls) == len(script)
    assert step.cost == sum(a.cost_usd for a in morning.attempts())


def test_each_attempt_is_saved_with_why_it_was_rejected_and_by_which_rules(
    morning: Morning,
) -> None:
    morning.step(morning.draft("m1", summary="They are up 99 points."), morning.draft("m1"))
    first, second = sorted(morning.attempts(), key=lambda a: a.attempt_number)
    assert first.rejections == {"digit": 1}
    assert first.draft is None
    assert second.rejections == {}  # checked, and nothing wrong
    assert second.draft is not None
    assert first.rules_version == second.rules_version == RULES_VERSION
    with Session(morning.engine) as session:
        results = brain_attempts.report_results(session, [morning.world.league.id], SheetKind.DAILY)
    (report,) = rewrites.drafted_reports(results)
    assert (report.rewritten, report.fell_back) == (True, False)
    assert set(report.reasons) == {"digit"}


def test_an_answer_that_never_came_has_no_rejections(morning: Morning) -> None:
    morning.step(err(ErrorKind.TIMEOUT))
    (attempt,) = morning.attempts()
    assert (attempt.rejections, attempt.rules_version) == (None, RULES_VERSION)


def test_a_trace_that_isnt_sent_throws_the_draft_away(morning: Morning) -> None:
    step, _ = morning.step(morning.draft("m1"), tracer=FakeTracer("timed out"))
    morning.assert_engine_report_stands()
    assert "trace_failed" in step.problems()[0]
    (attempt,) = morning.attempts()
    assert (attempt.outcome, attempt.draft) == ("trace_failed", None)
    assert attempt.rejections is None  # thrown away, so it says nothing about the draft
    assert attempt.cost_usd > 0  # it was still paid for


def test_the_spending_limit_stops_the_call(morning: Morning) -> None:
    step, executor = morning.step(morning.draft("m1"), limit="0.01")
    morning.assert_engine_report_stands()
    assert executor.calls == []
    assert "over_budget" in step.problems()[0]


def test_an_attempt_that_cant_be_saved_is_never_used(
    morning: Morning, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: Any) -> None:
        raise RuntimeError("SECRET database words")

    monkeypatch.setattr(brain_attempts, "save", broken)
    step, _ = morning.step(morning.draft("m1"))
    morning.assert_engine_report_stands()
    assert "halted" in step.problems()[0]


def test_a_failed_save_rolls_back_the_picks_with_the_report(
    morning: Morning, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: Any) -> None:
        raise RuntimeError("SECRET database words")

    with monkeypatch.context() as patched:
        patched.setattr(saved_reports, "save", broken)
        step, _ = morning.step(morning.draft("m1"))
    morning.assert_engine_report_stands()  # the picks were logged in that transaction: gone too
    assert step.problems() == [
        "Claude's words are missing from 1 report (the engine's report stands): the draft "
        "couldn't be saved (RuntimeError)"
    ]
    assert len(morning.attempts()) == 1  # what it cost is still on record


def test_after_tip_off_a_new_pick_is_never_logged_or_shown(morning: Morning) -> None:
    assert morning.sheet.first_tip_utc is not None
    late = At(morning.sheet.first_tip_utc + timedelta(seconds=1))
    step, _ = morning.step(morning.draft("m1"), clock=late)
    morning.assert_engine_report_stands()
    assert TIP_OFF_PASSED in step.problems()[0]


def test_a_step_that_cant_start_leaves_every_report(morning: Morning) -> None:
    @contextmanager
    def down() -> Iterator[Session]:
        raise RuntimeError("SECRET database words")
        yield

    step, executor = morning.step(morning.draft("m1"), transaction=down)
    morning.assert_engine_report_stands()
    assert executor.calls == []
    assert "couldn't start (RuntimeError)" in step.problems()[0]
    assert "SECRET" not in step.problems()[0]


def test_a_league_without_a_report_or_a_sheet_is_not_drafted(morning: Morning) -> None:
    morning.out.sheet = None
    step, executor = morning.step()
    assert (step.due, step.problems(), executor.calls, morning.spent) == (0, [], [], [])
