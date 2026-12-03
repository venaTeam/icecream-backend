"""`RuleChanges`: one append-only row for each edit or delete (NF-6), and a failed write raises.

The SQL refusal of an UPDATE or DELETE is admin's migration 027, tested there. The real table is
in `tests/integration/test_audit_sql.py`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from icecream.audit import RuleChanges
from icecream.config import Settings
from icecream.errors import DatabaseUnavailableError
from tests.conftest import FakeClock, FakePool, fake_pool, memory_app

TITLE = "CPU High (title)"


class RecordingDb:
    """Takes the statements `RuleChanges` sends, as a pool connection would."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.sent: list[dict[str, Any]] = []

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield

    def execute(self, sql: str, params: dict[str, Any]) -> None:
        if self.error is not None:
            raise self.error
        assert sql.lstrip().startswith("INSERT INTO rule_changes")
        self.sent.append(params)


class RecordingPool(FakePool):
    def __init__(self, db: RecordingDb) -> None:
        super().__init__()
        self.recording = db

    @contextmanager
    def connect(self) -> Iterator[Any]:
        yield self.recording


def changes(db: RecordingDb, clock: FakeClock | None = None) -> RuleChanges:
    return RuleChanges(fake_pool(RecordingPool(db)), clock or FakeClock(978_307_200.0))


def test_a_row_carries_names_and_never_values() -> None:
    db = RecordingDb()
    changes(db).record(
        rule_uid="icecream-it-r1",
        rule_title=TITLE,
        folder_uid="f1",
        team_id="Checkout",
        action="edit_v1",
        fields=["message", "severity"],
        by="alice",
    )
    (row,) = db.sent
    assert row == {
        "rule_uid": "icecream-it-r1",
        "rule_title": TITLE,
        "folder_uid": "f1",
        "team_id": "Checkout",
        "action": "edit_v1",
        "fields": '["message", "severity"]',
        "reopened_original_uid": None,
        "changed_by": "alice",
        "changed_at": row["changed_at"],
    }
    assert json.loads(row["fields"]) == ["message", "severity"]
    assert row["changed_at"].isoformat() == "2001-01-01T00:00:00"


def test_a_delete_has_no_fields_and_may_reopen_an_original() -> None:
    db = RecordingDb()
    changes(db).record(
        rule_uid="copy1",
        rule_title=TITLE,
        folder_uid="f1",
        team_id=None,
        action="delete",
        fields=None,
        by="alice",
        reopened_original_uid="o1",
    )
    (row,) = db.sent
    assert (row["fields"], row["team_id"], row["reopened_original_uid"]) == (None, None, "o1")


def test_a_failed_write_raises_and_logs_the_rule_not_its_title(
    capsys: pytest.CaptureFixture[str],
) -> None:
    db = RecordingDb(error=RuntimeError("cannot insert"))
    with pytest.raises(DatabaseUnavailableError):
        changes(db).record(
            rule_uid="icecream-it-r1",
            rule_title=TITLE,
            folder_uid="f1",
            team_id=None,
            action="edit_v2",
            fields=["message"],
            by="alice",
        )
    logged = capsys.readouterr().err
    assert "icecream-it-r1" in logged
    assert "edit_v2" in logged
    assert TITLE not in logged


def test_a_database_that_is_down_raises() -> None:
    pool = fake_pool(FakePool(error=RuntimeError("SQL Server is down")))
    with pytest.raises(DatabaseUnavailableError):
        RuleChanges(pool).record(
            rule_uid="icecream-it-r1",
            rule_title=TITLE,
            folder_uid="f1",
            team_id=None,
            action="delete",
            fields=None,
            by="alice",
        )


def test_the_app_carries_it(settings: Settings) -> None:
    assert isinstance(memory_app(settings).state.services.rule_changes, RuleChanges)
