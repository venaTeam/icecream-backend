"""The migration lock's release: a connection that fails to close never replaces the answer."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
from typing import Any, cast

import pytest
from alerts_bi_shared.db.connection import WebDatabasePool

from icecream.actions import lock
from icecream.errors import ApiError


class BrokenClose:
    def __enter__(self) -> BrokenClose:
        return self

    def __exit__(self, *exc: object) -> None:
        raise OSError("the connection did not close")


@pytest.fixture(autouse=True)
def held(monkeypatch: pytest.MonkeyPatch) -> None:
    def acquire(stack: ExitStack, _pool: Any, _uid: str) -> int:
        stack.enter_context(BrokenClose())
        return 0

    monkeypatch.setattr(lock, "_acquire", acquire)


async def _run(fail: bool) -> str:
    async with lock.migration_lock(cast(WebDatabasePool, None), "r1"):
        if fail:
            raise ApiError(409, "title_exists", "Taken.")
        return "migrated"


def test_a_failed_close_keeps_the_answer() -> None:
    assert asyncio.run(_run(fail=False)) == "migrated"


def test_a_failed_close_keeps_the_error() -> None:
    with pytest.raises(ApiError) as caught:
        asyncio.run(_run(fail=True))
    assert caught.value.error == "title_exists"
