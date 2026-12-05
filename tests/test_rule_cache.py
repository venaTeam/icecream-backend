"""The rule caches: the team cache (a team's folders, read on open, 60 s per team) and the full
list the assistant still reads until it reads the team's folders too. One Grafana read at a time,
the last answer kept when one fails."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, cast

import httpx
import pytest
import respx

from icecream.errors import ApiError
from icecream.grafana import rule_cache
from icecream.grafana.client import GrafanaClient
from icecream.grafana.rule_cache import GrafanaUnavailable, RuleCache, TeamRuleCache
from icecream.teams import TeamRecord
from tests.conftest import ADMIN_TOKEN, GRAFANA, RULES, FakeClock, grafana_rule

FOLDERS = f"{GRAFANA}/api/search"  # nested folders too; /api/folders lists the root only
FOLDER_LIST = [{"uid": "f1", "title": "Ops", "type": "dash-folder"}]
SECRET_BODY = "sk-SECRET rule payload"


def folder_hit(uid: str) -> dict[str, Any]:
    return {"uid": uid, "title": "t", "type": "dash-folder"}


@pytest.fixture
def cache(clock: FakeClock) -> RuleCache:
    admin = GrafanaClient(httpx.AsyncClient(), GRAFANA, token=ADMIN_TOKEN, admin=True)
    return RuleCache(admin, clock=clock)


async def list_folders() -> list[dict[str, Any]]:
    admin = GrafanaClient(httpx.AsyncClient(), GRAFANA, token=ADMIN_TOKEN, admin=True)
    return await admin.list_folders()


@pytest.fixture
def folders(mock: respx.MockRouter) -> respx.Route:
    return mock.get(FOLDERS).respond(json=FOLDER_LIST)


@pytest.fixture
def rules(mock: respx.MockRouter, folders: respx.Route) -> respx.Route:
    return mock.get(RULES).respond(json=[grafana_rule("r1", "One"), grafana_rule("r2", "Two")])


def test_fresh_within_30s(cache: RuleCache, clock: FakeClock, rules: respx.Route) -> None:
    async def scenario() -> None:
        first = await cache.snapshot()
        clock.advance(29)
        assert await cache.snapshot() is first

    asyncio.run(scenario())

    assert rules.call_count == 1


def test_refresh_after_30s(cache: RuleCache, clock: FakeClock, rules: respx.Route) -> None:
    """A rule deleted in Grafana is gone after 30 s (NF-2)."""

    async def scenario() -> None:
        assert set((await cache.snapshot()).rules) == {"r1", "r2"}
        rules.respond(json=[grafana_rule("r1", "One")])
        clock.advance(31)
        snapshot = await cache.snapshot()
        assert set(snapshot.rules) == {"r1"}
        assert not snapshot.stale

    asyncio.run(scenario())

    assert rules.call_count == 2


def test_one_refresh_at_a_time(cache: RuleCache, clock: FakeClock, rules: respx.Route) -> None:
    async def slow(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.01)
        return httpx.Response(200, json=[grafana_rule("r1", "One")])

    async def scenario() -> None:
        old = await cache.snapshot()
        rules.mock(side_effect=slow)
        clock.advance(31)
        results = await asyncio.gather(*(cache.snapshot() for _ in range(10)))
        assert sum(result is old for result in results) == 9
        assert set(results[0].rules) == {"r1"}
        assert set((await cache.snapshot()).rules) == {"r1"}

    asyncio.run(scenario())

    assert rules.call_count == 2


def test_failure_keeps_last_list(
    cache: RuleCache,
    clock: FakeClock,
    rules: respx.Route,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """LM-3: a failed refresh keeps the old rules, marked stale, with the old time."""
    caplog.set_level(logging.DEBUG)

    async def scenario() -> None:
        old = await cache.snapshot()
        rules.respond(500, text=SECRET_BODY)
        clock.advance(31)
        stale = await cache.snapshot()
        assert (stale.rules, stale.as_of, stale.stale) == (old.rules, old.as_of, True)
        assert stale.folders == {"f1": "Ops"}
        assert rules.call_count == 2
        # Backed off: for 30 s the stale list is served with no new request.
        clock.advance(29)
        assert (await cache.snapshot()).stale
        assert rules.call_count == 2
        # Then one caller tries again, and a good answer clears the mark.
        rules.respond(json=[grafana_rule("r1", "One")])
        clock.advance(2)
        fresh = await cache.snapshot()
        assert (set(fresh.rules), fresh.stale) == ({"r1"}, False)
        assert fresh.as_of > old.as_of

    asyncio.run(scenario())

    assert "refresh failed" in caplog.text
    assert SECRET_BODY not in caplog.text


def test_put_and_drop_during_a_failed_refresh_survive(
    cache: RuleCache, clock: FakeClock, rules: respx.Route
) -> None:
    async def slow_failure(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.01)
        return httpx.Response(500)

    async def scenario() -> None:
        await cache.snapshot()
        rules.mock(side_effect=slow_failure)
        clock.advance(31)
        refresh = asyncio.create_task(cache.snapshot())
        await asyncio.sleep(0)
        cache.put(grafana_rule("r3", "Three"))
        cache.drop("r1")
        stale = await refresh
        assert (set(stale.rules), stale.stale) == ({"r2", "r3"}, True)
        assert set((await cache.snapshot()).rules) == {"r2", "r3"}

    asyncio.run(scenario())


def test_no_list_yet_is_503(cache: RuleCache, rules: respx.Route) -> None:
    async def slow_failure(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.01)
        return httpx.Response(500, text=SECRET_BODY)

    rules.mock(side_effect=slow_failure)

    async def scenario() -> list[object]:
        return await asyncio.gather(*(cache.snapshot() for _ in range(3)), return_exceptions=True)

    results = asyncio.run(scenario())

    assert all(isinstance(result, GrafanaUnavailable) for result in results)
    error = results[0]
    assert isinstance(error, ApiError)
    assert (error.status, error.error, error.message) == (
        503,
        "grafana_unavailable",
        "Grafana can't be reached. Try again.",
    )
    assert SECRET_BODY not in error.message
    # The callers who waited share the one failed request.
    assert rules.call_count == 1


def test_put_and_drop_show_at_once(cache: RuleCache, rules: respx.Route) -> None:
    async def scenario() -> None:
        before = await cache.snapshot()
        cache.put(grafana_rule("r3", "Three", compliant=True))
        cache.drop("r1")
        after = await cache.snapshot()
        assert list(after.rules) == ["r2", "r3"]
        assert after.rules["r3"].title == "Three"
        assert (after.as_of, after.stale) == (before.as_of, before.stale)
        # The earlier snapshot is not changed under its reader.
        assert set(before.rules) == {"r1", "r2"}

    asyncio.run(scenario())

    assert rules.call_count == 1


def test_put_during_refresh_survives(
    cache: RuleCache, clock: FakeClock, rules: respx.Route
) -> None:
    """A write made while a refresh runs shows although Grafana's answer was read before it."""

    async def read_then_wait(_request: httpx.Request) -> httpx.Response:
        answer = httpx.Response(200, json=[grafana_rule("r1", "One"), grafana_rule("r2", "Two")])
        await asyncio.sleep(0.01)
        return answer

    async def scenario() -> None:
        await cache.snapshot()
        rules.mock(side_effect=read_then_wait)
        clock.advance(31)
        refresh = asyncio.create_task(cache.snapshot())
        await asyncio.sleep(0)
        cache.put(grafana_rule("r3", "Three"))
        cache.drop("r2")
        assert set((await refresh).rules) == {"r1", "r3"}
        assert set((await cache.snapshot()).rules) == {"r1", "r3"}

    asyncio.run(scenario())


