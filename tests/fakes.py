"""In-memory fakes of the stores, so unit tests never reach SQL Server.

The contract suites in `tests/contracts` hold each fake to what its SQL store does.
"""

from __future__ import annotations

import copy
import dataclasses
import secrets
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager, suppress

from icecream.config import Settings
from icecream.contract.models import RequestState
from icecream.errors import ApiError, RegistryUnavailableError
from icecream.registry.store import SOURCE, MigrationRow
from icecream.requests import (
    ALREADY_REQUESTED,
    LIST_LIMIT,
    Draft,
    MigrationRequest,
)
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
        self._next_id = 1

    @contextmanager
    def transaction(self) -> Iterator[MemoryRegistry]:
        rows = list(self._rows)
        try:
            yield self
        except BaseException:
            self._rows = rows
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


def _waiting_first(rows: Iterable[MigrationRequest]) -> list[MigrationRequest]:
    """Waiting first, then newest (the highest id) first, at most `LIST_LIMIT`, as SQL orders."""
    return sorted(rows, key=lambda row: (row.state != "requested", -row.id))[:LIST_LIMIT]


class MemoryRequests:
    """A RequestStore in a list, as `SqlRequests` answers it."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._rows: list[MigrationRequest] = []

    def send(
        self,
        *,
        rule_uid: str,
        rule_title: str,
        folder_uid: str,
        from_team_id: str,
        to_team_id: str,
        asked: Draft,
        note: str | None,
        by: str,
    ) -> MigrationRequest:
        # The filtered unique index of `migration_requests`.
        if rule_uid in self.open_for([rule_uid]):
            raise ApiError(409, "already_requested", ALREADY_REQUESTED)
        row = MigrationRequest(
            id=len(self._rows) + 1,
            rule_uid=rule_uid,
            rule_title=rule_title,
            folder_uid=folder_uid,
            from_team_id=from_team_id,
            to_team_id=to_team_id,
            state="requested",
            asked=asked,
            final=None,
            note=note,
            requested_by=by,
            requested_at=utc_naive(self._clock()),
            decided_by=None,
            decided_at=None,
            reason=None,
            copy_uid=None,
        )
        self._rows.append(row)
        return row

    def get(self, request_id: int) -> MigrationRequest | None:
        return next((row for row in self._rows if row.id == request_id), None)

    def sent_by(self, team_id: str) -> list[MigrationRequest]:
        return _waiting_first(row for row in self._rows if row.from_team_id == team_id)

    def received_by(self, team_id: str) -> list[MigrationRequest]:
        return _waiting_first(row for row in self._rows if row.to_team_id == team_id)

    def waiting_for(self, team_id: str) -> int:
        return sum(
            1 for row in self._rows if row.to_team_id == team_id and row.state == "requested"
        )

    def open_for(self, rule_uids: Collection[str]) -> dict[str, MigrationRequest]:
        return {
            row.rule_uid: row
            for row in self._rows
            if row.state == "requested" and row.rule_uid in rule_uids
        }

    def close(
        self,
        request_id: int,
        state: RequestState,
        *,
        by: str,
        reason: str | None = None,
        final: Draft | None = None,
        copy_uid: str | None = None,
    ) -> bool:
        if state == "requested":
            raise ValueError("a request is never reopened")
        row = self.get(request_id)
        if row is None or row.state != "requested":
            return False
        self._rows[self._rows.index(row)] = dataclasses.replace(
            row,
            state=state,
            decided_by=by,
            decided_at=utc_naive(self._clock()),
            reason=reason,
            final=final,
            copy_uid=copy_uid,
        )
        return True

    def approve_after_copy(self, request_id: int, *, by: str, final: Draft, copy_uid: str) -> None:
        row = self.get(request_id)
        if row is not None:
            self._rows[self._rows.index(row)] = dataclasses.replace(
                row,
                state="approved",
                decided_by=by,
                decided_at=utc_naive(self._clock()),
                reason=None,
                final=final,
                copy_uid=copy_uid,
            )
