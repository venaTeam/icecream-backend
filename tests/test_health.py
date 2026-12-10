"""/healthz: 200 when the schema is there, one fixed 503 when it is not; the log stream."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.health import SCHEMA_TABLES, schema_problems
from tests.conftest import FakeDb, FakePool, memory_app

NOT_READY = {"error": "schema_missing", "message": "The database schema is not ready."}


def health(settings: Settings, pool: FakePool) -> tuple[int, object, bool]:
    with TestClient(memory_app(settings, pool=pool)) as client:
        response = client.get("/healthz")
    return response.status_code, response.json(), "set-cookie" in response.headers


def test_healthz_ok(settings: Settings) -> None:
    pool = FakePool()
    assert health(settings, pool) == (200, {"status": "ok"}, False)
    # Every table is probed with no rows read, and the pool is let go at shutdown.
    assert len(pool.db.sql) == len(SCHEMA_TABLES)
    assert all(sql.startswith("SELECT TOP 0 ") for sql in pool.db.sql)
    assert pool.disposed


def test_healthz_503_body(settings: Settings) -> None:
    status, body, _ = health(settings, FakePool(error=RuntimeError("SQL Server is down")))
    assert (status, body) == (503, NOT_READY)


def test_healthz_503_when_a_table_is_missing(settings: Settings) -> None:
    status, body, _ = health(settings, FakePool(FakeDb(missing=("teams",))))
    assert (status, body) == (503, NOT_READY)


def test_schema_problems_lists_the_failing_tables_in_order() -> None:
    db = FakeDb(missing=("teams", "web_sessions"))
    assert schema_problems(db) == ["web_sessions", "teams"]  # type: ignore[arg-type]
    assert schema_problems(FakeDb()) == []  # type: ignore[arg-type]


def test_schema_tables_are_the_agreed_nine() -> None:
    assert list(SCHEMA_TABLES) == [
        "web_sessions",
        "rule_migrations",
        "rule_migration_seed_scans",
        "teams",
        "team_operators",
        "team_folders",
        "icecream_alerts",
        "icecream_weeks",
        "portal_reviews",
        "rule_changes",
        "deleted_rule_backups",
        "team_links",
        "team_link_applications",
        "migration_requests",
    ]
    # `schema` is a reserved word: every column is bracketed in the probe.
    db = FakeDb()
    schema_problems(db)  # type: ignore[arg-type]
    assert "[schema]" in next(sql for sql in db.sql if "[team_operators]" in sql)


def test_health_expects_link_and_request_tables() -> None:
    assert {"team_links", "team_link_applications", "migration_requests"} <= set(SCHEMA_TABLES)
    assert {"team_level", "department", "team_group"} <= set(SCHEMA_TABLES["teams"])


def test_logs_go_to_icecream_stream(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LOG_FORMAT", "json")
    app = memory_app(replace(settings, log_level="debug"))
    with TestClient(app) as client:
        client.get("/healthz")
    records = [
        json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")
    ]
    requests = [record for record in records if record["event"] == "http.request"]
    assert requests
    assert {(record["proc"], record["stream"]) for record in requests} == {("icecream", "icecream")}
    assert all(len(record["request_id"]) == 8 for record in requests)