def test_put_with_no_list_yet_changes_nothing(cache: RuleCache, rules: respx.Route) -> None:
    """The first list is read after the write, so it holds the rule already."""
    cache.put(grafana_rule("r3", "Three"))

    assert asyncio.run(cache.snapshot()).rules.keys() == {"r1", "r2"}


def test_folders_kept_10_minutes(
    cache: RuleCache, clock: FakeClock, rules: respx.Route, folders: respx.Route
) -> None:
    async def scenario() -> None:
        await cache.snapshot()
        for seconds in (200, 200, 198):  # the rules are read again each time, not the folders
            clock.advance(seconds)
            assert (await cache.snapshot()).folders == {"f1": "Ops"}
        assert (rules.call_count, folders.call_count) == (4, 1)
        clock.advance(31)  # past 10 minutes
        await cache.snapshot()

    asyncio.run(scenario())

    assert (rules.call_count, folders.call_count) == (5, 2)


def test_v2_by_routing(cache: RuleCache, rules: respx.Route) -> None:
    """The operator label sends to V2, with no `site` or any other label."""
    operator: dict[str, Any] = grafana_rule("v2", "Routed")
    operator["labels"] = {"Appchi - ops": "true"}
    rules.respond(json=[operator, grafana_rule("v1", "Plain")])

    snapshot = asyncio.run(cache.snapshot())

    assert snapshot.rules["v2"].schema == "v2"
    assert snapshot.rules["v1"].schema == "v1"
    assert snapshot.rules["v2"].folder_uid == "f1"
    assert snapshot.rules["v2"].updated == "2026-01-01T00:00:00Z"


