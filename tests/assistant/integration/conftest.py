"""The assistant's integration tests: the skip when SQL Server can't be reached (it lives under
`tests/integration/`, so it doesn't reach here by itself), and the test database's settings (A11).
Each file opens its own `pool` and deletes only its own rows."""

from __future__ import annotations

from dataclasses import replace

import pytest
from alerts_bi_shared.config.sql import load_sql_config

from icecream.config import Settings
from tests.integration.conftest import sql_server  # noqa: F401


@pytest.fixture
def sql_settings(settings: Settings) -> Settings:
    return replace(settings, sql_database=load_sql_config().test_database)
