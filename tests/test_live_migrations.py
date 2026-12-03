"""Which rules are Migrated, from the registry's rows and the rules Grafana has now (LM-1, LM-2).

`LiveMigrationCases` runs through a registry, so the unit run (`MemoryRegistry`) and the
integration run (`SqlRegistry`, tests/integration/test_live_migrations_sql.py) ask the same.
"""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

import pytest

from icecream.actions.reads import live_copy
from icecream.deps import Services
from icecream.registry.live import LiveMigrations, live_migrations, migration_ref
from icecream.registry.store import MigrationRow, RegistryStore
from tests.conftest import FakeClock
from tests.contracts.registry_contract import JAN_2001, RegistryFactory, record, uid
from tests.fakes import MemoryRegistry


def live_in(registry: RegistryStore, *live: str) -> LiveMigrations:
    """What a screen does: the rows of the rules Grafana has, joined with those rules."""
    uids = [uid(name) for name in live]
    return live_migrations(registry.migrations_for(uids), uids)


class LiveMigrationCases:
    @pytest.fixture
    def make_registry(self) -> RegistryFactory:
        raise NotImplementedError

    @pytest.fixture
    def clock(self) -> FakeClock:
        return FakeClock(float(JAN_2001))

    @pytest.fixture
    def registry(self, make_registry: RegistryFactory, clock: FakeClock) -> RegistryStore:
        return make_registry(clock)

    def test_a_live_copy_makes_its_original_migrated(self, registry: RegistryStore) -> None:
        row_id = record(registry, "a", "a2")
        live = live_in(registry, "a", "a2")
        assert {key: row.id for key, row in live.migrated.items()} == {uid("a"): row_id}
        assert {key: row.id for key, row in live.copy_of.items()} == {uid("a2"): row_id}
        assert live.created_new == frozenset()

    def test_copy_deleted_not_migrated(self, registry: RegistryStore) -> None:
        record(registry, "a", "a2")
        live = live_in(registry, "a")
        assert (live.migrated, live.copy_of, live.created_new) == ({}, {}, frozenset())

    def test_copy_in_other_folder_counts(self, registry: RegistryStore) -> None:
        record(registry, "a", "a2", folder="other")
        live = live_in(registry, "a", "a2")
        assert list(live.migrated) == [uid("a")]

    def test_older_live_copy_keeps_migrated(self, registry: RegistryStore) -> None:
        older = record(registry, "a", "a2")
        newer = record(registry, "a", "a3")
        # The newer copy is gone: the original is dated by the copy that is still there.
        live = live_in(registry, "a", "a2")
        assert live.migrated[uid("a")].id == older
        assert live.migrated[uid("a")].created_uid == uid("a2")
        # Both are there: the newest record.
        assert live_in(registry, "a", "a2", "a3").migrated[uid("a")].id == newer

    def test_the_newest_record_by_date_wins_whatever_the_id(
        self, registry: RegistryStore, clock: FakeClock
    ) -> None:
        # An imported row of the old tool is older than Icecream's, though its id is higher.
        clock.now = JAN_2001 + 30 * 86400
        newer = record(registry, "a", "a2")
        clock.now = JAN_2001
        older = record(registry, "a", "a3")
        assert older > newer
        live = live_in(registry, "a", "a2", "a3")
        assert live.migrated[uid("a")].id == newer
        # The newer copy gone: the older record still dates the original.
        assert live_in(registry, "a", "a3").migrated[uid("a")].id == older

    def test_record_without_name(self, registry: RegistryStore) -> None:
        record(registry, "a", "a2", by=None)
        record(registry, "b", "b2", by="bob")
        live = live_in(registry, "a", "a2", "b", "b2")
        assert sorted(live.migrated) == [uid("a"), uid("b")]
        # Shown the same, and neither names a person.
        refs = [migration_ref(live.migrated[uid(name)]) for name in "ab"]
        assert [set(ref.model_dump()) for ref in refs] == [
            {"copy_uid", "copy_title", "migrated_at"}
        ] * 2
        assert (refs[0].copy_uid, refs[0].copy_title) == (uid("a2"), "a2 title")

    def test_new_rule_is_new(self, registry: RegistryStore) -> None:
        record(registry, None, "n", via="create", by=None)
        live = live_in(registry, "n")
        assert live.created_new == {uid("n")}
        # It is nobody's copy, and nobody's original.
        assert (live.migrated, live.copy_of) == ({}, {})
        assert live_in(registry).created_new == frozenset()

    def test_a_clone_is_not_new(self, registry: RegistryStore) -> None:
        record(registry, "a", "a2")
        assert live_in(registry, "a", "a2").created_new == frozenset()

    def test_chain_v2_v2(self, registry: RegistryStore) -> None:
        record(registry, "a", "a-v2")
        record(registry, "a-v2", "a-v2-v2")
        live = live_in(registry, "a", "a-v2", "a-v2-v2")
        assert sorted(live.migrated) == [uid("a"), uid("a-v2")]
        assert sorted(live.copy_of) == [uid("a-v2"), uid("a-v2-v2")]

    def test_a_gone_original_of_a_live_copy_is_migrated(self, registry: RegistryStore) -> None:
        record(registry, "a", "a2")
        assert list(live_in(registry, "a2").migrated) == [uid("a")]

    def test_a_copy_that_is_not_known_migrates_nothing(self, registry: RegistryStore) -> None:
        # A row of the old tool whose copy was never found.
        row_id = registry.record_migration(
            original_uid=uid("a"),
            original_title="a title",
            created_uid=None,
            created_title="",
            folder_uid=uid("f1"),
            deleted_original=False,
            created_via="clone",
            migrated_by=None,
        )
        assert row_id is not None
        live = live_in(registry, "a")
        assert (live.migrated, live.copy_of) == ({}, {})

    def test_the_audit_row_of_a_deleted_view_rule_is_nothing(self, registry: RegistryStore) -> None:
        registry.record_view_delete(uid("v"), "v title", uid("f1"), uid("bob"))
        live = live_in(registry, "v")
        assert (live.migrated, live.copy_of, live.created_new) == ({}, {}, frozenset())

    def test_uids_that_differ_in_case_are_two_rules(self, registry: RegistryStore) -> None:
        record(registry, "a", "Copy")
        assert live_in(registry, "a", "copy").migrated == {}
        assert list(live_in(registry, "a", "Copy").migrated) == [uid("a")]


