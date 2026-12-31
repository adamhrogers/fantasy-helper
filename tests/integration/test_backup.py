"""A backup of a populated database restores into an empty one, byte for byte (ADR 0031).

The source and the target are their own throwaway databases on the test server, so the rows these
tests commit never reach the other tests (the registry can't be emptied: a trigger refuses)."""

import gzip
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import Engine, pool, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from fantasy_helper.adapters import _http
from fantasy_helper.domain.chat import ChatTurn, TurnStatus
from fantasy_helper.domain.league import Platform
from fantasy_helper.domain.reports import CardKind
from fantasy_helper.domain.takes import Direction, Horizon, Take
from fantasy_helper.pipeline.daily import run_daily
from fantasy_helper.pipeline.ingest import run_ingest
from fantasy_helper.storage import migrate
from fantasy_helper.storage.backup import (
    BACKED_UP,
    BackupError,
    LocalBackupStore,
    compare_database,
    create_backup,
    latest_prefix,
    read_manifest,
    restore_backup,
    verify_backup,
)
from fantasy_helper.storage.db import make_engine, normalize_url
from fantasy_helper.storage.raw_store import LocalRawStore
from fantasy_helper.storage.repositories import chat, game_locks, leagues, takes, users
from tests.integration.test_ingest import (
    KEY,
    NOW,
    FixedClock,
    seed_snapshots,
    serve_fixtures,
    setup_owner,
)

pytestmark = pytest.mark.db


def _scratch(database_url: str, suffix: str) -> Iterator[tuple[str, Engine]]:
    base = make_url(normalize_url(database_url))
    name = f"{base.database}_{suffix}"
    admin = make_engine(database_url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = base.set(database=name).render_as_string(hide_password=False)
    engine = make_engine(url, poolclass=pool.NullPool)
    try:
        yield url, engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def source(database_url: str) -> Iterator[tuple[str, Engine]]:
    yield from _scratch(database_url, "backup_src")


@pytest.fixture
def target(database_url: str) -> Iterator[tuple[str, Engine]]:
    yield from _scratch(database_url, "backup_dst")


def populate(engine: Engine, tmp_path: Path) -> LocalRawStore:
    """A day's real pipeline run in the source database: users, leagues, credentials, players,
    games, calls, fact sheets, reports, one lock the user tapped, two takes and two
    chat messages. Returns the raw snapshots it loaded, which a restore rebuilds the other
    tables from."""
    monkey_client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))
    with Session(engine) as session, session.begin():
        owner = setup_owner(session)
        for lg in leagues.list_for_user(session, owner.id):
            team = "1" if lg.platform is Platform.SLEEPER else "13"
            leagues.upsert(session, lg.model_copy(update={"my_team_external_id": team}))
        store = seed_snapshots(tmp_path / "raw")
        result = run_daily(
            session, monkey_client, store=store, user=owner, key=KEY, clock=FixedClock()
        )
        (daily,) = [lg for lg in result.leagues if lg.lock_in]
        assert daily.report is not None
        card = next(c for c in daily.report.cards if c.kind is CardKind.LOCK_OR_PASS)
        (sleeper,) = [
            lg for lg in leagues.list_for_user(session, owner.id) if lg.platform.value == "sleeper"
        ]
        game_locks.lock(
            session, owner.id, sleeper, UUID(str(card.data["player_id"])),
            UUID(str(card.data["game_id"])), at=NOW,
        )  # fmt: skip
        # A take and its replacement, whose id sorts first: a restore loads it first too.
        for take_id, supersedes_id in ((UUID(int=2), None), (UUID(int=1), UUID(int=2))):
            takes.save(
                session,
                Take(
                    id=take_id, user_id=owner.id, player_id=UUID(str(card.data["player_id"])),
                    created_at=NOW, direction=Direction.BEAT, horizon=Horizon.DAYS_14,
                    conviction=3, text="A made-up opinion", supersedes_id=supersedes_id,
                ),
            )  # fmt: skip
        # A chat subject and a message that went on about it, whose id sorts first.
        for turn_id in (UUID(int=2), UUID(int=1)):
            turn = ChatTurn(
                id=turn_id, topic_id=turn_id, user_id=owner.id, league_id=sleeper.id,
                created_at=NOW, message="A made-up message",
            )  # fmt: skip
            chat.open_turn(session, turn)
            done = {"topic_id": UUID(int=2), "status": TurnStatus.ASKED_BACK, "answered_at": NOW}
            chat.save(session, turn.model_copy(update=done))
    return store


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)


