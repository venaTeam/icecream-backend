"""Sessions and where they are kept.

The session id itself is never stored, only its SHA-256, and neither is the
user's password: a session holds who the user is and what Grafana said about
their role and teams when they were last verified. Sessions live in the
`web_sessions` table that admin's migration 025 creates.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from alerts_bi_shared.db.connection import Database, WebDatabasePool
from alerts_bi_shared.logging_setup import log

from icecream.config import Settings
from icecream.errors import DatabaseUnavailableError

# The id is 32 random bytes, as the spec says.
SESSION_ID_BYTES = 32


@dataclass
class SessionData:
    login: str
    user_id: int | None = None
    org_role: str | None = None
    # [{"id": ..., "name": ...}]
    teams: list[dict[str, Any]] = field(default_factory=list)
    # Unix seconds; create() sets the first two.
    created_at: float = 0.0
    last_used_at: float = 0.0
    last_verified_at: float = 0.0


class SessionStore(Protocol):
    """Keeps sessions by id, with an idle timeout and an absolute cap.

    Every method raises DatabaseUnavailableError when the database can't answer.
    """

    def create(self, data: SessionData) -> str:
        """Store a new session and return its id."""
        ...

    def get(self, sid: str) -> SessionData | None:
        """The session, or None when it is unknown or has expired."""
        ...

    def update(self, sid: str, data: SessionData) -> None:
        """Replace a live session's user data and last_verified_at."""
        ...

    def touch(self, sid: str, data: SessionData) -> None:
        """Mark the session used now, at most once per touch interval."""
        ...

    def delete(self, sid: str) -> None: ...

    def delete_expired(self) -> int:
        """Remove expired sessions; returns how many."""
        ...

    def cookie_expires_at(self, data: SessionData) -> float:
        """When the session cookie should expire if the session is used now."""
        ...


def hash_session_id(sid: str) -> bytes:
    return hashlib.sha256(sid.encode()).digest()


class SessionLifetime:
    """The idle timeout, the absolute cap and the touch throttle: every store applies the same."""

    def __init__(self, settings: Settings, clock: Callable[[], float]) -> None:
        self._ttl = settings.session_ttl_minutes * 60
        self._max_ttl = settings.session_max_ttl_days * 86400
        # Never touch less often than half the idle TTL, or active users would expire.
        self._touch_interval = min(settings.session_touch_interval_seconds, self._ttl / 2)
        self._clock = clock

    def _expired(self, data: SessionData, now: float) -> bool:
        return now - data.last_used_at >= self._ttl or now - data.created_at >= self._max_ttl

    def _touch_at(self, data: SessionData) -> float | None:
        """Now, when the session was last used long enough ago to write it down; else None."""
        now = self._clock()
        return None if now - data.last_used_at < self._touch_interval else now

    def cookie_expires_at(self, data: SessionData) -> float:
        return min(self._clock() + self._ttl, data.created_at + self._max_ttl)


def _utc(seconds: float) -> datetime:
    """DATETIME2(3) holds UTC without a zone, to the millisecond."""
    return datetime.fromtimestamp(round(seconds, 3), UTC).replace(tzinfo=None)


def _seconds(moment: datetime) -> float:
    return moment.replace(tzinfo=UTC).timestamp()


def _session(row: dict[str, Any]) -> SessionData:
    # user_id and org_role are NOT NULL in SQL: 0 and "" stand for "Grafana hadn't said yet".
    return SessionData(
        login=row["login"],
        user_id=row["user_id"] or None,
        org_role=row["org_role"] or None,
        teams=json.loads(row["teams"]),
        created_at=_seconds(row["created_at"]),
        last_used_at=_seconds(row["last_used_at"]),
        last_verified_at=_seconds(row["last_verified_at"]),
    )


class SqlSessionStore(SessionLifetime):
    """Sessions in `web_sessions`; any SQL failure is `DatabaseUnavailableError`, never "no session"."""

    def __init__(
        self, pool: WebDatabasePool, settings: Settings, clock: Callable[[], float]
    ) -> None:
        super().__init__(settings, clock)
        self._pool = pool

    @contextmanager
    def _db(self) -> Iterator[Database]:
        try:
            with self._pool.connect() as db:
                yield db
        except Exception as exc:
            # The engine hides bound parameters, and the log trims the message and strips URL
            # credentials. SQL Server's own text can still quote a value it truncated (a login or
            # a role here): never a password, token or session id, which no column holds.
            log.warn("sessions.sql", "A session query failed", exc=exc)
            raise DatabaseUnavailableError from None

    def create(self, data: SessionData) -> str:
        sid = secrets.token_urlsafe(SESSION_ID_BYTES)
        data.created_at = data.last_used_at = self._clock()
        with self._db() as db, db.transaction():
            db.execute(
                """INSERT INTO web_sessions (id_hash, login, user_id, org_role, teams,
                                             created_at, last_used_at, last_verified_at)
                   VALUES (:id_hash, :login, :user_id, :org_role, :teams,
                           :created_at, :last_used_at, :last_verified_at)""",
                {
                    "id_hash": hash_session_id(sid),
                    "login": data.login,
                    "user_id": data.user_id or 0,
                    "org_role": data.org_role or "",
                    "teams": json.dumps(data.teams),
                    "created_at": _utc(data.created_at),
                    "last_used_at": _utc(data.last_used_at),
                    "last_verified_at": _utc(data.last_verified_at),
                },
            )
        return sid

    def get(self, sid: str) -> SessionData | None:
        with self._db() as db:
            row = db.query_one(
                """SELECT login, user_id, org_role, teams, created_at, last_used_at,
                          last_verified_at
                   FROM web_sessions WHERE id_hash = :id_hash""",
                {"id_hash": hash_session_id(sid)},
            )
        if row is None:
            return None
        data = _session(row)
        if self._expired(data, self._clock()):
            self.delete(sid)
            return None
        return data

    def update(self, sid: str, data: SessionData) -> None:
        with self._db() as db, db.transaction():
            db.execute(
                """UPDATE web_sessions
                   SET login = :login, user_id = :user_id, org_role = :org_role, teams = :teams,
                       last_verified_at = :last_verified_at
                   WHERE id_hash = :id_hash""",
                {
                    "id_hash": hash_session_id(sid),
                    "login": data.login,
                    "user_id": data.user_id or 0,
                    "org_role": data.org_role or "",
                    "teams": json.dumps(data.teams),
                    "last_verified_at": _utc(data.last_verified_at),
                },
            )

    def touch(self, sid: str, data: SessionData) -> None:
        now = self._touch_at(data)
        if now is None:
            return
        with self._db() as db, db.transaction():
            db.execute(
                "UPDATE web_sessions SET last_used_at = :now WHERE id_hash = :id_hash",
                {"now": _utc(now), "id_hash": hash_session_id(sid)},
            )
        data.last_used_at = now

    def delete(self, sid: str) -> None:
        with self._db() as db, db.transaction():
            db.execute(
                "DELETE FROM web_sessions WHERE id_hash = :id_hash",
                {"id_hash": hash_session_id(sid)},
            )

    def delete_expired(self) -> int:
        now = self._clock()
        with self._db() as db, db.transaction():
            gone = db.query(
                """DELETE FROM web_sessions OUTPUT deleted.id_hash
                   WHERE last_used_at <= :idle OR created_at <= :old""",
                {"idle": _utc(now - self._ttl), "old": _utc(now - self._max_ttl)},
            )
        return len(gone)
