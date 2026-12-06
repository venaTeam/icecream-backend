"""A rule's query preview, kept per rule version, so Grafana evaluates it once for each."""

from __future__ import annotations

import asyncio

import pytest

from icecream.assistant.evidence.cache import Preview, PreviewCache
from icecream.assistant.evidence.extract import QueryEvidence

pytestmark = pytest.mark.anyio

UPDATED = "2026-01-01T00:00:00Z"
EDITED = "2026-01-02T00:00:00Z"
RAN: Preview = (QueryEvidence(series_count=1, labels={}, query_only={}), None)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Runs:
    """A preview that counts how often it ran, and answers what it was given."""

    def __init__(self, *answers: Preview | Exception) -> None:
        self.answers = list(answers) or [RAN]
        self.count = 0
        self.gate: asyncio.Event | None = None

    async def __call__(self) -> Preview:
        self.count += 1
        answer = self.answers[min(self.count, len(self.answers)) - 1]
        if self.gate is not None:
            await self.gate.wait()
        if isinstance(answer, Exception):
            raise answer
        return answer


async def test_a_rule_version_is_previewed_once() -> None:
    cache, run = PreviewCache(), Runs()
    for _ in range(3):  # however many answers ask, and however long after
        assert await cache.get_or_run("r1", UPDATED, run) is RAN
    assert run.count == 1
    await cache.get_or_run("r2", UPDATED, run)
    assert run.count == 2  # another rule


async def test_an_edited_rule_is_previewed_afresh_once() -> None:
    cache, run = PreviewCache(), Runs()
    await cache.get_or_run("r1", UPDATED, run)
    for _ in range(3):
        await cache.get_or_run("r1", EDITED, run)
    assert run.count == 2


async def test_a_rule_without_updated_is_never_kept() -> None:
    cache, run = PreviewCache(), Runs()
    for updated in (None, ""):
        await cache.get_or_run("r1", updated, run)
        await cache.get_or_run("r1", updated, run)
    assert run.count == 4


@pytest.mark.parametrize("reason", ["error", "timeout", "forbidden"])
async def test_a_failed_preview_is_asked_again(reason: str) -> None:
    cache, run = PreviewCache(), Runs((None, reason), RAN)
    assert await cache.get_or_run("r1", UPDATED, run) == (None, reason)
    assert await cache.get_or_run("r1", UPDATED, run) is RAN
    assert await cache.get_or_run("r1", UPDATED, run) is RAN
    assert run.count == 2


async def test_a_preview_that_found_no_series_is_kept() -> None:
    cache, run = PreviewCache(), Runs((None, "no_series"))
    for _ in range(2):
        assert await cache.get_or_run("r1", UPDATED, run) == (None, "no_series")
    assert run.count == 1


async def test_a_raising_preview_is_asked_again() -> None:
    cache, run = PreviewCache(), Runs(RuntimeError("boom"), RAN)
    with pytest.raises(RuntimeError):
        await cache.get_or_run("r1", UPDATED, run)
    assert await cache.get_or_run("r1", UPDATED, run) is RAN
    assert run.count == 2


async def test_callers_at_once_share_one_preview() -> None:
    cache, run = PreviewCache(), Runs()
    run.gate = asyncio.Event()
    callers = [asyncio.ensure_future(cache.get_or_run("r1", UPDATED, run)) for _ in range(3)]
    await asyncio.sleep(0)  # all three are waiting on the one preview
    run.gate.set()
    assert await asyncio.gather(*callers) == [RAN, RAN, RAN]
    assert run.count == 1


async def test_callers_at_once_get_the_same_failure_and_the_next_one_asks_again() -> None:
    cache, run = PreviewCache(), Runs((None, "error"), RAN)
    run.gate = asyncio.Event()
    callers = [asyncio.ensure_future(cache.get_or_run("r1", UPDATED, run)) for _ in range(2)]
    await asyncio.sleep(0)
    run.gate.set()
    assert await asyncio.gather(*callers) == [(None, "error"), (None, "error")]
    assert run.count == 1  # nothing was kept, and nobody asked Grafana twice
    assert await cache.get_or_run("r1", UPDATED, run) is RAN
    assert run.count == 2


async def test_callers_at_once_all_get_a_raised_failure_and_the_next_asks_again() -> None:
    cache, run = PreviewCache(), Runs(RuntimeError("boom"), RAN)
    run.gate = asyncio.Event()
    callers = [asyncio.ensure_future(cache.get_or_run("r1", UPDATED, run)) for _ in range(2)]
    await asyncio.sleep(0)
    run.gate.set()
    results = await asyncio.gather(*callers, return_exceptions=True)
    assert [type(r) for r in results] == [RuntimeError, RuntimeError]
    assert await cache.get_or_run("r1", UPDATED, run) is RAN
    assert run.count == 2


async def test_a_caller_that_leaves_does_not_stop_the_preview_for_the_others() -> None:
    cache, run = PreviewCache(), Runs()
    run.gate = asyncio.Event()
    first = asyncio.ensure_future(cache.get_or_run("r1", UPDATED, run))
    second = asyncio.ensure_future(cache.get_or_run("r1", UPDATED, run))
    await asyncio.sleep(0)
    first.cancel()
    run.gate.set()
    assert await second is RAN
    assert run.count == 1
    assert await cache.get_or_run("r1", UPDATED, run) is RAN  # kept all the same
    assert run.count == 1


async def test_the_least_recently_used_rule_goes_first() -> None:
    cache, run = PreviewCache(max_rules=2), Runs()
    await cache.get_or_run("r1", UPDATED, run)
    await cache.get_or_run("r2", UPDATED, run)
    await cache.get_or_run("r1", UPDATED, run)  # r1 is used again: r2 is now the oldest
    await cache.get_or_run("r3", UPDATED, run)
    assert run.count == 3
    for uid in ("r1", "r3"):
        await cache.get_or_run(uid, UPDATED, run)
    assert run.count == 3  # kept
    await cache.get_or_run("r2", UPDATED, run)
    assert run.count == 4  # gone
