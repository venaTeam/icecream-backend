"""What every SessionStore does. `MemorySessionStore` (unit) and `SqlSessionStore` (integration)
both run this suite, so the fake can't drift from the real thing.

A subclass named `Test...` supplies the `make_store` fixture.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest

from icecream.config import Settings
from icecream.session.store import SessionData, SessionStore
from tests.conftest import DAY, FakeClock

# Every row this suite creates has this login prefix, so an integration run can clean up its own.
LOGIN_PREFIX = "icecream-it-"
StoreFactory = Callable[[Settings, FakeClock], SessionStore]


def user(name: str = "alice", **fields: object) -> SessionData:
    return SessionData(login=f"{LOGIN_PREFIX}{name}", **fields)  # type: ignore[arg-type]


class SessionStoreContract:
    @pytest.fixture
    def make_store(self) -> StoreFactory:
        raise NotImplementedError

    @pytest.fixture
    def clock(self) -> FakeClock:
        # Whole seconds, 60 days back: the times survive SQL's milliseconds exactly, and
        # `delete_expired` on a shared database only removes rows that are expired in real time.
        return FakeClock(float(int(time.time()) - 60 * DAY))

    @pytest.fixture
    def store(self, make_store: StoreFactory, settings: Settings, clock: FakeClock) -> SessionStore:
        return make_store(settings, clock)

    def test_create_then_get(self, store: SessionStore, clock: FakeClock) -> None:
        teams = [{"id": 7, "name": "צוות ops"}]
        data = user(user_id=42, org_role="Editor", teams=teams, last_verified_at=clock.now)
        sid = store.create(data)
        assert len(sid) >= 32
        assert store.get(sid) == SessionData(
            login=f"{LOGIN_PREFIX}alice",
            user_id=42,
            org_role="Editor",
            teams=teams,
            created_at=clock.now,
            last_used_at=clock.now,
            last_verified_at=clock.now,
        )

    def test_unknown_id_is_none(self, store: SessionStore) -> None:
        assert store.get("no-such-session") is None

    def test_a_user_without_id_or_role_is_kept(self, store: SessionStore) -> None:
        # Sign-in may finish before Grafana has said what the role is.
        sid = store.create(user())
        got = store.get(sid)
        assert got is not None
        assert (got.user_id, got.org_role, got.teams, got.last_verified_at) == (None, None, [], 0.0)

    def test_changing_what_get_returned_changes_nothing(self, store: SessionStore) -> None:
        sid = store.create(user(org_role="Viewer"))
        got = store.get(sid)
        assert got is not None
        got.org_role = "Admin"
        again = store.get(sid)
        assert again is not None
        assert again.org_role == "Viewer"

    def test_update_replaces_the_user_data_and_the_verification(
        self, store: SessionStore, clock: FakeClock
    ) -> None:
        sid = store.create(user(user_id=1, org_role="Viewer"))
        clock.advance(DAY)
        data = store.get(sid)
        assert data is not None
        data.user_id, data.org_role, data.teams = 2, "Editor", [{"id": 9, "name": "db"}]
        data.last_verified_at = clock.now
        store.update(sid, data)
        got = store.get(sid)
        assert got is not None
        assert (got.user_id, got.org_role, got.teams) == (2, "Editor", [{"id": 9, "name": "db"}])
        assert (got.last_verified_at, got.created_at) == (clock.now, clock.now - DAY)

    def test_touch_is_throttled(self, store: SessionStore, clock: FakeClock) -> None:
        sid = store.create(user())
        created = clock.now
        data = store.get(sid)
        assert data is not None
        clock.advance(299)
        store.touch(sid, data)
        assert data.last_used_at == created
        stored = store.get(sid)
        assert stored is not None
        assert stored.last_used_at == created
        clock.advance(2)
        store.touch(sid, data)
        assert data.last_used_at == clock.now
        stored = store.get(sid)
        assert stored is not None
        assert stored.last_used_at == clock.now

    def test_idle_seven_days_expires(self, store: SessionStore, clock: FakeClock) -> None:
        sid = store.create(user())
        clock.advance(7 * DAY - 1)
        assert store.get(sid) is not None
        clock.advance(1)
        assert store.get(sid) is None

    def test_use_slides_the_idle_timeout(self, store: SessionStore, clock: FakeClock) -> None:
        sid = store.create(user())
        clock.advance(6 * DAY)
        data = store.get(sid)
        assert data is not None
        store.touch(sid, data)
        clock.advance(6 * DAY)
        assert store.get(sid) is not None

    def test_thirty_days_caps_an_active_session(
        self, store: SessionStore, clock: FakeClock
    ) -> None:
        data = user()
        sid = store.create(data)
        for _ in range(4):
            clock.advance(6 * DAY)
            live = store.get(sid)
            assert live is not None
            store.touch(sid, live)
        clock.advance(5 * DAY)  # day 29
        live = store.get(sid)
        assert live is not None
        # The cookie never outlives the cap.
        assert store.cookie_expires_at(live) == data.created_at + 30 * DAY
        store.touch(sid, live)
        clock.advance(DAY)  # day 30, used a day ago
        assert store.get(sid) is None

    def test_the_cookie_lasts_the_idle_timeout_when_new(
        self, store: SessionStore, clock: FakeClock
    ) -> None:
        data = user()
        store.create(data)
        assert store.cookie_expires_at(data) == clock.now + 7 * DAY

    def test_delete_expired_counts(self, store: SessionStore, clock: FakeClock) -> None:
        # Rows another run left behind that are older than all of this one's.
        store.delete_expired()
        idle = store.create(user("idle"))
        clock.advance(DAY)
        fresh = store.create(user("fresh"))
        clock.advance(6 * DAY)
        # `idle` has now been unused for 7 days, `fresh` for 6.
        assert store.delete_expired() == 1
        assert store.get(fresh) is not None
        assert store.get(idle) is None
        assert store.delete_expired() == 0

    def test_delete_expired_counts_the_absolute_cap(
        self, store: SessionStore, clock: FakeClock
    ) -> None:
        store.delete_expired()
        sid = store.create(user("old"))
        for _ in range(4):
            clock.advance(6 * DAY)
            live = store.get(sid)
            assert live is not None
            store.touch(sid, live)
        clock.advance(5 * DAY)  # day 29
        live = store.get(sid)
        assert live is not None
        store.touch(sid, live)
        clock.advance(DAY)
        # Day 30: used a day ago, but created 30 days ago.
        assert store.delete_expired() == 1

    def test_two_sessions_of_one_user_are_separate(
        self, store: SessionStore, clock: FakeClock
    ) -> None:
        first = store.create(user(org_role="Viewer"))
        second = store.create(user(org_role="Viewer"))
        assert first != second
        data = store.get(first)
        assert data is not None
        data.org_role = "Admin"
        store.update(first, data)
        second_data = store.get(second)
        assert second_data is not None
        assert second_data.org_role == "Viewer"
        store.delete(first)
        assert store.get(first) is None
        assert store.get(second) is not None

    def test_deleting_an_unknown_session_is_fine(self, store: SessionStore) -> None:
        store.delete("no-such-session")
