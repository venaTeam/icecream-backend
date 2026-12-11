"""The audit of what Icecream does to a rule: `rule_changes`, admin's migration 027 (NF-6), and
the backup of each rule it deletes: `deleted_rule_backups`, admin's migration 030.

One row for each edit or delete: who, when, which rule, and the names of the fields that changed,
never their values. The table is append-only (a trigger refuses an UPDATE and a DELETE), and so is
this class: it has no way to change a row. Unlike the registry's old writes, a failed write raises,
so an action can say that it was not recorded.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Collection, Mapping
from typing import Any, Literal

from alerts_bi_shared.db.connection import WebDatabasePool
from alerts_bi_shared.logging_setup import log

from icecream.errors import DatabaseUnavailableError
from icecream.sql import utc_naive

type AuditAction = Literal["edit_v1", "edit_v2", "delete", "delete_original"]

# Which of the uids Icecream deleted. The uids come in as one JSON parameter, in the column's own
# binary collation, and the join seeks `ix_rule_changes_rule` for each, a hint so that the table
# is never scanned, however few its rows (test_query_plans.py).
DELETED_UIDS_SQL = """SELECT DISTINCT c.rule_uid FROM OPENJSON(:uids)
    WITH (uid NVARCHAR(256) COLLATE Latin1_General_100_BIN2 '$') AS w
JOIN rule_changes AS c WITH (FORCESEEK (ix_rule_changes_rule (rule_uid))) ON c.rule_uid = w.uid
WHERE c.action = N'delete'"""

# How many rules Icecream deleted in these folders, other than originals that have a copy (those
# count as migrated). shortcut: reads rule_changes whole (no folder index); it has a row per rule
# edited or deleted in Icecream, not per alert. Add an index on (folder_uid, action) if it grows.
DELETED_IN_FOLDERS_SQL = """SELECT COUNT(DISTINCT c.rule_uid) AS deleted FROM rule_changes AS c
WHERE c.action = N'delete'
  AND c.folder_uid IN (SELECT f FROM OPENJSON(:folders)
                       WITH (f NVARCHAR(256) COLLATE Latin1_General_100_BIN2 '$'))
  AND NOT EXISTS (SELECT 1 FROM rule_migrations AS m WHERE m.original_uid = c.rule_uid)"""


class RuleChanges:
    def __init__(self, pool: WebDatabasePool, clock: Callable[[], float] = time.time) -> None:
        self._pool = pool
        self._clock = clock

    def deleted_uids(self, uids: Collection[str]) -> set[str]:
        """The uids Icecream deleted (a `delete` row), or raise `DatabaseUnavailableError`."""
        try:
            with self._pool.connect() as db:
                rows = db.query(DELETED_UIDS_SQL, {"uids": json.dumps(list(uids))})
        except Exception as exc:
            log.warn("audit.sql", "A read of the deleted rules failed", exc=exc)
            raise DatabaseUnavailableError from None
        return {row["rule_uid"] for row in rows}

    def deleted_in_folders(self, folder_uids: Collection[str]) -> int | None:
        """Rules Icecream deleted in these folders, migrated originals left out; None when SQL
        can't be read (the number is shown, never relied on)."""
        if not folder_uids:
            return 0
        try:
            with self._pool.connect() as db:
                rows = db.query(DELETED_IN_FOLDERS_SQL, {"folders": json.dumps(list(folder_uids))})
        except Exception as exc:
            log.warn("audit.sql", "A read of the deleted rules failed", exc=exc)
            return None
        return int(rows[0]["deleted"]) if rows else 0

    def back_up(self, rule: Mapping[str, Any], by: str) -> None:
        """Keep the whole rule as Grafana gave it (`get_rule`), before Icecream deletes it, so an
        org admin can recreate it (admin's docs/deleted-rule-backups.md); or raise
        `DatabaseUnavailableError`, and the caller deletes nothing. Append-only, as the audit."""
        uid = str(rule.get("uid") or "")
        try:
            with self._pool.connect() as db, db.transaction():
                db.execute(
                    """INSERT INTO deleted_rule_backups
                         (rule_uid, folder_uid, title, deleted_by, deleted_at, definition)
                       VALUES (:rule_uid, :folder_uid, :title, :deleted_by, :deleted_at,
                               :definition)""",
                    {
                        "rule_uid": uid,
                        "folder_uid": str(rule.get("folderUID") or ""),
                        "title": str(rule.get("title") or uid),
                        "deleted_by": by,
                        "deleted_at": utc_naive(self._clock()),
                        "definition": json.dumps(rule, ensure_ascii=False),
                    },
                )
        except Exception as exc:
            # The uid only: the definition is the rule's whole text.
            log.warn("audit.sql", "A rule was not backed up ({rule_uid})", exc=exc, rule_uid=uid)
            raise DatabaseUnavailableError from None

    def record(
        self,
        *,
        rule_uid: str,
        rule_title: str,
        folder_uid: str,
        team_id: str | None,
        action: AuditAction,
        fields: list[str] | None,
        by: str,
        reopened_original_uid: str | None = None,
    ) -> None:
        """Add the row, or raise `DatabaseUnavailableError`.

        `fields` are the names of what changed (None for a delete). A name is a label or an
        annotation key; the value never comes here, because a value may hold text that must not
        be copied into an audit.
        """
        try:
            with self._pool.connect() as db, db.transaction():
                db.execute(
                    """INSERT INTO rule_changes
                         (rule_uid, rule_title, folder_uid, team_id, action, fields,
                          reopened_original_uid, changed_by, changed_at)
                       VALUES (:rule_uid, :rule_title, :folder_uid, :team_id, :action, :fields,
                               :reopened_original_uid, :changed_by, :changed_at)""",
                    {
                        "rule_uid": rule_uid,
                        "rule_title": rule_title,
                        "folder_uid": folder_uid,
                        "team_id": team_id,
                        "action": action,
                        "fields": None if fields is None else json.dumps(fields),
                        "reopened_original_uid": reopened_original_uid,
                        "changed_by": by,
                        "changed_at": utc_naive(self._clock()),
                    },
                )
        except Exception as exc:
            # The rule's uid and the action only: the log is for finding the missing row.
            log.warn(
                "audit.sql",
                "A rule change was not recorded ({action} of {rule_uid})",
                exc=exc,
                action=action,
                rule_uid=rule_uid,
            )
            raise DatabaseUnavailableError from None
