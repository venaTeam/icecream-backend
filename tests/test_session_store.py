"""The in-memory SessionStore against the shared contract, and the lifetime rules every store has."""

from __future__ import annotations

import pytest

from icecream.config import Settings
from icecream.session.store import SessionData
from tests.conftest import FakeClock
from tests.contracts.session_store_contract import SessionStoreContract, StoreFactory
from tests.fakes import MemorySessionStore


class TestMemorySessionStore(SessionStoreContract):
    @pytest.fixture
    def make_store(self) -> StoreFactory:
        return MemorySessionStore


def test_touch_interval_never_exceeds_half_the_ttl(settings: Settings) -> None:
    # Two minutes idle, so a touch every five would let an active user expire.
    clock = FakeClock()
    store = MemorySessionStore(
        Settings(session_ttl_minutes=2, session_touch_interval_seconds=300), clock
    )
    data = SessionData(login="alice")
    sid = store.create(data)
    created = data.last_used_at
    clock.advance(59)
    store.touch(sid, data)
    assert data.last_used_at == created
    clock.advance(2)
    store.touch(sid, data)
    assert data.last_used_at == clock.now
