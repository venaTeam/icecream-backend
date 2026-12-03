"""The migrations registry (docs/PLAN-v1-migrated-flag.md section 4), in SQL Server.

Two tables, which admin's migration 026 creates:
  rule_migrations:           one row per step this tool performed or discovered, and the rows
                             the old tool wrote (source 'old tool'; ICE-9 imports them)
  rule_migration_seed_scans: folders whose one-time seeder pass is complete

A read that can't reach the database raises RegistryUnavailableError (503): "no memory" would
show a migrated rule as migratable. A write still never fails the migration itself: the public
write methods log and carry on, so at worst a migrated rule loses its badge until the seeder
finds it again on the next folder load.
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

    def is_folder_seeded(self, folder_uid: str) -> bool: ...

    def mark_folder_seeded(self, folder_uid: str, pairs_found: int) -> None: ...

    def migrations_for_folder(self, folder_uid: str) -> list[MigrationRow]: ...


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

    def is_folder_seeded(self, folder_uid: str) -> bool: ...

    def mark_folder_seeded(self, folder_uid: str, pairs_found: int) -> None: ...

    def migrations_for_folder(self, folder_uid: str) -> list[MigrationRow]: ...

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

    def is_folder_seeded(self, folder_uid: str) -> bool:
        # The range lock is held to the end of the transaction, so two first loads of a folder
        # can't both seed it: the second waits here, then finds the mark.
        row = self._db.query_one(
            """SELECT 1 AS seeded FROM rule_migration_seed_scans WITH (UPDLOCK, HOLDLOCK)
               WHERE folder_uid = :folder_uid""",
            {"folder_uid": folder_uid},
        )
        return row is not None

    def mark_folder_seeded(self, folder_uid: str, pairs_found: int) -> None:
        self._db.execute(
            """UPDATE rule_migration_seed_scans WITH (UPDLOCK, SERIALIZABLE)
               SET seeded_at = :now, pairs_found = :pairs_found WHERE folder_uid = :folder_uid;
               IF @@ROWCOUNT = 0
                   INSERT INTO rule_migration_seed_scans (folder_uid, seeded_at, pairs_found)
                   VALUES (:folder_uid, :now, :pairs_found)""",
            {
                "folder_uid": folder_uid,
                "now": utc_naive(self._clock()),
                "pairs_found": pairs_found,
            },
        )

    def migrations_for_folder(self, folder_uid: str) -> list[MigrationRow]:
        rows = self._db.query(
            f"SELECT {COLUMNS} FROM rule_migrations WHERE folder_uid = :folder_uid ORDER BY id",
            {"folder_uid": folder_uid},
        )
        return [_row(row) for row in rows]

    def latest_migration_for_original(self, original_uid: str) -> MigrationRow | None:
        row = self._db.query_one(
            f"""SELECT TOP 1 {COLUMNS} FROM rule_migrations
                WHERE original_uid = :original_uid
                ORDER BY migrated_at DESC, id DESC""",
            {"original_uid": original_uid},
        )
        return _row(row) if row is not None else None

    def latest_migrations_for_originals(self, original_uids: list[str]) -> dict[str, MigrationRow]:
        # shortcut: one bind per uid, so SQL Server's 2100-parameter cap is the limit; the one
        # caller (migration-status) allows 100 uids. Chunk this before a caller sends more.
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
        # The uids go in as one JSON parameter, not an IN list, so SQL Server's 2100-parameter cap
        # never applies. The binary collation is the column's (migration 026): "Abc" is not "abc".
        # OPENJSON cuts a value to its declared width, so the width is more than the column's 64:
        # a uid that is too long for the column then matches nothing, instead of matching its
        # first 64 characters. OPENJSON needs database compatibility level 130 or more.
        rows = self._db.query(
            f"""WITH wanted AS (
                    SELECT uid COLLATE Latin1_General_100_BIN2 AS uid
                    FROM OPENJSON(:uids) WITH (uid NVARCHAR(256) '$')
                )
                SELECT {COLUMNS} FROM rule_migrations
                WHERE original_uid IN (SELECT uid FROM wanted)
                   OR created_uid IN (SELECT uid FROM wanted)
                ORDER BY id""",
            {"uids": json.dumps(list(uids))},
        )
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
        # The folders go in as one JSON parameter, as in `migrations_for`.
        rows = self._db.query(
            f"""WITH folders AS (
                    SELECT uid COLLATE Latin1_General_100_BIN2 AS uid
                    FROM OPENJSON(:folders) WITH (uid NVARCHAR(256) '$')
                )
                SELECT {COLUMNS} FROM rule_migrations
                WHERE original_uid IS NOT NULL AND created_uid IS NOT NULL
                  AND (team_id = :team_id
                       OR (created_via = N'clone-and-delete'
                           AND folder_uid IN (SELECT uid FROM folders)))
                ORDER BY id""",
            {"team_id": team_id, "folders": json.dumps(list(folder_uids))},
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

    def is_folder_seeded(self, folder_uid: str) -> bool:
        with self._reader() as tx:
            return tx.is_folder_seeded(folder_uid)

    def mark_folder_seeded(self, folder_uid: str, pairs_found: int) -> None:
        self._write(
            lambda tx: tx.mark_folder_seeded(folder_uid, pairs_found),
            f"markFolderSeeded {folder_uid}",
        )

    def migrations_for_folder(self, folder_uid: str) -> list[MigrationRow]:
        with self._reader() as tx:
            return tx.migrations_for_folder(folder_uid)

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
