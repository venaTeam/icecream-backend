"""The audit of what Icecream does to a rule: `rule_changes`, admin's migration 027 (NF-6).

One row for each edit or delete: who, when, which rule, and the names of the fields that changed,
never their values. The table is append-only (a trigger refuses an UPDATE and a DELETE), and so is
this class: it has no way to change a row. Unlike the registry's old writes, a failed write raises,
so an action can say that it was not recorded.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Literal

from alerts_bi_shared.db.connection import WebDatabasePool
from alerts_bi_shared.logging_setup import log

from icecream.errors import DatabaseUnavailableError
from icecream.sql import utc_naive

type AuditAction = Literal["edit_v1", "edit_v2", "delete", "delete_original"]


class RuleChanges:
    def __init__(self, pool: WebDatabasePool, clock: Callable[[], float] = time.time) -> None:
        self._pool = pool
        self._clock = clock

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
