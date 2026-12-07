"""The team cache: each team's folders, read when a screen opens and kept 60 s for the team. One
Grafana read at a time, the last answer kept when one fails."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, cast

import httpx
import pytest

from icecream.grafana import rule_cache
from icecream.grafana.client import GrafanaClient
from icecream.grafana.rule_cache import GrafanaUnavailable, TeamRuleCache
from icecream.teams import TeamRecord
from tests.conftest import FakeClock, grafana_rule

SECRET_BODY = "sk-SECRET rule payload"


class FakeAdmin:
    """`get_folder_rules` and `get_folder` of a Grafana whose folders are `rules` (folder -> its
    rules); each call is recorded. `gate`, when set, holds every rule read until it is set."""

    def __init__(self, rules: dict[str, list[dict[str, Any]]]) -> None:
        self.rules, self.calls, self.failing = rules, [], set[str]()
        self.gate: asyncio.Event | None = None

    async def get_folder_rules(self, folder: str) -> list[dict[str, Any]]:
        self.calls.append(("rules", folder))
        if self.gate is not None:
            await self.gate.wait()
        if folder in self.failing:
            raise httpx.ConnectError(SECRET_BODY)
        return self.rules.get(folder, [])

    async def get_folder(self, folder: str) -> str | None:
        self.calls.append(("folder", folder))
        return folder.upper() if folder in self.rules else None


def kafka_team(*folders: str, team_id: str = "kafka") -> TeamRecord:
    return TeamRecord(
        team_id=team_id,
        name=team_id,
        v1_operators=[],
        v2_operators=[],
        folders=[],
        version=1,
        level=None,
        links=[],
        folder_uids=list(folders),
    )


@pytest.fixture
def admin() -> FakeAdmin:
    return FakeAdmin(
        {
            "kafka-ops": [
                grafana_rule("kafka-broker-down", "Kafka broker down", folder="kafka-ops")
            ],
            "orders": [grafana_rule("orders-consumer-lag", "Orders consumer lag", folder="orders")],
        }
    )


@pytest.fixture
def team_cache(admin: FakeAdmin, clock: FakeClock) -> TeamRuleCache:
    return TeamRuleCache(cast(GrafanaClient, admin), clock)


def test_v2_by_routing(team_cache: TeamRuleCache, admin: FakeAdmin) -> None:
    """The operator label sends to V2, with no `site` or any other label."""
    routed = {
        **grafana_rule("v2", "Routed", folder="kafka-ops"),
        "labels": {"Appchi - ops": "true"},
    }
    admin.rules["kafka-ops"] = [routed, grafana_rule("v1", "Plain", folder="kafka-ops")]

    snapshot = asyncio.run(team_cache.snapshot(kafka_team("kafka-ops")))

    assert snapshot.rules["v2"].schema == "v2"
    assert snapshot.rules["v1"].schema == "v1"
    assert snapshot.rules["v2"].folder_uid == "kafka-ops"
    assert snapshot.rules["v2"].updated == "2026-01-01T00:00:00Z"


def test_labels_and_annotations_stay_out_of_repr(
    team_cache: TeamRuleCache, admin: FakeAdmin
) -> None:
    admin.rules["kafka-ops"] = [grafana_rule("r1", "One", folder="kafka-ops", compliant=True)]

    snapshot = asyncio.run(team_cache.snapshot(kafka_team("kafka-ops")))
    text = repr(snapshot) + repr(snapshot.rules["r1"])

    assert "CPU is high" not in text
    assert "Appchi - ops" not in text
    assert "r1" in text


def test_a_rule_whose_query_can_never_fire_is_marked(
    team_cache: TeamRuleCache, admin: FakeAdmin
) -> None:
    dead = {
        **grafana_rule("r3", "Dead", folder="kafka-ops"),
        "data": [
            {
                "refId": "A",
                "datasourceUid": "__expr__",
                "model": {"type": "math", "expression": "1 > 2"},
            }
        ],
    }
    real = {
        **grafana_rule("r4", "Real", folder="kafka-ops"),
        "data": [{"refId": "A", "datasourceUid": "prom", "model": {"expr": "up == 0"}}],
    }
    admin.rules["kafka-ops"] = [dead]

    async def scenario() -> None:
        await team_cache.snapshot(kafka_team("kafka-ops"))
        team_cache.put(real)
        snap = await team_cache.snapshot(kafka_team("kafka-ops"))
        assert (snap.rules["r3"].cant_fire, snap.rules["r4"].cant_fire) == (True, False)

    asyncio.run(scenario())


def test_a_failed_read_logs_the_class_only(
    team_cache: TeamRuleCache, admin: FakeAdmin, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    admin.failing.add("kafka-ops")

    with pytest.raises(GrafanaUnavailable):
        asyncio.run(team_cache.snapshot(kafka_team("kafka-ops")))

    assert "read failed" in caplog.text
    assert SECRET_BODY not in caplog.text


def test_a_team_reads_its_folders_one_after_another_then_nothing_for_60_s(
    team_cache: TeamRuleCache, admin: FakeAdmin, clock: FakeClock
) -> None:
    team = kafka_team("kafka-ops", "orders", "gone")

    async def scenario() -> None:
        first = await team_cache.snapshot(team)
        assert set(first.rules) == {"kafka-broker-down", "orders-consumer-lag"}
        assert first.folders == {"kafka-ops": "KAFKA-OPS", "orders": "ORDERS"}  # `gone`: no title
        clock.advance(59)
        assert await team_cache.snapshot(kafka_team("kafka-ops", "orders", "gone")) is first
        clock.advance(1)
        assert await team_cache.snapshot(team) is not first

    asyncio.run(scenario())

    one_read = [(kind, f) for f in ("kafka-ops", "orders", "gone") for kind in ("rules", "folder")]
    assert admin.calls == one_read * 2


def test_teams_are_kept_apart_and_new_folders_are_read_at_once(
    team_cache: TeamRuleCache, admin: FakeAdmin
) -> None:
    async def scenario() -> None:
        kafka = await team_cache.snapshot(kafka_team("kafka-ops"))
        orders = await team_cache.snapshot(kafka_team("orders", team_id="orders"))
        assert (set(kafka.rules), set(orders.rules)) == (
            {"kafka-broker-down"},
            {"orders-consumer-lag"},
        )
        both = await team_cache.snapshot(kafka_team("kafka-ops", "orders"))  # a folder added
        assert set(both.rules) == {"kafka-broker-down", "orders-consumer-lag"}

    asyncio.run(scenario())

    assert len(admin.calls) == 2 + 2 + 4


def test_concurrent_opens_of_a_team_wait_for_one_read(
    team_cache: TeamRuleCache, admin: FakeAdmin
) -> None:
    async def scenario() -> list[Any]:
        admin.gate = asyncio.Event()
        opens = [
            asyncio.create_task(team_cache.snapshot(kafka_team("kafka-ops"))) for _ in range(5)
        ]
        await asyncio.sleep(0)
        admin.gate.set()
        return await asyncio.gather(*opens)

    snapshots = asyncio.run(scenario())

    assert admin.calls == [("rules", "kafka-ops"), ("folder", "kafka-ops")]
    assert all(s is snapshots[0] for s in snapshots)


def test_a_failed_read_keeps_nothing_and_serves_the_last_snapshot_stale_for_one_ttl(
    team_cache: TeamRuleCache, admin: FakeAdmin, clock: FakeClock
) -> None:
    team = kafka_team("kafka-ops", "orders")

    async def scenario() -> None:
        first = await team_cache.snapshot(team)
        admin.rules["kafka-ops"] = []  # a change that must not be half-kept
        admin.failing.add("orders")
        clock.advance(61)
        stale = await team_cache.snapshot(team)
        assert stale.stale and stale.as_of == first.as_of and stale.rules == first.rules
        calls = len(admin.calls)
        clock.advance(59)
        assert await team_cache.snapshot(team) is stale and len(admin.calls) == calls
        admin.failing.clear()
        clock.advance(1)
        fresh = await team_cache.snapshot(team)
        assert not fresh.stale and set(fresh.rules) == {"orders-consumer-lag"}

    asyncio.run(scenario())


def test_a_team_never_read_is_503_and_waiting_opens_share_the_failure(
    team_cache: TeamRuleCache, admin: FakeAdmin
) -> None:
    admin.failing.add("orders")

    async def scenario() -> list[Any]:
        admin.gate = asyncio.Event()
        team = kafka_team("kafka-ops", "orders")
        opens = [asyncio.create_task(team_cache.snapshot(team)) for _ in range(3)]
        await asyncio.sleep(0)
        admin.gate.set()
        return await asyncio.gather(*opens, return_exceptions=True)

    answers = asyncio.run(scenario())

    assert all(isinstance(a, GrafanaUnavailable) and a.status == 503 for a in answers)
    assert admin.calls.count(("rules", "orders")) == 1


def test_put_and_drop_change_every_team_holding_the_folder(
    team_cache: TeamRuleCache, clock: FakeClock
) -> None:
    async def scenario() -> None:
        kafka = kafka_team("kafka-ops")
        both = kafka_team("kafka-ops", "orders", team_id="both")
        orders = kafka_team("orders", team_id="orders")
        for team in (kafka, both, orders):
            await team_cache.snapshot(team)
        team_cache.put(grafana_rule("kafka-broker-down-v2", "Broker down v2", folder="kafka-ops"))
        team_cache.drop("orders-consumer-lag")
        held = {t.team_id: set((await team_cache.snapshot(t)).rules) for t in (kafka, both, orders)}
        assert held == {
            "kafka": {"kafka-broker-down", "kafka-broker-down-v2"},
            "both": {"kafka-broker-down", "kafka-broker-down-v2"},
            "orders": set(),
        }

    asyncio.run(scenario())


def test_a_put_during_a_read_is_kept(team_cache: TeamRuleCache, admin: FakeAdmin) -> None:
    async def scenario() -> set[str]:
        admin.gate = asyncio.Event()
        reading = asyncio.create_task(team_cache.snapshot(kafka_team("kafka-ops")))
        await asyncio.sleep(0)
        team_cache.put(grafana_rule("kafka-new", "New", folder="kafka-ops"))
        team_cache.drop("kafka-broker-down")
        admin.gate.set()
        return set((await reading).rules)

    assert asyncio.run(scenario()) == {"kafka-new"}


def test_at_most_max_teams_are_kept(
    team_cache: TeamRuleCache, admin: FakeAdmin, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rule_cache, "_MAX_TEAMS", 2)

    async def scenario() -> None:
        for team_id in ("a", "b", "a", "c", "a"):  # `b` is the least recently opened
            await team_cache.snapshot(kafka_team("kafka-ops", team_id=team_id))

    asyncio.run(scenario())

    assert len(admin.calls) == 2 * 3  # a, b, c read once each: `a` was kept throughout
