"""Backups of everything the pipeline can't rebuild, kept outside Supabase (ADR 0031).

Supabase's free plan keeps no backups, so a lost project would take the registry (every call, the
season's evidence), the user's locks and the league logins with it. A backup is one folder in a
separate, locked R2 bucket:

    <YYYY-MM-DD>/<HHMMSS>Z/<table>.jsonl.gz   one gzipped JSON-lines file per table
    <YYYY-MM-DD>/<HHMMSS>Z/manifest.json      written last: row counts, checksums, the revision

Every table is read inside one REPEATABLE READ transaction, so the files agree with each other
even while a run is writing. The credentials table is copied as the ciphertext it already is; the
backup never holds, or needs, the key that opens it.

Every table is classified here as backed up or rebuildable, and a test fails on one that is
neither (tests/unit/test_backup.py). A restore loads only into an empty database at the backup's
revision, checks every file's checksum first, and re-reads what it wrote before it commits.
"""

import base64
import gzip
import hashlib
import io
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from alembic.runtime.migration import MigrationContext
from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Connection,
    Date,
    DateTime,
    Engine,
    Float,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Table,
    Text,
    Uuid,
    insert,
    select,
)

from fantasy_helper.config import Settings
from fantasy_helper.domain.backups import FORMAT_VERSION, BackupManifest, BackupTable
from fantasy_helper.storage.r2_store import (
    R2RawStore,
    StoredObject,
    make_r2_client,
    md5_hex,
)
from fantasy_helper.storage.raw_store import RawStoreError, RawStoreUnavailableError
from fantasy_helper.storage.tables import Base

MANIFEST = "manifest.json"
_MANIFEST_NAME = re.compile(rf"\d{{4}}-\d{{2}}-\d{{2}}/\d{{6}}Z/{re.escape(MANIFEST)}")
BATCH = 500
# A restore into a database that is not plainly a scratch one needs its name typed back.
SCRATCH_WORDS = ("scratch", "test")


class BackupError(Exception):
    """A backup that can't be made, read or restored. Messages never hold a credential or data."""


# ----------------------------------------------------------------------- what is backed up

# Everything the pipeline can't rebuild from the raw store, plus whatever those rows point at.
# The second part is why the player and game tables are here: ids are random, made when a player
# or game is first seen, and the registry, the fact sheets and the locks all refer to them by id.
# A rebuilt `players` table would hand out new ids and orphan every call. `projection_snapshots`
# is here for the same reason: calls and fact sheets name the snapshots they used by id
# (`projection_snapshot_ids`), and a call is graded against those. Its bulk rows are not: ingest
# reloads them under the restored ids. When unsure about a table, back it up: a small table costs
# nothing.
BACKED_UP: frozenset[str] = frozenset(
    {
        "users",
        "leagues",
        "platform_credentials",
        "league_settings_versions",
        "players",
        "player_external_ids",
        "nba_games",
        "projection_snapshots",
        "recommendations",
        "game_locks",
        "fact_sheets",
        "reports",
        "push_subscriptions",
        "runs",
        "brain_attempts",
        "takes",
        "standings",
        "team_forecasts",
        "chat_turns",
    }
)

# Backed-up tables that a later migration added, with that migration's revision. A backup taken
# before it has no file for the table and a database restored at that revision has no such
# table, so both are left out for it: an older backup still verifies and restores.
ADDED_AT: dict[str, str] = {
    "brain_attempts": "0010",
    "takes": "0013",
    "standings": "0018",
    "team_forecasts": "0019",
    "chat_turns": "0020",
}

# The same for a column a later migration added to a backed-up table that already existed. (An
# older one, `reports.notified_at`, came before the first backup.)
COLUMNS_ADDED_AT: dict[tuple[str, str], str] = {
    ("reports", "screen"): "0011",
    ("brain_attempts", "rules_version"): "0012",
    ("brain_attempts", "rejections"): "0012",
    ("takes", "season"): "0015",
    ("reports", "saved_week"): "0016",
}

