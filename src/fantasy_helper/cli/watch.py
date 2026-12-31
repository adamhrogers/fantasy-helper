"""`fh watch`: the check that runs every 15 minutes during the day (ADR 0072)."""

import typer

from fantasy_helper.adapters import cloud_run
from fantasy_helper.adapters._http import make_client
from fantasy_helper.cli._common import fail, open_raw_store, require_db_and_key, transaction
from fantasy_helper.config import Settings, get_settings
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.ports import SystemClock
from fantasy_helper.observability.healthchecks import heartbeat_from_settings
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline import live_check
from fantasy_helper.pipeline.watch import evening_snapshot_due, lineups_can_change, save_lineups
from fantasy_helper.storage.raw_store import RawStore
from fantasy_helper.storage.repositories import database, leagues, nba, users

log = get_logger(__name__)


def watch() -> None:
    """Save each Sleeper league's lineups as they are now, work out a league's numbers again when
    something changed, and start the evening snapshot when it's due. The scheduler runs this every
    15 minutes from 10 AM to 11 PM Eastern.

    It never messages the phone itself: at 52 runs a day one bad minute at Sleeper would be a
    stream of alerts, and the next check makes up for it. Only a clean check pings the watchdog,
    which alerts after about 45 minutes without one."""
    settings = get_settings()
    store = open_raw_store(settings)
    # Separate jobs: none may stop another. What can't be made up later goes first.
    parts = (_start_evening_snapshot, _save_lineups, _update_numbers)
    failed = 0
    for part in parts:
        try:
            failed += not part(settings, store)
        except Exception as exc:
            log.exception("watch_part_failed", part=part.__name__, error=type(exc).__name__)
            failed += 1
    if failed:
        raise typer.Exit(code=1)
    heartbeat_from_settings(settings, "watch").success()


def _start_evening_snapshot(settings: Settings, store: RawStore) -> bool:
    if settings.next_job is None or not evening_snapshot_due(store, SystemClock().now()):
        return True
    try:
        cloud_run.start_job(settings.next_job)
    except cloud_run.CloudRunError as exc:
        # The next check tries again. The snapshot's own watchdog alerts at 17:46 if none works.
        typer.echo(f"✗ couldn't start the evening snapshot: {exc.kind}", err=True)
        return False
    typer.echo("✓ evening snapshot started")
    return True


def _save_lineups(settings: Settings, store: RawStore) -> bool:
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set (see .env.example)")
    now = SystemClock().now()
    today = now.astimezone(NBA_TIMEZONE).date()
    with transaction(settings.database_url.get_secret_value()) as session:
        owner = users.get_owner(session)
        mine = leagues.list_for_user(session, owner.id) if owner else []
        due = [
            league for league in mine
            if lineups_can_change(
                [g[1] for g in nba.games_between(session, league.season, today, today)], now
            )
        ]  # fmt: skip
    if not due:
        typer.echo("✓ no game left today: nothing to save")
        return True
    with make_client(timeout=20.0) as client:
        saved, problems = save_lineups(client, store, due, now)
    typer.echo(f"{'✗' if problems else '✓'} lineups saved for {saved} Sleeper leagues")
    for problem in problems:
        typer.echo(f"✗ a league's lineups weren't saved: {problem}", err=True)
    return not problems


def _update_numbers(settings: Settings, store: RawStore) -> bool:
    """Work out again the leagues where something changed since the morning (ADR 0073)."""
    url, key = require_db_and_key(settings)
    now = SystemClock().now()
    with transaction(url) as session:
        owner = users.get_owner(session)
        due = None if owner is None else live_check.leagues_due(session, owner, key, now)
    if due is None or not due.leagues:
        typer.echo("✓ no report from today with games left: no numbers to update")
        return True
    with make_client(timeout=20.0) as client:
        asked = live_check.ask(client, store, due, now)
        with transaction(url) as session:
            if not database.try_lock_pipeline(session):
                typer.echo("✓ another run is working on the numbers: the next check looks again")
                return True
            # Asking can take minutes, and a call must be logged before a game starts (ADR 0005).
            now = SystemClock().now()
            checked = live_check.apply(session, client, store, due, asked, now)
        live_check.remember_seen(store, checked, now)  # only once it's committed
    typer.echo(
        f"{'✗' if checked.problems else '✓'} numbers updated in {checked.updated} of "
        f"{len(due.leagues)} leagues; {checked.status_changes} status changes at ESPN; "
        f"{checked.unmatched} players on the NBA's report match nobody we know"
    )
    if checked.held:
        typer.echo(f"  {checked.held} left as they were: their data fails the morning's check")
    for problem in checked.problems:
        typer.echo(f"✗ {problem}", err=True)
    return not checked.problems
