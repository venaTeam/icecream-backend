"""Every error answers with one body: {error, message, fields?}."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel

from icecream.config import Settings
from icecream.errors import compliance_error, grafana_error
from icecream.jsonio import JSON_BODY_LIMIT_BYTES
from tests.conftest import COMPLIANCE, RULES, grafana_rule, memory_app, mock_permissions

JSON_HEADER = {"Content-Type": "application/json"}
LOGIN = "/api/auth/login"
SECRET = "hunter2-do-not-echo"


class Typed(BaseModel):
    username: str
    password: str


class Note(BaseModel):
    body: str


class Nested(BaseModel):
    note: Note


def add_test_routes(app: FastAPI) -> None:
    @app.post("/test/typed")
    async def typed(body: Typed) -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/test/nested")
    async def nested(body: Nested) -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/test/boom")
    async def boom() -> None:
        raise RuntimeError("boom")


@pytest.fixture
def error_client(settings: Settings) -> TestClient:
    app = memory_app(settings)
    add_test_routes(app)
    # An unhandled exception is still re-raised to the server; the test reads the answer.
    return TestClient(app, raise_server_exceptions=False)


CASES: dict[str, tuple[str, str, dict[str, Any], int, str]] = {
    "unknown_path": ("GET", "/nope", {}, 404, "not_found"),
    "wrong_method": ("PATCH", LOGIN, {}, 405, "method_not_allowed"),
    "malformed_json": (
        "POST",
        LOGIN,
        {"content": b"{not json", "headers": JSON_HEADER},
        400,
        "bad_request",
    ),
    "body_over_the_limit": (
        "POST",
        LOGIN,
        {"content": b'{"x":"' + b"a" * JSON_BODY_LIMIT_BYTES + b'"}', "headers": JSON_HEADER},
        413,
        "too_large",
    ),
    "missing_required_field": (
        "POST",
        "/test/typed",
        {"json": {"username": "a"}},
        422,
        "invalid_request",
    ),
    "cross_site_write": (
        "POST",
        LOGIN,
        {"json": {}, "headers": {"Origin": "https://evil.example"}},
        403,
        "forbidden",
    ),
    "raising_route": ("POST", "/test/boom", {}, 500, "internal"),
}


@pytest.mark.parametrize(("method", "path", "kwargs", "status", "error"), CASES.values(), ids=CASES)
def test_every_error_has_one_body(
    error_client: TestClient,
    method: str,
    path: str,
    kwargs: dict[str, Any],
    status: int,
    error: str,
) -> None:
    response = error_client.request(method, path, **kwargs)
    body = response.json()
    assert response.status_code == status
    assert set(body) <= {"error", "message", "fields"}
    assert isinstance(body["error"], str)
    assert isinstance(body["message"], str)
    assert body["error"] == error


def test_fixed_messages(error_client: TestClient) -> None:
    assert error_client.get("/nope").json() == {"error": "not_found", "message": "Not found."}
    assert error_client.post("/test/boom").json() == {
        "error": "internal",
        "message": "Something went wrong.",
    }


def test_405_names_the_allowed_method(error_client: TestClient) -> None:
    assert error_client.patch(LOGIN).headers["allow"] == "POST"


def test_422_fields(error_client: TestClient) -> None:
    response = error_client.post("/test/typed", json={"username": "alice"})
    assert response.status_code == 422
    assert response.json() == {
        "error": "invalid_request",
        "message": "Some fields are not valid.",
        "fields": {"password": "Field required"},
    }


def test_422_body_fields_keep_a_nested_key_named_body(error_client: TestClient) -> None:
    response = error_client.post("/test/nested", json={"note": {}})
    assert response.json()["fields"] == {"note.body": "Field required"}
    response = error_client.post("/test/nested", content=b"", headers=JSON_HEADER)
    assert response.json()["fields"] == {"body": "Field required"}


def test_422_never_echoes_the_submitted_value(error_client: TestClient) -> None:
    response = error_client.post("/test/typed", json={"username": "alice", "password": 12345678})
    assert response.status_code == 422
    assert list(response.json()["fields"]) == ["password"]
    assert "12345678" not in response.text


def test_500_logs_the_traceback_and_never_the_request_body(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LOG_FORMAT", "json")
    app = memory_app(replace(settings, log_level="debug"))
    add_test_routes(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/test/boom", json={"password": SECRET})
    logged = capsys.readouterr().err
    assert response.status_code == 500
    assert SECRET not in response.text
    assert "RuntimeError" in logged
    assert SECRET not in logged


def test_malformed_json_on_a_typed_route_is_a_400(error_client: TestClient) -> None:
    response = error_client.post("/test/typed", content=b"{not json", headers=JSON_HEADER)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "bad_request", "message": "Bad Request"},
    )


# A compliance failure carrying what it was sent: only a plain `message` may pass.
LEAKY = {"detail": [{"input": SECRET, "msg": "bad"}], "input": SECRET, "message": "Rule is bad."}
COMPLIANCE_ROUTES = {
    "standard": ("GET", "/api/standard/schema", "GET", "/standard/schema", None),
    "policies": ("GET", "/api/notification-policies", "GET", "/notification-policies", None),
    "backtest": (
        "POST",
        "/api/backtest",
        "POST",
        "/backtest",
        {"rule_query": "up", "threshold": 1},
    ),
}


@pytest.mark.parametrize(
    ("status", "body", "answer"),
    [
        (422, LEAKY, (422, "Rule is bad.")),
        (500, {"detail": SECRET}, (502, "The compliance service failed.")),
        (400, {"message": {"nested": SECRET}}, (400, "The compliance service failed.")),
    ],
)
@pytest.mark.parametrize(
    ("method", "path", "upstream_method", "upstream", "json"),
    COMPLIANCE_ROUTES.values(),
    ids=COMPLIANCE_ROUTES,
)
def test_compliance_failures_answer_one_body(
    logged_in: TestClient,
    mock: respx.MockRouter,
    method: str,
    path: str,
    upstream_method: str,
    upstream: str,
    json: dict[str, Any] | None,
    status: int,
    body: dict[str, Any],
    answer: tuple[int, str],
) -> None:
    mock.request(upstream_method, url__startswith=f"{COMPLIANCE}/api/v1{upstream}").respond(
        status, json=body
    )
    response = logged_in.request(method, path, json=json)
    assert (response.status_code, response.json()) == (
        answer[0],
        {"error": "compliance_error", "message": answer[1]},
    )
    assert SECRET not in response.text


def test_compliance_failure_on_load_answers_one_body(
    logged_in: TestClient, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "CPU High"))
    mock_permissions(mock, [{"teamId": 7, "permission": "View"}])
    mock.post(f"{COMPLIANCE}/api/v1/evaluate").respond(422, json=LEAKY)
    response = logged_in.post("/api/rules/load", json={"rule_url": "o1"})
    assert (response.status_code, response.json()) == (
        422,
        {"error": "compliance_error", "message": "Rule is bad."},
    )


@pytest.mark.parametrize(
    ("answer", "error", "message"),
    [
        (grafana_error, "request_failed", "Something went wrong."),
        (compliance_error, "compliance_error", "The compliance service failed."),
        (
            lambda exc: grafana_error(exc, "compliance_error"),
            "compliance_error",
            "The compliance service failed.",
        ),
    ],
)
def test_an_unexpected_failure_never_shows_its_text(
    answer: Callable[[Exception], JSONResponse], error: str, message: str
) -> None:
    response = answer(ValueError(f"bad value {SECRET}"))
    assert (response.status_code, json.loads(response.body)) == (
        502,
        {"error": error, "message": message},
    )
