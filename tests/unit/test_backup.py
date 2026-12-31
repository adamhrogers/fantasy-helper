"""Backups: every table is classified, the backed-up set can be restored on its own, and the
stores and settings behave (ADR 0031). The round trip through Postgres is in tests/integration."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import JSON, Identity, create_engine

from fantasy_helper.config import Settings
from fantasy_helper.storage.backup import (
    ADDED_AT,
    BACKED_UP,
    COLUMNS_ADDED_AT,
    REBUILDABLE,
    BackupError,
    LocalBackupStore,
    backed_up_at,
    backed_up_columns,
    backed_up_tables,
    backup_prefix,
    backup_store_from_settings,
    codec_for,
    guard_database,
    latest_prefix,
)
from fantasy_helper.storage.migrate import MIGRATIONS_DIR
from fantasy_helper.storage.tables import Base

NOW = datetime(2026, 11, 23, 14, 17, 5, tzinfo=UTC)


def test_every_table_is_classified_as_backed_up_or_rebuildable() -> None:
    """A new table must be put on one list or the other: a backup that silently leaves out a
    table the pipeline can't rebuild is the failure this test exists to stop."""
    tables = set(Base.metadata.tables)
    assert BACKED_UP | set(REBUILDABLE) == tables, sorted(tables - BACKED_UP - set(REBUILDABLE))
    assert not BACKED_UP & set(REBUILDABLE)
    assert all(REBUILDABLE.values())  # each says how it comes back


def test_a_table_added_by_a_later_migration_is_left_out_of_older_backups_only() -> None:
    versions = MIGRATIONS_DIR / "versions"
    for name, revision in ADDED_AT.items():
        assert name in BACKED_UP
        assert list(versions.glob(f"v{revision}_*.py")), f"{name}: no migration {revision}"
        before = f"{int(revision) - 1:04d}"
        assert name not in backed_up_at(before)
        assert name in backed_up_at(revision)
        assert name not in {t.name for t in backed_up_tables(before)}
    assert backed_up_at(None) == BACKED_UP
    assert backed_up_at("0009") == BACKED_UP - {
        "brain_attempts",
        "takes",
        "standings",
        "team_forecasts",
        "chat_turns",
    }
    assert backed_up_at("0012") == BACKED_UP - {
        "takes",
        "standings",
        "team_forecasts",
        "chat_turns",
    }


def test_a_column_added_by_a_later_migration_is_left_out_of_older_backups_only() -> None:
    versions = MIGRATIONS_DIR / "versions"
    tables = {t.name: t for t in backed_up_tables()}
    for (table, column), revision in COLUMNS_ADDED_AT.items():
        assert list(versions.glob(f"v{revision}_*.py")), f"{column}: no migration {revision}"
        names = [{c.name for c in backed_up_columns(tables[table], r)}
                 for r in (f"{int(revision) - 1:04d}", revision, None)]  # fmt: skip
        # A table can have gained columns more than once: `later` came after this one.
        together = {c for (t, c), r in COLUMNS_ADDED_AT.items() if (t, r) == (table, revision)}
        later = {c for (t, c), r in COLUMNS_ADDED_AT.items() if t == table and r > revision}
        assert column in together
        assert names[0] == names[2] - together - later
        assert names[1] == names[2] - later


def test_the_backed_up_tables_point_only_at_backed_up_tables() -> None:
    """A restore into an empty database loads only these tables, so a row that points at a table
    left out of the backup could never be loaded."""
    for table in backed_up_tables():
        for foreign in table.foreign_keys:
            assert foreign.column.table.name in BACKED_UP, f"{table.name} -> {foreign.column}"


def test_the_tables_come_parents_first() -> None:
    order = [t.name for t in backed_up_tables()]
    for table in backed_up_tables():
        for foreign in table.foreign_keys:
            if foreign.column.table is table:  # rows load in id order, so it must wait for commit
                assert foreign.constraint is not None
                assert foreign.constraint.initially == "DEFERRED", table.name
                continue
            assert order.index(foreign.column.table.name) < order.index(table.name)


def test_every_backed_up_column_has_a_codec_and_nothing_is_ambiguous() -> None:
    for table in backed_up_tables():
        assert table.primary_key.columns, table.name  # rows are written in key order
        for column in table.columns:
            codec_for(table.name, column)  # an unknown type raises here, in CI, not at 09:17
            # JSON null and SQL NULL both read back as None, so a nullable JSON column must
            # write None as SQL NULL (and its table must refuse JSON null: see the integration
            # test); and a generated id would need its sequence moved on.
            if isinstance(column.type, JSON) and column.nullable:
                assert column.type.none_as_null, column
            assert not isinstance(column.identity, Identity), column


