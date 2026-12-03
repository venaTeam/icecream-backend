"""The one-time import of the old migration tool's SQLite registry (ICE-9).

The only place SQLite is read: that file is input data, not a store. It is opened read-only, and
only ever inserted from. A row keeps the old tool's own id as `source_id`, so importing the file
twice writes each row once (migration 026's unique key on `source` and `source_id`), and a row
that is already there is never changed.

The old tool wrote `migrated_at` with SQLite's `datetime('now')`: UTC, without a zone.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alerts_bi_shared.db.connection import WebDatabasePool

OLD_SOURCE = "old tool"
OLD_FILE_UNREADABLE = "The old registry file can't be read. Nothing was imported."

_READ = """SELECT id, original_uid, original_title, created_uid, created_title, folder_uid,
                  deleted_original, created_via, migrated_by, migrated_at
           FROM migrations ORDER BY id"""

_INSERT = """INSERT INTO rule_migrations
               (original_uid, original_title, created_uid, created_title, folder_uid,
                deleted_original, created_via, migrated_by, migrated_at, team_id, source,
                source_id)
             VALUES (:original_uid, :original_title, :created_uid, :created_title, :folder_uid,
                     :deleted_original, :created_via, :migrated_by, :migrated_at, NULL, :source,
                     :source_id)"""


class OldRegistryUnreadable(Exception):  # noqa: N818 (named for what it says)
    """The file is missing, is not the old registry, or holds a date this can't read. The text is
    fixed: what the file holds, and its path, never reach an error."""

    def __init__(self) -> None:
        super().__init__(OLD_FILE_UNREADABLE)


@dataclass(frozen=True)
class ImportCounts:
    read: int
    inserted: int
    already_there: int


def _utc_naive(text: str) -> datetime:
    """UTC without a zone, as the registry holds it: SQLite's '2026-01-31 08:15:00' as it reads."""
    moment = datetime.fromisoformat(text)
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _read_old_rows(path: Path) -> list[dict[str, Any]]:
    """Every row of the old file, as the values `_INSERT` takes."""
    try:
        # A URI, so a path with a "?" or "#" in it is still the path; mode=ro never creates a file.
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as old:
            old.row_factory = sqlite3.Row
            return [
                {
                    **dict(row),
                    "deleted_original": bool(row["deleted_original"]),
                    "migrated_at": _utc_naive(row["migrated_at"]),
                    "source": OLD_SOURCE,
                    "source_id": str(row["id"]),
                }
                for row in old.execute(_READ)
            ]
    except (sqlite3.Error, ValueError, TypeError, OSError):
        raise OldRegistryUnreadable from None


def import_old_registry(path: Path, pool: WebDatabasePool) -> ImportCounts:
    """Write every row of the old file that is not there yet, in one transaction: a row that
    fails (a value too long for its column) leaves nothing written."""
    rows = _read_old_rows(path)
    with pool.connect() as db, db.transaction():
        there = {
            found["source_id"]
            for found in db.query(
                "SELECT source_id FROM rule_migrations WHERE source = :source",
                {"source": OLD_SOURCE},
            )
        }
        new = [row for row in rows if row["source_id"] not in there]
        db.execute_many(_INSERT, new)
    return ImportCounts(read=len(rows), inserted=len(new), already_there=len(rows) - len(new))
