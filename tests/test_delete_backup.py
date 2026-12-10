"""The backup of each rule Icecream deletes (`deleted_rule_backups`, admin's migration 030, v3):
written before Grafana's DELETE, and no backup means no delete, from the Delete button and from a
migration that deletes its original.

The SQL table is admin's; here the pool is recorded and Grafana is faked over HTTP.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.actions import delete as delete_action
from icecream.actions.migrate import _delete_original
from icecream.audit import RuleChanges
from icecream.contract.models import MigrateIn
from icecream.errors import DatabaseUnavailableError
from tests.conftest import (
    RULES,
    USERNAME,
    FakeClock,
    FakePool,
    fake_pool,
    grafana_rule,
    mock_permissions,
)
from tests.test_linked_alerts import FakeTeams, FakeWeekly
from tests.test_linked_rules import team
from tests.test_permissions import grant

RULE = {**grafana_rule("r1", "Kafka consumer lag"), "for": "5m", "noDataState": "OK"}


class BackupDb:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.sent: list[tuple[str, dict[str, Any]]] = []

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield

    def execute(self, sql: str, params: dict[str, Any]) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append((sql, params))


class BackupPool(FakePool):
    def __init__(self, db: BackupDb) -> None:
        super().__init__()
        self.backups = db

    @contextmanager
    def connect(self) -> Iterator[Any]:
        yield self.backups


def test_a_backup_keeps_the_whole_rule_and_who_deleted_it() -> None:
    db = BackupDb()
    RuleChanges(fake_pool(BackupPool(db)), FakeClock(978_307_200.0)).back_up(RULE, "alice")
    ((sql, row),) = db.sent
    assert sql.lstrip().startswith("INSERT INTO deleted_rule_backups")
    assert (row["rule_uid"], row["folder_uid"], row["title"], row["deleted_by"]) == (
        "r1",
        "f1",
        "Kafka consumer lag",
        "alice",
    )
    assert json.loads(row["definition"]) == RULE
    assert row["deleted_at"].year == 2001


def test_a_failed_backup_raises() -> None:
    changes = RuleChanges(fake_pool(BackupPool(BackupDb(RuntimeError("down")))), FakeClock(0.0))
    with pytest.raises(DatabaseUnavailableError):
        changes.back_up(RULE, "alice")


class Changes:
    """`RuleChanges` as the actions use it: what was backed up and recorded, in order."""

    def __init__(self, fails: bool = False) -> None:
        self.fails = fails
        self.done: list[str] = []

    def back_up(self, rule: dict[str, Any], by: str) -> None:
        if self.fails:
            raise DatabaseUnavailableError
        self.done.append(f"backup {rule['uid']} by {by}")

    def record(self, **row: Any) -> None:
        self.done.append(f"audit {row['action']}")


@pytest.fixture
def world(app: FastAPI, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> respx.Route:
    """Rule r1 in f1, where the caller has Edit; its DELETE, which records itself."""

    @asynccontextmanager
    async def no_lock(_pool: Any, _uid: str) -> AsyncIterator[None]:
        yield  # the SQL lock is tested in test_migration_lock

    services = app.state.services
    monkeypatch.setattr(delete_action, "migration_lock", no_lock)
    monkeypatch.setattr(services, "teams", FakeTeams(team("t1", "Kafka", None, "f1")))
    monkeypatch.setattr(services, "weekly", FakeWeekly())
    mock.get(f"{RULES}/r1").respond(json=RULE)
    mock.get("http://grafana.test/api/folders/f1").respond(json={"uid": "f1", "title": "Kafka"})
    mock_permissions(mock, [grant("Edit", teamId=7, team="ops")])
    return mock.delete(f"{RULES}/r1").respond(204)


def test_the_delete_button_backs_the_rule_up_first(
    app: FastAPI, logged_in: TestClient, world: respx.Route, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes = Changes()
    monkeypatch.setattr(app.state.services, "rule_changes", changes)
    response = logged_in.delete("/api/rules/r1", params={"team": "t1"})
    assert response.status_code == 200, response.text
    assert world.called
    assert changes.done == [f"backup r1 by {USERNAME}", "audit delete"]


def test_no_backup_no_delete(
    app: FastAPI, logged_in: TestClient, world: respx.Route, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes = Changes(fails=True)
    monkeypatch.setattr(app.state.services, "rule_changes", changes)
    response = logged_in.delete("/api/rules/r1", params={"team": "t1"})
    assert (response.status_code, response.json()["error"]) == (503, "backup_failed")
    assert "not deleted" in response.json()["message"]
    assert not world.called and changes.done == []


@pytest.mark.parametrize("fails", [False, True])
def test_a_migration_deletes_its_original_only_once_backed_up(
    app: FastAPI, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    changes = Changes(fails=fails)
    services = app.state.services
    monkeypatch.setattr(services, "rule_changes", changes)
    deleted = mock.delete(f"{RULES}/r1").respond(204)
    body = MigrateIn.model_validate(
        {"team": "t1", "values": {}, "delete_original": True, "updated": RULE["updated"]}
    )
    caller = SimpleNamespace(login="alice")

    done = asyncio.run(_delete_original(services, caller, "r1", body, RULE, 1))  # type: ignore[arg-type]

    # Without a backup the original stays, and the answer warns that it was not deleted.
    assert done is not fails
    assert deleted.called is not fails
    assert changes.done == ([] if fails else ["backup r1 by alice", "audit delete_original"])
