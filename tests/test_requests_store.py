"""The in-memory requests store against the shared contract, and the SQL store's failure rule."""

from __future__ import annotations

import pytest

from icecream.errors import DatabaseUnavailableError
from icecream.requests import SqlRequests
from tests.conftest import FakeClock, FakePool, fake_pool
from tests.contracts.requests_contract import ASKED, RequestsContract, RequestsFactory
from tests.fakes import MemoryRequests


class TestMemoryRequests(RequestsContract):
    @pytest.fixture
    def make_requests(self) -> RequestsFactory:
        return MemoryRequests


class TestWhenTheDatabaseIsDown:
    @pytest.fixture
    def down(self, clock: FakeClock) -> SqlRequests:
        return SqlRequests(fake_pool(FakePool(error=RuntimeError("SQL Server is down"))), clock)

    def test_every_call_raises_503(self, down: SqlRequests) -> None:
        calls = (
            lambda: down.send(
                rule_uid="r1",
                rule_title="t",
                folder_uid="f1",
                from_team_id="ops",
                to_team_id="strm",
                asked=ASKED,
                note=None,
                by="alice",
            ),
            lambda: down.get(1),
            lambda: down.sent_by("ops"),
            lambda: down.received_by("strm"),
            lambda: down.waiting_for("strm"),
            lambda: down.open_for(["r1"]),
            lambda: down.close(1, "withdrawn", by="alice"),
        )
        for call in calls:
            with pytest.raises(DatabaseUnavailableError):
                call()
