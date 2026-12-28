"""The scheduled runs (`fh run daily|weekly`, `fh ingest`): they wait for this morning's snapshot,
take turns, ping the watchdog, and exit non-zero for anything but a clean run (ADR 0025, 0026)."""

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from typer.testing import CliRunner

from fantasy_helper.adapters import cloud_run
from fantasy_helper.cli import _runs
from fantasy_helper.cli import ingest as cli_ingest
from fantasy_helper.cli import run as cli_run
from fantasy_helper.cli._common import REPORTED_EXIT
from fantasy_helper.cli.main import app
from fantasy_helper.config import Settings
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.ports import Alert
from fantasy_helper.domain.reports import Card, CardKind, ReportDocument, ReportKind
from fantasy_helper.domain.runs import FailureKind, RunRecord, RunStatus
from fantasy_helper.domain.users import Role, User
from fantasy_helper.observability.events import RunEvents
from fantasy_helper.pipeline.app_check import AppCheck
from fantasy_helper.pipeline.brain_report import AiStep
from fantasy_helper.pipeline.daily import DailyResult, LeagueDaily
from fantasy_helper.pipeline.freshness import mark_snapshot_complete
from fantasy_helper.pipeline.ingest import IngestReport, LeagueResult
from fantasy_helper.pipeline.notify import NotifyOutcome
from fantasy_helper.pipeline.ratball import RatballResult
from fantasy_helper.pipeline.weekly import LeagueWeekly, WeeklyResult
from fantasy_helper.storage import crypto
from fantasy_helper.storage.raw_store import LocalRawStore

runner = CliRunner()
OWNER = User(email="a@example.com", display_name="A", timezone="America/New_York", role=Role.OWNER)


class Beat:
    def __init__(self) -> None:
        self.pings: list[str] = []

    def start(self) -> None:
        self.pings.append("start")

    def success(self, detail: str = "") -> None:
        self.pings.append("success")

    def fail(self, detail: str = "") -> None:
        self.pings.append("fail")


class Harness:
    """Everything a run touches outside its own logic, replaced by recorders."""

    def __init__(self) -> None:
        self.beat = Beat()
        self.slugs: list[str] = []
        self.sleeps: list[float] = []
        self.locked = 0  # transactions that took the run lock
        self.open_transactions = 0  # begun and not yet committed (a push must wait for zero)
        self.logged: list[RunRecord] = []
        self.pipeline_calls = 0


def league(name: str = "L") -> League:
    return League(
        user_id=OWNER.id, platform=Platform.SLEEPER, external_id="1", season=2027, name=name
    )


