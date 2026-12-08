"""Shared fixtures: the app with a temp data dir, a fake clock, and mocked Grafana/compliance."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import ProgrammingError

from icecream.config import Settings
from icecream.main import create_app
from icecream.registry.store import RegistryStore
from icecream.requests import RequestStore
from icecream.session.middleware import COOKIE_NAME
from icecream.session.store import SessionStore
from tests.fakes import MemoryRegistry, MemoryRequests, MemorySessionStore

GRAFANA = "http://grafana.test"
COMPLIANCE = "http://compliance.test"
USERNAME = "alice"
PASSWORD = "s3cret"
USER_ID = 42
ADMIN_TOKEN = "glsa_admin"
RULES = f"{GRAFANA}/api/v1/provisioning/alert-rules"
RULER = f"{GRAFANA}/api/ruler/grafana/api/v1/rules"
DAY = 86400.0

# Same shape as the real schema: an exact-value label, the operator label, a
# length-checked label with the object fallback, and a required annotation.
SCHEMA: dict[str, Any] = {
    "version": "0.1.0",
    "fields": [
        {
            "name": "Send-Alert",
            "location": "label",
            "required": True,
            "explanation": "",
            "constraints": {"exact_value": "true"},
            "default_value": "true",
        },
        {
            "name": "Appchi-$operator",
            "location": "label",
            "required": True,
            "explanation": "",
            "constraints": {"starts_with": "Appchi - "},
            "default_value": None,
        },
        {
            "name": "component",
            "location": "label",
            "required": True,
            "explanation": "",
            "constraints": {"min_length": 2},
            "default_value": None,
        },
        {
            "name": "message",
            "location": "annotation",
            "required": True,
            "explanation": "",
            "constraints": {"min_length": 2},
            "default_value": None,
        },
    ],
}
COMPLIANT_LABELS = {"Send-Alert": "true", "Appchi - ops": "true", "component": "cpu"}
COMPLIANT_ANNOTATIONS = {"message": "CPU is high"}


class FakeDb:
    """Answers `SELECT TOP 0 ... FROM [table]` as SQL Server does: an error for a missing one."""

    def __init__(self, missing: tuple[str, ...] = ()) -> None:
        self.missing = missing
        self.sql: list[str] = []

    def query(self, sql: str, params: object = None) -> list[dict[str, object]]:
        self.sql.append(sql)
        if any(f"FROM [{table}]" in sql for table in self.missing):
            raise ProgrammingError(sql, None, Exception("Invalid object name"))
        return []

    def rollback(self) -> None:
        pass


class FakePool:
    """Stands in for the SQL pool, so unit tests never reach a SQL Server."""

    def __init__(self, db: FakeDb | None = None, error: Exception | None = None) -> None:
        self.db = db or FakeDb()
        self.error = error
        self.disposed = False

    @contextmanager
    def connect(self) -> Iterator[FakeDb]:
        if self.error is not None:
            raise self.error
        yield self.db

    def dispose(self) -> None:
        self.disposed = True


def fake_pool(pool: FakePool | None = None) -> WebDatabasePool:
    """The fake as the type `create_app` takes."""
    return pool or FakePool()  # type: ignore[return-value]


def memory_app(
    settings: Settings,
    *,
    clock: Callable[[], float] = time.time,
    pool: FakePool | None = None,
    registry: RegistryStore | None = None,
    requests: RequestStore | None = None,
) -> FastAPI:
    """`create_app` with sessions, the registry and the requests in memory and a fake SQL pool: no
    unit test reaches SQL Server."""
    return create_app(
        settings,
        clock=clock,
        sessions=MemorySessionStore(settings, clock),
        registry=registry or MemoryRegistry(clock),
        requests=requests or MemoryRequests(clock),
        pool=fake_pool(pool),
    )


class FakeClock:
    def __init__(self, start: float | None = None) -> None:
        self.now = time.time() if start is None else start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def settings() -> Settings:
    return Settings(
        grafana_url=GRAFANA,
        compliance_service_url=COMPLIANCE,
        session_secret="test-secret-0123456789",
        # TestClient talks http, where a Secure cookie is never sent back.
        session_cookie_secure="auto",
        grafana_admin_token=ADMIN_TOKEN,
    )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def app(settings: Settings, clock: FakeClock) -> FastAPI:
    return memory_app(settings, clock=clock)


@pytest.fixture
def mock() -> Iterator[respx.MockRouter]:
    """Grafana and the compliance service; unmocked calls fail the test."""
    with respx.mock(assert_all_called=False) as router:
        # The admin account works in org 1.
        router.get(f"{GRAFANA}/api/org").respond(json={"id": 1, "name": "Main"})
        yield router


@pytest.fixture
def client(app: FastAPI, mock: respx.MockRouter) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def registry(app: FastAPI) -> RegistryStore:
    registry: RegistryStore = app.state.services.registry
    return registry


@pytest.fixture
def requests(app: FastAPI) -> RequestStore:
    requests: RequestStore = app.state.services.requests
    return requests


@pytest.fixture
def store(app: FastAPI) -> SessionStore:
    store: SessionStore = app.state.services.sessions
    return store


def mock_login(
    mock: respx.MockRouter,
    *,
    role: str = "Viewer",
    teams: list[dict[str, Any]] | None = None,
) -> None:
    """Grafana as the user sees it at login: current org 1, where the user has `role`."""
    mock.get(f"{GRAFANA}/api/user").respond(
        json={"id": USER_ID, "login": USERNAME, "orgId": 1, "email": "alice@example.com"}
    )
    mock.get(f"{GRAFANA}/api/user/teams").respond(
        json=[{"id": 7, "name": "ops", "memberCount": 3}] if teams is None else teams
    )
    mock.get(f"{GRAFANA}/api/user/orgs").respond(
        json=[
            {"orgId": 2, "name": "Other", "role": "Admin"},
            {"orgId": 1, "name": "Main", "role": role},
        ]
    )


def use_cookie(client: TestClient, value: str) -> None:
    """Send this session cookie from now on (set as the server's own would be)."""
    client.cookies.clear()
    client.cookies.set(COOKIE_NAME, value, domain="testserver.local")


def login(client: TestClient, **headers: str) -> httpx.Response:
    response: httpx.Response = client.post(
        "/api/auth/login",
        json={"username": USERNAME, "password": PASSWORD},
        headers=headers,
    )
    return response


@pytest.fixture
def logged_in(client: TestClient, mock: respx.MockRouter) -> TestClient:
    mock_login(mock)
    assert login(client).status_code == 200
    return client


def mock_schema(mock: respx.MockRouter) -> None:
    mock.get(f"{COMPLIANCE}/api/v1/standard/schema").respond(json=SCHEMA)


def mock_permissions(
    mock: respx.MockRouter, items: list[dict[str, Any]], folder: str = "f1"
) -> respx.Route:
    return mock.get(f"{GRAFANA}/api/access-control/folders/{folder}").respond(json=items)


def grafana_rule(
    uid: str, title: str, *, folder: str = "f1", compliant: bool = False
) -> dict[str, Any]:
    return {
        "id": 1,
        "uid": uid,
        "title": title,
        "folderUID": folder,
        "ruleGroup": "g",
        "condition": "A",
        "data": [],
        "labels": dict(COMPLIANT_LABELS) if compliant else {"team": "ops"},
        "annotations": dict(COMPLIANT_ANNOTATIONS) if compliant else {},
        "provenance": "",
        "updated": "2026-01-01T00:00:00Z",
    }


def ruler_answer(rules: list[dict[str, Any]], folder: str) -> dict[str, Any]:
    """Grafana 12's ruler answer for one folder: its rules (`grafana_rule`'s shape) in one group."""
    mine = [
        {
            "for": rule.get("for", "5m"),
            "labels": rule.get("labels") or {},
            "annotations": rule.get("annotations") or {},
            "grafana_alert": {
                "uid": rule["uid"],
                "title": rule["title"],
                "namespace_uid": folder,
                "rule_group": rule.get("ruleGroup", "g"),
                "condition": rule.get("condition", "A"),
                "data": rule.get("data") or [],
                "updated": rule.get("updated", ""),
                "no_data_state": "NoData",
                "exec_err_state": "Error",
            },
        }
        for rule in rules
        if rule["folderUID"] == folder
    ]
    return {folder: [{"name": "g", "interval": "1m", "rules": mine}]} if mine else {}


def mock_ruler(
    mock: respx.MockRouter,
    rules: list[dict[str, Any]],
    titles: dict[str, str],
    *,
    others_404: bool = True,
) -> tuple[respx.Route, respx.Route | None]:
    """Grafana as a team read sees it: each folder's ruler answer, read from `rules` (a list the
    test may change), and its title from `titles` (a folder not there is 404). With `others_404`
    False the titles are one route each, so a test may still mock another folder itself."""

    def ruler(_request: httpx.Request, folder: str) -> httpx.Response:
        return httpx.Response(202, json=ruler_answer(rules, folder))

    def folder_of(_request: httpx.Request, folder: str) -> httpx.Response:
        if folder not in titles:
            return httpx.Response(404, json={"message": "folder not found"})
        return httpx.Response(200, json={"uid": folder, "title": titles[folder]})

    ruled = mock.get(url__regex=rf"^{re.escape(RULER)}/(?P<folder>[^/?]+)$").mock(side_effect=ruler)
    if not others_404:
        for uid, title in titles.items():
            mock.get(f"{GRAFANA}/api/folders/{uid}").respond(json={"uid": uid, "title": title})
        return ruled, None
    folders = mock.get(url__regex=rf"^{re.escape(GRAFANA)}/api/folders/(?P<folder>[^/?]+)$")
    return ruled, folders.mock(side_effect=folder_of)
