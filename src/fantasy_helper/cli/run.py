"""`fh run daily` and `fh run weekly`: the scheduled runs. Cloud Run starts them every morning
(ADR 0026); by hand they work the same way against whichever database `.env` names."""

import time
import webbrowser
from datetime import date
from itertools import permutations
from pathlib import Path
from typing import Annotated
from uuid import UUID

import typer

from fantasy_helper.adapters._http import make_client
from fantasy_helper.brain.draft import ROLE as WRITER
from fantasy_helper.cli._common import (
    REPORTED_EXIT,
    crash_guard,
    fail,
    open_raw_store,
    pipeline_transaction,
    require_db_and_key,
    transaction,
    watched,
    write_report_page,
)
from fantasy_helper.cli._runs import (
    REQUIRE_SNAPSHOT_TODAY,
    check_what_went_out,
    finish_run,
    push_report_ready,
    run_to_completion,
    start_next,
)
from fantasy_helper.cli.brain import make_gateway
from fantasy_helper.config import Settings, get_settings
from fantasy_helper.config.settings import role_model
from fantasy_helper.domain._base import new_id
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.facts import (
    DailyFactSheet,
    FactMoveSet,
    MoveChoiceError,
    MoveStatus,
    SheetKind,
)
from fantasy_helper.domain.ports import SystemClock
from fantasy_helper.domain.reports import ReportKind
from fantasy_helper.domain.runs import RunKind, RunRecord
from fantasy_helper.evaluation import rewrites
from fantasy_helper.observability.events import RunEvents, events_from_settings
from fantasy_helper.observability.healthchecks import heartbeat_from_settings
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.brain_report import AiStep, add_ai_words
from fantasy_helper.pipeline.daily import DailyResult, LeagueDaily, daily_summary, run_daily
from fantasy_helper.pipeline.freshness import require_snapshot_today
from fantasy_helper.pipeline.news import NewsBudget
from fantasy_helper.pipeline.ratball import RatballResult, save_projections
from fantasy_helper.pipeline.retry import classify_exception
from fantasy_helper.pipeline.weekly import WeeklyResult, run_weekly, weekly_summary
from fantasy_helper.storage.raw_store import RawStore
from fantasy_helper.storage.repositories import brain_attempts, users
from fantasy_helper.storage.repositories.runs import record_run

log = get_logger(__name__)

app = typer.Typer(help="Run the scheduled jobs by hand.", no_args_is_help=True)


def _sleep(seconds: float) -> None:
    """Retry waits. A module function so tests can replace it."""
    time.sleep(seconds)


