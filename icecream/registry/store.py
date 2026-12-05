"""The migrations registry (docs/PLAN-v1-migrated-flag.md section 4), in SQL Server.

Two tables, which admin's migration 026 creates:
  rule_migrations:           one row per step this tool performed or discovered, and the rows
                             the old tool wrote (source 'old tool'; ICE-9 imports them)
  rule_migration_seed_scans: folders the old seeder scanned; nothing here reads or writes it now

A read that can't reach the database raises RegistryUnavailableError (503): "no memory" would
show a migrated rule as migratable. A write still never fails the migration itself: the public
write methods log and carry on, so at worst a migrated rule loses its badge.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from alerts_bi_shared.db.connection import Database, WebDatabasePool
from alerts_bi_shared.logging_setup import log

from icecream.errors import RegistryUnavailableError
from icecream.sql import utc_naive

# What the rows this service writes say about who wrote them.
SOURCE = "icecream"

COLUMNS = (
    "id, original_uid, original_title, created_uid, created_title, folder_uid, "
    "deleted_original, created_via, migrated_by, migrated_at, team_id, source"
)


# The migrations of any of `:uids`, as the original or as the copy, in written order. The uids go in
# as one JSON parameter, not an IN list, so SQL Server's 2100-parameter cap never applies. Each
# column is joined on its own, a seek of its index (`ix_rule_migrations_original`, `_created`) for
# each uid, and UNION keeps a row that both match once. One OR of two IN subqueries scanned the
# table and ran the list again for each row: 7 to 10 s for 2,500 uids and 3,000 rows, where this
# takes 40 to 50 ms (run 10). It never reads the table whole: for 5 uids at 50,000 rows it takes
# 1 ms, where `OPTION (HASH JOIN)` on the OR (19 ms at 3,000 rows) scans the table and takes 28 ms.
# The binary collation is the column's (migration 026): "Abc" is not "abc". `DATALENGTH`: `=`
# ignores trailing spaces, even binary, so "uid " is another rule. OPENJSON cuts a value to its
# declared width, so the width is more than the column's 64: a uid that is too long for the column
# then matches nothing, instead of matching its first 64 characters. OPENJSON needs database
# compatibility level 130 or more.
MIGRATIONS_FOR_SQL = f"""WITH wanted AS (
        SELECT uid COLLATE Latin1_General_100_BIN2 AS uid
        FROM OPENJSON(:uids) WITH (uid NVARCHAR(256) '$')
    ), found AS (
        SELECT m.id FROM wanted AS w JOIN rule_migrations AS m
            ON m.original_uid = w.uid AND DATALENGTH(m.original_uid) = DATALENGTH(w.uid)
        UNION
        SELECT m.id FROM wanted AS w JOIN rule_migrations AS m
            ON m.created_uid = w.uid AND DATALENGTH(m.created_uid) = DATALENGTH(w.uid)
    )
    SELECT {COLUMNS} FROM rule_migrations WHERE id IN (SELECT id FROM found) ORDER BY id"""


# The originals of a team: the rows it wrote itself, and the old tool's clone-and-delete rows in its
# folders (which have no team). As `MIGRATIONS_FOR_SQL`, each side is its own seek, of
# `ix_rule_migrations_team` and `ix_rule_migrations_folder`, and UNION keeps a row that both match
# once. One `team_id = ... OR folder_uid IN (...)` scans the table, and runs the folder list again
# for each row (1,499 times with 3,000 rows). The folder side asks no more than the index holds
# (`folder_uid` and the key): with a lookup for `created_via` a scan of 3,000 rows is the cheaper
# plan, and with it the list is joined to a scan. `created_via` is tested where each row is read
# whole, by its key. Exact match as there: binary, `DATALENGTH` for a trailing space, and the folder
# list is cut wider than the column.
_OWN = "team_id = :team_id AND DATALENGTH(team_id) = DATALENGTH(CAST(:team_id AS NVARCHAR(256)))"
ORIGINALS_OF_TEAM_SQL = f"""WITH folders AS (
        SELECT uid COLLATE Latin1_General_100_BIN2 AS uid
        FROM OPENJSON(:folders) WITH (uid NVARCHAR(256) '$')
    ), found AS (
        SELECT id FROM rule_migrations WHERE {_OWN}
        UNION
        SELECT m.id FROM folders AS f JOIN rule_migrations AS m
            ON m.folder_uid = f.uid AND DATALENGTH(m.folder_uid) = DATALENGTH(f.uid)
    )
    SELECT {COLUMNS} FROM rule_migrations
    WHERE id IN (SELECT id FROM found) AND original_uid IS NOT NULL AND created_uid IS NOT NULL
      AND (created_via = N'clone-and-delete' OR ({_OWN}))
    ORDER BY id"""


@dataclass(frozen=True)
class MigrationRow:
    id: int
    original_uid: str | None
    original_title: str | None
    # NULL in a row of the old tool whose copy is not known.
    created_uid: str | None
    created_title: str | None
    folder_uid: str | None
    deleted_original: bool
    created_via: str
    migrated_by: str | None
    # UTC, without a zone.
    migrated_at: datetime
    # NULL in the old tool's rows.
    team_id: str | None
    source: str


class RegistryTx(Protocol):
    """Registry statements inside one transaction; errors propagate."""

    def insert_migration(
        self,
        *,
        original_uid: str | None,
        original_title: str | None,
        created_uid: str | None,
        created_title: str,
        folder_uid: str | None,
        deleted_original: bool,
        created_via: str,
        migrated_by: str | None,
        team_id: str | None = None,
    ) -> int: ...

    def mark_original_deleted(self, row_id: int) -> None: ...


class RegistryStore(Protocol):
    """Which Grafana rule became which. Uids are compared exactly: "Abc" and "abc" differ.

    The five reads raise RegistryUnavailableError when the database can't answer; the writes
    that don't return a transaction log that and carry on.
    """

    def transaction(self) -> AbstractContextManager[RegistryTx]:
        """One transaction: committed when the block ends, undone when it raises."""
        ...

    def record_migration(
        self,
        *,
        original_uid: str | None,
        original_title: str | None,
        created_uid: str | None,
        created_title: str,
        folder_uid: str | None,
        deleted_original: bool,
        created_via: str,
        migrated_by: str | None,
        team_id: str | None = None,
    ) -> int | None:
        """Write one migration row and return its id (None if the write failed). Never raises."""
        ...

    def record_view_delete(
        self, uid: str, title: str, folder_uid: str | None, deleted_by: str | None
    ) -> None:
        """Audit-only row for a v2 rule deleted from the review view (plan section 5.1)."""
        ...

    def mark_original_deleted(self, row_id: int) -> None:
        """The row's action went on to delete the original. Never raises."""
        ...

    def latest_migration_for_original(self, original_uid: str) -> MigrationRow | None: ...

    def latest_migrations_for_originals(self, original_uids: list[str]) -> dict[str, MigrationRow]:
        """Latest row per original uid: newest `migrated_at`, then highest `id`."""
        ...

    def migrations_for(self, uids: Collection[str]) -> list[MigrationRow]:
        """The rows whose original or copy is one of `uids`, in the order written. Any number of uids."""
        ...

    def created_by_team(self, team_id: str) -> list[str]:
        """The uids of the rules recorded with this team (copies and new rules), each once."""
        ...

    def originals_of_team(self, team_id: str, folder_uids: Collection[str]) -> list[MigrationRow]:
        """The rows with an original and a copy that are the team's: recorded with its id, or a
        clone-and-delete whose `folder_uid` is one of `folder_uids` (only for that `created_via`
        does the column hold the original's folder). In the order written."""
        ...


