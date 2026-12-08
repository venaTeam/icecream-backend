"""The usage metrics' migration totals, read from `rule_migrations` on a real SQL Server.

Every row this file writes starts with `icecream-usage-` and a random part of this run, and is
deleted by that prefix before and after the test.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import pytest
from alerts_bi_shared.db.connection import WebDatabasePool

from icecream.assistant.usage import migration_counts
from icecream.config import Settings
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool

pytestmark = pytest.mark.integration

PREFIX = f"icecream-usage-{secrets.token_hex(3)}-"


def clean(pool: WebDatabasePool) -> None:
    with pool.connect() as db, db.transaction():
        db.execute(
            "DELETE FROM rule_migrations WHERE original_uid LIKE :p OR created_uid LIKE :p",
            {"p": f"{PREFIX}%"},
        )


@pytest.fixture
def pool(sql_settings: Settings) -> Iterator[WebDatabasePool]:
    pool = open_pool(sql_settings)
    clean(pool)
    try:
        yield pool
    finally:
        clean(pool)
        pool.dispose()


def test_counts_read_the_registry(pool: WebDatabasePool) -> None:
    # The test database may hold other files' rows, so only this test's own are compared.
    before = migration_counts(pool)
    registry = SqlRegistry(pool, lambda: 1_700_000_000.0)
    for n, via in enumerate(["assistant", "clone", "create", "seed", "request"]):
        row = registry.record_migration(
            original_uid=f"{PREFIX}o{n}",
            original_title="Broker down",
            created_uid=f"{PREFIX}c{n}",
            created_title="Broker down-v2",
            folder_uid=f"{PREFIX}f",
            deleted_original=False,
            created_via=via,
            migrated_by="alice",
        )
        assert row is not None, via
    after = migration_counts(pool)
    assert {via: after.get(via, 0) - before.get(via, 0) for via in after} == {
        "assistant": 1,
        "form": 3,  # a clone, a create and an approved request; a seed is no one's
    }
