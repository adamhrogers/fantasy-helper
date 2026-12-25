import os
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import Engine, pool, text
from sqlalchemy.engine import make_url

from fantasy_helper.storage import migrate
from fantasy_helper.storage.db import make_engine, normalize_url


@contextmanager
def fresh_database(server_url: str, suffix: str) -> Iterator[str]:
    """An empty database beside the test one, named after it. A leftover from a killed run is
    dropped first."""
    base = make_url(normalize_url(server_url))
    name = f"{base.database}_{suffix}"
    admin = make_engine(server_url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield base.set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(scope="session")
def server_url() -> str:
    """FH_TEST_DATABASE_URL, checked. Tests use `database_url`, which no other worker shares."""
    url = os.environ.get("FH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("FH_TEST_DATABASE_URL is not set")
    name = make_url(normalize_url(url)).database or ""
    if "test" not in name:
        pytest.fail(
            "FH_TEST_DATABASE_URL must name a database containing 'test': these tests drop tables"
        )
    return url


@pytest.fixture(scope="session")
def database_url(server_url: str, worker_id: str) -> Iterator[str]:
    """The test database. Under `pytest -n`, each worker makes its own beside it: these tests drop
    tables, so two workers must never share one. (Scratch databases are named after it.)"""
    if worker_id == "master":  # not running in parallel
        yield server_url
        return
    with fresh_database(server_url, worker_id) as url:
        yield url


@pytest.fixture(scope="session")
def engine(database_url: str) -> Iterator[Engine]:
    migrate.downgrade(database_url, "base")
    migrate.upgrade(database_url, "head")
    engine = make_engine(database_url, poolclass=pool.NullPool)
    yield engine
    engine.dispose()
    migrate.downgrade(database_url, "base")
