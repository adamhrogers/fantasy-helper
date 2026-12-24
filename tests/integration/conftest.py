import os
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, pool, text
from sqlalchemy.engine import make_url

from fantasy_helper.storage import migrate
from fantasy_helper.storage.db import make_engine, normalize_url


@pytest.fixture(scope="session")
def database_url(worker_id: str) -> Iterator[str]:
    """The test database. Under `pytest -n`, each worker makes its own copy beside it: these tests
    drop tables, so two workers must never share one. (Scratch databases are named after it.)"""
    url = os.environ.get("FH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("FH_TEST_DATABASE_URL is not set")
    name = make_url(normalize_url(url)).database or ""
    if "test" not in name:
        pytest.fail(
            "FH_TEST_DATABASE_URL must name a database containing 'test': these tests drop tables"
        )
    if worker_id == "master":  # not running in parallel
        yield url
        return
    base = make_url(normalize_url(url))
    name = f"{base.database}_{worker_id}"
    admin = make_engine(url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")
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
def engine(database_url: str) -> Iterator[Engine]:
    migrate.downgrade(database_url, "base")
    migrate.upgrade(database_url, "head")
    engine = make_engine(database_url, poolclass=pool.NullPool)
    yield engine
    engine.dispose()
    migrate.downgrade(database_url, "base")
