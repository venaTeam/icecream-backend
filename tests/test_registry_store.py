"""The in-memory registry against the shared contract, and the SQL registry's failure rules."""

from __future__ import annotations

import pytest

from icecream.errors import RegistryUnavailableError
from icecream.registry.store import SqlRegistry
from tests.conftest import FakeClock, FakePool, fake_pool
from tests.contracts.registry_contract import RegistryContract, RegistryFactory
from tests.fakes import MemoryRegistry


class TestMemoryRegistry(RegistryContract):
    @pytest.fixture
    def make_registry(self) -> RegistryFactory:
        return MemoryRegistry


DATABASE_DOWN = {
    "error": "database_unavailable",
    "message": "The database can't be reached. Try again.",
}


@pytest.fixture
def down_registry(clock: FakeClock) -> SqlRegistry:
    """The real SQL registry on a pool that can't connect."""
    return SqlRegistry(fake_pool(FakePool(error=RuntimeError("SQL Server is down"))), clock)


class TestWhenTheDatabaseIsDown:
    def test_a_read_raises_and_never_answers_empty(self, down_registry: SqlRegistry) -> None:
        for read in (
            lambda: down_registry.latest_migration_for_original("o1"),
            lambda: down_registry.latest_migrations_for_originals(["o1"]),
            lambda: down_registry.migrations_for(["o1"]),
        ):
            with pytest.raises(RegistryUnavailableError):
                read()

    def test_a_write_logs_and_carries_on(self, down_registry: SqlRegistry) -> None:
        assert (
            down_registry.record_migration(
                original_uid="o1",
                original_title=None,
                created_uid="c1",
                created_title="t",
                folder_uid="f1",
                deleted_original=False,
                created_via="clone",
                migrated_by=None,
            )
            is None
        )
        down_registry.record_view_delete("c1", "t", "f1", "alice")
        down_registry.mark_original_deleted(1)

    def test_a_transaction_raises(self, down_registry: SqlRegistry) -> None:
        with pytest.raises(RegistryUnavailableError), down_registry.transaction():
            pass

    def test_the_error_answers_503(self) -> None:
        error = RegistryUnavailableError()
        assert (error.status, error.error, error.message) == (
            503,
            DATABASE_DOWN["error"],
            DATABASE_DOWN["message"],
        )