class TestMemoryLiveMigrations(LiveMigrationCases):
    @pytest.fixture
    def make_registry(self) -> RegistryFactory:
        return MemoryRegistry


def row(row_id: int, original: str | None, created: str | None, **fields: object) -> MigrationRow:
    return dataclasses.replace(
        MigrationRow(
            id=row_id,
            original_uid=original,
            original_title=None,
            created_uid=created,
            created_title=f"{created} title",
            folder_uid="f1",
            deleted_original=False,
            created_via="clone",
            migrated_by="alice",
            migrated_at=datetime(2001, 1, 1),
            team_id=None,
            source="icecream",
        ),
        **fields,
    )


def test_the_latest_row_wins_whatever_order_the_rows_come_in() -> None:
    rows = [row(2, "a", "a3"), row(1, "a", "a2"), row(3, "a", "a4")]
    for ordered in (rows, rows[::-1]):
        live = live_migrations(ordered, ["a2", "a3"])
        assert live.migrated["a"].id == 2

    assert live_migrations(rows, {"a2", "a3"}).migrated["a"].id == 2


def test_a_migration_ref_has_the_copy_and_the_date_in_utc() -> None:
    ref = migration_ref(row(1, "a", "a2", migrated_at=datetime(2001, 1, 1, 12, 30)))
    assert ref.model_dump() == {
        "copy_uid": "a2",
        "copy_title": "a2 title",
        "migrated_at": datetime(2001, 1, 1, 12, 30, tzinfo=UTC),
    }
    assert ref.model_dump_json().endswith('"migrated_at":"2001-01-01T12:30:00Z"}')


def test_live_copy_asks_no_one_about_a_row_with_no_copy_uid() -> None:
    """A row of the old tool may hold an empty copy uid as well as NULL: no copy to look for, so
    no read of `/alert-rules/` (which may answer with the whole list)."""
    asked: list[str] = []

    async def get_rule(uid: str) -> None:
        asked.append(uid)

    rows = [row(1, "a", ""), row(2, "a", None)]
    services = SimpleNamespace(
        registry=SimpleNamespace(migrations_for=lambda uids: rows),
        admin=SimpleNamespace(get_rule=get_rule),
    )

    assert asyncio.run(live_copy(cast(Services, services), "a")) is None
    assert asked == []