def test_a_backup_restores_into_an_empty_database_exactly(
    source: tuple[str, Engine], target: tuple[str, Engine], tmp_path: Path
) -> None:
    src_url, src = source
    dst_url, dst = target
    migrate.upgrade(src_url)
    migrate.upgrade(dst_url)
    populate(src, tmp_path)

    store = LocalBackupStore(tmp_path / "backups")
    prefix, manifest = create_backup(src, store, now=NOW, app_version="test")
    assert latest_prefix(store) == prefix
    assert {t.name for t in manifest.tables} == BACKED_UP
    by_name = {t.name: t.rows for t in manifest.tables}
    # The test means something only if the tables that matter hold rows.
    for name in (
        "users",
        "leagues",
        "platform_credentials",
        "players",
        "nba_games",
        "recommendations",
        "reports",
        "game_locks",
        "takes",
    ):  # fmt: skip  (fact sheets come from the weekly run; their JSON columns are reports' kind)
        assert by_name[name] > 0, name
    assert manifest.revision == migrate.head_revision()
    assert verify_backup(store, prefix)[1] == []

    restored = restore_backup(dst, store, prefix)
    assert restored == manifest
    assert compare_database(dst, manifest) == []  # every table, byte for byte, on a fresh read
    assert compare_database(src, manifest) == []  # and the source never changed

    # A second restore finds the data already there and refuses, changing nothing.
    with pytest.raises(BackupError, match="needs an empty database"):
        restore_backup(dst, store, prefix)


def test_after_a_restore_ingest_gives_every_call_its_projections_back(
    source: tuple[str, Engine], target: tuple[str, Engine], tmp_path: Path
) -> None:
    """Calls name the projection pulls they used, and are graded against them. A restore brings
    the pulls back under the same ids, and the next ingest reloads their rows from the raw
    payloads under those ids, once (ADR 0031)."""
    src_url, src = source
    dst_url, dst = target
    migrate.upgrade(src_url)
    migrate.upgrade(dst_url)
    raw = populate(src, tmp_path)
    backups = LocalBackupStore(tmp_path / "backups")
    prefix, _ = create_backup(src, backups, now=NOW, app_version="test")
    restore_backup(dst, backups, prefix)

    def rows_per_snapshot(engine: Engine) -> dict[UUID, int]:
        query = text(
            "select s.id, count(r.id) from projection_snapshots s"
            " left join projection_rows r on r.snapshot_id = s.id group by s.id"
        )
        with engine.connect() as connection:
            return {snapshot: int(n) for snapshot, n in connection.execute(query)}

    before = rows_per_snapshot(src)
    restored = rows_per_snapshot(dst)
    assert set(restored) == set(before)  # the same ids
    assert set(restored.values()) == {0}  # and none of the bulk rows: they aren't copied

    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))

    def ingest() -> tuple[int, int]:
        with Session(dst) as session, session.begin():
            owner = users.get_owner(session)
            assert owner is not None
            report = run_ingest(session, client, store=raw, user=owner, key=KEY, clock=FixedClock())
            assert report.errors == []
            return report.projection_snapshots, report.projection_rows

    assert ingest() == (len(before), sum(before.values()))
    after = rows_per_snapshot(dst)
    with dst.connect() as connection:
        named = set(
            connection.execute(
                text(
                    "select distinct jsonb_array_elements_text(inputs->'projection_snapshot_ids')"
                    "::uuid from recommendations"
                )
            ).scalars()
        )
    assert after == before  # every pull has its rows again, under its own id
    assert named  # the test means something only if calls name pulls
    assert all(after.get(snapshot, 0) > 0 for snapshot in named)
    assert ingest() == (0, 0)  # and the next ingest has nothing left to load


def test_a_damaged_backup_is_found_and_nothing_is_restored(
    source: tuple[str, Engine], target: tuple[str, Engine], tmp_path: Path
) -> None:
    src_url, src = source
    dst_url, dst = target
    migrate.upgrade(src_url)
    migrate.upgrade(dst_url)
    populate(src, tmp_path)
    store = LocalBackupStore(tmp_path / "backups")
    prefix, manifest = create_backup(src, store, now=NOW, app_version="test")

    damaged = tmp_path / "backups" / prefix / "recommendations.jsonl.gz"
    original = damaged.read_bytes()
    damaged.write_bytes(gzip.compress(gzip.decompress(original).replace(b"a", b"b", 1)))
    _, problems = verify_backup(store, prefix)
    assert any(p.startswith("recommendations: ") for p in problems), problems
    with pytest.raises(BackupError, match="is damaged"):
        restore_backup(dst, store, prefix)
    with dst.connect() as connection:  # not one row got in
        assert connection.execute(text("select count(*) from users")).scalar_one() == 0

    damaged.unlink()  # a missing file is a problem too, not a crash
    assert any("missing" in p for p in verify_backup(store, prefix)[1])
    damaged.write_bytes(original)
    assert verify_backup(store, prefix)[1] == []
    assert read_manifest(store, prefix) == manifest