def _row(row: dict[str, Any]) -> MigrationRow:
    return MigrationRow(**{**row, "deleted_original": bool(row["deleted_original"])})


class SqlRegistryTx:
    """Registry statements on one connection; errors propagate."""

    def __init__(self, db: Database, clock: Callable[[], float]) -> None:
        self._db = db
        self._clock = clock

    def insert_migration(
        self,
        *,
        original_uid: str | None,
        original_title: str | None,
        created_uid: str | None,
        created_title: str,
        folder_uid: str | None,
        deleted_original: bool,
        created_via: str,
        migrated_by: str | None,
        team_id: str | None = None,
    ) -> int:
        rows = self._db.query(
            """INSERT INTO rule_migrations
                 (original_uid, original_title, created_uid, created_title, folder_uid,
                  deleted_original, created_via, migrated_by, migrated_at, team_id, source)
               OUTPUT inserted.id
               VALUES (:original_uid, :original_title, :created_uid, :created_title, :folder_uid,
                       :deleted_original, :created_via, :migrated_by, :migrated_at, :team_id,
                       :source)""",
            {
                "original_uid": original_uid,
                "original_title": original_title,
                "created_uid": created_uid,
                "created_title": created_title,
                "folder_uid": folder_uid,
                "deleted_original": deleted_original,
                "created_via": created_via,
                "migrated_by": migrated_by,
                "migrated_at": utc_naive(self._clock()),
                "team_id": team_id,
                "source": SOURCE,
            },
        )
        return int(rows[0]["id"])

    def mark_original_deleted(self, row_id: int) -> None:
        self._db.execute(
            "UPDATE rule_migrations SET deleted_original = 1 WHERE id = :id", {"id": row_id}
        )

    def latest_migration_for_original(self, original_uid: str) -> MigrationRow | None:
        row = self._db.query_one(
            f"""SELECT TOP 1 {COLUMNS} FROM rule_migrations
                WHERE original_uid = :original_uid
                ORDER BY migrated_at DESC, id DESC""",
            {"original_uid": original_uid},
        )
        return _row(row) if row is not None else None

    def latest_migrations_for_originals(self, original_uids: list[str]) -> dict[str, MigrationRow]:
        # shortcut: one bind per uid, so SQL Server's 2100-parameter cap is the limit. Chunk this
        # before a caller sends more than 2000.
        binds = {f"uid{i}": uid for i, uid in enumerate(original_uids)}
        rows = self._db.query(
            f"""SELECT {COLUMNS} FROM (
                    SELECT {COLUMNS},
                           ROW_NUMBER() OVER (PARTITION BY original_uid
                                              ORDER BY migrated_at DESC, id DESC) AS n
                    FROM rule_migrations
                    WHERE original_uid IN ({", ".join(f":{name}" for name in binds)})
                ) latest WHERE n = 1""",
            binds,
        )
        latest = [_row(row) for row in rows]
        return {row.original_uid: row for row in latest if row.original_uid is not None}

    def migrations_for(self, uids: Collection[str]) -> list[MigrationRow]:
        rows = self._db.query(MIGRATIONS_FOR_SQL, {"uids": json.dumps(list(uids))})
        return [_row(row) for row in rows]

    def created_by_team(self, team_id: str) -> list[str]:
        rows = self._db.query(
            """SELECT created_uid FROM rule_migrations
               WHERE team_id = :team_id AND created_uid IS NOT NULL
               GROUP BY created_uid ORDER BY MIN(id)""",
            {"team_id": team_id},
        )
        return [row["created_uid"] for row in rows]

    def originals_of_team(self, team_id: str, folder_uids: Collection[str]) -> list[MigrationRow]:
        rows = self._db.query(
            ORIGINALS_OF_TEAM_SQL, {"team_id": team_id, "folders": json.dumps(list(folder_uids))}
        )
        return [_row(row) for row in rows]


