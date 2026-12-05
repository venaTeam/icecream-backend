"""Migrate a rule and delete the original (ICE-17 Task 5) on a real SQL Server (`icecream_it`, or
`SQL_TEST_DATABASE`), with Grafana and the compliance service faked over HTTP.

The harness is test_migrate.py's: its fixtures, its rules and its clean-up, whose uids start with
`icecream-mig-` and a random part of this run. `rule_changes` is append-only, so a test counts
the audit rows it adds instead of deleting them. Run with
`pytest -m integration -rs tests/integration/test_migrate_and_delete.py`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool, connect
from fastapi.testclient import TestClient

from icecream.errors import DatabaseUnavailableError, RegistryUnavailableError
from tests.conftest import ADMIN_TOKEN, GRAFANA, RULES, mock_permissions
from tests.integration import test_migrate as base
from tests.integration.test_migrate import (
    COPY,
    DST,
    ORIGINAL,
    SECRET_LABEL,
    SECRET_VALUE,
    SRC,
    VALUES,
    Grafana,
    error,
    migrate,
    records,
    resolve,
)
from tests.test_permissions import grant

pytestmark = pytest.mark.integration

# The fixtures of test_migrate.py, under their own names.
client = base.client
copy_uids = base.copy_uids  # autouse
grafana = base.grafana
pool = base.pool
sign_in = base.sign_in
sql_settings = base.sql_settings
team_id = base.team_id

NOT_DELETED = "The v2 rule was created. The original was not deleted."
TO_DST = {"folder_url": f"{GRAFANA}/dashboards/f/{DST}/x", "delete_original": True}
DELETE_ORIGINAL = f"DELETE {RULES.removeprefix(GRAFANA)}/{ORIGINAL}"
POST_COPY = f"POST {RULES.removeprefix(GRAFANA)}"


def audit_rows(pool: WebDatabasePool) -> list[dict[str, Any]]:
    with pool.connect() as db:
        return db.query(
            """SELECT rule_uid, rule_title, folder_uid, team_id, action, fields,
                      reopened_original_uid, changed_by
               FROM rule_changes WHERE rule_uid = :uid ORDER BY id""",
            {"uid": ORIGINAL},
        )


@pytest.fixture
def audited(pool: WebDatabasePool) -> Callable[[], list[dict[str, Any]]]:
    """The audit rows of the original that this test added (the table cannot be cleaned)."""
    before = len(audit_rows(pool))
    return lambda: audit_rows(pool)[before:]


def calls(grafana: Grafana) -> list[str]:
    return [f"{call.request.method} {call.request.url.path}" for call in grafana.mock.calls]


def lock_probe(pool: WebDatabasePool) -> int:
    """sp_getapplock on the original's lock from another session without waiting: 0 when it was
    free (and is then released with the session), -1 when someone holds it."""
    with connect(load_sql_config(), pool.database, autocommit=True) as other:
        row = other.query_one(
            """SET NOCOUNT ON; DECLARE @r INT;
               EXEC @r = sp_getapplock @Resource = :r, @LockMode = 'Exclusive',
                                       @LockOwner = 'Session', @LockTimeout = 0;
               SELECT @r AS r""",
            {"r": f"icecream-migrate:{ORIGINAL}"},
        )
    assert row is not None
    return int(row["r"])


@contextmanager
def second_registry_write_fails(client: TestClient) -> Iterator[None]:
    """The registry's first write works (the copy's row); the next ones fail."""
    registry = client.app.state.services.registry  # type: ignore[attr-defined]
    real, writes = registry.transaction, []

    def transaction() -> Any:
        writes.append(1)
        if len(writes) > 1:
            raise RegistryUnavailableError
        return real()

    registry.transaction = transaction
    try:
        yield
    finally:
        del registry.transaction


# What is made, and in which order.


def test_deleted_after_copy_and_record(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    assert resolve(client, ORIGINAL).status_code == 200
    seen: list[list[dict[str, Any]]] = []

    def deleting(request: httpx.Request) -> httpx.Response:
        seen.append(records(pool))  # what SQL holds when the DELETE is sent
        assert len(grafana.posted) == 1
        grafana.original.respond(404)  # Grafana has no original from now on
        return httpx.Response(204)

    grafana.delete(ORIGINAL).mock(side_effect=deleting)

    response = migrate(client, team_id, **TO_DST)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "copy": {"uid": COPY, "title": "Checkout latency-v2"},
        "copy_url": f"{GRAFANA}/alerting/grafana/{COPY}/view",
        "folder": {"uid": DST, "title": "Checkout V2", "url": f"{GRAFANA}/dashboards/f/{DST}/"},
        "original_deleted": True,
        "warning": None,
    }
    # The original is read, the copy is made, then the original is deleted: once each.
    order = calls(grafana)
    read, post = (
        order.index(f"GET {RULES.removeprefix(GRAFANA)}/{ORIGINAL}"),
        order.index(POST_COPY),
    )
    assert read < post < order.index(DELETE_ORIGINAL)
    assert grafana.writes() == [POST_COPY, DELETE_ORIGINAL]
    # Its row was there, not yet marked, when the DELETE was sent (GR-1, ED-7); now it is marked.
    [before] = seen
    assert [(row["created_uid"], row["deleted_original"]) for row in before] == [(COPY, False)]
    [row] = records(pool)
    assert (row["created_via"], row["folder_uid"], row["deleted_original"]) == (
        "clone-and-delete",
        SRC,
        True,
    )
    # The audit names the rule and who, and no field (NF-6).
    [change] = audited()
    assert change == {
        "rule_uid": ORIGINAL,
        "rule_title": "Checkout latency",
        "folder_uid": SRC,
        "team_id": team_id,
        "action": "delete_original",
        "fields": None,
        "reopened_original_uid": None,
        "changed_by": "alice",
    }
    # The original left the cache with the DELETE (NF-2): resolving it asks Grafana, which has none.
    assert error(resolve(client, ORIGINAL))[:2] == (404, "rule_deleted")


def test_the_lock_is_held_while_the_original_is_deleted(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
) -> None:
    during: list[int] = []

    def deleting(request: httpx.Request) -> httpx.Response:
        during.append(lock_probe(pool))
        return httpx.Response(204)

    grafana.delete(ORIGINAL).mock(side_effect=deleting)

    assert migrate(client, team_id, **TO_DST).json()["original_deleted"] is True

    assert during == [-1]  # held during the DELETE, so a second migration waits (GR-4)
    assert lock_probe(pool) == 0  # and released after it


def test_clone_without_delete_touches_nothing_else(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    response = migrate(client, team_id, delete_original=False)

    assert (response.json()["original_deleted"], response.json()["warning"]) == (False, None)
    assert grafana.writes() == [POST_COPY]
    assert [row["deleted_original"] for row in records(pool)] == [False]
    assert audited() == []


# What is refused before anything changes.


def test_no_source_edit_nothing_made(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], SRC)
    mock_permissions(mock, [grant("Edit", builtInRole="Editor")], DST)
    editor = sign_in("Editor")

    response = migrate(editor, team_id, **TO_DST)

    assert error(response) == (403, "folder_access", "This rule requires Grafana folder access.")
    assert grafana.writes() == []  # not the copy either
    assert records(pool) == []
    assert audited() == []


def test_original_already_gone(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    grafana.original.respond(404)

    response = migrate(client, team_id, **TO_DST)

    assert error(response) == (
        409,
        "unavailable",
        "This rule is no longer available for creation or migration.",
    )
    assert grafana.writes() == []
    assert records(pool) == []
    assert audited() == []


# What fails at the DELETE.


@pytest.mark.parametrize("status", [500, 403, 409])
def test_delete_fails_warning(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    caplog.set_level(logging.DEBUG)
    assert resolve(client, ORIGINAL).status_code == 200
    grafana.delete(ORIGINAL).respond(status, json={"message": SECRET_LABEL})

    response = migrate(client, team_id, **TO_DST)

    assert response.status_code == 200, response.text
    assert response.json()["copy"] == {"uid": COPY, "title": "Checkout latency-v2"}
    assert (response.json()["original_deleted"], response.json()["warning"]) == (False, NOT_DELETED)
    assert SECRET_LABEL not in response.text
    assert "was not deleted" in caplog.text  # the failure was logged, by status and path only
    for secret in (SECRET_LABEL, ADMIN_TOKEN):
        assert secret not in caplog.text
    # The copy and its record stay; the original is not marked or audited.
    [row] = records(pool)
    assert (row["created_uid"], row["created_via"], row["deleted_original"]) == (
        COPY,
        "clone-and-delete",
        False,
    )
    assert audited() == []
    # The rule is migrated once (GR-4). A paste reads the one rule: once Grafana has it no more,
    # it is deleted.
    assert error(migrate(client, team_id, **TO_DST))[1] == "already_migrated"
    assert error(resolve(client, ORIGINAL))[1] == "already_migrated"
    grafana.original.respond(404)
    assert error(resolve(client, ORIGINAL))[1] == "rule_deleted"


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("slow"), httpx.ConnectError("down")])
def test_delete_transport_failure_warning(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
    failure: httpx.TransportError,
) -> None:
    grafana.delete(ORIGINAL).mock(side_effect=failure)

    response = migrate(client, team_id, **TO_DST)

    assert response.status_code == 200, response.text
    assert (response.json()["original_deleted"], response.json()["warning"]) == (False, NOT_DELETED)
    [row] = records(pool)
    assert (row["created_uid"], row["deleted_original"]) == (COPY, False)
    assert audited() == []


def test_delete_not_found_counts_as_deleted(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    grafana.delete(ORIGINAL).respond(404)  # someone deleted it meanwhile

    response = migrate(client, team_id, **TO_DST)

    assert response.status_code == 200, response.text
    assert (response.json()["original_deleted"], response.json()["warning"]) == (True, None)
    assert [row["deleted_original"] for row in records(pool)] == [True]
    assert [change["action"] for change in audited()] == ["delete_original"]


# What fails after the DELETE: Grafana and the copy are right, so the answer is "deleted" (LM-1).


def test_record_update_fails_still_deleted(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    deleted = grafana.delete(ORIGINAL)

    with second_registry_write_fails(client):
        response = migrate(client, team_id, values={**VALUES, "message": SECRET_VALUE}, **TO_DST)

    assert response.status_code == 200, response.text
    assert (response.json()["original_deleted"], response.json()["warning"]) == (True, None)
    assert deleted.call_count == 1
    [row] = records(pool)
    assert row["deleted_original"] is False  # the update failed; the copy's row is there
    assert [change["action"] for change in audited()] == ["delete_original"]  # and was audited
    failed = [r for r in caplog.records if "record update" in r.getMessage()]
    assert [r.levelno for r in failed] == [logging.ERROR]
    assert f"{ORIGINAL} (row " in failed[0].getMessage()
    for secret in (SECRET_LABEL, SECRET_VALUE, ADMIN_TOKEN):
        assert secret not in caplog.text


def test_audit_fails_still_deleted(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(**_: Any) -> None:
        raise DatabaseUnavailableError

    client.app.state.services.rule_changes.record = broken  # type: ignore[attr-defined]
    grafana.delete(ORIGINAL)
    caplog.set_level(logging.DEBUG)

    try:
        response = migrate(client, team_id, **TO_DST)
    finally:
        del client.app.state.services.rule_changes.record  # type: ignore[attr-defined]

    assert response.status_code == 200, response.text
    assert (response.json()["original_deleted"], response.json()["warning"]) == (True, None)
    assert [row["deleted_original"] for row in records(pool)] == [True]  # still marked
    assert audited() == []
    assert any("audit" in r.getMessage() and r.levelno == logging.ERROR for r in caplog.records), (
        caplog.text
    )


# What the screens show after.


def test_original_shows_migrated_and_keeps_rule(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
) -> None:
    """The rule page of a deleted original reads Migrated (RS-3), though it fired in no week."""
    page = f"/api/rules/{ORIGINAL}"
    assert client.get(page, params={"team": team_id}).json()["rule"]["state"] == (
        "ready_to_migrate"
    )  # the rule list is cached, with the original in it
    grafana.delete(ORIGINAL)

    response = migrate(client, team_id, delete_original=True)
    assert response.json()["original_deleted"] is True
    # Grafana now lists the copy and not the original, so a refresh of the list would agree.
    grafana.original.respond(404)
    grafana.serve(*grafana.posted)
    shown = client.get(page, params={"team": team_id})

    assert shown.status_code == 200, shown.text  # not 404 `rule_deleted`
    assert (shown.json()["rule"]["state"], shown.json()["rule"]["title"]) == (
        "migrated",
        "Checkout latency",  # the registry's title: Grafana has no rule
    )
    assert shown.json()["migration"]["migrated"]["copy_uid"] == COPY
    assert shown.json()["labels"] == []  # nothing of the rule is read once it is gone
    assert SECRET_LABEL not in shown.text
