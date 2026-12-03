"""The one-time import of the old tool's SQLite registry, on a real SQL Server (ICE-9).

The tests make their own `migrations.db` with the old schema, import it into `rule_migrations`
under ids no real file has, and delete what they wrote: every uid starts with `icecream-it-` (the
cleanup of test_registry_sql.py takes those rows) and the imported ids are listed in `OLD_IDS`.
They never reset, drop or migrate the database. Run with `pytest -m integration -rs`.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import httpx
import pytest
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool
from sqlalchemy.exc import DBAPIError

from icecream.__main__ import main
from icecream.config import Settings
from icecream.grafana.client import GrafanaClient
from icecream.grafana.rule_cache import RuleCache
from icecream.registry.live import live_migrations
from icecream.registry.old_import import (
    OLD_FILE_UNREADABLE,
    ImportCounts,
    OldRegistryUnreadable,
    import_old_registry,
)
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from tests.conftest import (
    ADMIN_TOKEN,
    COMPLIANCE,
    GRAFANA,
    RULES,
    FakeClock,
    grafana_rule,
    mock_schema,
)
from tests.contracts.registry_contract import record, uid
from tests.integration.test_registry_sql import delete_test_rows
from tests.test_seed_all import FOLDERS, folder_hit

pytestmark = pytest.mark.integration

# The old tool's schema, as its last release created it (icecream/registry/store.py before the
# registry moved to SQL Server; commit ad230b3^). `datetime('now')` is UTC with no zone.
REGISTRY_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS migrations (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  original_uid     TEXT,
  original_title   TEXT,
  created_uid      TEXT NOT NULL,
  created_title    TEXT NOT NULL,
  folder_uid       TEXT,
  deleted_original INTEGER NOT NULL DEFAULT 0,
  created_via      TEXT NOT NULL,
  migrated_by      TEXT,
  migrated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_migrations_original ON migrations(original_uid);
CREATE INDEX IF NOT EXISTS idx_migrations_created  ON migrations(created_uid);
CREATE INDEX IF NOT EXISTS idx_migrations_folder   ON migrations(folder_uid);

CREATE TABLE IF NOT EXISTS seed_scan (
  folder_uid  TEXT PRIMARY KEY,
  seeded_at   TEXT NOT NULL DEFAULT (datetime('now')),
  pairs_found INTEGER NOT NULL DEFAULT 0
);
"""

# Ids far above any real file's, so a run never meets a row of a real import.
FIRST_ID = 9_000_001
VIA = ("clone", "clone-and-delete", "create", "seed", "view-delete")
OLD_IDS = [str(FIRST_ID + n) for n in range(len(VIA) + 1)]
IN_OLD_IDS = "source_id IN (" + ", ".join(f"N'{old_id}'" for old_id in OLD_IDS) + ")"  # constants
JAN_2001 = 978_307_200


def old_row(n: int, via: str, **fields: object) -> dict[str, object]:
    """A row of the old file: `n` makes its id and its uids."""
    has_original = via not in ("create", "view-delete")
    return {
        "id": FIRST_ID + n,
        "original_uid": uid(f"old-o{n}") if has_original else None,
        "original_title": f"Old {n}" if has_original else None,
        "created_uid": uid(f"old-c{n}"),
        "created_title": f"Old {n}-v2",
        "folder_uid": uid("old-f1" if n % 2 else "old-f2"),
        "deleted_original": 1 if via in ("clone-and-delete", "view-delete") else 0,
        "created_via": via,
        "migrated_by": f"user{n}",
        "migrated_at": f"2025-0{n + 1}-1{n} 0{n}:30:15",
        **fields,
    }


