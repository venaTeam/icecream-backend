"""The live Migrated answer on a real SQL Server: the same cases as the unit run, and a registry
that can't be read.

Rows are written and removed by uid prefix, as in test_registry_sql.py; the database is never
reset, dropped or migrated. Run with `pytest -m integration -rs`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool

from icecream.config import Settings
from icecream.errors import RegistryUnavailableError
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from tests.conftest import FakeClock
from tests.contracts.registry_contract import RegistryFactory
from tests.integration.test_registry_sql import delete_test_rows
from tests.test_live_migrations import LiveMigrationCases

pytestmark = pytest.mark.integration


@pytest.fixture
def sql_settings(settings: Settings) -> Settings:
    return replace(settings, sql_database=load_sql_config().test_database)


@pytest.fixture
def pool(sql_settings: Settings) -> Iterator[WebDatabasePool]:
    pool = open_pool(sql_settings)
    delete_test_rows(pool)  # what a crashed run left
    try:
        yield pool
    finally:
        delete_test_rows(pool)
        pool.dispose()


class TestSqlLiveMigrations(LiveMigrationCases):
    @pytest.fixture
    def make_registry(self, pool: WebDatabasePool) -> RegistryFactory:
        return lambda clock: SqlRegistry(pool, clock)


@pytest.mark.parametrize("database", ["icecream_no_such_database", "master"])
def test_registry_read_failure_is_503(sql_settings: Settings, database: str) -> None:
    """The server refuses the login, or answers "Invalid object name": never an empty list."""
    pool = open_pool(replace(sql_settings, sql_database=database))
    try:
        with pytest.raises(RegistryUnavailableError) as raised:
            SqlRegistry(pool, FakeClock()).migrations_for(["o1"])
    finally:
        pool.dispose()
    assert (raised.value.status, raised.value.error) == (503, "database_unavailable")
