"""Migration requests (docs: dev/mockups/lvl2-lvl3-requests-design.md, "The request"), in SQL Server.

One table, which admin's migration 028 creates: `migration_requests`, a row for each request an
LVL2 team sends to the team that owns a V1 rule. `asked` is the draft as it was sent and never
changes; `final` is what the owner approved. At most one request per rule is open: the filtered
unique index `ux_migration_requests_open` refuses a second row in state `requested`, and that
refusal, not a read before the write, is what `send` answers as 409.

Every failure of the database is `DatabaseUnavailableError` (503).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from alerts_bi_shared.db.connection import Database, WebDatabasePool
from alerts_bi_shared.logging_setup import log
from sqlalchemy.exc import IntegrityError

from icecream.contract.models import RequestState
from icecream.errors import ApiError, DatabaseUnavailableError
from icecream.jsonio import dumps
from icecream.sql import utc_naive

ALREADY_REQUESTED = "This rule already has an open request."
# The `by` of a request the system withdraws (the rule was migrated outside it, or is gone).
SYSTEM = "icecream"
# The most a list answers: the waiting ones first, then the newest.
LIST_LIMIT = 500
OPEN_INDEX = "ux_migration_requests_open"

Source = Literal["v1", "assistant", "ops", "owner"]


@dataclass(frozen=True)
class Draft:
    """The values of a V2 rule and where each came from."""

    values: dict[str, str]
    sources: dict[str, Source]


@dataclass(frozen=True)
class MigrationRequest:
    id: int
    rule_uid: str
    rule_title: str
    folder_uid: str
    from_team_id: str
    to_team_id: str
    state: RequestState
    asked: Draft
    final: Draft | None
    note: str | None
    requested_by: str
    # UTC, without a zone.
    requested_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    reason: str | None
    copy_uid: str | None


class RequestStore(Protocol):
    """Requests by id; every method raises DatabaseUnavailableError when the database can't answer."""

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
        """A new request in state `requested`; 409 `already_requested` when the rule has one open."""
        ...

    def get(self, request_id: int) -> MigrationRequest | None: ...

    def sent_by(self, team_id: str) -> list[MigrationRequest]:
        """The team's requests in every state, waiting first, then newest first, at most 500."""
        ...

    def received_by(self, team_id: str) -> list[MigrationRequest]:
        """The requests to the team in every state, waiting first, then newest first, at most
        500."""
        ...

    def waiting_for(self, team_id: str) -> int:
        """How many requests to the team are still `requested`."""
        ...

    def open_for(self, rule_uids: Collection[str]) -> dict[str, MigrationRequest]:
        """The request in state `requested` of each rule that has one, by rule uid."""
        ...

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
        """Close a request that is still `requested`; False when it is not (or doesn't exist).
        ValueError for `state` "requested": a request is never reopened."""
        ...

    def approve_after_copy(self, request_id: int, *, by: str, final: Draft, copy_uid: str) -> None:
        """Approved with its copy, whatever its state: only for an approval whose `migrate()` made
        the copy while its own close did not land (the record must say what happened)."""
        ...


COLUMNS = (
    "id, rule_uid, rule_title, folder_uid, from_team_id, to_team_id, state, asked, final, note, "
    "requested_by, requested_at, decided_by, decided_at, reason, copy_uid"
)


def _draft_json(draft: Draft) -> str:
    return dumps({"values": draft.values, "sources": draft.sources})


def _draft(text: str) -> Draft:
    data = json.loads(text)
    return Draft(values=data["values"], sources=data["sources"])


def _request(row: dict[str, Any]) -> MigrationRequest:
    return MigrationRequest(
        **{
            **row,
            "asked": _draft(row["asked"]),
            "final": None if row["final"] is None else _draft(row["final"]),
        }
    )


