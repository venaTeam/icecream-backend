"""Migrate a rule once (ICE-17 Task 4) on a real SQL Server (`icecream_it`, or `SQL_TEST_DATABASE`),
with Grafana and the compliance service faked over HTTP. Each step that can fail is a test.

Every row these tests write starts with `icecream-mig-` and a random part of this run: teams,
a run with its publication and alerts, and registry rows, deleted by that prefix before and after
each test. Run with `pytest -m integration -rs tests/integration/test_migrate.py`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool, connect
from fastapi.testclient import TestClient

from icecream.actions import lock
from icecream.actions import migrate as migrate_action
from icecream.config import Settings
from icecream.contract.models import MigrateIn, TeamIn, TeamLinkIn
from icecream.deps import Caller
from icecream.errors import RegistryUnavailableError
from icecream.main import create_app
from icecream.session.store import SessionData
from icecream.sql import open_pool
from icecream.states import Bit
from icecream.teams import TeamStore
from tests.conftest import (
    ADMIN_TOKEN,
    COMPLIANCE,
    GRAFANA,
    RULES,
    FakeClock,
    login,
    mock_login,
    mock_permissions,
    mock_ruler,
)
from tests.fakes import MemorySessionStore
from tests.test_permissions import grant
from tests.test_standard_fields import REAL_SCHEMA

pytestmark = pytest.mark.integration

RUN = secrets.token_hex(3)
PREFIX = f"icecream-mig-{RUN}-"
SRC, DST = f"{PREFIX}src", f"{PREFIX}dst"
FOLDER_TITLES = {SRC: "Checkout API", DST: "Checkout V2"}
ORIGINAL, COPY = f"{PREFIX}lat", f"{PREFIX}lat-copy"
UPDATED = "2026-03-04T05:06:07Z"
SECRET_LABEL = "s3cr3t-label-value"
SECRET_VALUE = "s3cr3t-form-value"
POLICY = "Appchi - checkout"
SECOND_POLICY = "Appchi - cart"  # mapped second: never the copy's operator
# A v2 form: the required fields and one with allowed values. Never `Send-Alert` or the operator.
VALUES = {
    "site": "dc1",
    "component": "gateway",
    "application": "Checkout",
    "message": "Latency is high",
    "severity": "critical",
}
NOT_CREATED = "The v2 rule could not be created. The original is still in Grafana."
NEW_UID = migrate_action.new_uid


@pytest.fixture(autouse=True)
def copy_uids(monkeypatch: pytest.MonkeyPatch) -> None:
    """The copies' uids, in the order they are chosen: COPY, then COPY2, COPY3, ..."""
    uids = iter([COPY, *(f"{COPY}{n}" for n in range(2, 10))])
    monkeypatch.setattr(migrate_action, "new_uid", lambda: next(uids))


@pytest.fixture
def sql_settings(settings: Settings) -> Settings:
    return replace(settings, sql_database=load_sql_config().test_database)


