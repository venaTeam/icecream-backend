"""The migration registry against a real SQL Server (`alerts_bi_test`).

These tests insert and delete their own `rule_migrations` rows, whose uids start with `icecream-it-`, and never reset, drop or migrate the database: admin's
fixtures own it. Run with `pytest -m integration -rs`; the normal run leaves them out.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.main import create_app
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from tests.conftest import FakeClock
from tests.contracts.registry_contract import (
    JAN_2001,
    UID_PREFIX,
    RegistryContract,
    RegistryFactory,
    record,
    uid,
)
from tests.fakes import MemorySessionStore

pytestmark = pytest.mark.integration


@pytest.fixture
def sql_settings(settings: Settings) -> Settings:
    return replace(settings, sql_database=load_sql_config().test_database)


def delete_test_rows(pool: WebDatabasePool) -> None:
    with pool.connect() as db, db.transaction():
        db.execute(
            """DELETE FROM rule_migrations
               WHERE original_uid LIKE :prefix OR created_uid LIKE :prefix
                  OR folder_uid LIKE :prefix OR source_id LIKE :prefix""",
            {"prefix": f"{UID_PREFIX}%"},
        )


@pytest.fixture
def pool(sql_settings: Settings) -> Iterator[WebDatabasePool]:
    pool = open_pool(sql_settings)
    delete_test_rows(pool)  # what a crashed run left
    try:
        yield pool
    finally:
        delete_test_rows(pool)
        pool.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(float(JAN_2001))


class TestSqlRegistry(RegistryContract):
    @pytest.fixture
    def make_registry(self, pool: WebDatabasePool) -> RegistryFactory:
        return lambda clock: SqlRegistry(pool, clock)


def insert_old_tool_row(pool: WebDatabasePool, **fields: object) -> None:
    """A row as the old tool's import will write it: no team, a source id, maybe no copy."""
    row = {
        "original_uid": uid("old-o"),
        "original_title": "Old title",
        "created_uid": None,
        "created_title": None,
        "folder_uid": uid("old-f"),
        "deleted_original": False,
        "created_via": "clone",
        "migrated_by": None,
        "migrated_at": datetime(2020, 5, 1, 12, 30),
        "source_id": uid("old-1"),
        **fields,
    }
    with pool.connect() as db, db.transaction():
        db.execute(
            """INSERT INTO rule_migrations
                 (original_uid, original_title, created_uid, created_title, folder_uid,
                  deleted_original, created_via, migrated_by, migrated_at, team_id, source,
                  source_id)
               VALUES (:original_uid, :original_title, :created_uid, :created_title, :folder_uid,
                       :deleted_original, :created_via, :migrated_by, :migrated_at, NULL,
                       N'old tool', :source_id)""",
            row,
        )


def test_rows_of_the_old_tool_are_read_as_those_of_icecream(
    pool: WebDatabasePool, clock: FakeClock
) -> None:
    registry = SqlRegistry(pool, clock)
    insert_old_tool_row(pool)
    # No folder and a known copy: found by original only.
    insert_old_tool_row(
        pool,
        original_uid=uid("old-o2"),
        created_uid=uid("old-c2"),
        created_title="Old copy",
        folder_uid=None,
        migrated_by="carol",
        source_id=uid("old-2"),
    )
    clock.now = datetime(2020, 6, 1, tzinfo=UTC).timestamp()
    record(registry, "old-o", "new-c")  # Icecream's own, written after, and dated after

    rows = registry.migrations_for([uid("old-o")])
    old = [row for row in rows if row.source == "old tool"]
    new = [row for row in rows if row.source == "icecream"]
    assert [(row.created_uid, row.created_title, row.team_id, row.source) for row in old] == [
        (None, None, None, "old tool")
    ]
    assert [(row.original_uid, row.created_uid) for row in new] == [(uid("old-o"), uid("new-c"))]
    assert old[0].migrated_at == datetime(2020, 5, 1, 12, 30)
    assert old[0].migrated_by is None

    latest = registry.latest_migrations_for_originals([uid("old-o"), uid("old-o2")])
    # The newer row (by date, then id) of the same original wins, whoever wrote either.
    assert (latest[uid("old-o")].created_uid, latest[uid("old-o")].source) == (
        uid("new-c"),
        "icecream",
    )
    folderless = registry.latest_migration_for_original(uid("old-o2"))
    assert folderless is not None
    assert (folderless.folder_uid, folderless.created_uid, folderless.migrated_by) == (
        None,
        uid("old-c2"),
        "carol",
    )


def test_the_app_keeps_its_registry_in_sql_by_default(
    sql_settings: Settings, pool: WebDatabasePool, clock: FakeClock
) -> None:
    record(SqlRegistry(pool, clock), "o1", "c1")
    app = create_app(sql_settings, clock=clock, sessions=MemorySessionStore(sql_settings, clock))
    with TestClient(app):
        (row,) = app.state.services.registry.migrations_for([uid("o1")])
    assert (row.created_uid, row.source) == (uid("c1"), "icecream")
