"""The card's create on a real SQL Server (A1): Icecream's own migrate, its lock and its teams,
with Grafana and the compliance service faked over HTTP.

Every row these tests write starts with `icecream-asst-` and a random part of this run, and is
deleted by that prefix before and after each test.
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.actions import migrate as migrate_action
from icecream.config import Settings
from icecream.contract.models import TeamIn
from icecream.main import create_app
from icecream.sql import open_pool
from icecream.teams import TeamStore
from tests.conftest import (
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
PREFIX = f"icecream-asst-{RUN}-"
FOLDER, ORIGINAL, COPY = f"{PREFIX}f", f"{PREFIX}broker", f"{PREFIX}broker-copy"
UPDATED = "2026-03-04T05:06:07Z"
POLICY = "Appchi - kafka"
SECRET_VALUE = "sk-ANNOTATION-canary"
# A card as the panel sends it, with no policy (G-2): `Send-Alert` is among its values (Task 6).
CARD: dict[str, Any] = {
    "values": {
        "Send-Alert": "true",
        "site": "dc1",
        "application": "kafka",
        "component": "broker",
        "message": SECRET_VALUE,
    },
    "updated": UPDATED,
}


@pytest.fixture(autouse=True)
def copy_uids(monkeypatch: pytest.MonkeyPatch) -> None:
    uids = iter([COPY, *(f"{COPY}{n}" for n in range(2, 10))])
    monkeypatch.setattr(migrate_action, "new_uid", lambda: next(uids))


def clean(pool: WebDatabasePool) -> None:
    like = {"p": f"icecream-asst-{RUN}%"}  # the team id too
    with pool.connect() as db, db.transaction():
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

        def sign(role: str) -> TestClient:
            mock_login(mock, role=role)
            assert login(test_client).status_code == 200
            return test_client

        yield sign


@pytest.fixture
def team_id(pool: WebDatabasePool) -> str:
    record = TeamStore(pool, GRAFANA).create(
        TeamIn(
            name=f"Icecream Asst {RUN}",  # its id is icecream-asst-<RUN>
            v1_operators=[],
            v2_operators=[POLICY],
            folders=[f"{GRAFANA}/dashboards/f/{FOLDER}/x"],
        ),
        "alice",
    )
    return record.team_id


def original_rule(**extra: Any) -> dict[str, Any]:
    return {
        "id": 7,
        "uid": ORIGINAL,
        "orgID": 1,
        "title": "Broker down",
        "folderUID": FOLDER,
        "ruleGroup": "kafka-group",
        "condition": "C",
        "data": [{"refId": "A", "datasourceUid": "prom", "model": {"expr": "up == 0"}}],
        "for": "5m",
        "labels": {"team": "ops", "object": "broker"},
        "annotations": {"summary": "Broker"},
        "provenance": "",
        "updated": UPDATED,
        **extra,
    }


class Grafana:
    def __init__(self, mock: respx.MockRouter) -> None:
        self.mock = mock
        self.original = mock.get(f"{RULES}/{ORIGINAL}").respond(json=original_rule())
        mock_ruler(mock, [original_rule()], {}, others_404=False)  # the title check's folder
        self.post = mock.post(RULES).mock(side_effect=self._create)
        self.delete = mock.delete(url__regex=rf"{RULES}/.*").respond(204)
        mock.get(f"{COMPLIANCE}/api/v1/standard/schema").respond(json=REAL_SCHEMA)
        mock.get(f"{GRAFANA}/api/folders/{FOLDER}").respond(json={"uid": FOLDER, "title": "Kafka"})
        mock.get(f"{GRAFANA}/api/search").respond(
            json=[{"uid": FOLDER, "title": "Kafka", "type": "dash-folder"}]
        )

    def _create(self, request: httpx.Request) -> httpx.Response:
        rule = {**json.loads(request.content), "updated": UPDATED}
        self.mock.get(f"{RULES}/{rule['uid']}").respond(json=rule)
        return httpx.Response(201, json=rule)

    def writes(self) -> list[str]:
        return [
            f"{call.request.method} {call.request.url.path}"
            for call in self.mock.calls
            if call.request.method in ("POST", "PUT", "DELETE")
        ]


@pytest.fixture
def grafana(mock: respx.MockRouter) -> Grafana:
    return Grafana(mock)


@pytest.fixture
def editor(sign_in: Callable[[str], TestClient], mock: respx.MockRouter) -> TestClient:
    """A person whose team may Edit the folder: not an org Admin."""
    mock_permissions(mock, [grant("Edit", teamId=7, team="ops")], FOLDER)
    return sign_in("Editor")


def create(http: TestClient, team_id: str, **change: Any) -> httpx.Response:
    return http.post(
        f"/api/assistant/migrations/{ORIGINAL}", json={**CARD, "team": team_id, **change}
    )


def rows(pool: WebDatabasePool) -> list[dict[str, Any]]:
    with pool.connect() as db:
        return db.query(
            """SELECT created_uid, folder_uid, deleted_original, created_via, migrated_by, team_id
               FROM rule_migrations WHERE original_uid = :uid ORDER BY id""",
            {"uid": ORIGINAL},
        )


def error(response: httpx.Response) -> tuple[int, str, str]:
    body = response.json()
    return response.status_code, body["error"], body["message"]


def test_the_card_migrates_as_the_person_and_keeps_the_original(
    editor: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    response = create(editor, team_id)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "copy": {"uid": COPY, "title": "Broker down-v2"},
        "copy_url": f"{GRAFANA}/alerting/grafana/{COPY}/view",
        "folder": {"uid": FOLDER, "title": "Kafka", "url": f"{GRAFANA}/dashboards/f/{FOLDER}/"},
        "original_deleted": False,
        "warning": None,
    }
    assert rows(pool) == [
        {
            "created_uid": COPY,
            "folder_uid": FOLDER,
            "deleted_original": False,
            "created_via": "assistant",
            "migrated_by": "alice",
            "team_id": team_id,
        }
    ]
    assert grafana.writes() == [f"POST {RULES.removeprefix(GRAFANA)}"]
    assert grafana.delete.call_count == 0
    # A card's values and annotations, and the session cookie, are never logged (NF-5, NF-6).
    logged = "\n".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
    assert SECRET_VALUE not in logged
    assert not [v for v in editor.cookies.values() if v in logged]


@pytest.mark.parametrize("sent", [{}, {"policy": "Appchi - x"}], ids=["no_policy", "old_card"])
def test_the_copy_has_the_teams_operator_whatever_the_card_says(
    editor: TestClient, grafana: Grafana, team_id: str, sent: dict[str, Any]
) -> None:
    """An older saved card still has a policy: accepted, and never read (G-2)."""
    response = create(editor, team_id, **sent)

    assert response.status_code == 200, response.text
    labels = json.loads(grafana.post.calls.last.request.content)["labels"]
    assert {k for k in labels if k.startswith("Appchi - ")} == {POLICY}


def test_card_on_a_changed_rule_is_409_changed(
    editor: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.original.respond(json=original_rule(updated="2026-04-01T00:00:00Z"))

    assert error(create(editor, team_id)) == (
        409,
        "changed",
        "This rule changed in Grafana after you opened it. Load it again to see the changes.",
    )
    assert grafana.post.call_count == 0 and rows(pool) == []


def test_second_click_is_409_already_migrated(
    editor: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    first = create(editor, team_id)
    second = create(editor, team_id)

    assert first.status_code == 200, first.text
    assert (second.status_code, second.json()["error"]) == (409, "already_migrated")
    assert grafana.post.call_count == 1 and len(rows(pool)) == 1


def test_card_without_view_is_403_folder_access(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
) -> None:
    mock_permissions(mock, [grant("Edit", teamId=99, team="other")], FOLDER)
    outsider = sign_in("Editor")

    assert error(create(outsider, team_id)) == (
        403,
        "folder_access",
        "This rule requires Grafana folder access.",
    )
    assert grafana.writes() == [] and rows(pool) == []


def test_card_without_edit_on_the_folder_is_403(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
) -> None:
    mock_permissions(mock, [grant("View", teamId=7, team="ops")], FOLDER)
    viewer = sign_in("Viewer")

    assert error(create(viewer, team_id)) == (
        403,
        "folder_access",
        "The destination requires Grafana folder access.",
    )
    assert grafana.writes() == [] and rows(pool) == []


def test_an_unknown_team_is_404(
    editor: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    response = create(editor, f"{PREFIX}no-such-team")

    assert response.status_code == 404
    assert grafana.writes() == [] and rows(pool) == []
