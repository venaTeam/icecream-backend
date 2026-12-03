"""The migration registry against a real SQL Server (`alerts_bi_test`).

These tests insert and delete their own `rule_migrations` and `rule_migration_seed_scans` rows,
whose uids start with `icecream-it-`, and never reset, drop or migrate the database: admin's
fixtures own it. Run with `pytest -m integration -rs`; the normal run leaves them out.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.errors import RegistryUnavailableError
from icecream.main import create_app
from icecream.registry.flags import RegistryRule, seed_folder
from icecream.registry.store import MigrationRow, SqlRegistry, SqlRegistryTx
from icecream.sql import open_pool
from tests.conftest import RULES, STATUS_TOKEN, FakeClock, grafana_rule
from tests.contracts.registry_contract import (
    JAN_2001,
    UID_PREFIX,
    RegistryContract,
    RegistryFactory,
    record,
    uid,
)
from tests.fakes import MemorySessionStore
from tests.test_registry_flags import SCHEMA, rule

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
        db.execute(
            "DELETE FROM rule_migration_seed_scans WHERE folder_uid LIKE :prefix",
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

    old = registry.migrations_for_folder(uid("old-f"))
    new = registry.migrations_for_folder(uid("f1"))
    assert [(row.created_uid, row.created_title, row.team_id, row.source) for row in old] == [
        (None, None, None, "old tool")
    ]
    assert [row.source for row in new] == ["icecream"]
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


def seed_rules(*names: str) -> list[RegistryRule]:
    """An original and its "-v2" copy per name, in folder `f1`."""
    rules = []
    for name in names:
        rules += [
            rule(uid(f"{name}-o"), f"{name} High", False),
            rule(uid(f"{name}-c"), f"{name} High-v2"),
        ]
    return rules


def test_seeding_writes_its_rows_and_the_mark_together(
    pool: WebDatabasePool, clock: FakeClock
) -> None:
    registry = SqlRegistry(pool, clock)
    assert seed_folder(registry, uid("f1"), seed_rules("cpu", "disk"), SCHEMA) == 2
    rows = registry.migrations_for_folder(uid("f1"))
    assert sorted((row.original_uid, row.created_via, row.migrated_by) for row in rows) == [
        (uid("cpu-o"), "seed", None),
        (uid("disk-o"), "seed", None),
    ]
    # A new registry, as after a restart, finds the mark and writes nothing.
    assert seed_folder(SqlRegistry(pool, clock), uid("f1"), seed_rules("cpu"), SCHEMA) == 0
    assert len(registry.migrations_for_folder(uid("f1"))) == 2


def test_a_seeding_that_fails_half_way_leaves_no_rows(
    pool: WebDatabasePool, clock: FakeClock
) -> None:
    registry = SqlRegistry(pool, clock)
    rules = seed_rules("cpu")
    # The second pair's copy has a uid that doesn't fit its column: SQL Server refuses the insert
    # after the first pair's row has been written.
    rules += [rule(uid("disk-o"), "disk High", False), rule(uid("d" * 70), "disk High-v2")]
    with pytest.raises(RegistryUnavailableError):
        seed_folder(registry, uid("f1"), rules, SCHEMA)
    assert registry.migrations_for_folder(uid("f1")) == []
    assert not registry.is_folder_seeded(uid("f1"))
    # So the next load seeds the folder, from the same rules.
    assert seed_folder(registry, uid("f1"), seed_rules("cpu"), SCHEMA) == 1


def test_concurrent_first_loads_seed_a_folder_once(
    pool: WebDatabasePool, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = SqlRegistryTx.migrations_for_folder

    def lingering(self: SqlRegistryTx, folder_uid: str) -> list[MigrationRow]:
        rows = read(self, folder_uid)
        time.sleep(0.3)  # long enough for every other first load to have read the same
        return rows

    monkeypatch.setattr(SqlRegistryTx, "migrations_for_folder", lingering)
    rules = seed_rules("cpu", "disk")
    with ThreadPoolExecutor(4) as threads:
        written = list(
            threads.map(
                lambda _: seed_folder(SqlRegistry(pool, clock), uid("f1"), rules, SCHEMA), range(4)
            )
        )
    assert sorted(written) == [0, 0, 0, 2]
    assert len(SqlRegistry(pool, clock).migrations_for_folder(uid("f1"))) == 2


def test_the_app_keeps_its_registry_in_sql_by_default(
    sql_settings: Settings, pool: WebDatabasePool, clock: FakeClock
) -> None:
    record(SqlRegistry(pool, clock), "o1", "c1")
    app = create_app(sql_settings, clock=clock, sessions=MemorySessionStore(sql_settings, clock))
    with respx.mock(assert_all_called=False) as router, TestClient(app) as client:
        router.get(RULES).respond(json=[grafana_rule(uid("c1"), "c1 title")])
        response = client.post(
            "/api/rules/migration-status",
            json={"rule_uids": [uid("o1"), uid("not-migrated")]},
            headers={"Authorization": f"Bearer {STATUS_TOKEN}"},
        )
    assert (response.status_code, response.json()) == (200, {"migrated": [uid("o1")]})