def test_a_database_at_another_revision_is_refused(
    source: tuple[str, Engine], target: tuple[str, Engine], tmp_path: Path
) -> None:
    src_url, src = source
    dst_url, dst = target
    migrate.upgrade(src_url)
    migrate.upgrade(dst_url, "0001")
    populate(src, tmp_path)
    store = LocalBackupStore(tmp_path / "backups")
    prefix, _ = create_backup(src, store, now=NOW, app_version="test")
    with pytest.raises(BackupError, match="migrate it to"):
        restore_backup(dst, store, prefix)


@pytest.mark.parametrize(
    ("revision", "no_table"),
    [
        ("0009", {"brain_attempts", "takes", "standings", "team_forecasts", "chat_turns"}),
        ("0010", {"takes", "standings", "team_forecasts", "chat_turns"}),
        ("0011", {"takes", "standings", "team_forecasts", "chat_turns"}),
        ("0012", {"takes", "standings", "team_forecasts", "chat_turns"}),
        ("0014", {"standings", "team_forecasts", "chat_turns"}),
    ],
)
def test_a_backup_from_before_a_later_migration_still_verifies_and_restores(
    source: tuple[str, Engine],
    target: tuple[str, Engine],
    tmp_path: Path,
    revision: str,
    no_table: set[str],
) -> None:
    """Backups taken at revision 0009 have no `brain_attempts` file (migration 0010 added the
    table), ones before 0011 have no `reports.screen`, ones before 0012
    have no rejections in `brain_attempts`, ones before 0013 have no `takes`, ones before
    0015 have no `takes.season`, ones before 0018 have no `standings`, ones before 0019 have no
    `team_forecasts`, and ones before 0020 have no `chat_turns`. A database restored at that
    revision doesn't have them either: an older backup must still work."""
    src_url, src = source
    dst_url, dst = target
    migrate.upgrade(src_url)
    populate(src, tmp_path)  # today's code needs today's schema
    migrate.downgrade(src_url, revision)
    migrate.upgrade(dst_url, revision)
    store = LocalBackupStore(tmp_path / "backups")
    prefix, manifest = create_backup(src, store, now=NOW, app_version="test")
    assert manifest.revision == revision
    assert {t.name for t in manifest.tables} == BACKED_UP - no_table
    assert verify_backup(store, prefix)[1] == []
    restore_backup(dst, store, prefix)
    assert compare_database(dst, manifest) == []
    migrate.upgrade(dst_url)  # and the restored database moves on to head as usual
    with dst.connect() as connection:
        assert connection.execute(text("select count(*) from brain_attempts")).scalar_one() == 0
        assert connection.execute(text("select count(*) from reports")).scalar_one() > 0
        screens = connection.execute(text("select count(screen) from reports")).scalar_one()
        assert (screens == 0) == (revision < "0011")


def test_the_commands_back_up_verify_and_restore_what_the_job_will(
    source: tuple[str, Engine],
    target: tuple[str, Engine],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`fh backup run` (what Cloud Run starts), `verify` and `restore --migrate`, by the CLI."""
    from typer.testing import CliRunner

    from fantasy_helper.cli.main import app
    from fantasy_helper.config import get_settings

    src_url, src = source
    dst_url, _dst = target
    migrate.upgrade(src_url)
    populate(src, tmp_path)
    folder = tmp_path / "backups"
    runner = CliRunner()

    monkeypatch.setenv("DATABASE_URL", src_url)
    get_settings.cache_clear()
    ran = runner.invoke(app, ["backup", "run", "--to", str(folder)])
    assert ran.exit_code == 0, ran.output
    assert "tables" in ran.output
    verified = runner.invoke(app, ["backup", "verify", "--from", str(folder)])
    assert verified.exit_code == 0, verified.output
    assert "every file is there" in verified.output

    # A brand-new, empty scratch database: --migrate brings it to the backup's revision first.
    monkeypatch.setenv("DATABASE_URL", dst_url)
    get_settings.cache_clear()
    restored = runner.invoke(app, ["backup", "restore", "--from", str(folder), "--migrate"])
    assert restored.exit_code == 0, restored.output
    assert "counts and contents match" in restored.output
    again = runner.invoke(app, ["backup", "restore", "--from", str(folder), "--migrate"])
    assert again.exit_code == 1  # not empty any more: refused
    assert "brand-new database" in again.output or "already has rows" in again.output
