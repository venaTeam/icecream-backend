"""SQL Server's application lock on a rule, so one migration of it runs at a time (GR-4)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from dataclasses import replace

import anyio
from alerts_bi_shared.db.connection import WebDatabasePool, connect
from starlette.concurrency import run_in_threadpool

from icecream.errors import ApiError, DatabaseUnavailableError
from icecream.grafana.errors import failure

log = logging.getLogger(__name__)

MIGRATION_RUNNING = "Someone is migrating this rule right now. Try again in a moment."
LOCK_TIMEOUT_MS = 15000


def _acquire(stack: ExitStack, pool: WebDatabasePool, uid: str) -> int:
    """sp_getapplock's result on a session of its own, which `stack` closes."""
    # The statement waits up to LOCK_TIMEOUT_MS: the driver must not give up first.
    config = replace(
        pool.config,
        request_timeout_ms=max(pool.config.request_timeout_ms, LOCK_TIMEOUT_MS + 5000),
    )
    db = stack.enter_context(connect(config, pool.database, autocommit=True))
    row = db.query_one(
        """SET NOCOUNT ON; DECLARE @result INT;
           EXEC @result = sp_getapplock @Resource = :resource, @LockMode = 'Exclusive',
                                        @LockOwner = 'Session', @LockTimeout = :timeout;
           SELECT @result AS result""",
        {"resource": f"icecream-migrate:{uid}", "timeout": LOCK_TIMEOUT_MS},
    )
    return -999 if row is None else int(row["result"])


@asynccontextmanager
async def migration_lock(pool: WebDatabasePool, uid: str) -> AsyncIterator[None]:
    """Hold `icecream-migrate:<uid>` for the block; 409 `migration_running` after 15 s of waiting.

    The lock is the session's, on a connection of its own (not the request pool's, whose
    connections are rolled back and reused), and goes when that connection closes.

    shortcut: each migration in flight holds one SQL connection outside the web pool (5 + 5),
    so concurrent migrations are bounded only by SQL Server's connection limit, and each one
    waiting here holds a threadpool thread for up to 15 s (Starlette's default is 40 threads,
    shared with every other blocking call). The lock is per original uid, so the title check
    is too: two originals with the same title migrated into one folder at once can both pass
    it. Put a semaphore here, and a lock on the destination's title, if a bulk migration ever
    runs many at once.
    """
    stack = ExitStack()
    try:
        try:
            result = await run_in_threadpool(_acquire, stack, pool, uid)
        except Exception as exc:
            log.warning("[migrate] the lock of %s could not be taken: %s", uid, failure(exc))
            raise DatabaseUnavailableError from None
        if result == -1:  # the wait timed out
            raise ApiError(409, "migration_running", MIGRATION_RUNNING)
        if result < 0:
            log.warning("[migrate] the lock of %s was refused (%s)", uid, result)
            raise DatabaseUnavailableError
        yield
    finally:
        # Closing the session releases the lock: also when the request is cancelled.
        # A failed close must not replace the request's answer.
        with anyio.CancelScope(shield=True):
            try:
                await run_in_threadpool(stack.close)
            except Exception as exc:
                log.warning("[migrate] the lock of %s did not close cleanly: %s", uid, failure(exc))
