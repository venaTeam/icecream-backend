"""`RuleChanges` against a real SQL Server (`SQL_TEST_DATABASE`, at migration 027).

`rule_changes` is append-only (admin's trigger refuses an UPDATE and a DELETE; admin tests that),
so these tests cannot clean up. Each writes under its own rule uid, `icecream-it-` and a random
suffix, and reads back only that uid. Run with `pytest -m integration -rs`.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool

from icecream.audit import RuleChanges
from icecream.config import Settings
from icecream.errors import DatabaseUnavailableError
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from tests.conftest import FakeClock
from tests.contracts.registry_contract import JAN_2001, UID_PREFIX

pytestmark = pytest.mark.integration


@pytest.fixture
def pool(settings: Settings) -> Iterator[WebDatabasePool]:
    pool = open_pool(replace(settings, sql_database=load_sql_config().test_database))
    try:
        yield pool
    finally:
        pool.dispose()


@pytest.fixture
def changes(pool: WebDatabasePool) -> RuleChanges:
    return RuleChanges(pool, FakeClock(float(JAN_2001)))


def fresh_uid(name: str) -> str:
    return f"{UID_PREFIX}{name}-{secrets.token_hex(6)}"


def rows_of(pool: WebDatabasePool, rule_uid: str) -> list[dict[str, Any]]:
    with pool.connect() as db:
        return db.query(
            """SELECT rule_uid, rule_title, folder_uid, team_id, action, fields,
                      reopened_original_uid, changed_by, changed_at
               FROM rule_changes WHERE rule_uid = :rule_uid ORDER BY id""",
            {"rule_uid": rule_uid},
        )


def test_an_edit_is_one_row_with_every_column(changes: RuleChanges, pool: WebDatabasePool) -> None:
    rule_uid, folder_uid = fresh_uid("edit"), fresh_uid("folder")
    changes.record(
        rule_uid=rule_uid,
        rule_title="CPU High “quoted” é",
        folder_uid=folder_uid,
        team_id="Checkout",
        action="edit_v1",
        fields=["message", "Runbook_url"],
        by="alice",
    )
    (row,) = rows_of(pool, rule_uid)
    assert row == {
        "rule_uid": rule_uid,
        "rule_title": "CPU High “quoted” é",
        "folder_uid": folder_uid,
        "team_id": "Checkout",
        "action": "edit_v1",
        "fields": '["message", "Runbook_url"]',
        "reopened_original_uid": None,
        "changed_by": "alice",
        "changed_at": datetime(2001, 1, 1),
    }


def test_fields_hold_names_and_never_values(changes: RuleChanges, pool: WebDatabasePool) -> None:
    # The caller names what changed; the text of the change (a message may quote a runbook or an
    # address) is never part of a call, so it can't reach the row (NF-6).
    rule_uid = fresh_uid("names")
    changes.record(
        rule_uid=rule_uid,
        rule_title="Disk full",
        folder_uid=fresh_uid("folder"),
        team_id=None,
        action="edit_v2",
        fields=["message", "severity", "Appchi - Znif"],
        by="alice",
    )
    (row,) = rows_of(pool, rule_uid)
    assert json.loads(row["fields"]) == ["message", "severity", "Appchi - Znif"]
    assert row["team_id"] is None


def test_a_delete_has_no_fields_and_names_the_reopened_original(
    changes: RuleChanges, pool: WebDatabasePool
) -> None:
    rule_uid, original = fresh_uid("copy"), fresh_uid("original")
    changes.record(
        rule_uid=rule_uid,
        rule_title="CPU High-v2",
        folder_uid=fresh_uid("folder"),
        team_id="Checkout",
        action="delete",
        fields=None,
        by="bob",
        reopened_original_uid=original,
    )
    (row,) = rows_of(pool, rule_uid)
    assert (row["action"], row["fields"], row["reopened_original_uid"]) == (
        "delete",
        None,
        original,
    )


def test_every_call_adds_a_row(changes: RuleChanges, pool: WebDatabasePool) -> None:
    rule_uid, folder_uid = fresh_uid("twice"), fresh_uid("folder")
    for action in ("edit_v2", "delete"):
        changes.record(
            rule_uid=rule_uid,
            rule_title="Disk full",
            folder_uid=folder_uid,
            team_id=None,
            action=action,
            fields=None,
            by="alice",
        )
    assert [row["action"] for row in rows_of(pool, rule_uid)] == ["edit_v2", "delete"]


@pytest.mark.parametrize(
    "bad",
    [
        {"rule_uid": fresh_uid("long") + "x" * 64},  # does not fit the column
        {"action": "edit"},  # not one of the four the table allows
    ],
    ids=["a uid too long", "an action the table refuses"],
)
def test_a_failed_write_raises_and_leaves_no_row(
    changes: RuleChanges, pool: WebDatabasePool, bad: dict[str, str]
) -> None:
    call: dict[str, Any] = {
        "rule_uid": fresh_uid("bad"),
        "rule_title": "Disk full",
        "folder_uid": fresh_uid("folder"),
        "team_id": None,
        "action": "delete",
        "fields": None,
        "by": "alice",
        **bad,
    }
    with pytest.raises(DatabaseUnavailableError):
        changes.record(**call)
    # Nothing at the uid as given, and nothing at the first 64 characters, where a silent cut
    # would have stored it.
    assert rows_of(pool, call["rule_uid"]) == rows_of(pool, call["rule_uid"][:64]) == []


def test_deleted_uids_are_the_ones_icecream_deleted(changes: RuleChanges) -> None:
    """Only a `delete` row counts; an edited rule, an unknown one and a case variant don't."""
    deleted, edited, unknown = fresh_uid("gone"), fresh_uid("kept"), fresh_uid("never")
    for uid, action in ((deleted, "delete"), (deleted, "delete"), (edited, "edit_v2")):
        changes.record(
            rule_uid=uid,
            rule_title="Kafka broker down",
            folder_uid=fresh_uid("folder"),
            team_id=None,
            action=action,
            fields=None,
            by="alice",
        )

    assert changes.deleted_uids([deleted, edited, unknown, deleted.upper()]) == {deleted}
    assert changes.deleted_uids([]) == set()


def test_deleted_in_folders_counts_rules_deleted_without_a_copy(
    pool: WebDatabasePool, changes: RuleChanges
) -> None:
    """Next step's `deleted`: each rule deleted in the folders once, however often; not an edit, not
    a migrated original (it counts as migrated), not another folder's."""
    folder, other = fresh_uid("folder"), fresh_uid("other")
    noise, twice, original, edited, elsewhere = (
        fresh_uid(name) for name in ("noise", "twice", "original", "edited", "elsewhere")
    )
    for uid, action, where in (
        (noise, "delete", folder),
        (twice, "delete", folder),
        (twice, "delete", folder),
        (original, "delete", folder),
        (edited, "edit_v1", folder),
        (elsewhere, "delete", other),
    ):
        changes.record(
            rule_uid=uid,
            rule_title="Kafka consumer lag",
            folder_uid=where,
            team_id=None,
            action=action,
            fields=None,
            by="alice",
        )
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=original,
        original_title="Kafka consumer lag",
        created_uid=fresh_uid("copy"),
        created_title="Kafka consumer lag",
        folder_uid=folder,
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
    )

    assert changes.deleted_in_folders([folder]) == 2
    assert changes.deleted_in_folders([folder, other]) == 3
    assert changes.deleted_in_folders([fresh_uid("empty")]) == 0
    assert changes.deleted_in_folders([]) == 0