@app.command("daily")
def daily(
    open_report: Annotated[
        bool, typer.Option("--open", help="Open the report in your browser when it's built.")
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run", help="Do everything, then roll back: nothing is saved or logged."
        ),
    ] = False,
    require_today: REQUIRE_SNAPSHOT_TODAY = False,
    ai: Annotated[
        bool,
        typer.Option(
            "--ai/--no-ai",
            envvar="FH_DAILY_AI",
            help="Let Claude write each report's words. PAID (see `fh brain costs`), so it's off "
            "unless asked for; the cloud's daily job turns it on. A dry run never calls Claude.",
        ),
    ] = False,
) -> None:
    """Ingest, then last night's recap for every league and, in lock-in leagues, lock or pass for
    every open starter (each call logged); build the report. With --ai, Claude then
    adds its words."""
    settings = get_settings()
    clock = SystemClock()
    started = clock.now()
    run_id = new_id()  # made now, so the run's model attempts can carry it (ADR 0047)
    events = events_from_settings(settings, RunKind.DAILY, label="Daily run")
    # Everything, including reading the settings, runs inside the watchdog: a bad secret fails the
    # check at once (and the phone hears) instead of an hour later at the end of its grace.
    with (
        watched(heartbeat_from_settings(settings, "daily")),
        crash_guard(settings, RunKind.DAILY, "Daily run"),
    ):
        url, key = require_db_and_key(settings)
        store = open_raw_store(settings)
        events.started()

        news_budget = NewsBudget()  # one for every attempt

        def once() -> DailyResult:
            if require_today:
                require_snapshot_today(store, clock.now())
            return _run_once(url, key, store, events, dry_run=dry_run, news_budget=news_budget)

        result, attempts = run_to_completion(
            once,
            events,
            kind=RunKind.DAILY,
            started=started,
            now=clock.now,
            retryable_parts=lambda r: r.retryable_failures(),
            describe_parts=lambda r, n: (
                f"{r.retryable_failures()} leagues failed in a way a retry can fix; "
                "everything else is saved.",
                [p for p in daily_summary(r, n)[1] if "failed" in p],
            ),
            after_stop="Nothing new was saved.",
            log_failed=lambda run: record_run_safely(url, run),
            sleep=_sleep,
            run_id=run_id,
        )

        # The engine's reports and calls are committed (or rolled back, on a dry run). From here
        # on, whatever goes wrong with Claude, that report stands (ADR 0052).
        ai_step = None
        if ai and dry_run:
            typer.echo("dry run: Claude isn't called")
        elif ai:
            elapsed = (clock.now() - started).total_seconds()
            ai_step = _ai_step(settings, url, result, run_id=run_id, elapsed=elapsed)
            events.step("Claude's words added", ai_step.detail())
            typer.echo(ai_step.detail())

        names = {str(lg.league.id): lg.league.name for lg in result.leagues}
        path = write_report_page(result.reports, names, settings.data_dir, "daily", "Daily report")
        cards = sum(len(r.cards) for r in result.reports)
        events.step("Report built", f"{cards} cards in {len(result.reports)} reports.")
        _print(result, path)

        detail, problems = daily_summary(result, attempts)
        if ai_step is not None:
            detail = f"{detail} {ai_step.detail()}"
            week, alerts = _rewrite_check(
                url, [lg.league.id for lg in result.leagues], run_id=run_id,
                today=started.astimezone(NBA_TIMEZONE).date(),
            )  # fmt: skip
            detail = f"{detail} {week}".rstrip()
            # First, so a morning with many warnings can't cut it off the notification.
            problems = alerts + problems + ai_step.problems()
        failed = [lg for lg in result.leagues if lg.failure] + [
            lg for lg in result.ingest.leagues if lg.failure
        ]
        # The reports are committed now (the transaction ended when the run did), so the phone can
        # be told. Never on a dry run, which saved nothing; never able to fail the run (ADR 0030).
        if not dry_run:
            problems = problems + push_report_ready(
                settings, events, url=url, kind=ReportKind.DAILY, reports=result.reports,
                now=clock.now(),
            )  # fmt: skip
            # Then what he sees when he opens it: ranges and photos, on the real report.
            problems = problems + check_what_went_out(events, url=url, reports=result.reports)
        finish_run(
            events,
            kind=RunKind.DAILY,
            started=started,
            ended=clock.now(),
            failed_parts=len(failed),
            urgent=not result.reports,
            detail=detail,
            problems=problems,
            errors=result.ingest.errors + result.ingest.warnings,
            log_run=lambda run: record_run_safely(url, run),
            run_id=run_id,
        )
        if open_report and path is not None:
            webbrowser.open(path.resolve().as_uri())
        if not dry_run:
            # The weekly overview is next in the morning chain: it starts when this run is done,
            # whatever its result (it checks its own inputs), never before.
            try:
                start_next(settings, events, after="Daily run")
            finally:  # a day of projections can't be fetched later, whatever the chain does
                _save_ratball(
                    settings, url, key, store, elapsed=(clock.now() - started).total_seconds()
                )
        if failed:
            raise typer.Exit(code=REPORTED_EXIT)  # the events above already told the phone


# The AI step's time (ADR 0052): ten minutes, or less when the engine's retries used up the job's.
# JOB_SECONDS is the daily job's --task-timeout in .github/workflows/deploy.yml (a test checks it).
JOB_SECONDS = 30 * 60
AI_STEP_SECONDS = 10 * 60
AFTER_AI_SECONDS = 3 * 60  # left for the page, the push, the run's log and starting `weekly`
AFTER_RATBALL_SECONDS = 60  # left for the watchdog's ping, with room to spare