class SqlRegistry:
    """The registry in `rule_migrations`; a read that can't be answered is RegistryUnavailableError."""

    def __init__(self, pool: WebDatabasePool, clock: Callable[[], float]) -> None:
        self._pool = pool
        self._clock = clock

    @contextmanager
    def _db(self) -> Iterator[Database]:
        try:
            with self._pool.connect() as db:
                yield db
        except Exception as exc:
            # The engine hides bound parameters, and the log trims the message and strips URL
            # credentials. SQL Server's own text can still quote a value it truncated (a uid or
            # a title here): never a password, token or session id, which no column holds.
            log.warn("registry.sql", "A registry query failed", exc=exc)
            raise RegistryUnavailableError from None

    @contextmanager
    def transaction(self) -> Iterator[RegistryTx]:
        with self._db() as db, db.transaction():
            yield SqlRegistryTx(db, self._clock)

    @contextmanager
    def _reader(self) -> Iterator[SqlRegistryTx]:
        with self._db() as db:
            yield SqlRegistryTx(db, self._clock)

    def _write[T](self, statement: Callable[[RegistryTx], T], what: str) -> T | None:
        try:
            with self.transaction() as tx:
                return statement(tx)
        except RegistryUnavailableError:  # already logged by _db
            log.warn(
                "registry.write",
                "A registry write failed ({what}); the migration is unaffected",
                what=what,
            )
            return None

    def record_migration(
        self,
        *,
        original_uid: str | None,
        original_title: str | None,
        created_uid: str | None,
        created_title: str,
        folder_uid: str | None,
        deleted_original: bool,
        created_via: str,
        migrated_by: str | None,
        team_id: str | None = None,
    ) -> int | None:
        return self._write(
            lambda tx: tx.insert_migration(
                original_uid=original_uid,
                original_title=original_title,
                created_uid=created_uid,
                created_title=created_title,
                folder_uid=folder_uid,
                deleted_original=deleted_original,
                created_via=created_via,
                migrated_by=migrated_by,
                team_id=team_id,
            ),
            f"recordMigration {'new' if original_uid is None else original_uid} -> {created_uid}",
        )

    def record_view_delete(
        self, uid: str, title: str, folder_uid: str | None, deleted_by: str | None
    ) -> None:
        self._write(
            lambda tx: tx.insert_migration(
                original_uid=None,
                original_title=None,
                created_uid=uid,
                created_title=title,
                folder_uid=folder_uid,
                deleted_original=True,
                created_via="view-delete",
                migrated_by=deleted_by,
            ),
            f"recordViewDelete {uid}",
        )

    def mark_original_deleted(self, row_id: int) -> None:
        self._write(lambda tx: tx.mark_original_deleted(row_id), f"markOriginalDeleted {row_id}")

    def latest_migration_for_original(self, original_uid: str) -> MigrationRow | None:
        with self._reader() as tx:
            return tx.latest_migration_for_original(original_uid)

    def latest_migrations_for_originals(self, original_uids: list[str]) -> dict[str, MigrationRow]:
        if not original_uids:
            return {}
        with self._reader() as tx:
            return tx.latest_migrations_for_originals(original_uids)

    def migrations_for(self, uids: Collection[str]) -> list[MigrationRow]:
        if not uids:
            return []
        with self._reader() as tx:
            return tx.migrations_for(uids)

    def created_by_team(self, team_id: str) -> list[str]:
        with self._reader() as tx:
            return tx.created_by_team(team_id)

    def originals_of_team(self, team_id: str, folder_uids: Collection[str]) -> list[MigrationRow]:
        with self._reader() as tx:
            return tx.originals_of_team(team_id, folder_uids)
