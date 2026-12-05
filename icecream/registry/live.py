"""Which rules are Migrated: the only place that decides it (LM-1, LM-2).

Pure: the registry's rows and the uids of the rules Grafana has now (the rule cache's snapshot)
come in as arguments, so the answer is the same on every screen.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from icecream.contract.models import MigrationRef
from icecream.registry.store import MigrationRow


@dataclass(frozen=True)
class LiveMigrations:
    # Original uid -> the latest record whose copy is live. The original may be gone itself.
    migrated: Mapping[str, MigrationRow]
    # Live copy uid -> the record that made it from an original.
    copy_of: Mapping[str, MigrationRow]
    # Live copies made with New v2 rule, from no original.
    created_new: frozenset[str]
    # Each of those -> the record that made it (its title, when Grafana's isn't read).
    made: Mapping[str, MigrationRow]


def live_migrations(rows: Iterable[MigrationRow], live_uids: Collection[str]) -> LiveMigrations:
    """The copy-exists rule: an original is migrated only while a copy of it is live, and an
    older live copy still counts when a newer one is gone. Copies in any folder count."""
    live = frozenset(live_uids)
    migrated: dict[str, MigrationRow] = {}
    copy_of: dict[str, MigrationRow] = {}
    made: dict[str, MigrationRow] = {}
    # A later record replaces an earlier one: by date, then id (an imported row's id says nothing).
    for row in sorted(rows, key=lambda row: (row.migrated_at, row.id)):
        copy = row.created_uid
        if copy is None or copy not in live:
            continue
        if row.original_uid is not None:
            migrated[row.original_uid] = row
            copy_of[copy] = row
        if row.created_via == "create":
            made[copy] = row
    return LiveMigrations(migrated, copy_of, frozenset(made), made)


def migration_ref(row: MigrationRow, title: str | None = None) -> MigrationRef:
    """The copy and the date; never who migrated it (LM-2), so a record without a name reads the
    same. For a record `live_migrations` returned, whose copy is live. The copy's title is
    `title` (the live rule's), else the record's, else its uid: never blank."""
    assert row.created_uid is not None
    return MigrationRef(
        copy_uid=row.created_uid,
        copy_title=title or row.created_title or row.created_uid,
        migrated_at=row.migrated_at,  # naive UTC; the contract's Instant says it is UTC
    )