def ai_seconds(elapsed: float) -> float:
    """How long the AI step may take, `elapsed` seconds into the run. Below the time one attempt
    can take, the gateway makes no call at all."""
    return max(0.0, min(AI_STEP_SECONDS, JOB_SECONDS - AFTER_AI_SECONDS - elapsed))


def ratball_seconds(elapsed: float) -> float:
    """How long saving RatBall's projections may take, `elapsed` seconds into the run."""
    return max(0.0, JOB_SECONDS - AFTER_RATBALL_SECONDS - elapsed)


def _save_ratball(
    settings: Settings, url: str, key: bytes, store: RawStore, *, elapsed: float
) -> None:
    """Save RatBall's and DARKO's projections, for a user who connected RatBall (ADR 0060). The
    run is over by now: its reports are out, it is logged, and the weekly run has been started. So
    this delays nothing, and what it misses is its own notification. Never raises."""
    try:
        with transaction(url) as session:
            owner = users.get_owner(session)
        if owner is None:
            return
        with make_client() as client:
            result = save_projections(
                lambda: transaction(url), client, store=store, user_id=owner.id, key=key,
                seconds=ratball_seconds(elapsed), sleep=_sleep,
            )  # fmt: skip
    except Exception as exc:
        log.error("ratball_failed", error=type(exc).__name__)
        result = RatballResult(failure=classify_exception(exc))
    if not result.signed_in and result.failure is None:
        return
    events = events_from_settings(settings, RunKind.DAILY, label="RatBall save")
    if problems := result.problems():
        events.warned(problems, result.detail())
    else:
        events.succeeded(result.detail())
    typer.echo(result.detail())


def _ai_step(
    settings: Settings, url: str, result: DailyResult, *, run_id: UUID, elapsed: float
) -> AiStep:
    """Let Claude write the words of a committed run's reports. Never raises."""
    deadline = time.monotonic() + ai_seconds(elapsed)
    writer = role_model(settings, WRITER)
    return add_ai_words(
        result,
        run_id=run_id,
        model=writer.model,
        effort=writer.effort,
        transaction=lambda: transaction(url),
        make_gateway=lambda spent: make_gateway(
            settings, writer.effort, already_spent=spent, deadline=deadline
        ),
    )


def _rewrite_check(
    url: str, league_ids: list[UUID], *, run_id: UUID, today: date
) -> tuple[str, list[str]]:
    """How often Claude's drafts get rejected (ADR 0055): the past week's line on Mondays, and a
    warning on the morning a rate reaches its limit, repeated on Mondays while it stays there.
    Never raises."""
    try:
        with transaction(url) as session:
            results = brain_attempts.report_results(session, league_ids, SheetKind.DAILY)
        done = rewrites.drafted_reports(results)
        monday = today.weekday() == 0
        week = rewrites.week_line(done, today) if monday else ""
        return week, rewrites.alerts(done, run_id, remind=monday)
    except Exception as exc:  # a broken count must not cost the run its ending
        return "", [f"Claude's rewrite rate couldn't be checked ({type(exc).__name__})"]


class _RolledBack(Exception):  # noqa: N818 (control flow for --dry-run, not an error)
    def __init__(self, result: DailyResult) -> None:
        self.result = result


def _run_once(
    url: str,
    key: bytes,
    store: RawStore,
    events: RunEvents,
    *,
    dry_run: bool,
    news_budget: NewsBudget | None = None,
) -> DailyResult:
    try:
        with pipeline_transaction(url) as session, make_client() as client:
            owner = users.get_owner(session)
            if owner is None:
                raise fail("no user yet: run `fh league add` first")
            result = run_daily(
                session, client, store=store, user=owner, key=key, events=events,
                news_budget=news_budget,
            )  # fmt: skip
            if dry_run:
                raise _RolledBack(result)  # leaving the transaction by exception rolls it back
            return result
    except _RolledBack as rolled_back:
        typer.echo("dry run: rolled back, nothing saved or logged")
        return rolled_back.result