def make_old_file(path: Path, rows: list[dict[str, object]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(REGISTRY_SCHEMA_SQL)
        for row in rows:
            columns = ", ".join(row)
            marks = ", ".join("?" for _ in row)
            conn.execute(f"INSERT INTO migrations ({columns}) VALUES ({marks})", list(row.values()))
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.fixture
def old_rows() -> list[dict[str, object]]:
    rows = [old_row(n, via) for n, via in enumerate(VIA)]
    rows.append(old_row(len(VIA), "clone", migrated_by=None))  # a row without migrated_by
    return rows


@pytest.fixture
def old_file(tmp_path: Path, old_rows: list[dict[str, object]]) -> Path:
    # A folder name with a space and a "#": a path is not a URI.
    return make_old_file(tmp_path / "old tool #1" / "migrations.db", old_rows)


@pytest.fixture
def sql_settings(settings: Settings) -> Settings:
    return replace(settings, sql_database=load_sql_config().test_database)


def delete_imported(pool: WebDatabasePool) -> None:
    delete_test_rows(pool)
    with pool.connect() as db, db.transaction():
        db.execute(f"DELETE FROM rule_migrations WHERE source = N'old tool' AND {IN_OLD_IDS}")


@pytest.fixture
def pool(sql_settings: Settings) -> Iterator[WebDatabasePool]:
    pool = open_pool(sql_settings)
    delete_imported(pool)  # what a crashed run left
    try:
        yield pool
    finally:
        delete_imported(pool)
        pool.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(float(JAN_2001))


@pytest.fixture
def jerusalem_time() -> Iterator[None]:
    """The machine's own zone is not the file's: the dates must still read as UTC."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Jerusalem"
    time.tzset()
    try:
        yield
    finally:
        if before is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = before
        time.tzset()


def imported(pool: WebDatabasePool) -> list[dict[str, object]]:
    with pool.connect() as db:
        return db.query(
            f"""SELECT source_id, original_uid, original_title, created_uid, created_title,
                      folder_uid, deleted_original, created_via, migrated_by, migrated_at,
                      team_id, source
               FROM rule_migrations WHERE source = N'old tool' AND {IN_OLD_IDS}
               ORDER BY id"""
        )


def test_every_row_arrives_with_its_own_data_and_date(
    pool: WebDatabasePool, old_file: Path, old_rows: list[dict[str, object]], jerusalem_time: None
) -> None:
    assert import_old_registry(old_file, pool) == ImportCounts(read=6, inserted=6, already_there=0)
    rows = imported(pool)
    assert [row["source_id"] for row in rows] == OLD_IDS
    for row, old in zip(rows, old_rows, strict=True):
        assert row["source"] == "old tool"
        assert row["team_id"] is None
        assert (row["original_uid"], row["original_title"]) == (
            old["original_uid"],
            old["original_title"],
        )
        assert (row["created_uid"], row["created_title"], row["folder_uid"]) == (
            old["created_uid"],
            old["created_title"],
            old["folder_uid"],
        )
        assert (row["created_via"], row["migrated_by"]) == (old["created_via"], old["migrated_by"])
        assert row["deleted_original"] == bool(old["deleted_original"])
        # `datetime('now')` is UTC: the text is the instant, whatever zone this machine is in.
        assert row["migrated_at"] == datetime.fromisoformat(str(old["migrated_at"]))
    assert {row["created_via"] for row in rows} == set(VIA)
    assert rows[-1]["migrated_by"] is None


def test_the_second_run_writes_nothing(pool: WebDatabasePool, old_file: Path) -> None:
    import_old_registry(old_file, pool)
    before = imported(pool)
    assert import_old_registry(old_file, pool) == ImportCounts(read=6, inserted=0, already_there=6)
    assert imported(pool) == before


def test_a_row_that_is_there_is_left_as_it_is_and_the_rest_arrive(
    pool: WebDatabasePool, old_file: Path
) -> None:
    with pool.connect() as db, db.transaction():
        db.execute(
            """INSERT INTO rule_migrations
                 (original_uid, original_title, created_uid, created_title, folder_uid,
                  deleted_original, created_via, migrated_by, migrated_at, team_id, source,
                  source_id)
               VALUES (NULL, N'Kept as it was', :created, N'Kept', :folder, 0, N'create', NULL,
                       '2001-01-01', NULL, N'old tool', :source_id)""",
            {"created": uid("kept"), "folder": uid("kept-f"), "source_id": OLD_IDS[2]},
        )
    assert import_old_registry(old_file, pool) == ImportCounts(read=6, inserted=5, already_there=1)
    kept = [row for row in imported(pool) if row["source_id"] == OLD_IDS[2]]
    assert [(row["original_title"], row["created_uid"], row["created_via"]) for row in kept] == [
        ("Kept as it was", uid("kept"), "create")
    ]


def test_a_row_that_does_not_fit_leaves_the_whole_import_undone(
    pool: WebDatabasePool, tmp_path: Path, old_rows: list[dict[str, object]]
) -> None:
    old_rows[-1]["created_uid"] = uid("far-too-long-" + "x" * 80)  # a column holds 64
    broken = make_old_file(tmp_path / "broken.db", old_rows)
    with pytest.raises(DBAPIError):  # SQL Server's "would be truncated"
        import_old_registry(broken, pool)
    assert imported(pool) == []


COLUMNS = (
    "id INTEGER PRIMARY KEY, original_uid TEXT, original_title TEXT, created_uid TEXT, "
    "created_title TEXT, folder_uid TEXT, deleted_original INTEGER, created_via TEXT, "
    "migrated_by TEXT, migrated_at TEXT"
)


@pytest.mark.parametrize(
    "statements",
    [
        ["CREATE TABLE something_else (id INTEGER)"],  # not the old registry
        [  # a date that can't be read
            f"CREATE TABLE migrations ({COLUMNS})",
            "INSERT INTO migrations VALUES (1, 'o', 't', 'c', 't', 'f', 0, 'clone', NULL, 'soon')",
        ],
        [  # no date at all
            f"CREATE TABLE migrations ({COLUMNS})",
            "INSERT INTO migrations VALUES (1, 'o', 't', 'c', 't', 'f', 0, 'clone', NULL, NULL)",
        ],
    ],
)
def test_a_file_that_is_not_the_old_registry_is_unreadable_and_nothing_is_written(
    pool: WebDatabasePool, tmp_path: Path, statements: list[str]
) -> None:
    path = tmp_path / "other.db"
    conn = sqlite3.connect(path)
    for statement in statements:
        conn.execute(statement)
    conn.commit()
    conn.close()
    with pytest.raises(OldRegistryUnreadable) as raised:
        import_old_registry(path, pool)
    assert str(raised.value) == OLD_FILE_UNREADABLE
    assert imported(pool) == []


def test_the_old_file_is_only_read(pool: WebDatabasePool, old_file: Path) -> None:
    before = hashlib.sha256(old_file.read_bytes()).hexdigest()
    import_old_registry(old_file, pool)
    assert hashlib.sha256(old_file.read_bytes()).hexdigest() == before
    assert sorted(path.name for path in old_file.parent.iterdir()) == ["migrations.db"]


def test_imported_rows_are_the_registrys_like_any_other(
    pool: WebDatabasePool, old_file: Path, clock: FakeClock
) -> None:
    """The copy of an imported migration is in Grafana's list: its original shows Migrated."""
    import_old_registry(old_file, pool)
    registry = SqlRegistry(pool, clock)
    admin = GrafanaClient(httpx.AsyncClient(), GRAFANA, token=ADMIN_TOKEN, admin=True)
    cache = RuleCache(admin, clock=clock)
    rule = grafana_rule(uid("old-c0"), "Old 0-v2", folder=uid("old-f2"))
    with respx.mock(assert_all_called=False) as router:
        router.get(RULES).respond(json=[rule])
        router.get(FOLDERS).respond(json=[folder_hit(uid("old-f2"))])
        snapshot = asyncio.run(cache.snapshot())
    rows = registry.migrations_for([uid("old-o0"), uid("old-o1"), *snapshot.rules])
    live = live_migrations(rows, snapshot.rules.keys())
    # Only the one whose copy is there; the other copies are gone.
    assert list(live.migrated) == [uid("old-o0")]
    assert live.migrated[uid("old-o0")].source == "old tool"


def test_an_imported_older_row_with_a_higher_id_is_not_the_latest(
    pool: WebDatabasePool, old_file: Path, clock: FakeClock
) -> None:
    """The ids of imported rows follow the old file, not the dates: the latest is by date."""
    registry = SqlRegistry(pool, clock)
    clock.now = datetime(2026, 12, 1).timestamp()  # Icecream's own row, written first
    newer = record(registry, "old-o0", "new-c")
    import_old_registry(old_file, pool)  # its row for old-o0 is from 2025, with a higher id
    row = registry.latest_migration_for_original(uid("old-o0"))
    assert row is not None
    assert (row.id, row.source) == (newer, "icecream")
    latest = registry.latest_migrations_for_originals([uid("old-o0")])
    assert latest[uid("old-o0")].id == newer
    old = [r for r in registry.migrations_for([uid("old-o0")]) if r.source == "old tool"]
    assert old[0].id > newer
    live = live_migrations(registry.migrations_for([uid("old-o0")]), [uid("old-c0"), uid("new-c")])
    assert live.migrated[uid("old-o0")].id == newer


class TestTheCommands:
    """`python -m icecream import-registry` and `seed-registry`, end to end: counts only."""

    @pytest.fixture(autouse=True)
    def environment(
        self, monkeypatch: pytest.MonkeyPatch, sql_settings: Settings, tmp_path: Path
    ) -> None:
        monkeypatch.chdir(tmp_path)  # no .env of a developer's
        for name, value in {
            "SESSION_SECRET": "test-secret-0123456789",
            "GRAFANA_ADMIN_TOKEN": ADMIN_TOKEN,
            "GRAFANA_URL": GRAFANA,
            "COMPLIANCE_SERVICE_URL": COMPLIANCE,
            "SQL_DATABASE": sql_settings.sql_database,
        }.items():
            monkeypatch.setenv(name, value)

    def test_import_prints_three_counts_and_nothing_else(
        self,
        pool: WebDatabasePool,
        old_file: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        main(["import-registry", str(old_file)])
        first = capsys.readouterr()
        main(["import-registry", str(old_file)])
        second = capsys.readouterr()
        assert first.out == "read 6, inserted 6, already there 0\n"
        assert second.out == "read 6, inserted 0, already there 6\n"
        password = load_sql_config().password
        for text in (first.out, first.err, second.out, second.err):
            assert password not in text
            assert "icecream-it" not in text
            assert "user1" not in text

    def test_a_failed_import_prints_a_fixed_text_and_exits_non_zero(
        self,
        pool: WebDatabasePool,
        tmp_path: Path,
        old_rows: list[dict[str, object]],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        old_rows[-1]["created_uid"] = uid("far-too-long-" + "x" * 80)
        broken = make_old_file(tmp_path / "broken.db", old_rows)
        with pytest.raises(SystemExit) as raised:
            main(["import-registry", str(broken)])
        output = capsys.readouterr()
        assert raised.value.code == "The import failed. Nothing was imported."
        assert output.out == ""
        for text in (output.out, output.err):
            assert load_sql_config().password not in text
            assert "far-too-long" not in text
        assert imported(pool) == []

    def test_seed_finds_the_copies_made_before_the_registry_and_prints_a_count(
        self,
        pool: WebDatabasePool,
        old_file: Path,
        mock: respx.MockRouter,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # The imported pair is in Grafana, and so is a copy nobody recorded.
        mock.get(FOLDERS).respond(json=[folder_hit(uid("old-f2")), folder_hit(uid("seed-f"))])
        mock.get(RULES).respond(
            json=[
                grafana_rule(uid("old-o0"), "Old 0", folder=uid("old-f2")),
                grafana_rule(uid("old-c0"), "Old 0-v2", folder=uid("old-f2"), compliant=True),
                grafana_rule(uid("seed-o"), "Made", folder=uid("seed-f")),
                grafana_rule(uid("seed-c"), "Made-v2", folder=uid("seed-f"), compliant=True),
            ]
        )
        mock_schema(mock)
        main(["import-registry", str(old_file)])
        capsys.readouterr()

        main(["seed-registry"])
        output = capsys.readouterr()
        # The seed folder's pair; the imported pair is already in its folder's rows.
        assert output.out == "seeded 1 migration(s)\n"
        assert "icecream-it" not in output.out + output.err
        registry = SqlRegistry(pool, FakeClock())
        (seeded,) = registry.migrations_for_folder(uid("seed-f"))
        assert (seeded.original_uid, seeded.created_uid) == (uid("seed-o"), uid("seed-c"))
        # The imported folder holds its imported rows only.
        old = registry.migrations_for_folder(uid("old-f2"))
        assert {row.created_via for row in old} == {"clone", "create", "view-delete"}