@pytest.fixture
def h(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Harness:
    harness = Harness()
    monkeypatch.setenv("DATABASE_URL", "postgresql://u@localhost/x")
    monkeypatch.setenv("FH_ENCRYPTION_KEY", crypto.generate_key())
    monkeypatch.setenv("FH_DATA_DIR", str(tmp_path / "data"))

    @contextmanager
    def locked_transaction(_url: str) -> Iterator[object]:
        harness.locked += 1
        harness.open_transactions += 1
        try:
            yield object()
        finally:
            harness.open_transactions -= 1

    @contextmanager
    def no_client() -> Iterator[None]:
        yield None

    def heartbeat(_settings: object, slug: str) -> Beat:
        harness.slugs.append(slug)
        return harness.beat

    for module in (cli_run, cli_ingest):
        monkeypatch.setattr(module, "pipeline_transaction", locked_transaction)
        monkeypatch.setattr(module, "make_client", no_client)
        monkeypatch.setattr(module.users, "get_owner", lambda _session: OWNER)
        monkeypatch.setattr(module, "_sleep", harness.sleeps.append)
    monkeypatch.setattr(cli_run, "heartbeat_from_settings", heartbeat)
    monkeypatch.setattr(_runs, "check_app", lambda *_a, **_k: AppCheck(leagues=1, players=9))
    monkeypatch.setattr(cli_run, "_save_ratball", lambda *_a, **_k: None)
    monkeypatch.setattr(cli_run, "record_run_safely", lambda _url, run: harness.logged.append(run))
    monkeypatch.setattr(cli_ingest, "_log_run", lambda _url, run: harness.logged.append(run))
    return harness


def no_snapshot_yet(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    empty = LocalRawStore(tmp_path / "empty")  # a different folder from snapshot_from's
    monkeypatch.setattr(cli_run, "open_raw_store", lambda _s: empty)


def snapshot_from(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, at: datetime) -> None:
    """A store holding the marker a complete morning snapshot leaves (ADR 0028)."""
    store = LocalRawStore(tmp_path / "raw")
    mark_snapshot_complete(store, run_set="morning", datasets=["espn.game_logs"], at=at)
    monkeypatch.setattr(cli_run, "open_raw_store", lambda _s: store)


def today() -> datetime:
    return datetime.now(UTC)


def clean_daily(harness: Harness) -> Any:
    def run(*_a: object, **_k: object) -> DailyResult:
        harness.pipeline_calls += 1
        return DailyResult(ingest=IngestReport())

    return run


def test_a_scheduled_daily_run_works_from_this_mornings_snapshot(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == 0, result.output
    assert h.pipeline_calls == 1
    assert h.locked == 1  # it took its turn behind any other run
    assert h.slugs == ["daily"]
    assert h.beat.pings == ["start", "success"]
    assert h.logged[0].status is RunStatus.SUCCEEDED


def test_a_scheduled_run_waits_for_a_late_snapshot_then_fails_loudly(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    no_snapshot_yet(monkeypatch, tmp_path)
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == REPORTED_EXIT
    assert h.pipeline_calls == 0  # nothing was built from stale data
    assert h.sleeps == [120.0, 300.0]  # two waits, three attempts
    assert h.beat.pings == ["start", "fail"]
    assert h.logged[0].status is RunStatus.FAILED
    assert h.locked == 0  # it never got as far as the database


def test_a_snapshot_that_arrives_during_the_wait_is_picked_up(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = LocalRawStore(tmp_path / "late")
    monkeypatch.setattr(cli_run, "open_raw_store", lambda _s: store)
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))

    def arrives(seconds: float) -> None:
        h.sleeps.append(seconds)
        mark_snapshot_complete(store, run_set="morning", datasets=[], at=today())

    monkeypatch.setattr(cli_run, "_sleep", arrives)
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == 0, result.output
    assert h.sleeps == [120.0]
    assert h.pipeline_calls == 1


def test_by_hand_a_run_doesnt_insist_on_todays_snapshot(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    no_snapshot_yet(monkeypatch, tmp_path)
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    result = runner.invoke(app, ["run", "daily"])
    assert result.exit_code == 0, result.output
    assert h.pipeline_calls == 1
    assert h.sleeps == []


def test_a_degraded_daily_run_exits_reported_and_pings_fail(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())

    def degraded(*_a: object, **_k: object) -> DailyResult:
        report = IngestReport(leagues=[LeagueResult(league=league(), failure=FailureKind.AUTH)])
        return DailyResult(ingest=report)

    monkeypatch.setattr(cli_run, "run_daily", degraded)
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == REPORTED_EXIT
    assert h.beat.pings == ["start", "fail"]
    assert h.logged[0].status is RunStatus.DEGRADED


def test_a_crash_after_the_run_still_alerts_and_pings_fail(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(cli_run, "write_report_page", boom)
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == REPORTED_EXIT  # alert_crash told the phone, which is what 3 means
    assert h.beat.pings == ["start", "fail"]


def test_a_bug_inside_the_run_stops_it_without_retrying(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())

    def bug(*_a: object, **_k: object) -> DailyResult:
        raise KeyError("oops")

    monkeypatch.setattr(cli_run, "run_daily", bug)
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == REPORTED_EXIT
    assert h.sleeps == []  # a bug isn't retried: retrying can't fix it
    assert h.beat.pings == ["start", "fail"]
    assert h.logged[0].status is RunStatus.FAILED


def test_the_weekly_run_has_the_same_gate_lock_and_watchdog(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())

    def weekly(*_a: object, **_k: object) -> WeeklyResult:
        h.pipeline_calls += 1
        return WeeklyResult(ingest=IngestReport())

    monkeypatch.setattr(cli_run, "run_weekly", weekly)
    result = runner.invoke(app, ["run", "weekly", "--require-snapshot-today"])
    assert result.exit_code == 0, result.output
    assert (h.slugs, h.locked, h.pipeline_calls) == (["weekly"], 1, 1)
    assert h.beat.pings == ["start", "success"]

    no_snapshot_yet(monkeypatch, tmp_path)
    stale = runner.invoke(app, ["run", "weekly", "--require-snapshot-today"])
    assert stale.exit_code == REPORTED_EXIT
    assert h.pipeline_calls == 1  # no second run


def test_ingest_takes_its_turn_and_a_failure_exits_reported(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli_ingest, "open_raw_store", lambda _s: LocalRawStore(tmp_path / "raw"))

    def clean(*_a: object, **_k: object) -> IngestReport:
        h.pipeline_calls += 1
        return IngestReport()

    monkeypatch.setattr(cli_ingest, "run_ingest", clean)
    ok = runner.invoke(app, ["ingest"])
    assert ok.exit_code == 0, ok.output
    assert h.locked == 1
    assert h.beat.pings == []  # a hand-started ingest isn't on the watchdog (no stray check)

    def bug(*_a: object, **_k: object) -> IngestReport:
        raise KeyError("oops")

    monkeypatch.setattr(cli_ingest, "run_ingest", bug)
    failed = runner.invoke(app, ["ingest"])
    assert failed.exit_code == REPORTED_EXIT
    assert h.logged[-1].status is RunStatus.FAILED


def with_next_job(
    monkeypatch: pytest.MonkeyPatch, started: list[str], *, fails: bool = False
) -> None:
    """Make this run the middle of a chain: FH_NEXT_JOB is set, and starting the next job is
    recorded (or refused) instead of calling Google."""
    monkeypatch.setenv(
        "FH_NEXT_JOB", "projects/fantasy-helper-123456/locations/us-east4/jobs/weekly"
    )

    def starter(resource: str) -> None:
        if fails:
            raise cloud_run.CloudRunError("HTTP 403")
        started.append(resource)

    real = _runs.start_next
    monkeypatch.setattr(
        cli_run, "start_next",
        lambda settings, events, after: real(settings, events, after=after, starter=starter),
    )  # fmt: skip


def test_warnings_alone_dont_make_a_run_fail(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A condition that lasts (a Sleeper player not linked yet, a matchup spanning two weeks, a
    database nearing its quota) is a warning on the phone and DEGRADED in the log. It must not
    exit non-zero: that would raise a "down" alert every morning and bury the real failures."""
    snapshot_from(monkeypatch, tmp_path, today())

    def warned(*_a: object, **_k: object) -> DailyResult:
        league_ok = LeagueResult(league=league(), unresolved_players=2)  # loaded, with a warning
        return DailyResult(ingest=IngestReport(leagues=[league_ok]))

    monkeypatch.setattr(cli_run, "run_daily", warned)
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == 0, result.output
    assert h.beat.pings == ["start", "success"]
    assert h.logged[0].status is RunStatus.DEGRADED  # the run log still says what it was

    def warned_week(*_a: object, **_k: object) -> WeeklyResult:
        league_ok = LeagueResult(league=league(), unresolved_players=2)
        return WeeklyResult(ingest=IngestReport(leagues=[league_ok]))

    monkeypatch.setattr(cli_run, "run_weekly", warned_week)
    weekly = runner.invoke(app, ["run", "weekly", "--require-snapshot-today"])
    assert weekly.exit_code == 0, weekly.output


def test_the_daily_run_hands_on_to_the_weekly_one_when_it_finishes(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    started: list[str] = []
    with_next_job(monkeypatch, started)
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == 0, result.output
    assert started == ["projects/fantasy-helper-123456/locations/us-east4/jobs/weekly"]


def test_the_weekly_one_starts_even_when_a_league_failed_in_the_daily_run(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The overview is its own product and checks its own inputs; one league's failure in the
    daily run shouldn't also cost the day's overview. The run still exits 3 and pings fail."""
    snapshot_from(monkeypatch, tmp_path, today())

    def one_failed(*_a: object, **_k: object) -> DailyResult:
        report = IngestReport(leagues=[LeagueResult(league=league(), failure=FailureKind.AUTH)])
        return DailyResult(ingest=report)

    monkeypatch.setattr(cli_run, "run_daily", one_failed)
    started: list[str] = []
    with_next_job(monkeypatch, started)
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == REPORTED_EXIT
    assert len(started) == 1
    assert h.beat.pings == ["start", "fail"]


def test_a_daily_run_that_stopped_never_starts_the_weekly_one(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    no_snapshot_yet(monkeypatch, tmp_path)  # the gate fails: this run never got going
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    started: list[str] = []
    with_next_job(monkeypatch, started)
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == REPORTED_EXIT
    assert started == []  # nothing is built on an incomplete snapshot, and nothing chains from it


def test_a_dry_run_starts_nothing(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    started: list[str] = []
    with_next_job(monkeypatch, started)
    result = runner.invoke(app, ["run", "daily", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert started == []


def test_a_chain_that_cant_continue_alerts_and_fails_the_check(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    with_next_job(monkeypatch, [], fails=True)
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == REPORTED_EXIT
    assert "couldn't start weekly: HTTP 403" in result.output
    assert h.beat.pings == ["start", "fail"]


def test_the_last_link_has_nothing_to_start(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(
        cli_run, "run_weekly", lambda *_a, **_k: WeeklyResult(ingest=IngestReport())
    )
    started: list[str] = []
    monkeypatch.setattr(
        cli_run, "start_next",
        lambda settings, events, after: started.append(after),
    )  # fmt: skip
    result = runner.invoke(app, ["run", "weekly", "--require-snapshot-today"])
    assert result.exit_code == 0, result.output
    assert started == ["Weekly run"]  # called; with FH_NEXT_JOB unset it does nothing


def test_a_bad_secret_fails_the_check_at_once_not_an_hour_later(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Reading the settings is inside the watchdog now: a missing or invalid secret pings start
    and fail immediately, so the alert comes at 06:18, not when the grace expires."""
    monkeypatch.setenv("FH_ENCRYPTION_KEY", "too-short")
    snapshot_from(monkeypatch, tmp_path, today())
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == 1
    assert "FH_ENCRYPTION_KEY is invalid" in result.output
    assert h.beat.pings == ["start", "fail"]


# ------------------------------------------------------------------ the push (ADR 0030)


def a_report(kind: ReportKind, day: date = date(2026, 11, 20)) -> ReportDocument:
    return ReportDocument(
        user_id=OWNER.id, league_id=league().id, kind=kind, for_date=day, generated_at=today(),
        cards=(Card(id="c1", kind=CardKind.RECAP, title="t", body="b"),),
    )  # fmt: skip


class Pushes:
    """Replaces the notifier the runs call: records each call, and answers with a prepared
    outcome (by default, a push that went out)."""

    def __init__(self, harness: Harness, outcome: NotifyOutcome | None = None) -> None:
        self.harness = harness
        self.outcome = outcome or NotifyOutcome(devices=1, delivered=1)
        self.calls: list[dict[str, Any]] = []
        self.open_when_called: list[int] = []

    def __call__(self, _open: object, _make: object, **kwargs: Any) -> NotifyOutcome:
        self.calls.append(kwargs)
        self.open_when_called.append(self.harness.open_transactions)
        return self.outcome


@pytest.fixture
def pushes(h: Harness, monkeypatch: pytest.MonkeyPatch) -> Pushes:
    recorder = Pushes(h)
    monkeypatch.setattr(_runs, "notify_report_ready", recorder)
    return recorder


def daily_with_a_report(harness: Harness) -> Any:
    def run(*_a: object, **_k: object) -> DailyResult:
        harness.pipeline_calls += 1
        report = a_report(ReportKind.DAILY)
        return DailyResult(ingest=IngestReport(), leagues=[LeagueDaily(league(), report=report)])

    return run


def test_a_daily_run_tells_the_phone_after_its_reports_are_committed(
    h: Harness, pushes: Pushes, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", daily_with_a_report(h))
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == 0, result.output
    (call,) = pushes.calls
    assert call["kind"] is ReportKind.DAILY
    assert call["dates"] == {date(2026, 11, 20)}
    assert call["user_id"] == OWNER.id
    assert pushes.open_when_called == [0]  # the transaction had ended: the reports are committed
    assert "push: 1 of 1 devices notified." in result.output
    assert h.logged[0].status is RunStatus.SUCCEEDED


def test_a_dry_run_never_pushes(
    h: Harness, pushes: Pushes, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A dry run rolled everything back: there is no report to announce."""
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", daily_with_a_report(h))
    result = runner.invoke(app, ["run", "daily", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert pushes.calls == []
    assert "push:" not in result.output


def test_a_run_with_no_report_has_nothing_to_announce(
    h: Harness, pushes: Pushes, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    assert runner.invoke(app, ["run", "daily"]).exit_code == 0
    assert pushes.calls == []


def test_a_refused_push_is_a_warning_the_run_still_exits_zero_and_the_chain_goes_on(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The report is built either way (ADR 0030): a 403 from the push service ends the run with
    a warning (DEGRADED in the log, an alert on the ops topic), not a failure."""
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", daily_with_a_report(h))
    refused = NotifyOutcome(
        devices=1, problems=("Report built, but the push service refused the push (HTTP 403).",)
    )
    monkeypatch.setattr(_runs, "notify_report_ready", Pushes(h, refused))
    alerts: list[Alert] = []

    class Recorder:
        def send(self, alert: Alert) -> None:
            alerts.append(alert)

    monkeypatch.setattr(
        cli_run, "events_from_settings",
        lambda _settings, kind, label=None: RunEvents(kind, Recorder(), label=label),
    )  # fmt: skip
    started: list[str] = []
    with_next_job(monkeypatch, started)
    result = runner.invoke(app, ["run", "daily", "--require-snapshot-today"])
    assert result.exit_code == 0, result.output
    assert h.beat.pings == ["start", "success"]  # a warning doesn't fail the watchdog's check
    assert h.logged[0].status is RunStatus.DEGRADED
    (warning,) = [a for a in alerts if a.title == "Daily run finished with warnings"]
    assert "the push service refused the push (HTTP 403)" in warning.message
    assert not any(a.title == "Daily run failed" for a in alerts)
    assert len(started) == 1  # the weekly overview still starts


def test_the_weekly_run_never_pushes(
    h: Harness, pushes: Pushes, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The app doesn't show the weekly overview, so nothing announces it (ADR 0056)."""
    snapshot_from(monkeypatch, tmp_path, today())

    def weekly(*_a: object, **_k: object) -> WeeklyResult:
        report = a_report(ReportKind.WEEKLY)
        return WeeklyResult(ingest=IngestReport(), leagues=[LeagueWeekly(league(), report=report)])

    monkeypatch.setattr(cli_run, "run_weekly", weekly)
    result = runner.invoke(app, ["run", "weekly", "--require-snapshot-today"])
    assert result.exit_code == 0, result.output
    assert h.logged[0].status is RunStatus.SUCCEEDED
    assert pushes.calls == []


def test_what_is_missing_in_the_app_is_a_warning_and_never_a_failure(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", daily_with_a_report(h))
    monkeypatch.setattr(_runs, "notify_report_ready", Pushes(h, NotifyOutcome()))

    def looked(*_a: object, **_k: object) -> AppCheck:
        assert h.open_transactions == 0  # the report is committed: this is what the app gets
        return AppCheck(leagues=1, players=9, no_photo=("Ada",))

    monkeypatch.setattr(_runs, "check_app", looked)
    result = runner.invoke(app, ["run", "daily"])
    assert result.exit_code == 0, result.output
    assert h.logged[0].status is RunStatus.DEGRADED
    assert "Ada" not in result.output


def test_the_push_settings_are_read_only_by_the_run_that_has_something_to_send(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A laptop run has no VAPID key and no devices: it must neither fail nor warn."""
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", daily_with_a_report(h))
    monkeypatch.delenv("FH_VAPID_PRIVATE_KEY", raising=False)
    quiet = NotifyOutcome(skipped="no devices have notifications on")
    monkeypatch.setattr(_runs, "notify_report_ready", Pushes(h, quiet))
    result = runner.invoke(app, ["run", "daily"])
    assert result.exit_code == 0, result.output
    assert h.logged[0].status is RunStatus.SUCCEEDED


@pytest.mark.parametrize("command", ["daily", "weekly"])
def test_a_run_is_logged_under_the_id_it_got_at_the_start_whether_it_finished_or_not(
    h: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: str
) -> None:
    """The run's model attempts carry the ID made at the start, and its cost is summed by that ID
    (ADR 0047), so the logged run must use the same one on every path."""
    made = UUID(int=47)
    monkeypatch.setattr(cli_run, "new_id", lambda: made)
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    monkeypatch.setattr(
        cli_run, "run_weekly", lambda *_a, **_k: WeeklyResult(ingest=IngestReport())
    )
    assert runner.invoke(app, ["run", command]).exit_code == 0
    no_snapshot_yet(monkeypatch, tmp_path)
    assert (
        runner.invoke(app, ["run", command, "--require-snapshot-today"]).exit_code == REPORTED_EXIT
    )
    assert [(r.id, r.status) for r in h.logged] == [
        (made, RunStatus.SUCCEEDED),
        (made, RunStatus.FAILED),
    ]


# --- Claude's switch (ADR 0052) ------------------------------------------------------------------


def ai_steps(monkeypatch: pytest.MonkeyPatch, step: AiStep | None = None) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def fake(_result: object, **kwargs: Any) -> AiStep:
        seen.append(kwargs)
        return step or AiStep()

    monkeypatch.setattr(cli_run, "add_ai_words", fake)
    monkeypatch.setattr(cli_run, "_rewrite_check", lambda *_a, **_k: ("", []))
    return seen


@pytest.mark.parametrize(
    ("args", "env", "asked"),
    [
        ([], None, False),  # by hand it's off, even with both keys in .env: it costs money
        (["--ai"], None, True),
        ([], "true", True),  # the cloud's daily job
        ([], "false", False),
        (["--no-ai"], "true", False),
        (["--ai", "--dry-run"], None, False),
        (["--dry-run"], "true", False),
    ],
)
def test_claude_is_asked_only_when_switched_on_and_never_on_a_dry_run(
    h: Harness, monkeypatch: pytest.MonkeyPatch, args: list[str], env: str | None, asked: bool
) -> None:
    monkeypatch.setenv("FH_ANTHROPIC_API_KEY", "sk-ant-not-real")
    if env is not None:
        monkeypatch.setenv("FH_DAILY_AI", env)
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    seen = ai_steps(monkeypatch)
    result = runner.invoke(app, ["run", "daily", *args])
    if "--dry-run" not in args:
        assert result.exit_code == 0, result.output
    assert len(seen) == int(asked)


def test_missing_words_warn_but_the_run_still_succeeds_under_the_same_id(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    step = AiStep(due=3, written=2, kept_engine=Counter({"the model call ended: refusal": 1}))
    seen = ai_steps(monkeypatch, step)
    result = runner.invoke(app, ["run", "daily", "--ai"])
    assert result.exit_code == 0, result.output  # the engine's report stands: nothing failed
    assert h.beat.pings == ["start", "success"]
    assert h.logged[0].status is RunStatus.DEGRADED
    assert h.logged[0].id == seen[0]["run_id"]  # so the run's cost is the sum of its attempts
    assert "Claude wrote 2 of 3 reports" in result.output


def test_a_rate_at_its_limit_is_the_first_warning_and_the_week_ends_the_detail(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended: list[tuple[str, list[str]]] = []
    asked: list[dict[str, Any]] = []
    monkeypatch.setattr(cli_run, "run_daily", clean_daily(h))
    seen = ai_steps(monkeypatch, AiStep(due=1, kept_engine=Counter({"why": 1})))

    def check(_url: str, _leagues: object, **kwargs: Any) -> tuple[str, list[str]]:
        asked.append(kwargs)
        return "The week.", ["the rate"]

    real = _runs.finish_run

    def finish(*args: Any, **kwargs: Any) -> RunStatus:
        ended.append((kwargs["detail"], kwargs["problems"]))
        return real(*args, **kwargs)

    monkeypatch.setattr(cli_run, "_rewrite_check", check)
    monkeypatch.setattr(cli_run, "finish_run", finish)
    assert runner.invoke(app, ["run", "daily", "--ai"]).exit_code == 0
    ((detail, problems),) = ended
    assert detail.endswith("The week.")
    assert problems[0] == "the rate"
    assert len(problems) == 2
    assert asked[0]["run_id"] == seen[0]["run_id"]


def test_a_rewrite_check_that_breaks_warns_without_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(_url: str) -> Any:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(cli_run, "transaction", broken)
    week, problems = cli_run._rewrite_check("url", [], run_id=UUID(int=1), today=today())
    assert week == ""
    assert problems == ["Claude's rewrite rate couldn't be checked (RuntimeError)"]


@pytest.mark.parametrize(
    ("elapsed", "allowed"),
    [(0, 600), (17 * 60, 600), (22 * 60, 300), (27 * 60, 0), (40 * 60, 0)],
)
def test_the_ai_step_always_leaves_time_to_finish_inside_the_jobs_limit(
    elapsed: float, allowed: float
) -> None:
    assert cli_run.ai_seconds(elapsed) == allowed


def test_ratball_is_last_of_all_and_never_costs_the_run(
    h: Harness, pushes: Pushes, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Nothing in a report uses its numbers, so the weekly run doesn't wait for it (ADR 0060)."""
    snapshot_from(monkeypatch, tmp_path, today())
    monkeypatch.setattr(cli_run, "run_daily", daily_with_a_report(h))
    started: list[str] = []
    with_next_job(monkeypatch, started)
    seen: list[tuple[int, int, int]] = []

    def save(*_a: object, **_k: object) -> None:
        seen.append((len(pushes.calls), len(h.logged), len(started)))

    monkeypatch.setattr(cli_run, "_save_ratball", save)
    assert runner.invoke(app, ["run", "daily", "--dry-run"]).exit_code == 0
    assert seen == []
    logged = len(h.logged)
    assert runner.invoke(app, ["run", "daily"]).exit_code == 0
    assert seen == [(1, logged + 1, 1)]
    # A chain that breaks still leaves the day's projections saved.
    with_next_job(monkeypatch, [], fails=True)
    assert runner.invoke(app, ["run", "daily"]).exit_code == REPORTED_EXIT
    assert len(seen) == 2


@pytest.mark.parametrize(
    ("found", "titles"),
    [
        (RatballResult(), []),
        (RatballResult(signed_in=True, due=4, saved=4), ["RatBall save succeeded"]),
        (RatballResult(signed_in=True, due=4, saved=1), ["RatBall save finished with warnings"]),
        (
            RatballResult(failure=FailureKind.DATABASE),
            ["RatBall save finished with warnings"],
        ),
    ],
)
def test_ratball_has_its_own_notification(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, found: RatballResult, titles: list[str]
) -> None:
    alerts: list[Alert] = []

    class Recorder:
        def send(self, alert: Alert) -> None:
            alerts.append(alert)

    @contextmanager
    def nothing(*_a: object) -> Iterator[None]:
        yield None

    monkeypatch.setattr(cli_run, "transaction", nothing)
    monkeypatch.setattr(cli_run, "make_client", nothing)
    monkeypatch.setattr("fantasy_helper.cli.run.users.get_owner", lambda _session: OWNER)
    monkeypatch.setattr(cli_run, "save_projections", lambda *_a, **_k: found)
    monkeypatch.setattr(
        cli_run, "events_from_settings",
        lambda _settings, kind, label=None: RunEvents(kind, Recorder(), label=label),
    )  # fmt: skip
    cli_run._save_ratball(Settings(), "url", b"", LocalRawStore(tmp_path), elapsed=0)
    assert [a.title for a in alerts] == titles
