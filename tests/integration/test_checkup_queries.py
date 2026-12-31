"""The queries the `checkup` skill runs on prod (.claude/skills/checkup/). They're SQL over the
real tables, so a schema change breaks them here and not on the day they're asked for."""

from collections.abc import Iterator
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, pool, text
from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.facts import SheetKind
from fantasy_helper.domain.holds import Hold
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.reports import ReportDocument, ReportKind
from fantasy_helper.domain.runs import RunKind, RunRecord, RunStatus
from fantasy_helper.domain.users import Role, User
from fantasy_helper.evaluation import rewrites
from fantasy_helper.reports.held import held_card
from fantasy_helper.storage import migrate
from fantasy_helper.storage.db import make_engine
from fantasy_helper.storage.repositories import brain_attempts as attempts
from fantasy_helper.storage.repositories import leagues, read_models, users
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.repositories.runs import record_run
from tests.integration.conftest import fresh_database
from tests.integration.test_brain_attempts import BASE, attempt, draft, save

pytestmark = pytest.mark.db

SKILL = Path(__file__).parents[2] / ".claude" / "skills" / "checkup"


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    """An empty database per test: these queries read every row."""
    with fresh_database(database_url, "checkup") as url:
        migrate.upgrade(url, "head")
        engine = make_engine(url, poolclass=pool.NullPool)
        yield engine
        engine.dispose()


def query(engine: Engine, name: str) -> list[dict[str, Any]]:
    """Run a file the way `fh sql` does: through the driver with no parameters."""
    sql = (SKILL / f"{name}.sql").read_text()
    assert not sql.startswith("-")  # the skill passes it as an argument: `--` would be an option
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        cursor.execute(sql)
        columns = [d[0] for d in cursor.description]
        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    finally:
        raw.close()


def add_league(engine: Engine) -> tuple[UUID, UUID]:
    with Session(engine) as session, session.begin():
        user = users.create(session, User(
            email=f"{uuid4().hex}@example.com", display_name="Test Owner",
            timezone="America/New_York", role=Role.OWNER,
        ))  # fmt: skip
        league, _ = leagues.upsert(session, League(
            user_id=user.id, platform=Platform.ESPN, external_id=uuid4().hex, season=2027,
            name="Checkup test league",
        ))  # fmt: skip
    return user.id, league.id


def eastern_now() -> datetime:
    return datetime.now(NBA_TIMEZONE)


def test_the_morning_query_names_the_late_and_missing_days(engine: Engine) -> None:
    user_id, league_id = add_league(engine)
    today = eastern_now().date()
    pushed = {5: time(6, 30), 4: time(9, 15), 3: None, 1: time(7, 59), 0: time(6, 30)}
    for ago, at in pushed.items():  # nothing at all two days ago
        day = today - timedelta(days=ago)
        with Session(engine) as session, session.begin():
            saved = saved_reports.save(session, ReportDocument(
                user_id=user_id, league_id=league_id, kind=ReportKind.DAILY, for_date=day,
                generated_at=datetime.combine(day, time(6, 20), NBA_TIMEZONE), cards=(),
                engine_only=True,
            ))  # fmt: skip
            if at is not None:
                session.execute(
                    text("update reports set notified_at = :at where id = :id"),
                    {"at": datetime.combine(day, at, NBA_TIMEZONE), "id": saved},
                )

    (row,) = query(engine, "morning_reports")

    assert row["days_checked"] in (5, 6)  # today counts from 8 a.m.
    assert row["days_missed"] == 3
    assert row["missed"] == ", ".join(
        f"{today - timedelta(days=ago)} {why}"
        for ago, why in ((2, "no report"), (3, "no push"), (4, "late"))
    )