def record_run_safely(url: str, run: RunRecord) -> None:
    """Log the run with what its model attempts cost (ADR 0047), read in the same transaction
    that writes the row, so the total always equals the sum of the run's saved attempts."""
    try:
        with transaction(url) as session:
            cost = brain_attempts.run_cost(session, run.id)
            record_run(session, run.model_copy(update={"model_cost_usd": cost}))
    except Exception as exc:  # the run's outcome still reaches the terminal and the phone
        typer.echo(f"⚠ run log not written ({type(exc).__name__})", err=True)


def _print(result: DailyResult, path: Path | None) -> None:
    in_ingest = {i.league.id for i in result.ingest.leagues if i.failure}
    for lg in result.leagues:
        if lg.failure is not None:
            typer.echo(f"✗ {lg.league.name!r}: {lg.failure.describe}")
            if lg.league.id not in in_ingest:  # those never got as far as the sheet
                _print_sheet(lg)
            continue
        if lg.recap_skipped and lg.report is None:
            typer.echo(
                f"- {lg.league.name!r}: no report (settings, the schedule or your team aren't "
                "loaded yet)"
            )
            _print_sheet(lg)
            continue
        calls = (
            f"{lg.calls} lock-or-pass calls ({lg.new_calls} newly logged), " if lg.lock_in else ""
        )
        typer.echo(f"✓ {lg.league.name!r}: {calls}{lg.recap_cards} recap cards")
        if lg.recap_failure is not None:
            typer.echo(f"  ⚠ recap cards failed: {lg.recap_failure.describe}")
        if lg.recap_skipped:
            typer.echo("  ⚠ recap skipped: settings, the schedule or your team aren't loaded yet")
        for card in lg.report.cards if lg.report else ():
            typer.echo(f"    · {card.title}")
        _print_sheet(lg)
    typer.echo(f"report: {path}" if path else "no report")


_NO_MOVES = {
    MoveStatus.LOCK_IN: "lineups lock in this league",
    MoveStatus.CATEGORIES: "a categories league",
    MoveStatus.NO_ADD_LIMIT: "the league's add limit isn't known",
    MoveStatus.NO_ADDS_LEFT: "no adds left",
}


def _print_sheet(lg: LeagueDaily) -> None:
    """The writer's daily FactSheet: its size, the scored moves and the best combination of
    them against the engine's own plan (which shows whether six moves are enough)."""
    sheet = lg.sheet
    if sheet is None:
        if lg.sheet_failure is not None:
            typer.echo(f"    sheet: failed: {lg.sheet_failure.describe}")
        elif lg.sheet_skipped:
            typer.echo("    sheet: skipped (settings, the schedule or your team aren't loaded yet)")
        else:
            typer.echo("    sheet: not built, because another part of the run failed")
        return
    size = (
        f"about {sheet.approx_tokens():,} tokens for the writer, "
        f"{sheet.saved_bytes() / 1024:.1f} KB saved"
    )
    if sheet.move_status is not MoveStatus.SCORED:
        why = _NO_MOVES.get(
            sheet.move_status, f"none adds {sheet.min_gain:g} expected points or more"
        )
        typer.echo(f"    sheet: {size}; no moves: {why}")
        return
    typer.echo(f"    sheet: {size}; {len(sheet.moves)} moves, {len(sheet.move_sets)} combinations")
    for m in sheet.moves:
        typer.echo(
            f"      {m.id} add {m.add_name}, drop {m.drop_name}: {m.gain:+.1f} "
            f"({m.games_added:+d} games)"
        )
    best = _best_set(sheet)
    plan = f"{sum(m.gain for m in sheet.engine_plan):+.1f}" if sheet.engine_plan else "none"
    if best is not None and sheet.no_move_points is not None:
        typer.echo(
            f"      best combination: {' + '.join(best.move_ids)}, "
            f"{best.points - sheet.no_move_points:+.1f} (engine plan: {plan})"
        )


