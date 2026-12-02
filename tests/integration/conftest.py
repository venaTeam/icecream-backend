"""Shared by the integration tests: skip, with the reason, when SQL Server can't be reached."""

from __future__ import annotations

from dataclasses import replace

import pytest
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import connect


@pytest.fixture(autouse=True)
def sql_server() -> None:
    """A skip, not a failure: against no server a 503 would prove nothing."""
    config = replace(load_sql_config(), request_timeout_ms=3000)
    try:
        with connect(config, "master") as db:
            db.query("SELECT 1 AS one")
    except Exception as exc:
        pytest.skip(f"SQL Server is not reachable: {type(exc).__name__}")
