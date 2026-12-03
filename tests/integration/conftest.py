"""Shared by the integration tests: skip, with the reason, when SQL Server can't be reached."""

from __future__ import annotations

import os
from dataclasses import replace

import pytest
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import connect


@pytest.fixture(autouse=True)
def sql_server() -> None:
    """A skip, not a failure: against no server a 503 would prove nothing. With ICECREAM_STACK=1
    the local stack is up, so a server that can't be reached is a failure."""
    config = replace(load_sql_config(), request_timeout_ms=3000)
    try:
        with connect(config, "master") as db:
            db.query("SELECT 1 AS one")
    except Exception as exc:
        reason = f"SQL Server is not reachable: {type(exc).__name__}"
        if os.environ.get("ICECREAM_STACK") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