def test_the_good_mornings_query_counts_back_to_the_last_miss(engine: Engine) -> None:
    user_id, league_id = add_league(engine)
    today = eastern_now().date()
    held = held_card((Hold.GAMES_MISSING,))

    def morning(ago: int, *, at: time = time(6, 30), ai: bool = True, held_: bool = False,
                due: bool = True) -> None:  # fmt: skip
        day = today - timedelta(days=ago)
        with Session(engine) as session, session.begin():
            sheet = BASE.model_copy(update={"id": uuid4(), "league_id": league_id, "for_date": day})
            nothing = {"moves": (), "lock_choices": (), "recap": None}
            read_models.save_fact_sheet(session, sheet if due else sheet.model_copy(update=nothing))
            saved = saved_reports.save(session, ReportDocument(
                user_id=user_id, league_id=league_id, kind=ReportKind.DAILY, for_date=day,
                generated_at=datetime.combine(day, time(6, 20), NBA_TIMEZONE),
                cards=(held,) if held_ else (), engine_only=not ai,
            ))  # fmt: skip
            session.execute(
                text("update reports set notified_at = :at where id = :id"),
                {"at": datetime.combine(day, at, NBA_TIMEZONE), "id": saved},
            )

    def asked() -> tuple[int, str | None]:
        (row,) = query(engine, "good_mornings")
        assert row["needed"] == 5
        return row["good_in_a_row"], row["last_miss"]

    assert BASE.recap or BASE.moves or BASE.lock_choices  # so Claude is due
    for ago in (9, 8):
        morning(ago)
    morning(7, at=time(9, 0))
    for ago in (6, 5, 4, 3):
        morning(ago)
    morning(2, ai=False, due=False)  # nothing for Claude to write about: still good
    morning(1)
    streak, miss = asked()
    todays = 1 if eastern_now().time() >= time(8) else 0  # no report yet today: a miss from 8 a.m.
    assert (streak, miss) == (
        (0, f"{today} no report") if todays else (6, f"{today - timedelta(days=7)} late")
    )
    morning(0)
    assert asked() == (6 + todays, f"{today - timedelta(days=7)} late")


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"ai": False}, "without Claude"),
        ({"ai": False, "no_facts": True}, "without Claude"),  # the day's facts broke
        ({"held_": True}, "calls held"),
    ],
)
def test_a_morning_without_claude_or_with_held_calls_isnt_good(
    engine: Engine, change: dict[str, bool], why: str
) -> None:
    user_id, league_id = add_league(engine)
    day = eastern_now().date() - timedelta(days=1)
    with Session(engine) as session, session.begin():
        sheet = BASE.model_copy(update={"id": uuid4(), "league_id": league_id, "for_date": day})
        if "no_facts" not in change:
            read_models.save_fact_sheet(session, sheet)
        for when, broken in ((day, True), (day + timedelta(days=1), False)):
            saved = saved_reports.save(session, ReportDocument(
                user_id=user_id, league_id=league_id, kind=ReportKind.DAILY, for_date=when,
                generated_at=datetime.combine(when, time(6, 20), NBA_TIMEZONE),
                cards=(held_card((Hold.GAMES_MISSING,)),) if broken and "held_" in change else (),
                engine_only=broken and "ai" in change,
            ))  # fmt: skip
            session.execute(
                text("update reports set notified_at = :at where id = :id"),
                {"at": datetime.combine(when, time(6, 30), NBA_TIMEZONE), "id": saved},
            )

    (row,) = query(engine, "good_mornings")

    assert row["last_miss"] == f"{day} {why}"
    assert row["good_in_a_row"] in (0, 1)  # today counts from 8 a.m.


def test_a_report_a_rerun_saved_after_the_push_was_late(engine: Engine) -> None:
    leagues_ = [add_league(engine), add_league(engine)]
    day = eastern_now().date() - timedelta(days=1)
    with Session(engine) as session, session.begin():
        for (user_id, league_id), pushed in zip(leagues_, (True, False), strict=True):
            saved = saved_reports.save(session, ReportDocument(
                user_id=user_id, league_id=league_id, kind=ReportKind.DAILY, for_date=day,
                generated_at=datetime.combine(day, time(6, 20), NBA_TIMEZONE), cards=(),
                engine_only=False,
            ))  # fmt: skip
            if pushed:
                session.execute(
                    text("update reports set notified_at = :at where id = :id"),
                    {"at": datetime.combine(day, time(6, 30), NBA_TIMEZONE), "id": saved},
                )
    (row,) = query(engine, "good_mornings")
    if eastern_now().time() < time(8):  # after that, today's missing report is the last miss
        assert row["last_miss"] == f"{day} a league was late"
    assert row["good_in_a_row"] == 0


