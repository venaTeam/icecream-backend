"""FolderAccess: what a caller may View, kept 30 s per login and folder, failing closed."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
import pytest
import respx

from icecream.deps import Caller
from icecream.grafana.access import FolderAccess, FolderViews, ViewCache
from icecream.grafana.client import GrafanaClient
from icecream.grafana.errors import GrafanaAPIError
from icecream.session.store import SessionData
from tests.conftest import ADMIN_TOKEN, GRAFANA, FakeClock
from tests.test_permissions import grant

VIEWABLE = [grant("View", builtInRole="Viewer")]
HIDDEN = [grant("Edit", teamId=99, team="other")]


def caller(role: str = "Viewer", login: str = "alice") -> Caller:
    data = SessionData(login=login, org_role=role, teams=[])
    return Caller(session=None, data=data)  # type: ignore[arg-type]


def permissions(mock: respx.MockRouter, folder: str, **answer: Any) -> respx.Route:
    route = mock.get(f"{GRAFANA}/api/access-control/folders/{folder}")
    return route.respond(**answer)


def ask(cache: ViewCache, who: Caller, *folders: str) -> FolderViews:
    async def run() -> FolderViews:
        async with httpx.AsyncClient() as http:
            admin = GrafanaClient(http, GRAFANA, token=ADMIN_TOKEN, admin=True)
            return await FolderAccess(admin, who, cache).can_view_all(folders)

    return asyncio.run(run())


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(1000.0)


@pytest.fixture
def cache(clock: FakeClock) -> ViewCache:
    return ViewCache(clock)


def test_an_answer_is_kept_for_30_seconds(cache: ViewCache, clock: FakeClock) -> None:
    with respx.mock() as mock:
        route = permissions(mock, "a", json=VIEWABLE)
        assert ask(cache, caller(), "a") == {"a": True}
        clock.advance(29)
        assert ask(cache, caller(), "a") == {"a": True}
        assert route.call_count == 1
        clock.advance(2)
        assert ask(cache, caller(), "a") == {"a": True}
        assert route.call_count == 2


def test_a_no_is_kept_too_and_each_login_has_its_own(cache: ViewCache) -> None:
    with respx.mock() as mock:
        route = permissions(mock, "a", json=HIDDEN)
        assert ask(cache, caller(), "a") == {"a": False}
        assert ask(cache, caller(), "a") == {"a": False}
        assert route.call_count == 1
        assert ask(cache, caller(login="bob"), "a") == {"a": False}
        assert route.call_count == 2


def test_a_full_cache_of_live_answers_drops_the_oldest(clock: FakeClock) -> None:
    """Bounded even when no answer has expired: the oldest goes, a new one is always kept."""
    small = ViewCache(clock, max_answers=3)
    for n in range(5):
        small.put("alice", f"f{n}", n % 2 == 0)
        clock.advance(1)  # all alive (30 s)
    assert len(small._answers) == 3
    assert [small.get("alice", f"f{n}") for n in range(5)] == [None, None, True, False, True]
    small.put("alice", "f4", False)  # an answer renewed is not a second entry
    assert (len(small._answers), small.get("alice", "f4")) == (3, False)


def test_an_org_admin_is_never_asked(cache: ViewCache) -> None:
    with respx.mock():  # an unmocked call would fail the test
        assert ask(cache, caller("Admin"), "a", "b") == {"a": True, "b": True}


@pytest.mark.parametrize(
    ("role", "admin"), [("Admin", True), ("admin", True), ("Editor", False), ("Viewer", False)]
)
def test_the_answer_says_whether_the_caller_is_an_org_admin(
    cache: ViewCache, role: str, admin: bool
) -> None:
    """An org Admin may View every folder, one nobody can name too: the answer carries it."""
    with respx.mock(assert_all_called=False) as mock:  # an Admin is never asked
        permissions(mock, "a", json=VIEWABLE)
        assert ask(cache, caller(role), "a").admin is admin


def test_each_folder_is_asked_once(cache: ViewCache) -> None:
    with respx.mock() as mock:
        a = permissions(mock, "a", json=VIEWABLE)
        b = permissions(mock, "b", json=HIDDEN)
        assert ask(cache, caller(), "a", "b", "a") == {"a": True, "b": False}
        assert (a.call_count, b.call_count) == (1, 1)


@pytest.mark.parametrize("status", [500, 502, 401, 403, 404])
def test_a_failure_is_no_and_is_not_kept(
    cache: ViewCache, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    secret = "glsa_a_body_that_must_not_be_logged"
    with respx.mock(assert_all_called=False) as mock:
        route = permissions(mock, "a", status_code=status, json={"message": secret})
        mock.get(f"{GRAFANA}/api/folders/a").respond(200, json={})
        assert ask(cache, caller(), "a") == {"a": False}
        assert ask(cache, caller(), "a") == {"a": False}
        # A refused service account or a missing folder is an answer; a failure is asked again.
        assert route.call_count == (1 if status in (403, 404) else 2)
    assert secret not in caplog.text


def test_unreachable_grafana_is_no(cache: ViewCache) -> None:
    with respx.mock() as mock:
        permissions(mock, "a", json=[]).mock(side_effect=httpx.ConnectError("refused"))
        assert ask(cache, caller(), "a") == {"a": False}


def test_check_view_raises_where_can_view_fails_closed(cache: ViewCache) -> None:
    async def run() -> tuple[bool, str]:
        async with httpx.AsyncClient() as http:
            admin = GrafanaClient(http, GRAFANA, token=ADMIN_TOKEN, admin=True)
            access = FolderAccess(admin, caller(), cache)
            closed = await access.can_view("a")
            with pytest.raises(GrafanaAPIError) as raised:
                await access.check_view("a")
            return closed, type(raised.value).__name__

    with respx.mock() as mock:
        mock.get(f"{GRAFANA}/api/access-control/folders/a").mock(
            side_effect=httpx.ConnectError("x")
        )
        assert asyncio.run(run()) == (False, "GrafanaAPIError")
    assert cache.get("alice", "a") is None  # a failed check is not kept