# Every other table, and how it comes back (all of it from the raw store, by `fh ingest`, or the
# next weekly run). A table that is neither here nor above fails the classification test.
REBUILDABLE: dict[str, str] = {
    "teams": "fh ingest, from the raw league payloads",
    "roster_entries": "fh ingest, from the raw league payloads",
    "matchups": "fh ingest, from the raw league payloads",
    "transactions": "fh ingest, from the raw league payloads",
    "projection_rows": "fh ingest, from the raw projection payloads, under the backed-up snapshots",
    "injury_observations": "fh ingest, from the raw projection payloads",
    "player_game_stats": "fh ingest, from the raw box scores",
    "player_news": "the next daily run, from the raw news answers",
    "raw_loads": "fh ingest (it records what it loads)",
    "league_player_values": "the next weekly run (a cache of what the engine computes)",
}


def backed_up_at(revision: str | None = None) -> frozenset[str]:
    """The backed-up tables a database at `revision` has (all of them when it's None)."""
    if revision is None:
        return BACKED_UP
    return frozenset(
        name for name in BACKED_UP if name not in ADDED_AT or int(ADDED_AT[name]) <= int(revision)
    )


def backed_up_tables(revision: str | None = None) -> list[Table]:
    """The backed-up tables (at `revision`, see `backed_up_at`), parents before the tables that
    point at them."""
    names = backed_up_at(revision)
    return [t for t in Base.metadata.sorted_tables if t.name in names]


def backed_up_columns(table: Table, revision: str | None = None) -> list[Column[Any]]:
    """The columns of a backed-up table that a database at `revision` has."""
    return [
        c for c in table.columns
        if revision is None
        or int(COLUMNS_ADDED_AT.get((table.name, c.name), "0")) <= int(revision)
    ]  # fmt: skip


# --------------------------------------------------------------------------- column codecs

_Codec = tuple[Callable[[Any], Any], Callable[[Any], Any]]


def _utc(value: datetime) -> str:
    if value.tzinfo is None:
        raise BackupError("a timestamp without a time zone")
    return value.astimezone(UTC).isoformat()


def codec_for(table: str, column: Any) -> _Codec:
    """(encode, decode) for a column, by its type. Both directions are typed: a value comes back
    as the Python type the column holds, so a restore is lossless. An unknown type raises, so a
    column nobody thought about fails the tests, not a night's backup."""
    kind = column.type
    if isinstance(kind, Uuid):
        return str, UUID
    if isinstance(kind, DateTime):
        return _utc, datetime.fromisoformat
    if isinstance(kind, Date):
        return (lambda v: v.isoformat()), date.fromisoformat
    if isinstance(kind, LargeBinary):
        return (lambda v: base64.b64encode(bytes(v)).decode("ascii")), base64.b64decode
    if isinstance(kind, JSON):
        return (lambda v: v), (lambda v: v)
    if isinstance(kind, Float):  # REAL is a Float; Float is a Numeric, so this comes first
        return float, float
    if isinstance(kind, Numeric):
        return str, Decimal
    if isinstance(kind, Text | String | Integer | Boolean):
        return (lambda v: v), (lambda v: v)
    raise BackupError(f"{table}.{column.name}: no codec for {type(kind).__name__}")


def _codecs(table: Table, revision: str | None = None) -> dict[str, _Codec]:
    return {c.name: codec_for(table.name, c) for c in backed_up_columns(table, revision)}


def _line(table_codecs: dict[str, _Codec], row: Any) -> bytes:
    record = {
        name: None if row[name] is None else encode(row[name])
        for name, (encode, _) in table_codecs.items()
    }
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _record(table_codecs: dict[str, _Codec], line: bytes) -> dict[str, Any]:
    raw = json.loads(line)
    return {
        name: None if raw[name] is None else decode(raw[name])
        for name, (_, decode) in table_codecs.items()
    }