def test_values_come_back_as_the_python_type_the_column_holds() -> None:
    by_name = {t.name: t for t in backed_up_tables()}
    encode, decode = codec_for("runs", by_name["runs"].c.model_cost_usd)
    assert decode(encode(Decimal("0.0123"))) == Decimal("0.0123")
    encode, decode = codec_for("platform_credentials", by_name["platform_credentials"].c.ciphertext)
    assert decode(encode(b"\x00\xffciphertext")) == b"\x00\xffciphertext"
    encode, decode = codec_for("runs", by_name["runs"].c.started_at)
    assert decode(encode(NOW)) == NOW
    with pytest.raises(BackupError):
        encode(NOW.replace(tzinfo=None))  # no time zone: refused, never guessed
    encode, decode = codec_for("users", by_name["users"].c.id)
    some = uuid4()
    assert decode(encode(some)) == some


def test_a_backup_is_named_for_the_utc_moment_it_was_taken() -> None:
    assert backup_prefix(NOW) == "2026-11-23/141705Z"


def test_the_local_store_never_overwrites_and_finds_the_newest_finished_backup(
    tmp_path: Path,
) -> None:
    store = LocalBackupStore(tmp_path)
    assert latest_prefix(store) is None
    store.create("2026-11-22/091700Z/manifest.json", b"{}", content_type="application/json")
    store.create("2026-11-23/091700Z/manifest.json", b"{}", content_type="application/json")
    # The newest folder has no manifest yet: it is unfinished, so it is never the one offered.
    store.create("2026-11-24/091700Z/users.jsonl.gz", b"x", content_type="application/gzip")
    assert latest_prefix(store) == "2026-11-23/091700Z"
    with pytest.raises(BackupError, match="refusing to overwrite"):
        store.create("2026-11-23/091700Z/manifest.json", b"{}", content_type="application/json")
    with pytest.raises(BackupError, match="no backup file"):
        store.read("2026-11-23/091700Z/missing")


def _settings(**env: str) -> Settings:
    return Settings.model_validate(env)  # no .env here: the tests run in an empty folder


def test_the_backup_store_needs_its_own_keys_and_its_own_bucket() -> None:
    with pytest.raises(BackupError, match="FH_BACKUP_R2_ACCESS_KEY_ID"):
        backup_store_from_settings(
            _settings(FH_R2_ENDPOINT="https://acct.r2.cloudflarestorage.com")
        )
    same_bucket = _settings(
        FH_R2_ENDPOINT="https://acct.r2.cloudflarestorage.com",
        FH_BACKUP_R2_ACCESS_KEY_ID="id",
        FH_BACKUP_R2_SECRET_ACCESS_KEY="secret",  # noqa: S106 (a fake)
        FH_BACKUP_BUCKET="fantasy-helper-raw",
    )
    with pytest.raises(BackupError, match="raw bucket"):
        backup_store_from_settings(same_bucket)


def test_a_restore_only_goes_into_a_scratch_database_unless_its_name_is_typed() -> None:
    def engine(name: str):  # type: ignore[no-untyped-def]
        return create_engine(f"postgresql+psycopg://u@localhost/{name}")  # never connects

    guard_database(engine("fh_scratch"), None)
    guard_database(engine("fh_test"), None)
    with pytest.raises(BackupError, match="not a scratch or test one"):
        guard_database(engine("postgres"), None)
    with pytest.raises(BackupError, match="not a scratch or test one"):
        guard_database(engine("postgres"), "something_else")
    guard_database(engine("postgres"), "postgres")


def test_the_raw_bucket_lock_list_is_every_public_dataset_and_never_a_leagues_own_data() -> None:
    """The runbook's list of prefixes to lock (Cloudflare, no end date) is checked against what the
    snapshot actually writes, so a new dataset can't be left unlocked. The league prefixes hold one
    person's data and must stay deletable (ADR 0023)."""
    from fantasy_helper.pipeline.freshness import MARKER
    from fantasy_helper.pipeline.snapshot import DATASETS, STATE

    runbook = (Path(__file__).parents[2] / "docs" / "runbooks" / "backups.md").read_text()
    block = runbook.split("## Raw bucket: lock the public prefixes", 1)[1].split("```")[1]
    listed = {line for line in block.splitlines() if line.strip()}
    written = {f"{d.source}/{d.name}/" for d in (*DATASETS, STATE)} | {"/".join(MARKER) + "/"}
    written.add("espn/injuries/")  # saved beside the set (pipeline/injuries.py)
    assert listed == written
    assert not any("leagues" in prefix for prefix in listed)