class SqlRequests:
    """The requests in `migration_requests`."""

    def __init__(self, pool: WebDatabasePool, clock: Callable[[], float] = time.time) -> None:
        self._pool = pool
        self._clock = clock

    @contextmanager
    def _db(self) -> Iterator[Database]:
        try:
            with self._pool.connect() as db:
                yield db
        except ApiError:
            raise
        except Exception as exc:
            # The class only: SQL Server's own text can quote a rule title or a note.
            log.warn("requests.sql", "A requests query failed ({kind})", kind=type(exc).__name__)
            raise DatabaseUnavailableError from None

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
        with self._db() as db, db.transaction():
            try:
                (row,) = db.query(
                    """INSERT INTO migration_requests
                         (rule_uid, rule_title, folder_uid, from_team_id, to_team_id, state, asked,
                          note, requested_by, requested_at)
                       OUTPUT inserted.id
                       VALUES (:rule_uid, :rule_title, :folder_uid, :from_team_id, :to_team_id,
                               N'requested', :asked, :note, :by, :now)""",
                    {
                        "rule_uid": rule_uid,
                        "rule_title": rule_title,
                        "folder_uid": folder_uid,
                        "from_team_id": from_team_id,
                        "to_team_id": to_team_id,
                        "asked": _draft_json(asked),
                        "note": note,
                        "by": by,
                        "now": utc_naive(self._clock()),
                    },
                )
            except IntegrityError as exc:
                # Any other integrity error (a NULL, a state outside the check) is a bug, answered 503.
                if OPEN_INDEX in str(exc.orig):
                    raise ApiError(409, "already_requested", ALREADY_REQUESTED) from None
                raise
            written = db.query_one(
                f"SELECT {COLUMNS} FROM migration_requests WHERE id = :id", {"id": row["id"]}
            )
        assert written is not None  # read back in the transaction that wrote it
        return _request(written)

    def get(self, request_id: int) -> MigrationRequest | None:
        with self._db() as db:
            row = db.query_one(
                f"SELECT {COLUMNS} FROM migration_requests WHERE id = :id", {"id": request_id}
            )
        return None if row is None else _request(row)

    def _of(self, column: str, team_id: str) -> list[MigrationRequest]:
        with self._db() as db:
            rows = db.query(
                f"""SELECT TOP ({LIST_LIMIT}) {COLUMNS} FROM migration_requests
                    WHERE {column} = :team_id
                    ORDER BY CASE WHEN state = N'requested' THEN 0 ELSE 1 END, id DESC""",
                {"team_id": team_id},
            )
        return [_request(row) for row in rows]

    def sent_by(self, team_id: str) -> list[MigrationRequest]:
        return self._of("from_team_id", team_id)

    def received_by(self, team_id: str) -> list[MigrationRequest]:
        return self._of("to_team_id", team_id)

    def waiting_for(self, team_id: str) -> int:
        with self._db() as db:
            row = db.query_one(
                """SELECT COUNT(*) AS n FROM migration_requests
                   WHERE to_team_id = :team_id AND state = N'requested'""",
                {"team_id": team_id},
            )
        return int(row["n"]) if row else 0

    def open_for(self, rule_uids: Collection[str]) -> dict[str, MigrationRequest]:
        if not rule_uids:
            return {}
        # The uids go in as one JSON parameter, not an IN list: no 2100-parameter cap. The state
        # test is the filtered index's, so each uid is one seek of it.
        with self._db() as db:
            rows = db.query(
                f"""SELECT {COLUMNS} FROM migration_requests
                    WHERE state = N'requested' AND rule_uid IN (
                        SELECT uid COLLATE Latin1_General_100_BIN2
                        FROM OPENJSON(:uids) WITH (uid NVARCHAR(256) '$'))""",
                {"uids": json.dumps(list(rule_uids))},
            )
        found = [_request(row) for row in rows]
        return {request.rule_uid: request for request in found}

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
        with self._db() as db, db.transaction():
            # One statement: of two closes of one request, the second finds no row to change.
            changed = db.query(
                """UPDATE migration_requests
                   SET state = :state, decided_by = :by, decided_at = :now, reason = :reason,
                       final = :final, copy_uid = :copy_uid
                   OUTPUT inserted.id
                   WHERE id = :id AND state = N'requested'""",
                {
                    "id": request_id,
                    "state": state,
                    "by": by,
                    "now": utc_naive(self._clock()),
                    "reason": reason,
                    "final": None if final is None else _draft_json(final),
                    "copy_uid": copy_uid,
                },
            )
        return bool(changed)

    def approve_after_copy(self, request_id: int, *, by: str, final: Draft, copy_uid: str) -> None:
        with self._db() as db, db.transaction():
            db.execute(
                """UPDATE migration_requests
                   SET state = N'approved', decided_by = :by, decided_at = :now, reason = NULL,
                       final = :final, copy_uid = :copy_uid
                   WHERE id = :id""",
                {
                    "id": request_id,
                    "by": by,
                    "now": utc_naive(self._clock()),
                    "final": _draft_json(final),
                    "copy_uid": copy_uid,
                },
            )
