"""Every error answers with one body: {error, message, fields?}."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from icecream.config import Settings
from icecream.jsonio import JSON_BODY_LIMIT_BYTES
from icecream.main import create_app
from tests.conftest import fake_pool

JSON_HEADER = {"Content-Type": "application/json"}
LOGIN = "/api/auth/login"
SECRET = "hunter2-do-not-echo"


class Typed(BaseModel):
    username: str
    password: str


def add_test_routes(app: FastAPI) -> None:
    @app.post("/test/typed")
    async def typed(body: Typed) -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/test/boom")
    async def boom() -> None:
        raise RuntimeError("boom")


@pytest.fixture
def error_client(settings: Settings) -> TestClient:
    app = create_app(settings, pool=fake_pool())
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
        "Forbidden",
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


def test_422_never_echoes_the_submitted_value(error_client: TestClient) -> None:
    response = error_client.post("/test/typed", json={"username": "alice", "password": 12345678})
    assert response.status_code == 422
    assert list(response.json()["fields"]) == ["password"]
    assert "12345678" not in response.text


def test_500_logs_the_traceback_and_never_the_request_body(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LOG_FORMAT", "json")
    app = create_app(replace(settings, log_level="debug"), pool=fake_pool())
    add_test_routes(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/test/boom", json={"password": SECRET})
    logged = capsys.readouterr().err
    assert response.status_code == 500
    assert SECRET not in response.text
    assert "RuntimeError" in logged
    assert SECRET not in logged
