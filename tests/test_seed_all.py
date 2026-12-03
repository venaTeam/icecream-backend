"""`seed_registry`: the one-time seeder over every folder at once (ICE-9).

The cases of tests/test_registry_flags.py (the seeder over one folder) hold in each of two folders
here; what is new is the walk over the rule cache's snapshot.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
import respx

from icecream.grafana.client import GrafanaClient
from icecream.grafana.rule_cache import GrafanaUnavailable, RuleCache
from icecream.registry.seed_all import seed_registry
from icecream.registry.store import MigrationRow, RegistryStore
from tests.conftest import ADMIN_TOKEN, GRAFANA, RULES, SCHEMA, FakeClock, grafana_rule
from tests.fakes import MemoryRegistry

FOLDERS = f"{GRAFANA}/api/search"


def folder_hit(uid: str) -> dict[str, Any]:
    return {"uid": uid, "title": uid.upper(), "type": "dash-folder"}


def rules_of(folder: str) -> list[dict[str, Any]]:
    """Every case of the seeder in one folder; a uid starts with the folder's."""

    def rule(name: str, title: str, *, compliant: bool = True) -> dict[str, Any]:
        return grafana_rule(f"{folder}-{name}", title, folder=folder, compliant=compliant)

    return [
        rule("pair-o", "Pair", compliant=False),
        rule("pair-c", "Pair-v2"),
        rule("typed-o", "Typed", compliant=False),
        rule("typed-c", "Typed -v2"),  # a hand-typed space
        rule("lone-c", "Lone-v2"),  # a copy whose original is gone
        rule("chain-o", "Chain", compliant=False),
        rule("chain-c1", "Chain-v2"),
        rule("chain-c2", "Chain-v2-v2"),
        rule("hand-c", "Hand-v2", compliant=False),  # not made by the tool: fails the standard
        rule("alone-o", "Alone", compliant=False),
    ]


def rows_of(registry: RegistryStore, folder: str) -> list[tuple[str | None, str | None, bool]]:
    rows = registry.migrations_for_folder(folder)
    return sorted(
        ((row.original_uid, row.created_uid, row.deleted_original) for row in rows),
        key=repr,
    )


def seeded_rows(folder: str) -> list[tuple[str | None, str | None, bool]]:
    return sorted(
        [
            (f"{folder}-pair-o", f"{folder}-pair-c", False),
            (f"{folder}-typed-o", f"{folder}-typed-c", False),
            (None, f"{folder}-lone-c", True),  # a copy without an original
            (f"{folder}-chain-o", f"{folder}-chain-c1", False),  # one row per hop
            (f"{folder}-chain-c1", f"{folder}-chain-c2", False),
        ],
        key=repr,
    )


@pytest.fixture
def registry(clock: FakeClock) -> RegistryStore:
    return MemoryRegistry(clock)


@pytest.fixture
def cache(clock: FakeClock) -> RuleCache:
    admin = GrafanaClient(httpx.AsyncClient(), GRAFANA, token=ADMIN_TOKEN, admin=True)
    return RuleCache(admin, clock=clock)


@pytest.fixture
def grafana(mock: respx.MockRouter) -> respx.Route:
    """Two folders with rules and one without."""
    mock.get(FOLDERS).respond(json=[folder_hit("f1"), folder_hit("f2"), folder_hit("empty")])
    return mock.get(RULES).respond(json=[*rules_of("f1"), *rules_of("f2")])


def seed(cache: RuleCache, registry: RegistryStore) -> int:
    return asyncio.run(seed_registry(cache, registry, SCHEMA))


def test_the_cases_of_one_folder_hold_in_each_of_two(
    cache: RuleCache, registry: RegistryStore, grafana: respx.Route
) -> None:
    assert seed(cache, registry) == 10
    assert rows_of(registry, "f1") == seeded_rows("f1")
    assert rows_of(registry, "f2") == seeded_rows("f2")
    # Nobody migrated them: the seeder's rows name no person.
    rows: list[MigrationRow] = [
        *registry.migrations_for_folder("f1"),
        *registry.migrations_for_folder("f2"),
    ]
    assert {(row.created_via, row.migrated_by, row.source) for row in rows} == {
        ("seed", None, "icecream")
    }


def test_the_chain_gives_one_row_per_hop_and_a_hand_made_copy_none(
    cache: RuleCache, registry: RegistryStore, grafana: respx.Route
) -> None:
    seed(cache, registry)
    rows = registry.migrations_for_folder("f1")
    assert sorted(row.created_uid or "" for row in rows if "chain" in (row.created_uid or "")) == [
        "f1-chain-c1",
        "f1-chain-c2",
    ]
    assert not any("hand" in (row.created_uid or "") for row in rows)
    assert not any("alone" in (row.original_uid or "") for row in rows)


def test_each_folder_is_scanned_once_and_one_without_rules_not_at_all(
    cache: RuleCache, registry: RegistryStore, grafana: respx.Route
) -> None:
    assert seed(cache, registry) == 10
    assert registry.is_folder_seeded("f1")
    assert registry.is_folder_seeded("f2")
    assert not registry.is_folder_seeded("empty")
    # A second run finds the marks and writes nothing.
    assert seed(cache, registry) == 0
    assert len(registry.migrations_for_folder("f1")) == 5


def test_a_hop_the_registry_already_has_is_not_written_again(
    cache: RuleCache, registry: RegistryStore, grafana: respx.Route
) -> None:
    # What the import of the old tool's file leaves: the pair, in its folder.
    registry.record_migration(
        original_uid="f1-pair-o",
        original_title="Pair",
        created_uid="f1-pair-c",
        created_title="Pair-v2",
        folder_uid="f1",
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
    )
    assert seed(cache, registry) == 9
    pairs = [(row.original_uid, row.created_uid) for row in registry.migrations_for_folder("f1")]
    assert pairs.count(("f1-pair-o", "f1-pair-c")) == 1
    assert len(pairs) == 5


def test_a_rule_list_that_is_stale_is_not_seeded_from(
    cache: RuleCache, registry: RegistryStore, grafana: respx.Route, clock: FakeClock
) -> None:
    """A folder is marked seeded for good: never from a list that may miss its copies."""

    async def scenario() -> None:
        await cache.snapshot()
        clock.advance(31)  # past the rules' TTL
        grafana.mock(side_effect=httpx.ConnectError("down"))
        with pytest.raises(GrafanaUnavailable):
            await seed_registry(cache, registry, SCHEMA)

    asyncio.run(scenario())
    assert registry.migrations_for_folder("f1") == []
    assert not registry.is_folder_seeded("f1")


def test_grafana_unreachable_writes_nothing(
    cache: RuleCache, registry: RegistryStore, mock: respx.MockRouter
) -> None:
    mock.get(RULES).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(GrafanaUnavailable) as raised:
        seed(cache, registry)
    assert raised.value.message == "Grafana can't be reached. Try again."
    assert registry.migrations_for_folder("f1") == []
    assert not registry.is_folder_seeded("f1")
