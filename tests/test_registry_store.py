"""The in-memory registry against the shared contract, and the SQL registry's failure rules."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
import respx
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.errors import RegistryUnavailableError
from icecream.registry.store import SqlRegistry
from tests.conftest import (
    COMPLIANCE,
    RULES,
    STATUS_TOKEN,
    FakeClock,
    FakePool,
    fake_pool,
    grafana_rule,
    login,
    memory_app,
    mock_login,
    mock_permissions,
    mock_schema,
)
from tests.contracts.registry_contract import RegistryContract, RegistryFactory
from tests.fakes import MemoryRegistry
from tests.test_rules import clone_body


class TestMemoryRegistry(RegistryContract):
    @pytest.fixture
    def make_registry(self) -> RegistryFactory:
        return MemoryRegistry


DATABASE_DOWN = {
    "error": "database_unavailable",
    "message": "The database can't be reached. Try again.",
}
TEAM_EDIT = [{"teamId": 7, "permission": "Edit"}]


@pytest.fixture
def down_registry(clock: FakeClock) -> SqlRegistry:
    """The real SQL registry on a pool that can't connect."""
    return SqlRegistry(fake_pool(FakePool(error=RuntimeError("SQL Server is down"))), clock)


class TestWhenTheDatabaseIsDown:
    def test_a_read_raises_and_never_answers_empty(self, down_registry: SqlRegistry) -> None:
        for read in (
            lambda: down_registry.latest_migration_for_original("o1"),
            lambda: down_registry.latest_migrations_for_originals(["o1"]),
            lambda: down_registry.migrations_for_folder("f1"),
            lambda: down_registry.migrations_for(["o1"]),
            lambda: down_registry.is_folder_seeded("f1"),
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
        down_registry.mark_folder_seeded("f1", 0)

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


class TestRegistryReadFailureIs503:
    """A registry that can't be read is a 503, not "nothing is migrated": a migrated rule would
    be offered again, and cloned twice."""

    @pytest.fixture
    def down_client(
        self,
        settings: Settings,
        clock: FakeClock,
        mock: respx.MockRouter,
        down_registry: SqlRegistry,
    ) -> Iterator[TestClient]:
        mock_schema(mock)
        mock_permissions(mock, TEAM_EDIT)
        mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "CPU High"))
        mock.get(RULES).respond(json=[grafana_rule("o1", "CPU High")])
        mock.post(f"{COMPLIANCE}/api/v1/evaluate").respond(json={"rule_uid": "o1"})
        mock_login(mock)
        with TestClient(memory_app(settings, clock=clock, registry=down_registry)) as client:
            assert login(client).status_code == 200
            yield client

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/api/rules/load", {"rule_url": "o1"}),
            ("/api/rules/load-list", {"rule_urls": ["o1"]}),
            ("/api/rules/load-folder-classified", {"folder_url": "f1"}),
            ("/api/rules/o1/clone", clone_body()),
            ("/api/rules/o1/clone-and-delete", clone_body()),
        ],
    )
    def test_registry_read_failure_is_503(
        self, down_client: TestClient, mock: respx.MockRouter, path: str, body: dict[str, Any]
    ) -> None:
        create = mock.post(RULES).respond(json={"uid": "new1"})
        delete = mock.delete(f"{RULES}/o1").respond(204)
        response = down_client.post(path, json=body)
        assert (response.status_code, response.json()) == (503, DATABASE_DOWN)
        # Nothing was changed in Grafana.
        assert not create.called
        assert not delete.called

    def test_the_status_route_is_503_too(self, down_client: TestClient) -> None:
        response = down_client.post(
            "/api/rules/migration-status",
            json={"rule_uids": ["o1"]},
            headers={"Authorization": f"Bearer {STATUS_TOKEN}"},
        )
        assert (response.status_code, response.json()) == (503, DATABASE_DOWN)
