"""The Grafana client: the service-account token only, and Grafana's answers never echoed."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.grafana.client import ALERT_RULES_PATH, GrafanaClient
from icecream.grafana.errors import GrafanaAdminAuthError, GrafanaAPIError
from icecream.grafana.rule_cache import _live_rule
from icecream.main import create_app
from tests.conftest import (
    ADMIN_TOKEN,
    GRAFANA,
    RULER,
    RULES,
    login,
    mock_login,
    mock_permissions,
)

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


# The ruler read of one folder (the team cache's), from a recorded Grafana 12.3 answer.
RULER_ANSWER = json.loads((Path(__file__).parent / "fixtures" / "ruler_kafka_ops.json").read_text())


def folder_rules(mock: respx.MockRouter, folder: str = "kafka-ops") -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        async with httpx.AsyncClient() as http:
            admin = GrafanaClient(http, GRAFANA, token=ADMIN_TOKEN, admin=True)
            return await admin.get_folder_rules(folder)

    return asyncio.run(run())


def test_ruler_answer_maps_to_the_provisioning_shape(mock: respx.MockRouter) -> None:
    route = mock.get(f"{RULER}/kafka-ops").respond(202, json=RULER_ANSWER)

    found = folder_rules(mock)

    assert route.call_count == 1
    broker, lag = found
    assert {key: broker[key] for key in broker if key != "data"} == {
        "uid": "kafka-broker-down",
        "title": "Kafka broker down",
        "folderUID": "kafka-ops",
        "ruleGroup": "kafka-ops",
        "labels": {"application": "payments-api", "object": "broker", "severity": "critical"},
        "annotations": {"message": "Broker down on {{ $labels.instance }}"},
        "for": "5m",
        "updated": "2026-12-04T02:57:04Z",
        "condition": "C",
        "noDataState": "OK",
        "execErrState": "OK",
    }
    assert [query["refId"] for query in broker["data"]] == ["A", "B", "C"]
    # What the team cache keeps of it: the schema from the routing, the query read.
    assert (_live_rule(broker).schema, _live_rule(lag).schema) == ("v1", "v2")
    assert _live_rule(lag).labels["component"] == "consumer"


def test_a_folder_grafana_does_not_have_has_no_rules(mock: respx.MockRouter) -> None:
    """404, or Grafana 12.3's 403 for a folder it doesn't have; a 403 for one it has is an error."""
    mock.get(f"{RULER}/gone").respond(404)
    mock.get(f"{RULER}/missing").respond(403, json={"message": "Access denied"})
    mock.get(f"{GRAFANA}/api/folders/missing").respond(404)
    mock.get(f"{RULER}/kept").respond(403, json={"message": "Access denied"})
    mock.get(f"{GRAFANA}/api/folders/kept").respond(200, json={"uid": "kept", "title": "Kept"})

    assert folder_rules(mock, "gone") == [] and folder_rules(mock, "missing") == []
    with pytest.raises(GrafanaAdminAuthError):
        folder_rules(mock, "kept")


# One rule group, one request (the spec's section 4).
GROUP = f"{GRAFANA}/api/v1/provisioning/folder/kafka-ops/rule-groups/kafka%20ops"


def admin_call(call: str, *args: str) -> Any:
    async def run() -> Any:
        async with httpx.AsyncClient() as http:
            admin = GrafanaClient(http, GRAFANA, token=ADMIN_TOKEN, admin=True)
            return await getattr(admin, call)(*args)

    return asyncio.run(run())


def test_rule_group_is_its_rules_in_their_folder_and_group(mock: respx.MockRouter) -> None:
    broker = {"uid": "kafka-broker-down", "title": "Kafka broker down"}
    route = mock.get(GROUP).respond(json={"title": "kafka ops", "interval": 60, "rules": [broker]})

    found = admin_call("get_rule_group", "kafka-ops", "kafka ops")

    assert found == [{**broker, "folderUID": "kafka-ops", "ruleGroup": "kafka ops"}]
    assert route.call_count == 1


def test_a_rule_group_grafana_does_not_have_has_no_rules(mock: respx.MockRouter) -> None:
    mock.get(GROUP).respond(404)

    assert admin_call("get_rule_group", "kafka-ops", "kafka ops") == []


def test_rule_group_interval_is_its_seconds(mock: respx.MockRouter) -> None:
    mock.get(GROUP).respond(json={"title": "kafka ops", "interval": 60, "rules": []})

    assert admin_call("rule_group_interval", "kafka-ops", "kafka ops") == 60
