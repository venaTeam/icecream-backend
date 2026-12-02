"""In-memory fakes of the stores, so unit tests never reach SQL Server.

The contract suites in `tests/contracts` hold each fake to what its SQL store does.
"""

from __future__ import annotations

import copy
import secrets
from collections.abc import Callable

from icecream.config import Settings
from icecream.session.store import (
    SESSION_ID_BYTES,
    SessionData,
    SessionLifetime,
    hash_session_id,
)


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