# ----------------------------------------------------------------------------------- stores


class BackupStore(Protocol):
    """Where backups go: the locked R2 bucket, or a folder. Nothing here deletes or replaces."""

    def create(self, name: str, data: bytes, *, content_type: str) -> None: ...

    def read(self, name: str) -> bytes: ...

    def objects(self, prefix: str = "") -> Iterator[StoredObject]: ...


class LocalBackupStore:
    """A folder, for tests and for a backup kept on this machine (`fh backup run --to`)."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def create(self, name: str, data: bytes, *, content_type: str) -> None:
        path = self._root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as handle:
                handle.write(data)
        except FileExistsError as exc:
            raise BackupError(f"refusing to overwrite {name}") from exc

    def read(self, name: str) -> bytes:
        try:
            return (self._root / name).read_bytes()
        except FileNotFoundError as exc:
            raise BackupError(f"no backup file {name}") from exc

    def objects(self, prefix: str = "") -> Iterator[StoredObject]:
        for path in sorted(self._root.rglob("*")):
            name = path.relative_to(self._root).as_posix()
            if path.is_file() and name.startswith(prefix):
                data = path.read_bytes()
                yield StoredObject(name=name, etag=md5_hex(data), size=len(data))


def backup_missing_settings(settings: Settings) -> list[str]:
    return [
        name
        for name, value in (
            ("FH_R2_ENDPOINT", settings.r2_endpoint),
            ("FH_BACKUP_R2_ACCESS_KEY_ID", settings.backup_r2_access_key_id),
            ("FH_BACKUP_R2_SECRET_ACCESS_KEY", settings.backup_r2_secret_access_key),
        )
        if value is None
    ]


def backup_store_from_settings(settings: Settings) -> BackupStore:
    """The backup bucket, with the backup token (its own key, not the raw bucket's)."""
    missing = backup_missing_settings(settings)
    if missing:
        raise BackupError(f"the backup store needs {', '.join(missing)} (see .env.example)")
    if settings.backup_bucket == settings.r2_bucket:
        raise BackupError(
            "FH_BACKUP_BUCKET is the raw bucket: backups belong in their own locked bucket"
        )
    endpoint, key_id, secret = (
        settings.r2_endpoint,
        settings.backup_r2_access_key_id,
        settings.backup_r2_secret_access_key,
    )
    if endpoint is None or key_id is None or secret is None:  # unreachable: checked above
        raise BackupError("the backup store's settings are incomplete")
    client = make_r2_client(
        endpoint.get_secret_value(), key_id.get_secret_value(), secret.get_secret_value()
    )
    return R2RawStore(client, settings.backup_bucket)


# ----------------------------------------------------------------------------------- export


def backup_prefix(at: datetime) -> str:
    utc = at.astimezone(UTC)
    return f"{utc:%Y-%m-%d}/{utc:%H%M%S}Z"


@dataclass(frozen=True)
class _Dump:
    table: str
    stored: bytes  # the gzipped JSON lines
    rows: int
    content_sha256: str


def _dump_table(connection: Connection, table: Table, revision: str) -> _Dump:
    codecs = _codecs(table, revision)
    digest = hashlib.sha256()
    buffer = io.BytesIO()
    rows = 0
    columns = backed_up_columns(table, revision)
    result = connection.execute(select(*columns).order_by(*table.primary_key.columns))
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as packed:
        for row in result.mappings():
            line = _line(codecs, row)
            digest.update(line)
            packed.write(line)
            rows += 1
    return _Dump(table.name, buffer.getvalue(), rows, digest.hexdigest())


def _revision(connection: Connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


def create_backup(
    engine: Engine, store: BackupStore, *, now: datetime, app_version: str
) -> tuple[str, BackupManifest]:
    """Read every backed-up table in one consistent snapshot, then write the files and, last, the
    manifest. Returns the backup's folder and its manifest. Nothing is ever overwritten."""
    prefix = backup_prefix(now)
    with engine.connect() as connection:
        connection = connection.execution_options(
            isolation_level="REPEATABLE READ", postgresql_readonly=True
        )
        with connection.begin():
            revision = _revision(connection)
            if revision is None:
                raise BackupError("the database has no migration revision: nothing to back up")
            dumps = [
                _dump_table(connection, table, revision) for table in backed_up_tables(revision)
            ]
    entries = []
    for dump in dumps:
        name = f"{prefix}/{dump.table}.jsonl.gz"
        store.create(name, dump.stored, content_type="application/gzip")
        entries.append(
            BackupTable(
                name=dump.table,
                file=name.removeprefix(f"{prefix}/"),
                rows=dump.rows,
                stored_bytes=len(dump.stored),
                sha256=hashlib.sha256(dump.stored).hexdigest(),
                content_sha256=dump.content_sha256,
            )
        )
    manifest = BackupManifest(
        format_version=FORMAT_VERSION,
        created_at=now,
        app_version=app_version,
        revision=revision,
        tables=tuple(entries),
    )
    store.create(
        f"{prefix}/{MANIFEST}",
        manifest.model_dump_json(indent=2).encode(),
        content_type="application/json",
    )
    return prefix, manifest


# ------------------------------------------------------------------------------ find, verify


def latest_prefix(store: BackupStore) -> str | None:
    """The newest finished backup (one with a manifest), or None."""
    names = [o.name for o in store.objects() if _MANIFEST_NAME.fullmatch(o.name)]
    return max(names).removesuffix(f"/{MANIFEST}") if names else None


def read_manifest(store: BackupStore, prefix: str) -> BackupManifest:
    try:
        manifest = BackupManifest.model_validate_json(store.read(f"{prefix}/{MANIFEST}"))
    except ValueError as exc:
        raise BackupError(f"{prefix}: the manifest isn't readable ({type(exc).__name__})") from exc
    if manifest.format_version != FORMAT_VERSION:
        raise BackupError(f"{prefix}: format {manifest.format_version}, this code reads 1")
    return manifest


def _read_file(store: BackupStore, prefix: str, entry: BackupTable) -> bytes | str:
    """The stored bytes, or a plain-words problem. An outage isn't a problem with the backup."""
    try:
        return store.read(f"{prefix}/{entry.file}")
    except RawStoreUnavailableError:
        raise
    except (BackupError, RawStoreError):
        return f"{entry.name}: the file is missing"


def _check_file(entry: BackupTable, stored: bytes) -> tuple[str | None, bytes]:
    """(problem, unpacked lines) for one table's file."""
    if len(stored) != entry.stored_bytes or hashlib.sha256(stored).hexdigest() != entry.sha256:
        return f"{entry.name}: the stored file doesn't match its checksum", b""
    try:
        content = gzip.decompress(stored)
    except (OSError, EOFError):
        return f"{entry.name}: the file isn't a valid gzip", b""
    if hashlib.sha256(content).hexdigest() != entry.content_sha256:
        return f"{entry.name}: the contents don't match their checksum", b""
    lines = content.splitlines()
    if len(lines) != entry.rows:
        return f"{entry.name}: {len(lines)} lines, the manifest says {entry.rows}", b""
    return None, content


def _read_and_check(
    store: BackupStore, prefix: str
) -> tuple[BackupManifest, list[str], dict[str, bytes]]:
    """Every file read back, checked and unpacked: (manifest, problems, lines by table)."""
    manifest = read_manifest(store, prefix)
    problems = []
    contents: dict[str, bytes] = {}
    names = {t.name for t in manifest.tables}
    expected = backed_up_at(manifest.revision)
    if names != expected:
        left_out = ", ".join(sorted(expected - names)) or "none"
        extra = ", ".join(sorted(names - expected)) or "none"
        problems.append(
            f"tables differ from what this code backs up (missing: {left_out}; extra: {extra})"
        )
    for entry in manifest.tables:
        stored = _read_file(store, prefix, entry)
        if isinstance(stored, str):
            problems.append(stored)
            continue
        problem, content = _check_file(entry, stored)
        if problem:
            problems.append(problem)
        else:
            contents[entry.name] = content
    return manifest, problems, contents


def verify_backup(store: BackupStore, prefix: str) -> tuple[BackupManifest, list[str]]:
    """Read a backup back and check every file against its manifest. The problems are the
    answer: an empty list means every table is there and intact."""
    manifest, problems, _ = _read_and_check(store, prefix)
    return manifest, problems


# ----------------------------------------------------------------------------------- restore


def _database_name(engine: Engine) -> str:
    return engine.url.database or ""


def guard_database(engine: Engine, confirm_database: str | None) -> None:
    name = _database_name(engine)
    if any(word in name.lower() for word in SCRATCH_WORDS):
        return
    if confirm_database != name:
        raise BackupError(
            f"the database is called {name!r}, not a scratch or test one. A restore is only "
            "for an empty database; to restore into this one, say its name with "
            "--confirm-database"
        )


def restore_backup(
    engine: Engine,
    store: BackupStore,
    prefix: str,
    *,
    confirm_database: str | None = None,
) -> BackupManifest:
    """Load a backup into an EMPTY database that is at the backup's revision, in one transaction.

    Every file's checksum is checked before the first row is written. After the last row, the
    tables are exported again inside the same transaction and compared with the manifest: if one
    byte differs, nothing is committed."""
    guard_database(engine, confirm_database)
    manifest, problems, files = _read_and_check(store, prefix)
    if problems:
        raise BackupError(f"{prefix} is damaged: " + "; ".join(problems))
    with engine.begin() as connection:
        found = _revision(connection)
        if found != manifest.revision:
            raise BackupError(
                f"the database is at revision {found or 'none'} and the backup is at "
                f"{manifest.revision}: migrate it to {manifest.revision} first"
            )
        tables = backed_up_tables(manifest.revision)
        for table in tables:
            if connection.execute(select(*table.primary_key.columns).limit(1)).first() is not None:
                raise BackupError(
                    f"{table.name} already has rows: a restore needs an empty database"
                )
        for table in tables:
            codecs = _codecs(table, manifest.revision)
            batch: list[dict[str, Any]] = []
            for line in files[table.name].splitlines():
                batch.append(_record(codecs, line))
                if len(batch) == BATCH:
                    connection.execute(insert(table), batch)
                    batch = []
            if batch:
                connection.execute(insert(table), batch)
        mismatches = compare_with_manifest(connection, manifest)
        if mismatches:
            raise BackupError(
                "the restored data doesn't match the backup: " + "; ".join(mismatches)
            )
    return manifest


def compare_with_manifest(connection: Connection, manifest: BackupManifest) -> list[str]:
    """Export the database's tables again and compare each with the manifest: row counts and the
    checksum of the contents. The restore does this before it commits; the drill does it again on
    the committed database."""
    problems = []
    entries = {t.name: t for t in manifest.tables}
    for table in backed_up_tables(manifest.revision):
        entry = entries.get(table.name)
        if entry is None:
            problems.append(f"{table.name}: not in the manifest")
            continue
        dump = _dump_table(connection, table, manifest.revision)
        if dump.rows != entry.rows:
            problems.append(f"{table.name}: {dump.rows} rows, the backup has {entry.rows}")
        elif dump.content_sha256 != entry.content_sha256:
            problems.append(f"{table.name}: the rows differ from the backup's")
    return problems


def compare_database(engine: Engine, manifest: BackupManifest) -> list[str]:
    """`compare_with_manifest` on a fresh, consistent read of a database."""
    with engine.connect() as connection:
        connection = connection.execution_options(
            isolation_level="REPEATABLE READ", postgresql_readonly=True
        )
        with connection.begin():
            return compare_with_manifest(connection, manifest)
