"""The Grafana client: the service-account token only, and Grafana's answers never echoed."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.grafana.client import ALERT_RULES_PATH, GrafanaClient
from icecream.grafana.errors import GrafanaAPIError
from icecream.main import create_app
from tests.conftest import ADMIN_TOKEN, GRAFANA, RULES, login, mock_login, mock_permissions

SECRET_BODY = "sk-SECRET rule payload"
TEAM_VIEW = [{"teamId": 7, "permission": "View"}]


def list_rules(answer: httpx.Response | Exception) -> Any:
    async def run() -> Any:
        async with httpx.AsyncClient() as http:
            return await GrafanaClient(http, GRAFANA, token=ADMIN_TOKEN, admin=True).list_rules()

    with respx.mock() as mock:
        route = mock.get(RULES)
        if isinstance(answer, Exception):
            route.mock(side_effect=answer)
        else:
            route.mock(return_value=answer)
        return asyncio.run(run())


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (httpx.Response(500, text=SECRET_BODY), 500),
        (httpx.ReadTimeout("slow"), 504),
        (httpx.ConnectError("refused"), 502),
    ],
    ids=["500", "timeout", "connection-error"],
)
def test_list_rules_failure_raises(answer: httpx.Response | Exception, status: int) -> None:
    """Every failure raises (LM-3): never an empty list."""
    with pytest.raises(GrafanaAPIError) as info:
        list_rules(answer)
    assert (info.value.status_code, info.value.path) == (status, ALERT_RULES_PATH)
    assert SECRET_BODY not in str(info.value)


def test_list_rules_rejects_a_non_list() -> None:
    with pytest.raises(TypeError):
        list_rules(httpx.Response(200, json={"rules": []}))


def test_grafana_error_body_not_echoed(
    logged_in: TestClient, mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    mock_permissions(mock, TEAM_VIEW)
    mock.get(RULES).respond(500, text=SECRET_BODY)
    mock.get(f"{RULES}/o1").respond(500, text=SECRET_BODY)

    folder = logged_in.post("/api/rules/load-folder", json={"folder_url": "f1"})
    rule = logged_in.post("/api/rules/load", json={"rule_url": "o1"})

    assert folder.status_code == 502
    assert folder.json() == {
        "error": "grafana_error",
        "message": "Failed to list rules (HTTP 500)",
    }
    assert rule.status_code == 502
    for response in (folder, rule):
        assert SECRET_BODY not in response.text
    assert caplog.records, "the failures are logged"
    assert SECRET_BODY not in caplog.text


class TestSignIn:
    """The user's own credentials, checked with Grafana: its status mapped, its body dropped."""

    def test_wrong_account_is_401(self, client: TestClient, mock: respx.MockRouter) -> None:
        mock.get(f"{GRAFANA}/api/user").respond(401, text=SECRET_BODY)
        response = login(client)
        assert (response.status_code, response.json()) == (
            401,
            {"error": "unauthorized", "message": "The username or password is not valid."},
        )
        assert "set-cookie" not in response.headers

    @pytest.mark.parametrize(
        "answer",
        [
            httpx.Response(500, text=SECRET_BODY),
            httpx.Response(503, text=SECRET_BODY),
            httpx.Response(403, text=SECRET_BODY),
            httpx.Response(429, text=SECRET_BODY),
            httpx.Response(200, text=SECRET_BODY),
            httpx.ConnectError(SECRET_BODY),
            httpx.ReadTimeout(SECRET_BODY),
        ],
        ids=["500", "503", "403", "429", "not-json", "unreachable", "timeout"],
    )
    def test_grafana_failure_is_502(
        self,
        client: TestClient,
        mock: respx.MockRouter,
        caplog: pytest.LogCaptureFixture,
        answer: httpx.Response | Exception,
    ) -> None:
        caplog.set_level(logging.DEBUG)
        route = mock.get(f"{GRAFANA}/api/user")
        if isinstance(answer, Exception):
            route.mock(side_effect=answer)
        else:
            route.mock(return_value=answer)
        response = login(client)
        assert (response.status_code, response.json()) == (
            502,
            {"error": "grafana_error", "message": "Grafana can't be reached. Try again."},
        )
        assert "set-cookie" not in response.headers
        assert SECRET_BODY not in caplog.text

    def test_a_partial_failure_logs_no_body(
        self, client: TestClient, mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG)
        mock_login(mock)
        mock.get(f"{GRAFANA}/api/user/teams").respond(500, text=SECRET_BODY)
        response = login(client)
        assert response.status_code == 502
        assert SECRET_BODY not in response.text
        assert "/api/user/teams" in caplog.text
        assert SECRET_BODY not in caplog.text


class TestAdminToken:
    def test_admin_token_required(self) -> None:
        with pytest.raises(ValueError, match="GRAFANA_ADMIN_TOKEN"):
            Settings.from_env({})
        # The admin username and password are no longer read.
        with pytest.raises(ValueError, match="GRAFANA_ADMIN_TOKEN"):
            Settings.from_env({"GRAFANA_ADMIN_USERNAME": "admin", "GRAFANA_ADMIN_PASSWORD": "pw"})
        with pytest.raises(ValueError, match="GRAFANA_ADMIN_TOKEN"):
            create_app(Settings())
        settings = Settings.from_env({"GRAFANA_ADMIN_TOKEN": "glsa_x", "SESSION_SECRET": "s" * 16})
        assert settings.grafana_admin_token == "glsa_x"

    def test_the_admin_client_takes_a_token_only(self) -> None:
        http = httpx.AsyncClient()
        with pytest.raises(ValueError, match="token"):
            GrafanaClient(http, GRAFANA, username="admin", password="pw", admin=True)
        asyncio.run(http.aclose())

    def test_every_admin_call_sends_the_token(
        self, logged_in: TestClient, mock: respx.MockRouter
    ) -> None:
        permissions = mock_permissions(mock, TEAM_VIEW)
        rules = mock.get(RULES).respond(json=[])
        assert (
            logged_in.post("/api/rules/load-folder", json={"folder_url": "f1"}).status_code == 200
        )
        for route in (permissions, rules):
            assert route.calls.last.request.headers["Authorization"] == f"Bearer {ADMIN_TOKEN}"


@pytest.mark.parametrize(
    ("answer", "title"),
    [
        (httpx.Response(200, json={"uid": "f", "title": "Checkout"}), "Checkout"),
        (httpx.Response(404), None),
    ],
)
def test_get_folder_is_its_title_or_none(answer: httpx.Response, title: str | None) -> None:
    async def run() -> str | None:
        async with httpx.AsyncClient() as http:
            return await GrafanaClient(http, GRAFANA, token=ADMIN_TOKEN, admin=True).get_folder("f")

    with respx.mock() as mock:
        mock.get(f"{GRAFANA}/api/folders/f").mock(return_value=answer)
        assert asyncio.run(run()) == title


def test_get_folder_fails_on_anything_else() -> None:
    async def run() -> None:
        async with httpx.AsyncClient() as http:
            await GrafanaClient(http, GRAFANA, token=ADMIN_TOKEN, admin=True).get_folder("f")

    with respx.mock() as mock:
        mock.get(f"{GRAFANA}/api/folders/f").respond(500, text=SECRET_BODY)
        with pytest.raises(GrafanaAPIError) as raised:
            asyncio.run(run())
    assert SECRET_BODY not in str(raised.value)