def clean(pool: WebDatabasePool) -> None:
    like = {"p": f"icecream-mig-{RUN}%"}
    with pool.connect() as db, db.transaction():
        db.execute("DELETE FROM review_publications WHERE run_id LIKE :p", like)
        db.execute("DELETE FROM runs WHERE run_id LIKE :p", like)  # and its alerts
        db.execute("DELETE FROM team_links WHERE l3_team_id LIKE :p OR l2_team_id LIKE :p", like)
        for table in ("team_operators", "team_folders", "team_changes", "teams"):
            db.execute(f"DELETE FROM {table} WHERE team_id LIKE :p", like)
        db.execute(
            """DELETE FROM rule_migrations
               WHERE original_uid LIKE :p OR created_uid LIKE :p OR folder_uid LIKE :p""",
            like,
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


@pytest.fixture
def sign_in(
    sql_settings: Settings, mock: respx.MockRouter, pool: WebDatabasePool
) -> Iterator[Callable[[str], TestClient]]:
    clock = FakeClock()
    app = create_app(sql_settings, clock=clock, sessions=MemorySessionStore(sql_settings, clock))
    with TestClient(app) as test_client:

        def sign(role: str = "Admin") -> TestClient:
            mock_login(mock, role=role)
            assert login(test_client).status_code == 200
            return test_client

        yield sign


@pytest.fixture
def client(sign_in: Callable[[str], TestClient]) -> TestClient:
    return sign_in("Admin")  # an org Admin may Edit every folder


@pytest.fixture
def team_id(pool: WebDatabasePool) -> str:
    record = TeamStore(pool, GRAFANA).create(
        TeamIn(
            name=f"Icecream Mig {RUN}",
            v1_operators=[],
            v2_operators=[POLICY, SECOND_POLICY],
            folders=[f"{GRAFANA}/dashboards/f/{SRC}/x"],
        ),
        "alice",
    )
    return record.team_id


@pytest.fixture
def bare_team_id(pool: WebDatabasePool) -> str:
    """A team the admins mapped no v2 operator to (G-2: TX-3, nothing is made)."""
    record = TeamStore(pool, GRAFANA).create(
        TeamIn(
            name=f"Icecream Mig {RUN} Bare",
            v1_operators=[],
            v2_operators=[],
            folders=[f"{GRAFANA}/dashboards/f/{SRC}/x"],
        ),
        "alice",
    )
    return record.team_id


def linked_team(pool: WebDatabasePool, *ops_v2: str) -> str:
    """An LVL3 team (own V1 operator STREAMING) served by an LVL2 team that maps CLOUD-OPS to
    `ops_v2`."""
    store = TeamStore(pool, GRAFANA)
    ops = store.create(
        TeamIn(
            name=f"Icecream Mig {RUN} Ops",
            v1_operators=["CLOUD-OPS"],
            v2_operators=list(ops_v2),
            folders=[],
            level="L2",
        ),
        "alice",
    )
    strm = store.create(
        TeamIn(
            name=f"Icecream Mig {RUN} Strm",
            v1_operators=["STREAMING"],
            v2_operators=["Appchi - streaming"],
            folders=[f"{GRAFANA}/dashboards/f/{SRC}/x"],
            level="L3",
            links=[TeamLinkIn(team_id=ops.team_id)],
        ),
        "alice",
    )
    return strm.team_id


def original_rule(**extra: Any) -> dict[str, Any]:
    return {
        "id": 7,
        "uid": ORIGINAL,
        "orgID": 1,
        "title": "Checkout latency",
        "folderUID": SRC,
        "ruleGroup": "checkout-group",
        "condition": "C",
        "data": [{"refId": "A", "datasourceUid": "prom", "model": {"expr": "rate(x[5m])"}}],
        "for": "5m",
        "noDataState": "OK",
        "execErrState": "Error",
        "labels": {"team": "ops", "object": "gateway", "secret": SECRET_LABEL},
        "annotations": {"summary": "Latency", "message": "Old message"},
        "provenance": "",
        "updated": UPDATED,
        **extra,
    }


class Grafana:
    """The original, each folder's rules, the folders, the copies POSTed and the compliance
    service."""

    def __init__(self, mock: respx.MockRouter) -> None:
        self.mock = mock
        self.original = mock.get(f"{RULES}/{ORIGINAL}").respond(json=original_rule())
        self.listed = [original_rule()]  # what each folder holds, for a team's read
        self.ruler, _ = mock_ruler(mock, self.listed, {}, others_404=False)
        self.posted: list[dict[str, Any]] = []
        self.post = mock.post(RULES).mock(side_effect=self._create)
        self.copies: dict[str, respx.Route] = {}
        self.deletes: dict[str, respx.Route] = {}
        mock.get(f"{COMPLIANCE}/api/v1/standard/schema").respond(json=REAL_SCHEMA)
        for uid, title in FOLDER_TITLES.items():
            mock.get(f"{GRAFANA}/api/folders/{uid}").respond(json={"uid": uid, "title": title})

    def serve(self, *rules: dict[str, Any]) -> None:
        """Grafana holds these rules now, in their folders."""
        self.listed[:] = rules

    def _create(self, request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        uid = sent["uid"]  # the provisioning API keeps the uid it is sent
        rule = {**sent, "updated": UPDATED}
        self.posted.append(rule)
        self.listed.append(rule)
        self.copy(uid).respond(json=rule)  # Grafana has it from now on
        return httpx.Response(201, json=rule)

    def copy(self, uid: str = COPY) -> respx.Route:
        if uid not in self.copies:
            self.copies[uid] = self.mock.get(f"{RULES}/{uid}")
        return self.copies[uid]

    def delete(self, uid: str = COPY) -> respx.Route:
        """The DELETE of a rule: by default 204, and Grafana has the rule no more."""
        if uid not in self.deletes:
            self.deletes[uid] = self.mock.delete(f"{RULES}/{uid}").mock(
                side_effect=partial(self._delete, uid)
            )
        return self.deletes[uid]

    def _delete(self, uid: str, _request: httpx.Request) -> httpx.Response:
        self.gone(uid)
        return httpx.Response(204)

    def gone(self, uid: str = COPY) -> None:
        """Grafana has the rule no more: its read is 404 and no folder holds it."""
        (self.original if uid == ORIGINAL else self.copy(uid)).respond(404)
        self.listed[:] = [rule for rule in self.listed if rule["uid"] != uid]

    def writes(self) -> list[str]:
        """Every call that would change Grafana."""
        return [
            f"{call.request.method} {call.request.url.path}"
            for call in self.mock.calls
            if call.request.method in ("POST", "PUT", "DELETE")
        ]


@pytest.fixture
def grafana(mock: respx.MockRouter) -> Grafana:
    return Grafana(mock)


def body(team_id: str, **extra: Any) -> dict[str, Any]:
    return {"team": team_id, "values": VALUES, "updated": UPDATED, **extra}


def migrate(http: TestClient, team_id: str, **extra: Any) -> httpx.Response:
    return http.post(f"/api/rules/{ORIGINAL}/migrate", json=body(team_id, **extra))


def resolve(http: TestClient, url: str) -> httpx.Response:
    return http.post("/api/rules/resolve", json={"url": url})


def error(response: httpx.Response) -> tuple[int, str, str]:
    answer = response.json()
    return response.status_code, answer["error"], answer["message"]


def records(pool: WebDatabasePool) -> list[dict[str, Any]]:
    with pool.connect() as db:
        return db.query(
            """SELECT original_uid, original_title, created_uid, created_title, folder_uid,
                      deleted_original, created_via, migrated_by, team_id, source
               FROM rule_migrations WHERE original_uid = :uid ORDER BY id""",
            {"uid": ORIGINAL},
        )


@contextmanager
def registry_down(client: TestClient) -> Iterator[None]:
    """The registry's writes fail; its reads still work."""
    registry = client.app.state.services.registry  # type: ignore[attr-defined]

    def broken() -> None:
        raise RegistryUnavailableError

    registry.transaction = broken
    try:
        yield
    finally:
        del registry.transaction


# What is made.


def test_copy_matches_original(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    assert resolve(client, ORIGINAL).status_code == 200  # the rule list is cached

    response = migrate(client, team_id)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "copy": {"uid": COPY, "title": "Checkout latency-v2"},
        "copy_url": f"{GRAFANA}/alerting/grafana/{COPY}/view",
        "folder": {"uid": SRC, "title": "Checkout API", "url": f"{GRAFANA}/dashboards/f/{SRC}/"},
        "original_deleted": False,
        "warning": None,
    }
    [sent] = grafana.posted
    original = original_rule()
    # Query, condition, group and timing are the original's (GR-1).
    for key in ("data", "condition", "ruleGroup", "for", "noDataState", "execErrState"):
        assert sent[key] == original[key]
    assert sent["title"] == "Checkout latency-v2"
    assert sent["folderUID"] == SRC
    # Labels only from the form; the original's other labels are not copied.
    assert sent["labels"] == {**{k: v for k, v in VALUES.items() if k != "message"},
                              POLICY: "true", "Send-Alert": "true"}  # fmt: skip
    # The original's annotations with the form's over them.
    assert sent["annotations"] == {"summary": "Latency", "message": "Latency is high"}
    assert grafana.post.calls.last.request.headers["X-Disable-Provenance"] == "true"
    assert records(pool) == [
        {
            "original_uid": ORIGINAL,
            "original_title": "Checkout latency",
            "created_uid": COPY,
            "created_title": "Checkout latency-v2",
            "folder_uid": SRC,
            "deleted_original": False,
            "created_via": "clone",
            "migrated_by": "alice",
            "team_id": team_id,
            "source": "icecream",
        }
    ]
    # Resolving the copy reads it, as one rule.
    reads = grafana.copy().call_count
    assert resolve(client, COPY).json()["schema"] == "v2"
    assert grafana.copy().call_count == reads + 1


def test_another_folder(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    response = migrate(client, team_id, folder_url=f"{GRAFANA}/dashboards/f/{DST}/checkout-v2")

    assert response.status_code == 200, response.text
    assert response.json()["folder"] == {
        "uid": DST,
        "title": "Checkout V2",
        "url": f"{GRAFANA}/dashboards/f/{DST}/",
    }
    assert grafana.posted[0]["folderUID"] == DST
    # A clone records its destination (A7).
    assert [row["folder_uid"] for row in records(pool)] == [DST]


def test_migrate_and_delete_records_the_source_folder(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    # The delete itself is test_migrate_and_delete.py's.
    grafana.delete(ORIGINAL)

    response = migrate(
        client, team_id, folder_url=f"{GRAFANA}/dashboards/f/{DST}/x", delete_original=True
    )

    assert response.status_code == 200, response.text
    assert (response.json()["original_deleted"], response.json()["warning"]) == (True, None)
    [row] = records(pool)
    assert (row["created_via"], row["folder_uid"]) == ("clone-and-delete", SRC)
    assert grafana.writes() == [
        f"POST {RULES.removeprefix(GRAFANA)}",
        f"DELETE {RULES.removeprefix(GRAFANA)}/{ORIGINAL}",
    ]


def migrate_as(
    client: TestClient, team_id: str, *, created_via: str | None, delete_original: bool = False
) -> None:
    """The action itself, as another surface calls it, on the app's own loop and services."""
    form = MigrateIn(
        team=team_id,
        values=VALUES,
        folder_url=f"{GRAFANA}/dashboards/f/{DST}/x",
        delete_original=delete_original,
        updated=UPDATED,
    )
    who = Caller(session=None, data=SessionData(login="alice", org_role="Admin"))  # type: ignore[arg-type]
    client.portal.call(  # type: ignore[union-attr]
        partial(
            migrate_action.migrate,
            client.app.state.services,  # type: ignore[attr-defined]
            who,
            ORIGINAL,
            form,
            created_via=created_via,
        )
    )


@pytest.mark.parametrize("via", ["assistant", "request"])
def test_created_via_is_recorded_as_given(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str, via: str
) -> None:
    migrate_as(client, team_id, created_via=via)

    [row] = records(pool)
    assert (row["created_via"], row["team_id"]) == (via, team_id)
    assert (row["folder_uid"], row["deleted_original"]) == (DST, False)  # the destination (A7)
    assert grafana.writes() == [f"POST {RULES.removeprefix(GRAFANA)}"]  # the original stays


def test_without_created_via_the_values_are_unchanged(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.delete(ORIGINAL)
    migrate_as(client, team_id, created_via=None)
    grafana.gone()  # the copy is deleted in Grafana: the original can migrate again
    migrate_as(client, team_id, created_via=None, delete_original=True)

    assert [row["created_via"] for row in records(pool)] == ["clone", "clone-and-delete"]


def test_the_route_ignores_a_created_via_in_the_body(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    assert migrate(client, team_id, created_via="assistant").status_code == 200

    assert [row["created_via"] for row in records(pool)] == ["clone"]


# What is refused before anything changes.


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"values": {**VALUES, "severity": "bogus"}}, (400, "invalid_values")),
        ({"values": {**VALUES, "site": " "}}, (400, "missing_fields")),
        ({"folder_url": "https://evil.test/dashboards/f/x/y"}, (400, "folder_url")),
        ({"team": "icecream-mig-nobody"}, (404, "not_found")),
    ],
)
def test_wrong_value_refused(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    change: dict[str, Any],
    expected: tuple[int, str],
) -> None:
    response = client.post(f"/api/rules/{ORIGINAL}/migrate", json={**body(team_id), **change})

    assert error(response)[:2] == expected
    assert grafana.writes() == []
    assert records(pool) == []


def test_wrong_value_names_the_field(client: TestClient, grafana: Grafana, team_id: str) -> None:
    response = migrate(client, team_id, values={**VALUES, "severity": "bogus"})
    assert response.json()["fields"] == {"severity": "“bogus” is not an allowed value"}
    assert error(migrate(client, team_id, folder_url="nope")) == (
        400,
        "folder_url",
        "Paste the folder's URL from Grafana; it contains /dashboards/f/.",
    )


def test_body_policy_is_ignored_and_the_first_mapped_operator_written(
    client: TestClient, grafana: Grafana, team_id: str
) -> None:
    """G-2: the body has no policy, and one that is sent is ignored (two are mapped)."""
    response = migrate(client, team_id, policy="Appchi - other")

    assert response.status_code == 200, response.text
    [sent] = grafana.posted
    assert {k for k in sent["labels"] if k.startswith("Appchi - ")} == {POLICY}


def test_team_without_operator_is_400_no_operator_and_nothing_written(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, bare_team_id: str
) -> None:
    response = migrate(client, bare_team_id)

    assert error(response) == (400, "no_operator", "No v2 operator mapped")
    assert grafana.writes() == []
    assert records(pool) == []


@pytest.mark.parametrize(
    ("operator", "written"),
    [
        ("CLOUD-OPS", "Appchi - cloud-ops"),
        ("STREAMING", "Appchi - streaming"),
        (None, "Appchi - streaming"),
    ],
)
def test_the_copy_keeps_the_operator_its_v1_rule_sends_to(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    operator: str | None,
    written: str,
) -> None:
    """A rule carrying the linked LVL2 team's V1 operator gets that team's V2 operator; the
    team's own, or none, keeps the team's own."""
    team = linked_team(pool, "Appchi - cloud-ops")
    labels = {"team": "ops"} | ({"operator": operator} if operator else {})
    grafana.original.respond(json=original_rule(labels=labels))

    response = migrate(client, team)

    assert response.status_code == 200, response.text
    [sent] = grafana.posted
    assert {k for k in sent["labels"] if k.startswith("Appchi - ")} == {written}


def test_a_linked_lvl2_team_without_a_v2_operator_is_no_operator(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool
) -> None:
    team = linked_team(pool)
    grafana.original.respond(json=original_rule(labels={"operator": "CLOUD-OPS"}))

    response = migrate(client, team)

    assert error(response) == (400, "no_operator", "No v2 operator mapped")
    assert grafana.writes() == []
    assert records(pool) == []


def test_v2_original_refused(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.original.respond(json=original_rule(labels={POLICY: "true", "team": "ops"}))

    assert error(migrate(client, team_id)) == (
        409,
        "unavailable",
        "This rule is no longer available for creation or migration.",
    )
    assert grafana.writes() == []
    assert records(pool) == []


def test_changed_refused(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    response = migrate(client, team_id, updated="2026-01-01T00:00:00Z")

    assert error(response) == (
        409,
        "changed",
        "This rule changed in Grafana after you opened it. Load it again to see the changes.",
    )
    assert grafana.writes() == []
    assert records(pool) == []


def test_original_gone_refused(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.original.respond(404)

    assert error(migrate(client, team_id)) == (
        409,
        "unavailable",
        "This rule is no longer available for creation or migration.",
    )
    assert grafana.writes() == []


def test_title_exists_nothing_changes(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    existing = {**original_rule(), "uid": f"{PREFIX}other", "title": "Checkout latency-v2"}
    grafana.serve(original_rule(), existing)

    response = migrate(client, team_id)

    assert error(response) == (
        409,
        "title_exists",
        "“Checkout latency-v2” already exists in Checkout API.",
    )
    assert grafana.writes() == []  # the existing rule is not overwritten (GR-3)
    assert records(pool) == []


def gets(grafana: Grafana, start: int) -> list[str]:
    """The paths Grafana was asked to GET since call `start`."""
    return [
        call.request.url.path for call in grafana.mock.calls[start:] if call.request.method == "GET"
    ]


def test_title_check_reads_only_the_destination_folder(
    client: TestClient, grafana: Grafana, team_id: str
) -> None:
    start = len(grafana.mock.calls)

    response = migrate(client, team_id, folder_url=f"{GRAFANA}/dashboards/f/{DST}/x")

    assert response.status_code == 200, response.text
    read = gets(grafana, start)
    assert [path for path in read if "/api/ruler/" in path] == [
        f"/api/ruler/grafana/api/v1/rules/{DST}"
    ]
    assert "/api/v1/provisioning/alert-rules" not in read  # never the full list


def test_new_copy_is_listed_at_once_after_migrate(
    client: TestClient, grafana: Grafana, team_id: str
) -> None:
    """The team's Rules screen read SRC once; the copy is put in that read, not read again."""
    assert client.get(f"/api/teams/{team_id}/rules").status_code == 200
    assert migrate(client, team_id).status_code == 200
    start = len(grafana.mock.calls)

    response = client.get(f"/api/teams/{team_id}/rules")

    assert response.status_code == 200
    rows = {row["uid"]: row for s in response.json()["sections"] for row in s["rules"]}
    assert rows[ORIGINAL]["state"] == "migrated" and COPY in rows
    assert gets(grafana, start) == []  # no second folder read


def test_same_title_in_another_folder_is_no_conflict(
    client: TestClient, grafana: Grafana, team_id: str
) -> None:
    elsewhere = {**original_rule(), "uid": f"{PREFIX}other", "title": "Checkout latency-v2"}
    grafana.serve(original_rule(), {**elsewhere, "folderUID": DST})

    assert migrate(client, team_id).status_code == 200


def test_no_destination_edit(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
) -> None:
    mock_permissions(mock, [grant("Edit", builtInRole="Editor")], SRC)
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], DST)
    editor = sign_in("Editor")

    response = migrate(editor, team_id, folder_url=f"{GRAFANA}/dashboards/f/{DST}/x")

    assert error(response) == (
        403,
        "folder_access",
        "The destination requires Grafana folder access.",
    )
    assert grafana.writes() == []
    assert records(pool) == []


def test_no_source_edit_to_delete_it(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    team_id: str,
) -> None:
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], SRC)
    mock_permissions(mock, [grant("Edit", builtInRole="Editor")], DST)
    editor = sign_in("Editor")

    response = migrate(
        editor, team_id, folder_url=f"{GRAFANA}/dashboards/f/{DST}/x", delete_original=True
    )

    assert error(response) == (403, "folder_access", "This rule requires Grafana folder access.")
    assert grafana.writes() == []


def test_no_source_view_says_nothing_of_the_rule(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    client: TestClient,
    grafana: Grafana,
    team_id: str,
) -> None:
    assert migrate(client, team_id).status_code == 200  # migrated, by an admin
    mock_permissions(mock, [], SRC)
    mock_permissions(mock, [grant("Edit", builtInRole="Editor")], DST)
    editor = sign_in("Editor")

    # Not "already migrated" with its title: the caller may not see the rule (GR-2).
    response = migrate(editor, team_id, folder_url=f"{GRAFANA}/dashboards/f/{DST}/x")

    assert error(response) == (403, "folder_access", "This rule requires Grafana folder access.")
    assert len(grafana.posted) == 1


def test_a_rule_with_no_folder_grants_nothing(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    """An answer without `folderUID` is 403 as for an edit, not a 500."""
    grafana.original.respond(json={k: v for k, v in original_rule().items() if k != "folderUID"})

    assert error(migrate(client, team_id)) == (
        403,
        "folder_access",
        "This rule requires Grafana folder access.",
    )
    assert grafana.writes() == []
    assert records(pool) == []


# What fails after the checks.


def test_the_copys_uid_is_chosen_before_the_post(
    client: TestClient, grafana: Grafana, team_id: str
) -> None:
    assert migrate(client, team_id).status_code == 200
    assert json.loads(grafana.post.calls.last.request.content)["uid"] == COPY
    for _ in range(50):
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,40}", NEW_UID())  # a uid Grafana takes
    assert NEW_UID() != NEW_UID()


def test_create_fails(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.post.mock(side_effect=None).respond(500, json={"message": "boom"})
    removed = grafana.delete().respond(404)  # a 5xx may come after the save: it was not

    assert error(migrate(client, team_id)) == (502, "create_failed", NOT_CREATED)
    assert removed.call_count == 1
    assert records(pool) == []


def test_create_refused_deletes_nothing(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.post.mock(side_effect=None).respond(400, json={"message": "bad rule"})

    assert error(migrate(client, team_id)) == (502, "create_failed", NOT_CREATED)
    assert grafana.writes() == [f"POST {RULES.removeprefix(GRAFANA)}"]


def saved_then_timed_out(grafana: Grafana) -> None:
    def create(request: httpx.Request) -> httpx.Response:
        grafana._create(request)
        raise httpx.ReadTimeout("slow", request=request)

    grafana.post.mock(side_effect=create)


def test_timeout_after_save_removes_copy(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    saved_then_timed_out(grafana)
    grafana.delete()

    assert error(migrate(client, team_id)) == (502, "create_failed", NOT_CREATED)
    assert grafana.writes() == [
        f"POST {RULES.removeprefix(GRAFANA)}",
        f"DELETE {RULES.removeprefix(GRAFANA)}/{COPY}",
    ]
    assert records(pool) == []


def test_timeout_and_undo_fail_names_copy(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    saved_then_timed_out(grafana)
    grafana.delete().respond(500)

    assert error(migrate(client, team_id)) == (
        502,
        "create_and_undo_failed",
        "The v2 rule “Checkout latency-v2” may have been created in Grafana and could not be "
        "removed. Check the folder in Grafana, delete it if it is there, then try again.",
    )
    assert records(pool) == []


@pytest.mark.parametrize("answer", [{}, {"uid": COPY, "title": None}, []])
def test_answer_lacking_fields_uses_what_was_sent(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str, answer: Any
) -> None:
    grafana.post.mock(side_effect=None).respond(201, json=answer)

    response = migrate(client, team_id)

    assert response.status_code == 200, response.text
    assert response.json()["copy"] == {"uid": COPY, "title": "Checkout latency-v2"}
    assert [(row["created_uid"], row["created_title"]) for row in records(pool)] == [
        (COPY, "Checkout latency-v2")
    ]


def test_record_fails_copy_deleted(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    deleted = grafana.delete()
    assert resolve(client, ORIGINAL).status_code == 200  # the rule list is cached

    with registry_down(client):
        response = migrate(client, team_id)

    assert error(response) == (503, "record_failed", NOT_CREATED)
    assert deleted.call_count == 1
    assert records(pool) == []
    # The copy is gone from the cache too: resolving it asks Grafana, which has none.
    grafana.copy().respond(404)
    assert resolve(client, COPY).status_code == 404


def test_record_and_undo_fail_names_copy(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.delete().respond(500)

    with registry_down(client):
        response = migrate(client, team_id)

    assert error(response) == (
        503,
        "record_and_undo_failed",
        "The v2 rule “Checkout latency-v2” was created in Grafana but could not be recorded or "
        "removed. Delete it in Grafana, then try again.",
    )
    # The original is untouched (GR-5): no write but the copy's POST and its DELETE.
    assert grafana.writes() == [
        f"POST {RULES.removeprefix(GRAFANA)}",
        f"DELETE {RULES.removeprefix(GRAFANA)}/{COPY}",
    ]
    assert records(pool) == []


# Once.


def test_two_at_once_one_copy(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    """Two requests at once, against SQL Server's own application lock: the first holds it while
    Grafana takes its time over the POST; the second waits, then finds the copy (GR-4)."""
    posting = threading.Event()

    async def slow_create(request: httpx.Request) -> httpx.Response:
        posting.set()
        await asyncio.sleep(1.5)
        return grafana._create(request)

    grafana.post.mock(side_effect=slow_create)
    answers: list[httpx.Response] = []

    def press() -> None:
        answers.append(migrate(client, team_id))

    first = threading.Thread(target=press)
    first.start()
    assert posting.wait(10)
    second = threading.Thread(target=press)  # the first is inside the lock, in its POST
    second.start()
    first.join(30)
    second.join(30)

    assert sorted(response.status_code for response in answers) == [200, 409]
    refused = next(response for response in answers if response.status_code == 409)
    assert error(refused)[1] == "already_migrated"
    assert error(refused)[2].startswith("“Checkout latency” was already migrated on ")
    assert grafana.post.call_count == 1
    assert len(records(pool)) == 1


def test_lock_wait_times_out(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Someone else holds the rule's lock: after the wait, 409 `migration_running`."""
    monkeypatch.setattr(lock, "LOCK_TIMEOUT_MS", 200)
    # Its own session, closed at the end of the block, which releases the lock.
    with connect(load_sql_config(), pool.database, autocommit=True) as other:
        held = other.query_one(
            """SET NOCOUNT ON; DECLARE @r INT;
               EXEC @r = sp_getapplock @Resource = :r, @LockMode = 'Exclusive',
                                       @LockOwner = 'Session';
               SELECT @r AS r""",
            {"r": f"icecream-migrate:{ORIGINAL}"},
        )
        assert held == {"r": 0}
        response = migrate(client, team_id)

    assert error(response) == (
        409,
        "migration_running",
        "Someone is migrating this rule right now. Try again in a moment.",
    )
    assert grafana.writes() == []


def test_copy_deleted_later_can_migrate_again(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    assert migrate(client, team_id).status_code == 200
    assert error(migrate(client, team_id))[1] == "already_migrated"

    grafana.gone()  # deleted in Grafana: the original is not migrated (LM-1)
    again = migrate(client, team_id)

    assert again.status_code == 200, again.text
    assert again.json()["copy"]["uid"] == f"{COPY}2"
    assert [row["created_uid"] for row in records(pool)] == [COPY, f"{COPY}2"]


def test_copy_check_that_fails_blocks(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    assert migrate(client, team_id).status_code == 200
    grafana.copy().respond(500)  # only a 404 means the copy is gone (A5)

    assert error(migrate(client, team_id))[:2] == (502, "grafana_unavailable")
    assert len(grafana.posted) == 1


def test_rule_in_delete_lane_migrates(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    """A rule whose review says Delete migrates like any other: no check result is read (MG-3)."""
    run_id, end, now = f"{PREFIX}w", datetime(2026, 11, 30), datetime(2026, 12, 1, 9, 0)
    with pool.connect() as db, db.transaction():
        db.execute(
            """INSERT INTO runs (run_id, run_at, team_id, team_display_name, window_start,
                                 window_end, registry_version, registry_sha256,
                                 registry_entry_snapshot, ruleset_version, prompt_version,
                                 llm_assessed, phase_derived, app_version, status, started_at,
                                 completed_at)
               VALUES (:run_id, :now, :team_id, N'Icecream It Mig', :start, :end, N'v', N'0',
                       N'{}', N'r', N'p', 1, N'phase_0', N'test', N'completed', :now, :now)""",
            {"run_id": run_id, "now": now, "team_id": team_id,
             "start": end - timedelta(days=7), "end": end},
        )  # fmt: skip
        db.execute(
            """INSERT INTO review_publications (run_id, team_id, window_start, window_end,
                                                published_at, published_by)
               VALUES (:run_id, :team_id, :start, :end, :now, N'it')""",
            {"run_id": run_id, "team_id": team_id,
             "start": end - timedelta(days=7), "end": end, "now": now},
        )  # fmt: skip
        db.execute(
            """INSERT INTO run_icecream_alerts (run_id, alert_id, alert_schema, application,
                                                key_field, component, message, rule_uid,
                                                problem_mask, checked, cycles, events,
                                                first_seen, last_seen)
               VALUES (:run_id, :alert_id, N'v1', N'app', N'k', NULL, NULL, :rule_uid,
                       :mask, 1, 2, 5, :now, :now)""",
            {"run_id": run_id, "alert_id": hashlib.sha256(run_id.encode()).digest(),
             "rule_uid": ORIGINAL, "mask": int(Bit.HEARTBEAT), "now": now},
        )  # fmt: skip
    form = client.get(f"/api/rules/{ORIGINAL}/form", params={"team": team_id}).json()
    assert form["rule"]["state"] == "delete_first"

    response = migrate(client, team_id)

    assert response.status_code == 200, response.text
    assert len(records(pool)) == 1


def test_logs_no_values(
    client: TestClient,
    grafana: Grafana,
    team_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    values = {**VALUES, "message": SECRET_VALUE}

    assert migrate(client, team_id, values=values).status_code == 200
    grafana.gone()
    grafana.delete(f"{COPY}2").respond(500)
    with registry_down(client):
        assert error(migrate(client, team_id, values=values))[1] == "record_and_undo_failed"
    grafana.gone(f"{COPY}2")  # deleted by hand, as the answer asked
    grafana.post.mock(side_effect=None).respond(500, json={"message": SECRET_LABEL})
    grafana.delete(f"{COPY}3").respond(404)
    assert error(migrate(client, team_id, values=values))[1] == "create_failed"

    assert caplog.records  # the failures were logged
    for secret in (SECRET_LABEL, SECRET_VALUE, ADMIN_TOKEN, "Latency"):
        assert secret not in caplog.text
