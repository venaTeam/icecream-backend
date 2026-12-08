"""What every RequestStore does. `MemoryRequests` (unit) and `SqlRequests` (integration) both run
this suite, so the fake can't drift from the real thing.

A subclass named `Test...` supplies the `make_requests` fixture. Every rule uid and team id this
suite writes starts with `PREFIX`, and each test uses its own, so an integration run never meets
another's rows (the table has no cleanup).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import pytest

from icecream.contract.models import RequestState
from icecream.errors import ApiError
from icecream.requests import (
    ALREADY_REQUESTED,
    SYSTEM,
    Draft,
    MigrationRequest,
    RequestStore,
)
from tests.conftest import FakeClock

JAN_2001 = 978_307_200  # 2001-01-01 00:00:00 UTC
PREFIX = "icecream-it-"
RequestsFactory = Callable[[FakeClock], RequestStore]

ASKED = Draft(
    values={"summary": "Kafka consumer lag is high", "component": "kafka"},
    sources={"summary": "v1", "component": "assistant"},
)


def send(store: RequestStore, rule: str, *, to: str, frm: str = "ops", by: str = "alice") -> int:
    """One request for the rule `rule`; returns its id."""
    return store.send(
        rule_uid=f"{PREFIX}{rule}",
        rule_title="Kafka lag",
        folder_uid=f"{PREFIX}f1",
        from_team_id=f"{PREFIX}{frm}",
        to_team_id=f"{PREFIX}{to}",
        asked=ASKED,
        note=None,
        by=by,
    ).id


class RequestsContract:
    @pytest.fixture
    def make_requests(self) -> RequestsFactory:
        raise NotImplementedError

    @pytest.fixture
    def clock(self) -> FakeClock:
        return FakeClock(float(JAN_2001))

    @pytest.fixture
    def requests(self, make_requests: RequestsFactory, clock: FakeClock) -> RequestStore:
        return make_requests(clock)

    def test_send_then_get_round_trips_draft_and_sources(self, requests: RequestStore) -> None:
        sent = requests.send(
            rule_uid=f"{PREFIX}kafka-lag",
            rule_title="Kafka lag",
            folder_uid=f"{PREFIX}f1",
            from_team_id=f"{PREFIX}ops",
            to_team_id=f"{PREFIX}strm",
            asked=ASKED,
            note="Our lag alert; the S3 sink is fine.",
            by="alice",
        )
        expected = MigrationRequest(
            id=sent.id,
            rule_uid=f"{PREFIX}kafka-lag",
            rule_title="Kafka lag",
            folder_uid=f"{PREFIX}f1",
            from_team_id=f"{PREFIX}ops",
            to_team_id=f"{PREFIX}strm",
            state="requested",
            asked=ASKED,
            final=None,
            note="Our lag alert; the S3 sink is fine.",
            requested_by="alice",
            requested_at=datetime(2001, 1, 1),
            decided_by=None,
            decided_at=None,
            reason=None,
            copy_uid=None,
        )
        assert sent == expected
        assert requests.get(sent.id) == expected

    def test_an_unknown_request_is_none(self, requests: RequestStore) -> None:
        assert requests.get(2**62) is None

    def test_second_open_request_for_a_rule_is_409(self, requests: RequestStore) -> None:
        send(requests, "flink-checkpoint", to="strm")
        with pytest.raises(ApiError) as caught:
            send(requests, "flink-checkpoint", to="other")
        assert (caught.value.status, caught.value.error, caught.value.message) == (
            409,
            "already_requested",
            ALREADY_REQUESTED,
        )

    def test_a_closed_rule_can_be_requested_again(self, requests: RequestStore) -> None:
        first = send(requests, "s3-errors", to="strm")
        assert requests.close(first, "declined", by="bob", reason="Not ours.")
        second = send(requests, "s3-errors", to="strm")
        assert second != first
        assert requests.close(second, "withdrawn", by=SYSTEM, reason="Migrated elsewhere.")
        assert send(requests, "s3-errors", to="strm") not in (first, second)

    def test_close_only_from_requested(self, requests: RequestStore, clock: FakeClock) -> None:
        request_id = send(requests, "kafka-disk", to="strm")
        final = Draft(values={"summary": "Kafka disk"}, sources={"summary": "owner"})
        clock.advance(60)
        assert requests.close(
            request_id, "approved", by="bob", final=final, copy_uid=f"{PREFIX}copy"
        )
        closed = requests.get(request_id)
        assert closed is not None
        assert (closed.state, closed.decided_by, closed.decided_at, closed.reason) == (
            "approved",
            "bob",
            datetime(2001, 1, 1, 0, 1),
            None,
        )
        assert (closed.final, closed.copy_uid) == (final, f"{PREFIX}copy")
        assert closed.asked == ASKED

        clock.advance(60)
        assert not requests.close(request_id, "declined", by="carol", reason="Too late.")
        assert requests.get(request_id) == closed

    def test_close_never_reopens(self, requests: RequestStore) -> None:
        request_id = send(requests, "kafka-reopen", to="strm")
        with pytest.raises(ValueError):
            requests.close(request_id, "requested", by="bob")
        stored = requests.get(request_id)
        assert stored is not None and stored.decided_by is None

    @pytest.mark.parametrize("state", ["declined", "withdrawn"])
    def test_approve_after_copy_overrides_a_closed_request(
        self, requests: RequestStore, clock: FakeClock, state: RequestState
    ) -> None:
        request_id = send(requests, f"kafka-raced-{state}", to="strm")
        assert requests.close(request_id, state, by="carol", reason="Not ours.")
        final = Draft(values={"summary": "Kafka lag"}, sources={"summary": "owner"})
        clock.advance(60)

        requests.approve_after_copy(request_id, by="bob", final=final, copy_uid=f"{PREFIX}copy")

        stored = requests.get(request_id)
        assert stored is not None
        assert (stored.state, stored.final, stored.copy_uid, stored.reason) == (
            "approved",
            final,
            f"{PREFIX}copy",
            None,
        )
        assert (stored.decided_by, stored.decided_at) == ("bob", datetime(2001, 1, 1, 0, 1))
        assert stored.asked == ASKED

    def test_a_decline_keeps_its_reason(self, requests: RequestStore) -> None:
        request_id = send(requests, "flink-lag", to="strm")
        assert requests.close(request_id, "declined", by="bob", reason="Not ours.")
        declined = requests.get(request_id)
        assert declined is not None
        assert (declined.state, declined.reason, declined.final, declined.copy_uid) == (
            "declined",
            "Not ours.",
            None,
            None,
        )

    def test_closing_an_unknown_request_changes_nothing(self, requests: RequestStore) -> None:
        assert not requests.close(2**62, "withdrawn", by="alice")

    def test_waiting_for_counts_only_requested_received(self, requests: RequestStore) -> None:
        assert requests.waiting_for(f"{PREFIX}strm-w") == 0
        a = send(requests, "w-a", to="strm-w")
        send(requests, "w-b", to="strm-w")
        c = send(requests, "w-c", to="strm-w")
        send(requests, "w-d", to="other-w")
        assert requests.waiting_for(f"{PREFIX}strm-w") == 3
        requests.close(a, "declined", by="bob", reason="No.")
        requests.close(c, "withdrawn", by="alice")
        assert requests.waiting_for(f"{PREFIX}strm-w") == 1
        # What a team sent is not what it waits for.
        assert requests.waiting_for(f"{PREFIX}ops") == 0

    def test_open_for_returns_only_requested(self, requests: RequestStore) -> None:
        open_id = send(requests, "o-open", to="strm")
        closed_id = send(requests, "o-closed", to="strm")
        requests.close(closed_id, "withdrawn", by="alice")
        found = requests.open_for([f"{PREFIX}o-open", f"{PREFIX}o-closed", f"{PREFIX}o-none"])
        assert {uid: request.id for uid, request in found.items()} == {f"{PREFIX}o-open": open_id}
        assert requests.open_for([]) == {}

    def test_sent_and_received_list_every_state_waiting_first_then_newest(
        self, requests: RequestStore, clock: FakeClock
    ) -> None:
        # Teams of their own, so rows of other tests in a shared table never show here.
        sender, owner = f"{PREFIX}ops-l", f"{PREFIX}strm-l"
        ids = []
        for rule in ("l-a", "l-b", "l-c", "l-d"):
            clock.advance(1)
            ids.append(send(requests, rule, frm="ops-l", to="strm-l"))
        # The newest is closed: a capped list must never drop a waiting one for it.
        requests.close(ids[3], "declined", by="bob", reason="No.")
        requests.close(ids[1], "withdrawn", by="alice")
        expected = [ids[2], ids[0], ids[3], ids[1]]
        assert [r.id for r in requests.sent_by(sender)] == expected
        assert [r.id for r in requests.received_by(owner)] == expected
        assert [r.state for r in requests.received_by(owner)] == [
            "requested",
            "requested",
            "declined",
            "withdrawn",
        ]
        assert requests.sent_by(owner) == []
        assert requests.received_by(sender) == []
