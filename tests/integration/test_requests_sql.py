"""The requests store against a real SQL Server (`SQL_TEST_DATABASE`, migrated to 028).

The table has no cleanup, so each test uses its own rule uids and team ids, and what every test
wrote (a uid that starts with `icecream-it-`) is deleted before and after. Run with
`pytest -m integration -rs tests/integration/test_requests_sql.py`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool

from icecream.config import Settings
from icecream.requests import SqlRequests
from icecream.sql import open_pool
from tests.contracts.requests_contract import PREFIX, RequestsContract, RequestsFactory

pytestmark = pytest.mark.integration


def delete_test_rows(pool: WebDatabasePool) -> None:
    with pool.connect() as db, db.transaction():
        db.execute("DELETE FROM migration_requests WHERE rule_uid LIKE :p", {"p": f"{PREFIX}%"})


@pytest.fixture
def pool(settings: Settings) -> Iterator[WebDatabasePool]:
    pool = open_pool(replace(settings, sql_database=load_sql_config().test_database))
    delete_test_rows(pool)  # what a crashed run left
    try:
        yield pool
    finally:
        delete_test_rows(pool)
        pool.dispose()


class TestSqlRequests(RequestsContract):
    @pytest.fixture
    def make_requests(self, pool: WebDatabasePool) -> RequestsFactory:
        return lambda clock: SqlRequests(pool, clock)
