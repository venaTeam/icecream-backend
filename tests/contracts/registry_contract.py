"""What every RegistryStore does. `MemoryRegistry` (unit) and `SqlRegistry` (integration) both
run this suite, so the fake can't drift from the real thing.

A subclass named `Test...` supplies the `make_registry` fixture.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import pytest

from icecream.errors import RegistryUnavailableError
from icecream.registry.store import MigrationRow, RegistryStore
from tests.conftest import FakeClock

JAN_2001 = 978_307_200  # 2001-01-01 00:00:00 UTC
# Every uid this suite writes starts with this, so an integration run can clean up its own rows
# and never touches another's.
UID_PREFIX = "icecream-it-"
RegistryFactory = Callable[[FakeClock], RegistryStore]


def uid(name: str) -> str:
    return f"{UID_PREFIX}{name}"


def record(
    registry: RegistryStore,
    original: str | None,
    created: str,
    *,
    folder: str = "f1",
    via: str = "clone",
    by: str | None = "alice",
    team: str | None = None,
) -> int:
    """One migration row; returns its id."""
    row_id = registry.record_migration(
        original_uid=None if original is None else uid(original),
        original_title=None if original is None else f"{original} title",
        created_uid=uid(created),
        created_title=f"{created} title",
        folder_uid=uid(folder),
        deleted_original=False,
        created_via=via,
        migrated_by=None if by is None else uid(by),
        team_id=team,
    )
    assert row_id is not None
    return row_id


def pairs(rows: list[MigrationRow]) -> list[tuple[str | None, str | None]]:
    return [(row.original_uid, row.created_uid) for row in rows]


class RegistryContract:
    @pytest.fixture
    def make_registry(self) -> RegistryFactory:
        raise NotImplementedError

    @pytest.fixture
    def clock(self) -> FakeClock:
        return FakeClock(float(JAN_2001))

    @pytest.fixture
    def registry(self, make_registry: RegistryFactory, clock: FakeClock) -> RegistryStore:
        return make_registry(clock)

    def test_record_then_read_the_latest_by_original(self, registry: RegistryStore) -> None:
        row_id = record(registry, "o1", "c1", via="clone-and-delete")
        row = registry.latest_migration_for_original(uid("o1"))
        assert row == MigrationRow(
            id=row_id,
            original_uid=uid("o1"),
            original_title="o1 title",
            created_uid=uid("c1"),
            created_title="c1 title",
            folder_uid=uid("f1"),
            deleted_original=False,
            created_via="clone-and-delete",
            migrated_by=uid("alice"),
            migrated_at=datetime(2001, 1, 1),
            team_id=None,
            source="icecream",
        )

    def test_an_unknown_original_is_none(self, registry: RegistryStore) -> None:
        assert registry.latest_migration_for_original(uid("nobody")) is None

    def test_the_team_is_kept(self, registry: RegistryStore) -> None:
        record(registry, "o1", "c1", team="Checkout")
        row = registry.latest_migration_for_original(uid("o1"))
        assert row is not None
        assert row.team_id == "Checkout"

    def test_a_rule_made_from_scratch_has_no_original_and_no_author(
        self, registry: RegistryStore
    ) -> None:
        row_id = record(registry, None, "new", via="create", by=None)
        (row,) = registry.migrations_for([uid("new")])
        assert (row.id, row.original_uid, row.original_title, row.migrated_by) == (
            row_id,
            None,
            None,
            None,
        )

    def test_the_latest_of_several_wins(self, registry: RegistryStore) -> None:
        record(registry, "a", "a1")
        record(registry, "b", "b1")
        latest_a = record(registry, "a", "a2")
        row = registry.latest_migration_for_original(uid("a"))
        assert row is not None
        assert (row.id, row.created_uid) == (latest_a, uid("a2"))
        latest = registry.latest_migrations_for_originals([uid("a"), uid("b"), uid("c")])
        assert {key: row.created_uid for key, row in latest.items()} == {
            uid("a"): uid("a2"),
            uid("b"): uid("b1"),
        }

    def test_the_latest_is_the_newest_by_date_whatever_the_id(
        self, registry: RegistryStore, clock: FakeClock
    ) -> None:
        # What an import leaves: an old row, written later and so with a higher id, that is older.
        clock.now = JAN_2001 + 30 * 86400
        newer = record(registry, "a", "a-new")
        record(registry, "b", "b-new")
        clock.now = JAN_2001
        record(registry, "a", "a-old")
        row = registry.latest_migration_for_original(uid("a"))
        assert row is not None
        assert (row.id, row.created_uid) == (newer, uid("a-new"))
        latest = registry.latest_migrations_for_originals([uid("a"), uid("b")])
        assert {key: row.created_uid for key, row in latest.items()} == {
            uid("a"): uid("a-new"),
            uid("b"): uid("b-new"),
        }
        # Written in the same millisecond, the higher id is the latest.
        clock.now = JAN_2001 + 30 * 86400
        last = record(registry, "a", "a-same")
        again = registry.latest_migration_for_original(uid("a"))
        assert again is not None
        assert again.id == last

    def test_no_originals_is_empty(self, registry: RegistryStore) -> None:
        record(registry, "a", "a1")
        assert registry.latest_migrations_for_originals([]) == {}

    def test_migrations_for_finds_a_row_by_its_original_or_its_copy(
        self, registry: RegistryStore
    ) -> None:
        record(registry, "a", "a1")
        record(registry, "b", "b1")
        record(registry, None, "n", via="create", by=None)
        record(registry, "c", "c1")
        # Written order, whichever column matched; a row matched twice comes once.
        assert pairs(registry.migrations_for([uid("c1"), uid("a"), uid("n"), uid("a1")])) == [
            (uid("a"), uid("a1")),
            (None, uid("n")),
            (uid("c"), uid("c1")),
        ]
        # The same uid twice, or both of a row's uids, still gives the row once.
        assert pairs(registry.migrations_for([uid("a"), uid("a"), uid("a1")])) == [
            (uid("a"), uid("a1"))
        ]
        assert registry.migrations_for([uid("nobody")]) == []
        assert registry.migrations_for([]) == []
        assert pairs(registry.migrations_for({uid("b")})) == [(uid("b"), uid("b1"))]

    def test_migrations_for_takes_thousands_of_uids(self, registry: RegistryStore) -> None:
        record(registry, "a", "a1")
        record(registry, "b", "b1")
        record(registry, "c", "c1")
        wanted = [uid("a"), *(uid(f"none-{i}") for i in range(3000)), uid("b1")]
        assert pairs(registry.migrations_for(wanted)) == [
            (uid("a"), uid("a1")),
            (uid("b"), uid("b1")),
        ]

    def test_migrations_for_compares_uids_exactly(self, registry: RegistryStore) -> None:
        record(registry, "Abc", "c-upper")
        record(registry, "abc", "c-lower")
        assert registry.migrations_for([uid("ABC")]) == []
        assert pairs(registry.migrations_for([uid("abc")])) == [(uid("abc"), uid("c-lower"))]
        # A trailing space is another uid, though SQL Server's `=` ignores it, even in binary.
        assert registry.migrations_for([uid("abc") + " ", uid("c-lower") + "  "]) == []
        record(registry, "pad ", "c-pad")
        assert registry.migrations_for([uid("pad")]) == []
        assert pairs(registry.migrations_for([uid("pad ")])) == [(uid("pad "), uid("c-pad"))]

    def test_migrations_for_does_not_cut_a_uid_to_the_column(self, registry: RegistryStore) -> None:
        full = "p" * (64 - len(UID_PREFIX))  # a uid as long as the column
        record(registry, full, "c1")
        assert registry.migrations_for([uid(full) + "x", uid(full) + "x" * 300]) == []
        assert pairs(registry.migrations_for([uid(full)])) == [(uid(full), uid("c1"))]

    def test_migrations_for_finds_a_uid_with_quotes_and_non_ascii(
        self, registry: RegistryStore
    ) -> None:
        odd = "o'\"\\é"
        record(registry, odd, "c1")
        assert pairs(registry.migrations_for([uid(odd), "'; --"])) == [(uid(odd), uid("c1"))]

    def test_created_by_team_lists_its_copies_and_new_rules_once(
        self, registry: RegistryStore
    ) -> None:
        record(registry, "a", "a1", team=uid("t1"))
        record(registry, "b", "b1", team=uid("t2"))
        record(registry, None, "n", via="create", by=None, team=uid("t1"))
        record(registry, "a", "a1", team=uid("t1"))  # the same copy again
        record(registry, "c", "c1")  # no team: the old tool's row
        assert registry.created_by_team(uid("t1")) == [uid("a1"), uid("n")]
        assert registry.created_by_team(uid("t2")) == [uid("b1")]
        assert registry.created_by_team(uid("T1")) == []  # compared exactly
        assert registry.created_by_team(uid("nobody")) == []

    def test_originals_of_team_are_its_rows_and_clone_and_delete_of_its_folders(
        self, registry: RegistryStore
    ) -> None:
        record(registry, "a", "a1", team=uid("t1"))
        record(registry, "b", "b1", team=uid("t2"))
        record(registry, "c", "c1", via="clone-and-delete", folder="f1")  # the old tool's, no team
        record(registry, "d", "d1", folder="f1")  # a plain clone: f1 is the copy's folder
        record(registry, "e", "e1", via="clone-and-delete", folder="f2")  # another team's folder
        # A seed's `folder_uid` is the original's folder too, but X5 counts only the team's own rows
        # and the clone-and-delete ones, so a seed is not an original of the team.
        record(registry, "g", "g1", via="seed", folder="f1")
        record(registry, None, "n", via="create", team=uid("t1"))  # no original
        folders = [uid("f1"), uid("f3")]
        assert pairs(registry.originals_of_team(uid("t1"), folders)) == [
            (uid("a"), uid("a1")),
            (uid("c"), uid("c1")),
        ]
        assert pairs(registry.originals_of_team(uid("t2"), [])) == [(uid("b"), uid("b1"))]
        assert registry.originals_of_team(uid("T1"), [uid("F1")]) == []  # compared exactly

    def test_originals_of_team_lists_a_row_once_that_matches_by_team_and_by_folder(
        self, registry: RegistryStore
    ) -> None:
        record(registry, "a", "a1", team=uid("t1"), via="clone-and-delete", folder="f1")  # both
        record(registry, "b", "b1", via="clone-and-delete", folder="f1")  # the folder only
        record(registry, "c", "c1", team=uid("t1"), folder="f9")  # the team only
        record(registry, "d", "d1", via="clone-and-delete", folder="f1")  # the folder only
        assert pairs(registry.originals_of_team(uid("t1"), [uid("f1"), uid("f1")])) == [
            (uid("a"), uid("a1")),
            (uid("b"), uid("b1")),
            (uid("c"), uid("c1")),
            (uid("d"), uid("d1")),
        ]

    def test_originals_of_team_compares_the_team_and_folders_exactly(
        self, registry: RegistryStore
    ) -> None:
        record(registry, "a", "a1", team=uid("t1"))
        record(registry, "b", "b1", via="clone-and-delete", folder="f1")
        # A trailing space is another uid, though SQL Server's `=` ignores it, even in binary.
        assert registry.originals_of_team(uid("t1") + " ", [uid("f1") + " "]) == []
        assert registry.originals_of_team(uid("t1") + "x" * 300, [uid("f1") + "x" * 300]) == []
        assert pairs(registry.originals_of_team(uid("t1"), [uid("F1")])) == [(uid("a"), uid("a1"))]
        assert registry.originals_of_team(uid("t2"), [uid("F1")]) == []
        assert pairs(registry.originals_of_team(uid("t2"), [uid("f1")])) == [(uid("b"), uid("b1"))]

    def test_mark_original_deleted_changes_that_row_only(self, registry: RegistryStore) -> None:
        first = record(registry, "a", "a1")
        second = record(registry, "b", "b1")
        registry.mark_original_deleted(first)
        a, b = (registry.latest_migration_for_original(uid(name)) for name in "ab")
        assert a is not None
        assert b is not None
        assert [(a.id, a.deleted_original), (b.id, b.deleted_original)] == [
            (first, True),
            (second, False),
        ]

    def test_a_deleted_view_rule_leaves_an_audit_row(self, registry: RegistryStore) -> None:
        registry.record_view_delete(uid("gone"), "Gone title", uid("f1"), uid("bob"))
        (row,) = registry.migrations_for([uid("gone")])
        assert (
            row.original_uid,
            row.original_title,
            row.created_uid,
            row.created_title,
            row.deleted_original,
            row.created_via,
            row.migrated_by,
            row.source,
        ) == (
            None,
            None,
            uid("gone"),
            "Gone title",
            True,
            "view-delete",
            uid("bob"),
            "icecream",
        )

    def test_uids_that_differ_in_case_are_two_rules(self, registry: RegistryStore) -> None:
        record(registry, "Abc", "c-upper", folder="Folder")
        record(registry, "abc", "c-lower", folder="folder")
        upper = registry.latest_migration_for_original(uid("Abc"))
        lower = registry.latest_migration_for_original(uid("abc"))
        assert upper is not None
        assert lower is not None
        assert (upper.created_uid, lower.created_uid) == (uid("c-upper"), uid("c-lower"))
        latest = registry.latest_migrations_for_originals([uid("Abc"), uid("abc")])
        assert sorted(latest) == [uid("Abc"), uid("abc")]
        assert pairs(registry.migrations_for([uid("Abc")])) == [(uid("Abc"), uid("c-upper"))]
        assert pairs(registry.migrations_for([uid("abc")])) == [(uid("abc"), uid("c-lower"))]

    def test_a_transaction_commits_when_it_ends(self, registry: RegistryStore) -> None:
        with registry.transaction() as tx:
            row_id = tx.insert_migration(
                original_uid=uid("a"),
                original_title=None,
                created_uid=uid("a1"),
                created_title="a1 title",
                folder_uid=uid("f1"),
                deleted_original=False,
                created_via="clone-and-delete",
                migrated_by=None,
            )
            tx.mark_original_deleted(row_id)
        (row,) = registry.migrations_for([uid("a")])
        assert (row.created_uid, row.deleted_original) == (uid("a1"), True)

    def test_a_write_outside_a_transaction_that_fails_is_none(
        self, registry: RegistryStore
    ) -> None:
        # The contract plan's rule, which the legacy routes keep: the old write never raises.
        assert (
            registry.record_migration(
                original_uid=uid("a"),
                original_title=None,
                created_uid="c" * 70,  # does not fit the column
                created_title="c1 title",
                folder_uid=uid("f1"),
                deleted_original=False,
                created_via="clone",
                migrated_by=None,
            )
            is None
        )
        assert registry.migrations_for([uid("a")]) == []

    def test_a_failed_insert_raises_and_leaves_nothing(self, registry: RegistryStore) -> None:
        # What an action relies on (GR-5): through a transaction a failed insert is an error, not
        # a None, and takes the rows written before it in the same transaction along.
        record(registry, "a", "a1")
        with pytest.raises(RegistryUnavailableError), registry.transaction() as tx:
            tx.insert_migration(
                original_uid=uid("b"),
                original_title=None,
                created_uid=uid("b1"),
                created_title="b1 title",
                folder_uid=uid("f1"),
                deleted_original=False,
                created_via="clone",
                migrated_by=None,
            )
            tx.insert_migration(
                original_uid=uid("c"),
                original_title=None,
                created_uid="c" * 70,  # does not fit the column
                created_title="c1 title",
                folder_uid=uid("f1"),
                deleted_original=False,
                created_via="clone",
                migrated_by=None,
            )
        assert pairs(registry.migrations_for([uid("a"), uid("b"), uid("c")])) == [
            (uid("a"), uid("a1"))
        ]

    def test_a_transaction_that_fails_leaves_nothing(self, registry: RegistryStore) -> None:
        with pytest.raises(RegistryUnavailableError), registry.transaction() as tx:
            row_id = tx.insert_migration(
                original_uid=uid("a"),
                original_title=None,
                created_uid=uid("a1"),
                created_title="a1 title",
                folder_uid=uid("f1"),
                deleted_original=False,
                created_via="clone-and-delete",
                migrated_by=None,
            )
            tx.mark_original_deleted(row_id)
            raise RegistryUnavailableError
        assert registry.migrations_for([uid("a")]) == []
