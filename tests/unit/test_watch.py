"""The 15-minute check (ADR 0072): which save speaks for a game, when the evening snapshot is
started, and what the watchdog hears."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from zoneinfo import ZoneInfo

import httpx
import pytest
from typer.testing import CliRunner

from fantasy_helper.adapters import _http, cloud_run
from fantasy_helper.cli import watch as cli_watch
from fantasy_helper.cli.main import app
from fantasy_helper.config import get_settings
from fantasy_helper.domain._base import new_id
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.users import User
from fantasy_helper.pipeline import live_check
from fantasy_helper.pipeline.tip_lineups import save_at_tip, saves_on
from fantasy_helper.pipeline.watch import evening_snapshot_due, lineups_can_change, save_lineups
from fantasy_helper.storage import crypto
from fantasy_helper.storage.raw_store import LocalRawStore
from fantasy_helper.storage.repositories import database, leagues, nba, users

EASTERN = ZoneInfo("America/New_York")
EVENING = (("espn", "season"), ("espn", "players_projections"), ("sleeper", "projections_week"))
runner = CliRunner()


def et(hour: int, minute: int = 0, day: int = 5) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=EASTERN).astimezone(UTC)


def league(platform: Platform = Platform.SLEEPER) -> League:
    return League(user_id=new_id(), platform=platform, external_id="333", season=2027, name="L")


def put(store: LocalRawStore, at: datetime, source: str, dataset: str) -> None:
    store.put(source=source, dataset=dataset, fetched_at=at, body=b"[]", meta={})


# ------------------------------------------------------------------------- which save counts


def picked(tip: datetime, *saves: datetime) -> datetime | None:
    found = save_at_tip([(at, "key") for at in saves], tip)
    return found[0] if found else None


def test_the_first_save_after_the_start_shows_who_started() -> None:
    # A starter benched after his game (6:46 PM's save is before it, 10:01's after) still started.
    assert picked(et(19), et(18, 46), et(19, 1), et(19, 16), et(22, 1)) == et(19, 1)
    assert picked(et(19, 1), et(18, 46), et(19, 1)) == et(19, 1)  # on the minute


def test_with_no_save_near_the_start_the_last_one_before_it_stands_in() -> None:
    # 7:31 is too late: his game is under way or over, and he may have been moved since.
    assert picked(et(19), et(6, 17), et(18, 16), et(19, 31)) == et(18, 16)
    assert picked(et(19), et(19, 31)) is None


def test_a_days_saves_end_before_the_next_mornings_ingest(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    times = (et(23, 59, day=4), et(6, 17), et(22, 46), et(1, day=6), et(6, 17, day=6))
    for at in times:
        put(store, at, "sleeper", "leagues/333/rosters")
    # 10:46 PM Eastern is already the 6th in UTC, where the store files it.
    assert [at for at, _ in saves_on(store, league(), et(12).date())] == list(times[1:4])


def test_lineups_are_saved_until_half_an_hour_after_the_last_start() -> None:
    tips = [et(19), et(22, 30)]
    assert lineups_can_change(tips, et(10, 1))
    assert lineups_can_change(tips, et(22, 46))
    assert not lineups_can_change([et(13)], et(13, 31))
    assert not lineups_can_change([], et(12))


# ------------------------------------------------------------------------- evening snapshot


def test_the_evening_snapshot_is_due_from_515_until_all_of_it_is_saved(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    put(store, et(6, 17), "espn", "players_projections")  # the morning's doesn't count
    assert not evening_snapshot_due(store, et(17, 1))
    assert evening_snapshot_due(store, et(17, 16))
    assert evening_snapshot_due(store, et(17, 31))  # the 5:16 check failed: this one makes up
    assert evening_snapshot_due(store, et(18, 46))
    assert not evening_snapshot_due(store, et(19, 1))  # games have started
    # A run cut short after one file is started again: the missing ones can't be made up later.
    put(store, et(17, 18), "sleeper", "projections_week")
    assert evening_snapshot_due(store, et(17, 31))
    put(store, et(17, 32), "espn", "players_projections")
    put(store, et(17, 32), "espn", "season")
    assert not evening_snapshot_due(store, et(17, 31))


def test_the_evening_snapshot_is_found_in_summer_time_too(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    april = datetime(2027, 4, 5, 17, 16, tzinfo=EASTERN).astimezone(UTC)
    assert evening_snapshot_due(store, april)
    for source, dataset in EVENING:
        put(store, april + timedelta(minutes=1), source, dataset)
    assert not evening_snapshot_due(store, april + timedelta(minutes=15))


# ------------------------------------------------------------------------------ saving


def test_lineups_are_asked_for_fresh_and_saved_as_they_came(tmp_path: Path) -> None:
    asked: list[httpx.URL] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        return httpx.Response(200, json=[{"roster_id": 1, "players": ["1"], "starters": ["1"]}])

    store = LocalRawStore(tmp_path)
    client = _http.make_client(transport=httpx.MockTransport(answer))
    now = et(19, 1)
    assert save_lineups(client, store, [league(), league(Platform.ESPN)], now) == (1, [])
    (url,) = asked  # ESPN shows any past day's lineup, so it isn't asked
    # Sleeper keeps a copy for minutes: a question nobody asked before gets the lineup as it is.
    assert url.params["asked_at"] == str(int(now.timestamp()))
    ((_, key),) = saves_on(store, league(), datetime.now(EASTERN).date())
    assert json.loads(store.get(key))[0]["starters"] == ["1"]


@pytest.mark.parametrize("answer", [[], {"error": "busy"}])
def test_an_answer_without_teams_is_a_problem_and_never_saved(
    answer: object, tmp_path: Path
) -> None:
    store = LocalRawStore(tmp_path)
    client = _http.make_client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=answer))
    )
    saved, problems = save_lineups(client, store, [league()], et(19, 1))
    assert (saved, len(problems)) == (0, 1)
    assert store.keys("sleeper", "leagues/333/rosters") == []


# ------------------------------------------------------------------------------ the command


class Beat:
    def __init__(self) -> None:
        self.pings: list[str] = []

    def success(self, detail: str = "") -> None:
        self.pings.append("success")


@pytest.fixture
def beat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Beat]:
    beat = Beat()
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@localhost/none")
    monkeypatch.setenv("FH_NEXT_JOB", "projects/fantasy-1/locations/us-east4/jobs/snapshot-evening")
    get_settings.cache_clear()

    @contextmanager
    def nothing(_url: str) -> Iterator[None]:
        yield None

    monkeypatch.setattr(cli_watch, "transaction", nothing)
    monkeypatch.setattr(cli_watch, "open_raw_store", lambda _s: LocalRawStore(tmp_path))
    monkeypatch.setattr(cli_watch, "heartbeat_from_settings", lambda _s, _slug: beat)
    monkeypatch.setattr(users, "get_owner", lambda _s: SimpleNamespace(id=new_id()))
    monkeypatch.setattr(leagues, "list_for_user", lambda _s, _u: [league()])
    monkeypatch.setattr(
        nba, "games_between", lambda *_a: [(new_id(), et(19), et(19).date(), "A", "B")]
    )
    monkeypatch.setattr(cli_watch, "save_lineups", lambda _c, _s, due, _n: (len(due), []))
    monkeypatch.setattr(cloud_run, "start_job", lambda _r: None)
    monkeypatch.setenv("FH_ENCRYPTION_KEY", crypto.generate_key())
    no_reports = live_check.Due(cast(User, None), (), None)
    monkeypatch.setattr(live_check, "leagues_due", lambda *_a: no_reports)
    yield beat
    get_settings.cache_clear()


def at(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    monkeypatch.setattr(cli_watch, "SystemClock", lambda: SimpleNamespace(now=lambda: now))


def test_a_clean_check_saves_and_pings_once(beat: Beat, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []
    monkeypatch.setattr(cloud_run, "start_job", started.append)
    at(monkeypatch, et(17, 1))
    result = runner.invoke(app, ["watch"])
    assert result.exit_code == 0, result.output
    assert "lineups saved for 1 Sleeper league" in result.output
    assert (beat.pings, started) == (["success"], [])
    at(monkeypatch, et(17, 16))
    assert runner.invoke(app, ["watch"]).exit_code == 0
    assert started == ["projects/fantasy-1/locations/us-east4/jobs/snapshot-evening"]


def test_nothing_is_saved_once_the_days_games_have_started(
    beat: Beat, monkeypatch: pytest.MonkeyPatch
) -> None:
    at(monkeypatch, et(22, 1))
    result = runner.invoke(app, ["watch"])
    assert "nothing to save" in result.output
    assert beat.pings == ["success"]


def test_neither_part_stops_the_other_and_a_failed_check_doesnt_ping(
    beat: Beat, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(_resource: str) -> None:
        raise cloud_run.CloudRunError("HTTP 403")

    monkeypatch.setattr(cloud_run, "start_job", refused)
    at(monkeypatch, et(17, 16))
    result = runner.invoke(app, ["watch"])
    assert result.exit_code == 1
    assert "couldn't start the evening snapshot: HTTP 403" in result.output
    assert "lineups saved for 1" in result.output  # still saved
    assert beat.pings == []

    started: list[str] = []
    monkeypatch.setattr(cloud_run, "start_job", started.append)

    def down(*_a: object) -> None:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(cli_watch, "save_lineups", down)
    assert runner.invoke(app, ["watch"]).exit_code == 1
    assert len(started) == 1  # the snapshot still started
    assert beat.pings == []


def updating(monkeypatch: pytest.MonkeyPatch, checked: live_check.Checked) -> None:
    """One league to check, and what checking it found."""
    due = live_check.Due(cast(User, None), (league(),), None)
    asked = cast(live_check.Asked, None)
    monkeypatch.setattr(live_check, "leagues_due", lambda *_a: due)
    monkeypatch.setattr(live_check, "ask", lambda *_a: asked)
    monkeypatch.setattr(live_check, "apply", lambda *_a: checked)
    monkeypatch.setattr(live_check, "remember_seen", lambda *_a: None)
    monkeypatch.setattr(database, "try_lock_pipeline", lambda _s: True)


def test_updated_leagues_are_counted_and_what_was_left_out_is_said(
    beat: Beat, monkeypatch: pytest.MonkeyPatch
) -> None:
    updating(monkeypatch, live_check.Checked(updated=1, unmatched=4, status_changes=2, held=1))
    at(monkeypatch, et(16, 1))
    result = runner.invoke(app, ["watch"])
    assert result.exit_code == 0, result.output
    assert "numbers updated in 1 of 1 leagues; 2 status changes" in result.output
    assert "4 players on the NBA's report match nobody" in result.output
    assert "1 left as they were" in result.output
    assert beat.pings == ["success"]


def test_a_problem_with_the_numbers_keeps_the_watchdog_quiet_but_the_lineups_saved(
    beat: Beat, monkeypatch: pytest.MonkeyPatch
) -> None:
    updating(monkeypatch, live_check.Checked(problems=["ESPN rosters: refused"]))
    at(monkeypatch, et(16, 1))
    result = runner.invoke(app, ["watch"])
    assert result.exit_code == 1
    assert "lineups saved for 1" in result.output
    assert "ESPN rosters: refused" in result.output
    assert beat.pings == []


def test_numbers_are_left_to_a_run_that_is_already_going(
    beat: Beat, monkeypatch: pytest.MonkeyPatch
) -> None:
    updating(monkeypatch, live_check.Checked(problems=["never reached"]))
    monkeypatch.setattr(database, "try_lock_pipeline", lambda _s: False)
    at(monkeypatch, et(16, 1))
    result = runner.invoke(app, ["watch"])
    assert result.exit_code == 0, result.output
    assert "the next check looks again" in result.output
    assert beat.pings == ["success"]
