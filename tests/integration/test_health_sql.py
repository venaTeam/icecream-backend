"""/healthz against a real SQL Server (SQL_HOST, SQL_PORT, SQL_USER, SQL_PASSWORD).

Read-only: these tests never create, reset or write a database. Run with
`pytest -m integration -rs`; the normal run leaves them out.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import connect
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.main import create_app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def sql_server() -> None:
    """Skip, with the reason, when SQL Server can't be reached; a 503 would then prove nothing."""
    config = replace(load_sql_config(), request_timeout_ms=3000)
    try:
        with connect(config, "master") as db:
            db.query("SELECT 1 AS one")
    except Exception as exc:
        pytest.skip(f"SQL Server is not reachable: {type(exc).__name__}")


def healthz(settings: Settings, database: str) -> tuple[int, object]:
    with TestClient(create_app(replace(settings, sql_database=database))) as client:
        response = client.get("/healthz")
    return response.status_code, response.json()


def test_healthz_with_schema(settings: Settings) -> None:
    # The database admin's test suite migrates: `alerts_bi_test` by default.
    assert healthz(settings, load_sql_config().test_database) == (200, {"status": "ok"})


def test_healthz_without_schema(settings: Settings) -> None:
    status, body = healthz(settings, "master")
    assert status == 503
    assert body == {"error": "schema_missing", "message": "The database schema is not ready."}