def test_list_folders_reads_pages_until_a_short_one(folders: respx.Route) -> None:
    nested = {"uid": "sub", "title": "Sub", "type": "dash-folder", "folderUid": "f0"}
    pages = {"1": [folder_hit(f"f{i}") for i in range(1000)], "2": [nested]}
    route = folders.mock(
        side_effect=lambda request: httpx.Response(200, json=pages[request.url.params["page"]])
    )

    found = asyncio.run(list_folders())

    assert len(found) == 1001
    assert nested in found
    params = [call.request.url.params for call in route.calls]
    assert [(p["type"], p["limit"], p["page"]) for p in params] == [
        ("dash-folder", "1000", "1"),
        ("dash-folder", "1000", "2"),
    ]


def test_list_folders_stops_when_a_page_adds_nothing(folders: respx.Route) -> None:
    """A server that ignores `page` answers the same full page again and again."""
    page = [folder_hit(f"f{i}") for i in range(1000)]
    folders.respond(json=page)

    assert len(asyncio.run(list_folders())) == 1000
    assert folders.call_count == 2


def test_list_folders_keeps_only_folders(folders: respx.Route) -> None:
    """A dashboard in the answer is no folder, and a page of them is not the end of the list."""
    dashboards = [{"uid": f"d{i}", "title": "t", "type": "dash-db"} for i in range(1000)]
    pages = {"1": dashboards, "2": [folder_hit("f1"), {"uid": "d-last", "type": "dash-db"}]}
    folders.mock(
        side_effect=lambda request: httpx.Response(200, json=pages[request.url.params["page"]])
    )

    assert [hit["uid"] for hit in asyncio.run(list_folders())] == ["f1"]
    assert folders.call_count == 2


def test_list_folders_drops_a_hit_with_no_type(folders: respx.Route) -> None:
    folders.respond(json=[folder_hit("f1"), {"uid": "x", "title": "no type"}])

    assert [hit["uid"] for hit in asyncio.run(list_folders())] == ["f1"]


def test_labels_and_annotations_stay_out_of_repr(cache: RuleCache, rules: respx.Route) -> None:
    rules.respond(json=[grafana_rule("r1", "One", compliant=True)])

    snapshot = asyncio.run(cache.snapshot())
    text = repr(snapshot) + repr(snapshot.rules["r1"])

    assert "CPU is high" not in text
    assert "Appchi - ops" not in text
    assert "r1" in text


def test_a_rule_whose_query_can_never_fire_is_marked(cache: RuleCache, rules: respx.Route) -> None:
    dead = {
        **grafana_rule("r3", "Dead"),
        "data": [
            {
                "refId": "A",
                "datasourceUid": "__expr__",
                "model": {"type": "math", "expression": "1 > 2"},
            }
        ],
    }
    real = {
        **grafana_rule("r4", "Real"),
        "data": [{"refId": "A", "datasourceUid": "prom", "model": {"expr": "up == 0"}}],
    }

    async def scenario() -> None:
        await cache.snapshot()
        cache.put(dead)
        cache.put(real)
        snap = await cache.snapshot()
        assert (snap.rules["r3"].cant_fire, snap.rules["r4"].cant_fire) == (True, False)

    asyncio.run(scenario())


# The team cache: each team's folders, read when a screen opens, kept 60 s for the team.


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
            raise httpx.ConnectError("refused")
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
