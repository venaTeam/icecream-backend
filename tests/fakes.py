"""In-memory fakes of the stores, so unit tests never reach SQL Server.

The contract suites in `tests/contracts` hold each fake to what its SQL store does.
"""

from __future__ import annotations

import copy
import dataclasses
import secrets
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager, suppress

from icecream.config import Settings
from icecream.errors import RegistryUnavailableError
from icecream.registry.store import SOURCE, MigrationRow
from icecream.session.store import (
    SESSION_ID_BYTES,
    SessionData,
    SessionLifetime,
    hash_session_id,
)
from icecream.sql import utc_naive

# The width of the uid columns of `rule_migrations` (admin's migration 026).
UID_WIDTH = 64


class MemorySessionStore(SessionLifetime):
    """A SessionStore in a dict; rows are copied in and out, as a database would."""

    def __init__(self, settings: Settings, clock: Callable[[], float]) -> None:
        super().__init__(settings, clock)
        self._rows: dict[bytes, SessionData] = {}

    def create(self, data: SessionData) -> str:
        sid = secrets.token_urlsafe(SESSION_ID_BYTES)
        data.created_at = data.last_used_at = self._clock()
        self._rows[hash_session_id(sid)] = copy.deepcopy(data)
        return sid

    def get(self, sid: str) -> SessionData | None:
        row = self._rows.get(hash_session_id(sid))
        if row is None:
            return None
        if self._expired(row, self._clock()):
            self.delete(sid)
            return None
        return copy.deepcopy(row)

    def update(self, sid: str, data: SessionData) -> None:
        row = self._rows.get(hash_session_id(sid))
        if row is not None:
            row.login, row.user_id, row.org_role = data.login, data.user_id, data.org_role
            row.teams = copy.deepcopy(data.teams)
            row.last_verified_at = data.last_verified_at

    def touch(self, sid: str, data: SessionData) -> None:
        now = self._touch_at(data)
        if now is None:
            return
        row = self._rows.get(hash_session_id(sid))
        if row is not None:
            row.last_used_at = now
        data.last_used_at = now

    def delete(self, sid: str) -> None:
        self._rows.pop(hash_session_id(sid), None)

    def delete_expired(self) -> int:
        now = self._clock()
        gone = [key for key, row in self._rows.items() if self._expired(row, now)]
        for key in gone:
            del self._rows[key]
        return len(gone)


class MemoryRegistry:
    """A RegistryStore in a list and a dict. A transaction that raises is undone, as in SQL.

    It is its own RegistryTx too: inside `transaction()` the same methods run on the same rows.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._rows: list[MigrationRow] = []
        self._seeded: dict[str, int] = {}
        self._next_id = 1

    @contextmanager
    def transaction(self) -> Iterator[MemoryRegistry]:
        rows, seeded = list(self._rows), dict(self._seeded)
        try:
            yield self
        except BaseException:
            self._rows, self._seeded = rows, seeded
            raise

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
        # As SQL Server refuses a uid that doesn't fit its column, so a test of a failed insert
        # runs the same on the fake.
        if any(len(uid) > UID_WIDTH for uid in (original_uid, created_uid, folder_uid) if uid):
            raise RegistryUnavailableError
        row = MigrationRow(
            id=self._next_id,
            original_uid=original_uid,
            original_title=original_title,
            created_uid=created_uid,
            created_title=created_title,
            folder_uid=folder_uid,
            deleted_original=deleted_original,
            created_via=created_via,
            migrated_by=migrated_by,
            migrated_at=utc_naive(self._clock()),
            team_id=team_id,
            source=SOURCE,
        )
        self._next_id += 1
        self._rows.append(row)
        return row.id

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
        # As SqlRegistry: a write outside a transaction that fails is None, never an error.
        try:
            return self.insert_migration(
                original_uid=original_uid,
                original_title=original_title,
                created_uid=created_uid,
                created_title=created_title,
                folder_uid=folder_uid,
                deleted_original=deleted_original,
                created_via=created_via,
                migrated_by=migrated_by,
                team_id=team_id,
            )
        except RegistryUnavailableError:
            return None

    def record_view_delete(
        self, uid: str, title: str, folder_uid: str | None, deleted_by: str | None
    ) -> None:
        with suppress(RegistryUnavailableError):
            self.insert_migration(
                original_uid=None,
                original_title=None,
                created_uid=uid,
                created_title=title,
                folder_uid=folder_uid,
                deleted_original=True,
                created_via="view-delete",
                migrated_by=deleted_by,
            )

    def mark_original_deleted(self, row_id: int) -> None:
        self._rows = [
            dataclasses.replace(row, deleted_original=True) if row.id == row_id else row
            for row in self._rows
        ]

    def is_folder_seeded(self, folder_uid: str) -> bool:
        return folder_uid in self._seeded

    def mark_folder_seeded(self, folder_uid: str, pairs_found: int) -> None:
        self._seeded[folder_uid] = pairs_found

    def migrations_for_folder(self, folder_uid: str) -> list[MigrationRow]:
        return [row for row in self._rows if row.folder_uid == folder_uid]

    def latest_migration_for_original(self, original_uid: str) -> MigrationRow | None:
        rows = (row for row in self._rows if row.original_uid == original_uid)
        return max(rows, key=lambda row: (row.migrated_at, row.id), default=None)

    def latest_migrations_for_originals(self, original_uids: list[str]) -> dict[str, MigrationRow]:
        latest = (self.latest_migration_for_original(uid) for uid in original_uids)
        return {row.original_uid: row for row in latest if row and row.original_uid is not None}

    def migrations_for(self, uids: Collection[str]) -> list[MigrationRow]:
        wanted = set(uids)
        return [row for row in self._rows if {row.original_uid, row.created_uid} & wanted]

    def created_by_team(self, team_id: str) -> list[str]:
        made = (row.created_uid for row in self._rows if row.team_id == team_id)
        return list(dict.fromkeys(uid for uid in made if uid is not None))

    def originals_of_team(self, team_id: str, folder_uids: Collection[str]) -> list[MigrationRow]:
        folders = set(folder_uids)
        return [
            row
            for row in self._rows
            if row.original_uid is not None
            and row.created_uid is not None
            and (
                row.team_id == team_id
                or (row.created_via == "clone-and-delete" and row.folder_uid in folders)
            )
        ]
