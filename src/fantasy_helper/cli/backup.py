"""`fh backup`: copies of what the pipeline can't rebuild, kept outside Supabase (ADR 0031)."""

from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import pool

from fantasy_helper import __version__
from fantasy_helper.cli._common import REPORTED_EXIT, alert_crash, fail, watched
from fantasy_helper.config import Settings, get_settings
from fantasy_helper.domain.ports import SystemClock
from fantasy_helper.domain.runs import RunKind
from fantasy_helper.observability.events import events_from_settings
from fantasy_helper.observability.healthchecks import heartbeat_from_settings
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.storage import migrate as migrations
from fantasy_helper.storage.backup import (
    BackupError,
    BackupStore,
    LocalBackupStore,
    backup_store_from_settings,
    compare_database,
    create_backup,
    guard_database,
    latest_prefix,
    read_manifest,
    restore_backup,
    verify_backup,
)
from fantasy_helper.storage.db import make_engine
from fantasy_helper.storage.raw_store import RawStoreError

log = get_logger(__name__)

app = typer.Typer(help="Backups of what can't be rebuilt.", no_args_is_help=True)

FROM = Annotated[
    Path | None,
    typer.Option("--from", help="A folder holding backups, instead of the backup bucket."),
]
WHICH = Annotated[
    str | None,
    typer.Option(
        "--backup", help="A backup's folder, like 2026-11-23/091700Z. Default: the newest."
    ),
]


def _open(settings: Settings, folder: Path | None) -> BackupStore:
    try:
        return LocalBackupStore(folder) if folder else backup_store_from_settings(settings)
    except BackupError as exc:
        raise fail(str(exc)) from exc


def _pick(store: BackupStore, which: str | None) -> str:
    try:
        prefix = which or latest_prefix(store)
    except RawStoreError as exc:
        raise fail(str(exc)) from exc
    if prefix is None:
        raise fail("no finished backup found")
    return prefix


@app.command("run")
def run(
    to: Annotated[
        Path | None, typer.Option("--to", help="A folder to write into, instead of the bucket.")
    ] = None,
) -> None:
    """Back up every table that can't be rebuilt, then read the copy back and check it. The
    Cloud Run `backup` job runs this every morning. Nothing in the store is ever overwritten."""
    settings = get_settings()
    label = "Backup"
    with watched(heartbeat_from_settings(settings, "backup")):
        events = events_from_settings(settings, RunKind.BACKUP, label=label)
        try:
            store = LocalBackupStore(to) if to else backup_store_from_settings(settings)
        except BackupError as exc:
            typer.echo(f"✗ {exc}", err=True)
            what = "a backup store that isn't set up"
            raise alert_crash(settings, RunKind.BACKUP, label, what) from exc
        if settings.database_url is None:
            typer.echo("✗ DATABASE_URL is not set", err=True)
            raise alert_crash(settings, RunKind.BACKUP, label, "a missing database setting")
        events.started()
        engine = make_engine(settings.database_url.get_secret_value(), poolclass=pool.NullPool)
        try:
            prefix, manifest = create_backup(
                engine, store, now=SystemClock().now(), app_version=__version__
            )
            _, problems = verify_backup(store, prefix)
        except (BackupError, RawStoreError) as exc:
            typer.echo(f"✗ {exc}", err=True)
            events.failed(
                f"The backup didn't finish: {exc}. Yesterday's copy is still there.",
                title="Backup failed",
                urgent=True,
            )
            raise typer.Exit(code=REPORTED_EXIT) from exc
        except Exception as exc:
            log.exception("backup_crashed", error=type(exc).__name__)
            what = f"an unexpected {type(exc).__name__}"
            raise alert_crash(settings, RunKind.BACKUP, label, what) from exc
        finally:
            engine.dispose()
        summary = (
            f"{len(manifest.tables)} tables, {manifest.total_rows} rows, "
            f"{manifest.total_bytes / 1024:.0f} KB"
        )
        typer.echo(f"✓ {summary} -> {prefix} (revision {manifest.revision})")
        if problems:
            for problem in problems:
                typer.echo(f"✗ {problem}", err=True)
            events.failed(
                "The backup was written but reading it back found problems: "
                + "; ".join(problems[:5]),
                title="Backup failed its check",
                urgent=True,
            )
            raise typer.Exit(code=REPORTED_EXIT)
        events.succeeded(f"{summary}, read back and checked.")


@app.command("verify")
def verify(source: FROM = None, backup: WHICH = None) -> None:
    """Read a backup back and check every file against its manifest."""
    store = _open(get_settings(), source)
    prefix = _pick(store, backup)
    try:
        manifest, problems = verify_backup(store, prefix)
    except (BackupError, RawStoreError) as exc:
        raise fail(str(exc)) from exc
    taken = f"{manifest.created_at:%Y-%m-%d %H:%M} UTC"
    typer.echo(f"{prefix}: revision {manifest.revision}, taken {taken}")
    for table in manifest.tables:
        typer.echo(f"  {table.name:<26}{table.rows:>8} rows")
    if problems:
        for problem in problems:
            typer.echo(f"✗ {problem}", err=True)
        raise typer.Exit(code=1)
    typer.echo("✓ every file is there and matches its checksum")


@app.command("restore")
def restore(
    source: FROM = None,
    backup: WHICH = None,
    migrate: Annotated[
        bool,
        typer.Option(
            "--migrate", help="First bring a brand-new database to the backup's revision."
        ),
    ] = False,
    confirm_database: Annotated[
        str | None,
        typer.Option(help="Restore into a database that isn't scratch or test: type its name."),
    ] = None,
) -> None:
    """Load a backup into DATABASE_URL, which must be empty. Refuses any database that isn't
    plainly a scratch one unless you type its name. Checks everything before it commits."""
    settings = get_settings()
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set: it is the database to restore INTO")
    url = settings.database_url.get_secret_value()
    store = _open(settings, source)
    prefix = _pick(store, backup)
    engine = make_engine(url, poolclass=pool.NullPool)
    try:
        guard_database(engine, confirm_database)
        manifest = read_manifest(store, prefix)
        if migrate:
            if migrations.current_revision(engine) is not None:
                raise BackupError("--migrate is only for a brand-new database with no tables yet")
            migrations.upgrade(url, manifest.revision)
        manifest = restore_backup(engine, store, prefix, confirm_database=confirm_database)
        problems = compare_database(engine, manifest)
    except (BackupError, RawStoreError) as exc:
        raise fail(str(exc)) from exc
    finally:
        engine.dispose()
    for table in manifest.tables:
        typer.echo(f"  {table.name:<26}{table.rows:>8} rows")
    if problems:
        for problem in problems:
            typer.echo(f"✗ {problem}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"✓ restored {prefix}: counts and contents match the manifest")
    typer.echo("Next: `fh migrate` if the code has moved on, then `fh ingest` for the rest.")