def test_a_league_that_stops_getting_reports_breaks_the_count(engine: Engine) -> None:
    today = eastern_now().date()
    leagues_ = [add_league(engine), add_league(engine)]
    for ago, how_many in ((3, 2), (2, 1), (1, 2)):
        day = today - timedelta(days=ago)
        with Session(engine) as session, session.begin():
            for user_id, league_id in leagues_[:how_many]:
                saved = saved_reports.save(session, ReportDocument(
                    user_id=user_id, league_id=league_id, kind=ReportKind.DAILY, for_date=day,
                    generated_at=datetime.combine(day, time(6, 20), NBA_TIMEZONE), cards=(),
                    engine_only=False,
                ))  # fmt: skip
                session.execute(
                    text("update reports set notified_at = :at where id = :id"),
                    {"at": datetime.combine(day, time(6, 30), NBA_TIMEZONE), "id": saved},
                )
    with engine.connect() as connection:
        sql = (SKILL / "good_mornings.sql").read_text()
        # Ask as of 7 a.m. today, so today itself isn't in it yet.
        frozen = f"timestamp '{today} 07:00'"
        assert sql.count("now() at time zone 'America/New_York'") == 1
        sql = sql.replace("now() at time zone 'America/New_York'", frozen)
        row = connection.exec_driver_sql(sql).one()
    assert (row.good_in_a_row, row.last_miss) == (
        1, f"{today - timedelta(days=2)} a league has no report",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("older", "newer", "counted"),
    [(6, 26, rewrites.WINDOW), (30, 8, 8)],  # a full window, and one a change cut short
)
def test_the_draft_query_counts_what_the_daily_run_counts(
    engine: Engine, older: int, newer: int, counted: int
) -> None:
    _, league_id = add_league(engine)
    with Session(engine) as session, session.begin():
        sheet = BASE.model_copy(update={"id": uuid4(), "league_id": league_id})
        read_models.save_fact_sheet(session, sheet)
    start = eastern_now() - timedelta(days=40)

    def one_report(n: int, **changes: Any) -> None:
        """Report `n`: its first answer is rejected, or never comes, on some of them."""
        run = uuid4()
        first: dict[str, Any] = {"app_run_id": run, "created_at": start + timedelta(hours=n)}
        first |= changes
        second = first | {
            "attempt_number": 2, "created_at": first["created_at"] + timedelta(minutes=1),
        }  # fmt: skip
        if n % 7 == 0:  # no accepted draft at all
            save(engine, attempt(sheet, **first), attempt(sheet, **second))
        elif n % 3 == 0:  # rejected once, then accepted
            save(engine, attempt(sheet, **first), attempt(sheet, **second, draft=draft()))
        elif n % 5 == 0:  # the first call failed, so the second was the first one checked
            failed = first | {"outcome": "server_error"}
            save(engine, attempt(sheet, **failed), attempt(sheet, **second, draft=draft()))
        else:
            save(engine, attempt(sheet, **first, draft=draft()))

    for n in range(older):
        one_report(n, prompt_version="p0")  # an older writer: not counted
    for n in range(older, older + newer):
        one_report(n)
    one_report(older + newer, purpose="preview")

    with Session(engine) as session:
        results = attempts.report_results(session, [league_id], SheetKind.DAILY)
    want = rewrites.rates(rewrites.current_window(rewrites.drafted_reports(results)))

    (row,) = query(engine, "claude_drafts")

    assert (row["reports"], row["rewritten"], row["fell_back"]) == (
        want.reports, want.rewritten, want.fell_back,
    )  # fmt: skip
    assert want.reports == counted
    assert want.rewritten
    assert want.fell_back


def test_the_cost_query_adds_up_this_month(engine: Engine) -> None:
    _, league_id = add_league(engine)
    with Session(engine) as session, session.begin():
        sheet = BASE.model_copy(update={"id": uuid4(), "league_id": league_id})
        read_models.save_fact_sheet(session, sheet)
    now = eastern_now()
    run = uuid4()
    save(
        engine,
        attempt(sheet, app_run_id=run, created_at=now, cost_usd=Decimal("0.02")),
        attempt(sheet, app_run_id=run, created_at=now, attempt_number=2, cost_usd=Decimal("0.01")),
        attempt(sheet, app_run_id=run, created_at=now, purpose="pick", cost_usd=Decimal("0.03")),
        attempt(sheet, created_at=now, purpose="preview", cost_usd=Decimal("7")),
        attempt(sheet, created_at=now - timedelta(days=40), cost_usd=Decimal("5")),
    )

    (row,) = query(engine, "ai_cost")

    assert (row["usd_this_month"], row["reports"]) == (Decimal("0.06"), 1)
    assert row["chat_usd_this_month"] == Decimal("0.00")
    assert row["usd_per_report"] == Decimal("0.060")
    assert row["usd_month_at_this_pace"] >= Decimal("0.06")


def test_the_runs_query_lists_what_did_not_simply_succeed(engine: Engine) -> None:
    now = eastern_now()
    with Session(engine) as session, session.begin():
        for kind, status, at, errors in (
            (RunKind.DAILY, RunStatus.SUCCEEDED, now, ()),
            (RunKind.WEEKLY, RunStatus.DEGRADED, now, ("one league failed",)),
            (RunKind.DAILY, RunStatus.FAILED, now - timedelta(days=4), ("old",)),
        ):
            record_run(session, RunRecord(
                kind=kind, status=status, started_at=at, ended_at=at, errors=errors,
            ))  # fmt: skip

    rows = query(engine, "recent_runs")

    assert [(r["kind"], r["status"]) for r in rows] == [("weekly", "degraded"), ("all runs", "2")]
    assert "one league failed" in rows[0]["errors"]