def _best_set(sheet: DailyFactSheet) -> FactMoveSet | None:
    """The highest unrounded total among sets with at least one order `step_gains` accepts;
    ties go to fewer moves, then move ids."""

    def makeable(s: FactMoveSet) -> bool:
        for order in permutations(s.move_ids):
            try:
                sheet.step_gains(order)
            except MoveChoiceError:
                continue
            return True
        return False

    ok = [s for s in sheet.move_sets if makeable(s)]
    return min(ok, key=lambda s: (-s.points, len(s.move_ids), s.move_ids), default=None)


@app.command("weekly")
def weekly(
    open_report: Annotated[
        bool, typer.Option("--open", help="Open the overview in your browser when it's built.")
    ] = False,
    require_today: REQUIRE_SNAPSHOT_TODAY = False,
) -> None:
    """Ingest, then the weekly overview for every league: matchup, games, streaming moves."""
    settings = get_settings()
    clock = SystemClock()
    started = clock.now()
    run_id = new_id()  # made now, so the run's model attempts can carry it (ADR 0047)
    events = events_from_settings(settings, RunKind.WEEKLY, label="Weekly run")
    with (
        watched(heartbeat_from_settings(settings, "weekly")),
        crash_guard(settings, RunKind.WEEKLY, "Weekly run"),
    ):
        url, key = require_db_and_key(settings)
        store = open_raw_store(settings)
        events.started()

        def once() -> WeeklyResult:
            if require_today:
                require_snapshot_today(store, clock.now())
            with pipeline_transaction(url) as session, make_client() as client:
                owner = users.get_owner(session)
                if owner is None:
                    raise fail("no user yet: run `fh league add` first")
                return run_weekly(
                    session, client, store=store, user=owner, key=key, events=events,
                )  # fmt: skip

        result, attempts = run_to_completion(
            once,
            events,
            kind=RunKind.WEEKLY,
            started=started,
            now=clock.now,
            retryable_parts=lambda r: r.retryable_failures(),
            describe_parts=lambda r, n: (
                f"{r.retryable_failures()} leagues failed in a way a retry can fix.",
                [p for p in weekly_summary(r, n)[1] if "failed" in p],
            ),
            after_stop="Nothing new was saved.",
            log_failed=lambda run: record_run_safely(url, run),
            sleep=_sleep,
            run_id=run_id,
        )

        names = {str(lg.league.id): lg.league.name for lg in result.leagues}
        path = write_report_page(
            result.reports, names, settings.data_dir, "weekly", "Weekly overview"
        )
        events.step("Report built", f"{sum(len(r.cards) for r in result.reports)} cards in "
                    f"{len(result.reports)} reports.")  # fmt: skip
        for lg in result.leagues:
            if lg.failure is not None:
                typer.echo(f"✗ {lg.league.name!r}: {lg.failure.describe}")
                continue
            typer.echo(f"✓ {lg.league.name!r}: {lg.calls} calls ({lg.new_calls} newly logged)")
            for card in lg.report.cards if lg.report else ():
                typer.echo(f"    · {card.title}")
        typer.echo(f"report: {path}" if path else "no report")

        detail, problems = weekly_summary(result, attempts)
        failed = [lg for lg in result.leagues if lg.failure]
        finish_run(
            events,
            kind=RunKind.WEEKLY,
            started=started,
            ended=clock.now(),
            failed_parts=len(failed),
            urgent=not result.reports,
            detail=detail,
            problems=problems,
            errors=result.ingest.errors + result.ingest.warnings,
            log_run=lambda run: record_run_safely(url, run),
            run_id=run_id,
        )
        if open_report and path is not None:
            webbrowser.open(path.resolve().as_uri())
        start_next(settings, events, after="Weekly run")  # the last link: nothing set, no-op
        if failed:
            raise typer.Exit(code=REPORTED_EXIT)  # the events above already told the phone
