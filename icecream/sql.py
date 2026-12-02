"""The SQL Server pool: settings come from alerts_bi_shared, the database from `Settings`."""

from __future__ import annotations

from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool

from icecream.config import Settings


def open_pool(settings: Settings) -> WebDatabasePool:
    """One bounded pool for the app. No connection is made until the first request needs one."""
    return WebDatabasePool(load_sql_config(), settings.sql_database)
