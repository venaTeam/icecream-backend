"""GET /healthz: ready only when SQL Server answers and admin's migrations are applied.

The tables are the ones this backend reads and writes; the columns are the ones it names, as
admin's migrations 020 and 023 to 029 create them. A probe selects no rows (`TOP 0`), so a
table that is missing, or lacks a column, fails without reading anything.
"""

from __future__ import annotations

from alerts_bi_shared.db.connection import Database
from alerts_bi_shared.logging_setup import log
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError

from icecream.contract.models import ErrorBody, Status
from icecream.deps import ServicesDep

SCHEMA_TABLES: dict[str, tuple[str, ...]] = {
    "web_sessions": (
        "id_hash",
        "login",
        "user_id",
        "org_role",
        "teams",
        "created_at",
        "last_used_at",
        "last_verified_at",
    ),
    "rule_migrations": (
        "id",
        "original_uid",
        "original_title",
        "created_uid",
        "created_title",
        "folder_uid",
        "deleted_original",
        "created_via",
        "migrated_by",
        "migrated_at",
        "team_id",
        "source",
        "source_id",
    ),
    "rule_migration_seed_scans": ("folder_uid", "seeded_at", "pairs_found"),
    "teams": (
        "team_id",
        "display_name",
        "name_key",
        "weekly_enabled",
        "v1_rule_effort_days",
        "panels",
        "version",
        "created_at",
        "updated_at",
        "updated_by",
        "team_level",
        "department",
        "team_group",
    ),
    "team_operators": ("team_id", "schema", "position", "operator"),
    "team_folders": ("team_id", "position", "folder_uid", "url"),
    "icecream_alerts": (
        "team_id",
        "window_start",
        "window_end",
        "run_id",
        "alert_id",
        "alert_schema",
        "application",
        "key_field",
        "component",
        "node_name",
        "message",
        "severity",
        "rule_uid",
        "rule_url",
        "problem_mask",
        "checked",
        "cycles",
        "events",
        "active_seconds",
        "first_seen",
        "last_seen",
    ),
    "icecream_weeks": ("team_id", "run_id", "window_start", "window_end", "published_at"),
    "portal_reviews": ("team_id", "run_id", "phase_derived"),
    "rule_changes": (
        "id",
        "rule_uid",
        "rule_title",
        "folder_uid",
        "team_id",
        "action",
        "fields",
        "reopened_original_uid",
        "changed_by",
        "changed_at",
    ),
    "deleted_rule_backups": (
        "id",
        "rule_uid",
        "folder_uid",
        "title",
        "deleted_by",
        "deleted_at",
        "definition",
    ),
    "team_links": ("l3_team_id", "l2_team_id"),
    "team_link_applications": ("l3_team_id", "l2_team_id", "position", "application", "name_key"),
    "migration_requests": (
        "id",
        "rule_uid",
        "rule_title",
        "folder_uid",
        "from_team_id",
        "to_team_id",
        "state",
        "asked",
        "final",
        "note",
        "requested_by",
        "requested_at",
        "decided_by",
        "decided_at",
        "reason",
        "copy_uid",
    ),
}

NOT_READY = {"error": "schema_missing", "message": "The database schema is not ready."}

router = APIRouter()


def schema_problems(db: Database) -> list[str]:
    """The tables (or views) that can't be selected with every column this backend names."""
    problems: list[str] = []
    for table, columns in SCHEMA_TABLES.items():
        # Names are constants above, never input; brackets cover reserved words like `schema`.
        select = ", ".join(f"[{column}]" for column in columns)
        try:
            db.query(f"SELECT TOP 0 {select} FROM [{table}]")
        except DBAPIError:
            problems.append(table)
            db.rollback()
    return problems


@router.get("/healthz", response_model=Status, responses={503: {"model": ErrorBody}})
def healthz(services: ServicesDep) -> JSONResponse:
    """No session and no origin check: probes call it. Sync, so the query runs off the loop."""
    try:
        with services.pool.connect() as db:
            problems = schema_problems(db)
    except Exception as exc:
        # Unreachable server, bad login or exhausted pool: the message is redacted by the log.
        log.warn("health.sql", "The health check could not query SQL Server", exc=exc)
        return JSONResponse(NOT_READY, status_code=503)
    if problems:
        log.warn("health.schema", "Missing or incomplete: {tables}", tables=problems)
        return JSONResponse(NOT_READY, status_code=503)
    return JSONResponse({"status": "ok"})
