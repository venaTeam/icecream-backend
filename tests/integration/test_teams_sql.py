"""Teams against a real SQL Server (`alerts_bi_test`, or `SQL_TEST_DATABASE`).

Every team these tests make has an id that starts with `icecream-it-` (their names start with
"Icecream IT"), and every row they write is deleted by that prefix before and after each test:
other teams, the schema and the migrations are never touched. Run with
`pytest -m integration -rs tests/integration/test_teams_sql.py`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import Database, WebDatabasePool
from fastapi.testclient import TestClient

import icecream.teams
from icecream.config import Settings
from icecream.contract.models import TeamIn
from icecream.errors import ApiError, DatabaseUnavailableError
from icecream.links import ADMIN_ONLY
from icecream.main import create_app
from icecream.sql import open_pool, utc_naive
from icecream.teams import (
    DEPARTMENT_ADMIN_ONLY,
    NAME_TAKEN,
    NO_FOLDER_ACCESS,
    VERSION_CHANGED,
    TeamStore,
    too_long,
)
from tests.conftest import (
    COMPLIANCE,
    GRAFANA,
    FakeClock,
    grafana_rule,
    login,
    mock_login,
    mock_permissions,
    mock_ruler,
)
from tests.fakes import MemorySessionStore
from tests.test_permissions import grant

pytestmark = pytest.mark.integration

ID_PREFIX = "icecream-it-"
G = GRAFANA  # a folder URL must be of the Grafana in use
NOW = 1_000_000_000.0  # 2001-09-09 01:46:40 UTC
CHILD_TABLES = ("team_operators", "team_folders", "team_changes")


@pytest.fixture
def sql_settings(settings: Settings) -> Settings:
    return replace(settings, sql_database=load_sql_config().test_database)


def delete_test_rows(pool: WebDatabasePool) -> None:
    with pool.connect() as db, db.transaction():
        # The applications of a link go with it (ON DELETE CASCADE).
        db.execute(
            "DELETE FROM team_links WHERE l3_team_id LIKE :prefix OR l2_team_id LIKE :prefix",
            {"prefix": f"{ID_PREFIX}%"},
        )
        for table in (*CHILD_TABLES, "teams"):
            db.execute(
                f"DELETE FROM {table} WHERE team_id LIKE :prefix", {"prefix": f"{ID_PREFIX}%"}
            )


@pytest.fixture
def pool(sql_settings: Settings) -> Iterator[WebDatabasePool]:
    pool = open_pool(sql_settings)
    delete_test_rows(pool)  # what a crashed run left
    try:
        yield pool
    finally:
        delete_test_rows(pool)
        pool.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def store(pool: WebDatabasePool, clock: FakeClock) -> TeamStore:
    return TeamStore(pool, GRAFANA, clock)


def team(name: str = "Icecream IT Checkout Platform", **fields: Any) -> TeamIn:
    return TeamIn(**{"name": name, "v1_operators": [], "v2_operators": [], "folders": [], **fields})


def rows(pool: WebDatabasePool, sql: str, **params: Any) -> list[dict[str, Any]]:
    with pool.connect() as db:
        return db.query(sql, params)


def count(pool: WebDatabasePool, table: str) -> int:
    (row,) = rows(
        pool, f"SELECT COUNT(*) AS n FROM {table} WHERE team_id LIKE :p", p=f"{ID_PREFIX}%"
    )
    return int(row["n"])


def mine(summaries: list[Any]) -> list[str]:
    return [summary.name for summary in summaries if summary.team_id.startswith(ID_PREFIX)]


def import_team(pool: WebDatabasePool, **row: Any) -> str:
    """A team as admin's loader writes it: no `created_at`, its own panels and settings."""
    team_row = {
        "team_id": f"{ID_PREFIX}imported",
        "display_name": "Icecream IT Imported",
        "weekly_enabled": 0,
        "v1_rule_effort_days": 2.5,
        "panels": '[{"panel_id":"p1","schema":"v1","sql":"SELECT 1"}]',
        **row,
    }
    team_row["name_key"] = team_row["display_name"].lower()
    with pool.connect() as db, db.transaction():
        db.execute(
            """INSERT INTO teams (team_id, display_name, name_key, weekly_enabled,
                                  v1_rule_effort_days, panels, version, created_at, updated_at,
                                  updated_by)
               VALUES (:team_id, :display_name, :name_key, :weekly_enabled, :v1_rule_effort_days,
                       :panels, 1, NULL, '2020-01-01', 'admin loader')""",
            team_row,
        )
        db.execute(
            """INSERT INTO team_operators (team_id, [schema], position, operator)
               VALUES (:t, N'v1', 0, N'imported-v1'), (:t, N'v2', 0, N'Appchi - imported')""",
            {"t": team_row["team_id"]},
        )
    return str(team_row["team_id"])


def test_list_alphabetical_ignoring_case(store: TeamStore) -> None:
    # In binary order the lower-case name would come last.
    for name in ("Icecream IT zeta", "Icecream IT Alpha", "icecream IT beta", "Icecream IT Gamma"):
        store.create(team(name), "alice")

    assert mine(store.list()) == [
        "Icecream IT Alpha",
        "icecream IT beta",
        "Icecream IT Gamma",
        "Icecream IT zeta",
    ]


def test_create_then_get(store: TeamStore, pool: WebDatabasePool) -> None:
    created = store.create(
        team(
            v1_operators=["kafka-a"],
            v2_operators=["Appchi - kafka"],
            folders=[f"{G}/dashboards/f/ckt-api/checkout-api", f"{G}/folders/ckt-db"],
        ),
        "alice",
    )

    assert store.get(created.team_id) == created
    assert created.team_id == "icecream-it-checkout-platform"
    assert (created.name, created.version) == ("Icecream IT Checkout Platform", 1)
    assert created.v1_operators == ["kafka-a"]
    assert created.v2_operators == ["Appchi - kafka"]
    assert created.folder_uids == ["ckt-api", "ckt-db"]
    assert [(f.uid, f.title, f.url) for f in created.folders] == [
        # What the person typed is not kept: the URL is built from the UID.
        ("ckt-api", "ckt-api", f"{G}/dashboards/f/ckt-api/"),
        ("ckt-db", "ckt-db", f"{G}/dashboards/f/ckt-db/"),
    ]
    (row,) = rows(pool, "SELECT * FROM teams WHERE team_id = :t", t=created.team_id)
    assert row["name_key"] == "icecream it checkout platform"
    assert (row["weekly_enabled"], row["v1_rule_effort_days"], row["panels"]) == (True, None, "[]")
    assert row["created_at"] == row["updated_at"] == utc_naive(NOW)
    assert row["updated_by"] == "alice"


def test_get_unknown_team(store: TeamStore) -> None:
    assert store.get(f"{ID_PREFIX}nobody") is None
    with pytest.raises(ApiError) as caught:
        store.update(f"{ID_PREFIX}nobody", team(version=1), "alice")
    assert (caught.value.status, caught.value.error) == (404, "not_found")


def test_a_team_without_operators_or_folders(store: TeamStore) -> None:
    created = store.create(team(), "alice")

    assert (created.v1_operators, created.v2_operators, created.folders) == ([], [], [])


def test_operators_kept_exactly(store: TeamStore) -> None:
    v1 = ["Kafka-A", "kafka-a", "Kafka-A", " spaced  out "]
    v2 = ["Appchi - Kafka", "Appchi - kafka", "Appchi - Kafka"]

    created = store.create(team(v1_operators=v1, v2_operators=v2), "alice")
    read = store.get(created.team_id)

    assert read is not None
    assert (read.v1_operators, read.v2_operators) == (v1, v2)
    updated = store.update(
        created.team_id, team(v1_operators=v1[::-1], v2_operators=[], version=1), "bob"
    )
    assert (updated.v1_operators, updated.v2_operators) == (v1[::-1], [])


def test_operators_with_other_scripts_and_quotes(store: TeamStore) -> None:
    operators = ["צוות א", "O'Brien; DROP TABLE teams;--", 'say "hi" \\ 100%', "café ☕ \U0001f600"]

    created = store.create(team(v1_operators=operators), "alice")

    assert store.get(created.team_id) == created
    assert created.v1_operators == operators


def test_name_clash_ignores_case_and_spaces(store: TeamStore, pool: WebDatabasePool) -> None:
    store.create(team("Icecream IT Checkout Platform"), "alice")

    with pytest.raises(ApiError) as caught:
        store.create(team(" icecream it checkout platform "), "bob")

    assert (caught.value.status, caught.value.error, caught.value.message) == (
        409,
        "name_taken",
        NAME_TAKEN,
    )
    assert (count(pool, "teams"), count(pool, "team_changes")) == (1, 1)


def test_rename_to_a_taken_name_is_refused(store: TeamStore) -> None:
    store.create(team("Icecream IT Checkout Platform"), "alice")
    other = store.create(team("Icecream IT Other"), "alice")

    with pytest.raises(ApiError) as caught:
        store.update(other.team_id, team(" ICECREAM IT checkout platform", version=1), "bob")

    assert caught.value.error == "name_taken"
    assert store.get(other.team_id) == other


def test_a_team_keeps_its_own_name_when_saved(store: TeamStore) -> None:
    created = store.create(team(), "alice")

    # Only the case and the spaces differ from its own name: not a clash.
    updated = store.update(
        created.team_id, team(" icecream IT checkout platform ", version=1), "alice"
    )

    assert (updated.name, updated.version) == ("icecream IT checkout platform", 2)


def test_second_save_409(store: TeamStore, pool: WebDatabasePool) -> None:
    created = store.create(team(v1_operators=["first"]), "alice")

    first = store.update(created.team_id, team(v1_operators=["from-bob"], version=1), "bob")
    with pytest.raises(ApiError) as caught:
        store.update(created.team_id, team(v1_operators=["from-carol"], version=1), "carol")

    assert (caught.value.status, caught.value.error, caught.value.message) == (
        409,
        "version_changed",
        VERSION_CHANGED,
    )
    assert first.version == 2
    assert store.get(created.team_id) == first
    # Nothing of the second save: not its operators, not a change record.
    assert count(pool, "team_changes") == 2
    assert [
        r["operator"]
        for r in rows(
            pool, "SELECT operator FROM team_operators WHERE team_id = :t", t=created.team_id
        )
    ] == ["from-bob"]


def test_a_save_from_an_older_version_is_409(store: TeamStore) -> None:
    created = store.create(team(), "alice")
    store.update(created.team_id, team(version=1), "alice")
    store.update(created.team_id, team(version=2), "alice")

    with pytest.raises(ApiError) as caught:
        store.update(created.team_id, team(version=2), "alice")

    assert caught.value.error == "version_changed"
    assert store.get(created.team_id) is not None
    assert store.get(created.team_id).version == 3  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "panels", ["null", '[{"panel_id":"p1","schema":"v1","sql":"SELECT 1"}]', "[]"]
)
def test_settings_kept_on_edit(store: TeamStore, pool: WebDatabasePool, panels: str) -> None:
    team_id = import_team(pool, panels=panels)

    updated = store.update(
        team_id,
        team("Icecream IT Imported Renamed", v1_operators=["new"], v2_operators=[], version=1),
        "alice",
    )

    (row,) = rows(pool, "SELECT * FROM teams WHERE team_id = :t", t=team_id)
    assert (row["panels"], row["weekly_enabled"], row["v1_rule_effort_days"]) == (
        panels,
        False,
        2.5,
    )
    assert row["created_at"] is None  # an imported team stays imported
    assert (row["display_name"], row["version"], row["updated_by"]) == (
        "Icecream IT Imported Renamed",
        2,
        "alice",
    )
    assert row["updated_at"] == utc_naive(NOW)
    assert (updated.v1_operators, updated.v2_operators) == (["new"], [])


def test_an_imported_team_reads_back(store: TeamStore, pool: WebDatabasePool) -> None:
    team_id = import_team(pool)

    read = store.get(team_id)

    assert read is not None
    assert (read.name, read.v1_operators, read.v2_operators, read.folders, read.version) == (
        "Icecream IT Imported",
        ["imported-v1"],
        ["Appchi - imported"],
        [],
        1,
    )


def test_rename_keeps_id(store: TeamStore, pool: WebDatabasePool) -> None:
    created = store.create(team("Icecream IT Old Name", v1_operators=["kafka-a"]), "alice")

    renamed = store.update(
        created.team_id, team("Icecream IT New Name", v1_operators=["kafka-a"], version=1), "alice"
    )
    # A later create of the old name does not take its id.
    again = store.create(team("Icecream IT Old Name"), "alice")

    assert renamed.team_id == created.team_id == "icecream-it-old-name"
    assert renamed.name == "Icecream IT New Name"
    assert again.team_id == "icecream-it-old-name-2"
    assert count(pool, "teams") == 2


def test_ids_that_would_clash_get_a_number(store: TeamStore) -> None:
    ids = [
        store.create(team(name), "alice").team_id
        for name in ("Icecream IT A&B", "Icecream IT A B", "Icecream IT a-b")
    ]

    assert ids == ["icecream-it-a-b", "icecream-it-a-b-2", "icecream-it-a-b-3"]


def test_change_recorded(store: TeamStore, pool: WebDatabasePool, clock: FakeClock) -> None:
    created = store.create(
        team(v1_operators=["kafka-a"], v2_operators=["Appchi - kafka"], folders=[f"{G}/folders/a"]),
        "alice",
    )
    clock.advance(60)
    store.update(
        created.team_id,
        team(
            "Icecream IT Checkout Renamed",
            v1_operators=["kafka-a", "kafka-b"],
            v2_operators=[],
            folders=[f"{G}/folders/a", f"{G}/dashboards/f/b/b"],
            version=1,
        ),
        "bob",
    )

    first, second = rows(
        pool,
        "SELECT changed_by, changed_at, [before] AS before_, after FROM team_changes "
        "WHERE team_id = :t ORDER BY id",
        t=created.team_id,
    )

    assert (first["changed_by"], first["changed_at"], first["before_"]) == (
        "alice",
        utc_naive(NOW),
        None,
    )
    assert json.loads(first["after"]) == {
        "name": "Icecream IT Checkout Platform",
        "v1_operators": ["kafka-a"],
        "v2_operators": ["Appchi - kafka"],
        "folders": [f"{G}/dashboards/f/a/"],
        "level": None,
        "links": [],
        "department": None,
        "group": None,
    }
    assert (second["changed_by"], second["changed_at"]) == ("bob", utc_naive(NOW + 60))
    assert second["before_"] == first["after"]
    assert json.loads(second["after"]) == {
        "name": "Icecream IT Checkout Renamed",
        "v1_operators": ["kafka-a", "kafka-b"],
        "v2_operators": [],
        "folders": [f"{G}/dashboards/f/a/", f"{G}/dashboards/f/b/"],
        "level": None,
        "links": [],
        "department": None,
        "group": None,
    }


def test_the_first_edit_of_an_imported_team_records_what_it_had(
    store: TeamStore, pool: WebDatabasePool
) -> None:
    team_id = import_team(pool)

    store.update(team_id, team("Icecream IT Imported", v1_operators=["x"], version=1), "alice")

    (change,) = rows(
        pool, "SELECT [before] AS before_ FROM team_changes WHERE team_id = :t", t=team_id
    )
    assert json.loads(change["before_"]) == {
        "name": "Icecream IT Imported",
        "v1_operators": ["imported-v1"],
        "v2_operators": ["Appchi - imported"],
        "folders": [],
        "level": None,
        "links": [],
        "department": None,
        "group": None,
    }


def test_folder_both_url_forms_one_folder(store: TeamStore, pool: WebDatabasePool) -> None:
    created = store.create(
        team(folders=[f"{G}/dashboards/f/ckt-api/checkout-api", f"{G}/folders/ckt-api"]), "alice"
    )

    assert created.folder_uids == ["ckt-api"]
    assert [f.url for f in created.folders] == [f"{G}/dashboards/f/ckt-api/"]
    (row,) = rows(pool, "SELECT url FROM team_folders WHERE team_id = :t", t=created.team_id)
    assert row["url"] == f"{G}/dashboards/f/ckt-api/"
    assert count(pool, "team_folders") == 1


def test_a_stored_url_is_never_answered(store: TeamStore, pool: WebDatabasePool) -> None:
    created = store.create(team(folders=[f"{G}/folders/ckt-api"]), "alice")
    with pool.connect() as db, db.transaction():  # a row some other writer left
        db.execute(
            "UPDATE team_folders SET url = :url WHERE team_id = :t",
            {"url": "https://evil.example/phish", "t": created.team_id},
        )

    read = store.get(created.team_id)

    assert read is not None
    assert [f.url for f in read.folders] == [f"{G}/dashboards/f/ckt-api/"]


def test_folders_replaced_in_the_order_given(store: TeamStore) -> None:
    created = store.create(team(folders=[f"{G}/folders/a", f"{G}/folders/b"]), "alice")

    updated = store.update(
        created.team_id, team(folders=[f"{G}/folders/c", f"{G}/folders/a"], version=1), "alice"
    )

    assert updated.folder_uids == ["c", "a"]
    assert store.get(created.team_id) == updated


def test_a_folder_is_not_unique_across_teams(store: TeamStore) -> None:
    one = store.create(team("Icecream IT One", folders=[f"{G}/folders/shared"]), "alice")
    two = store.create(team("Icecream IT Two", folders=[f"{G}/folders/shared"]), "alice")

    assert one.folder_uids == two.folder_uids == ["shared"]


def test_the_widest_values_are_stored(store: TeamStore) -> None:
    name = "Icecream IT " + "n" * 188
    operator = "o" * 256
    uid = "u" * 40

    created = store.create(
        team(name, v1_operators=[operator], folders=[f"{G}/folders/{uid}"]), "x" * 256
    )

    assert (len(created.name), created.v1_operators, created.folder_uids) == (
        200,
        [operator],
        [uid],
    )


def test_a_stale_version_is_told_before_a_taken_name(store: TeamStore) -> None:
    store.create(team("Icecream IT Checkout Platform"), "alice")
    other = store.create(team("Icecream IT Other"), "alice")
    store.update(other.team_id, team("Icecream IT Other", version=1), "bob")

    # Stale, and the name is taken too: the form has to be reloaded first.
    with pytest.raises(ApiError) as caught:
        store.update(other.team_id, team("Icecream IT Checkout Platform", version=1), "carol")

    assert (caught.value.status, caught.value.error) == (409, "version_changed")


def test_a_team_that_cannot_be_read_back_is_undone(
    store: TeamStore, pool: WebDatabasePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(icecream.teams, "_read", lambda *_args, **_kwargs: None)

    with pytest.raises(DatabaseUnavailableError):
        store.create(team("Icecream IT Unreadable", v1_operators=["x"]), "alice")

    monkeypatch.undo()
    assert [count(pool, t) for t in ("teams", "team_operators", "team_changes")] == [0, 0, 0]


def test_a_folder_url_of_another_host_is_refused_by_the_store(
    store: TeamStore, pool: WebDatabasePool
) -> None:
    for url in (
        "https://evil.example/folders/a",
        "http://grafana.test:3000/folders/a",
        # urlsplit reads the host grafana.test; a browser opens evil.example
        "http://evil.example\\@grafana.test/folders/a",
        "http://u@grafana.test/folders/a",
        "http://grafana.test/folders/../folders/a",
    ):
        with pytest.raises(ApiError) as caught:
            store.create(team(folders=[f"{G}/folders/ok", url]), "alice")
        assert (caught.value.status, list(caught.value.fields or {})) == (422, ["folders"])

    assert count(pool, "teams") == 0


def test_v2_users(store: TeamStore) -> None:
    store.create(
        team("Icecream IT Zed", v2_operators=["Appchi - kafka", "Appchi - kafka"]), "alice"
    )
    store.create(
        team("icecream IT alpha", v2_operators=["Appchi - kafka", "Appchi - redis"]), "alice"
    )
    store.create(team("Icecream IT Quiet", v1_operators=["Appchi - kafka"]), "alice")

    users = store.v2_users()

    # A v1 operator is not a policy; a team that lists a policy twice is named once.
    assert users["Appchi - kafka"] == ["icecream IT alpha", "Icecream IT Zed"]
    assert users["Appchi - redis"] == ["icecream IT alpha"]


def test_a_failed_write_leaves_nothing(
    store: TeamStore, pool: WebDatabasePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = store.create(team(v1_operators=["kept"]), "alice")

    def fail(*_args: Any) -> None:
        raise RuntimeError("the change record failed")

    monkeypatch.setattr(icecream.teams, "_record_change", fail)
    with pytest.raises(DatabaseUnavailableError):
        store.update(
            created.team_id, team("Icecream IT Renamed", v1_operators=["lost"], version=1), "bob"
        )
    with pytest.raises(DatabaseUnavailableError):
        store.create(team("Icecream IT Never"), "bob")

    monkeypatch.undo()
    assert store.get(created.team_id) == created
    assert (count(pool, "teams"), count(pool, "team_operators"), count(pool, "team_changes")) == (
        1,
        1,
        1,
    )


def test_the_database_down_is_503(sql_settings: Settings, clock: FakeClock) -> None:
    down = open_pool(replace(sql_settings, sql_database="icecream_it_does_not_exist"))
    store = TeamStore(down, GRAFANA, clock)
    try:
        for call in (
            store.list,
            store.v2_users,
            lambda: store.get("x"),
            lambda: store.create(team(), "a"),
        ):
            with pytest.raises(DatabaseUnavailableError):
                call()
    finally:
        down.dispose()


def test_concurrent_creates_of_one_name_make_one_team(
    pool: WebDatabasePool, clock: FakeClock
) -> None:
    def create(_: int) -> str:
        try:
            return (
                TeamStore(pool, GRAFANA, clock).create(team("Icecream IT Racing"), "alice").team_id
            )
        except ApiError as refusal:
            return refusal.error

    with ThreadPoolExecutor(4) as threads:
        answers = list(threads.map(create, range(4)))

    assert sorted(answers) == ["icecream-it-racing", "name_taken", "name_taken", "name_taken"]
    assert count(pool, "teams") == 1


def test_concurrent_creates_with_one_id_take_different_ones(
    pool: WebDatabasePool, clock: FakeClock
) -> None:
    names = ["Icecream IT R&D", "Icecream IT R D", "Icecream IT r-d", "Icecream IT R/D"]

    with ThreadPoolExecutor(4) as threads:
        ids = list(
            threads.map(
                lambda n: TeamStore(pool, GRAFANA, clock).create(team(n), "alice").team_id, names
            )
        )

    assert sorted(ids) == [
        "icecream-it-r-d",
        "icecream-it-r-d-2",
        "icecream-it-r-d-3",
        "icecream-it-r-d-4",
    ]


def test_concurrent_saves_of_one_version_one_wins(pool: WebDatabasePool, clock: FakeClock) -> None:
    created = TeamStore(pool, GRAFANA, clock).create(team(), "alice")

    def save(n: int) -> str:
        try:
            body = team(v1_operators=[f"op-{n}"], version=1)
            return (
                TeamStore(pool, GRAFANA, clock).update(created.team_id, body, f"user-{n}").team_id
            )
        except ApiError as refusal:
            return refusal.error

    with ThreadPoolExecutor(4) as threads:
        answers = list(threads.map(save, range(4)))

    assert sorted(answers) == [
        created.team_id,
        "version_changed",
        "version_changed",
        "version_changed",
    ]
    assert count(pool, "team_changes") == 2
    assert count(pool, "team_operators") == 1


# Level and links (the LVL2 / LVL3 design).

OPS, DOPS, STRM = "Icecream IT Ops", "Icecream IT Dops", "Icecream IT Streaming"


def link(record: Any, *applications: str) -> dict[str, Any]:
    return {"team_id": record.team_id, "applications": list(applications)}


def l2_team(store: TeamStore, name: str = OPS) -> Any:
    return store.create(team(name, level="L2"), "admin")


def l3_team(store: TeamStore, *links: dict[str, Any], name: str = STRM) -> Any:
    return store.create(team(name, level="L3", links=list(links)), "admin")


def shape(links: list[Any]) -> list[tuple[str, str, str, list[str]]]:
    return [(item.team_id, item.name, item.level, item.applications) for item in links]


def test_a_team_has_no_level_and_no_links_until_set(store: TeamStore) -> None:
    created = store.create(team(), "alice")

    assert (created.level, created.links) == (None, [])
    (summary,) = [s for s in store.list() if s.team_id == created.team_id]
    assert (summary.level, summary.links) == (None, [])


def test_links_are_read_from_both_ends(store: TeamStore) -> None:
    ops, dops = l2_team(store), l2_team(store, DOPS)

    strm = l3_team(store, link(ops, "Kafka", " S3 "), link(dops, "Flink"))

    assert strm.level == "L3"
    # By name, ignoring case; applications trimmed, in the order typed.
    assert shape(strm.links) == [
        (dops.team_id, DOPS, "L2", ["Flink"]),
        (ops.team_id, OPS, "L2", ["Kafka", "S3"]),
    ]
    assert store.get(strm.team_id) == strm
    assert shape(store.get(ops.team_id).links) == [(strm.team_id, STRM, "L3", ["Kafka", "S3"])]  # type: ignore[union-attr]
    assert store.get(ops.team_id).level == "L2"  # type: ignore[union-attr]
    by_id = {s.team_id: s for s in store.list()}
    assert by_id[strm.team_id].level == "L3"
    assert shape(by_id[strm.team_id].links) == shape(strm.links)
    assert shape(by_id[dops.team_id].links) == [(strm.team_id, STRM, "L3", ["Flink"])]


def test_the_linked_teams_with_their_applications(store: TeamStore) -> None:
    ops, dops = l2_team(store), l2_team(store, DOPS)
    strm = l3_team(store, link(ops, "Kafka"), link(dops, "Flink", "S3"))

    served_by = store.linked_l2(strm.team_id)
    serves = store.linked_l3(ops.team_id)

    assert [(x.team.team_id, x.applications) for x in served_by] == [
        (dops.team_id, ("Flink", "S3")),
        (ops.team_id, ("Kafka",)),
    ]
    assert [(x.team.team_id, x.applications) for x in serves] == [(strm.team_id, ("Kafka",))]
    # Each side asks only for its own kind; an unlinked or unknown team has none.
    assert store.linked_l3(strm.team_id) == store.linked_l2(ops.team_id) == []
    assert store.linked_l2(f"{ID_PREFIX}nobody") == []


def test_a_linked_team_is_the_whole_team(store: TeamStore) -> None:
    ops = store.create(
        team(
            OPS,
            level="L2",
            v1_operators=["kafka-a"],
            v2_operators=["Appchi - kafka", "Appchi - s3"],
            folders=[f"{G}/folders/ckt-api", f"{G}/folders/ckt-db"],
        ),
        "admin",
    )
    dops = store.create(team(DOPS, level="L2", v1_operators=["flink-a"]), "admin")
    strm = l3_team(store, link(ops, "Kafka"), link(dops, "Flink"))
    other = l3_team(store, link(ops, "S3"), name="Icecream IT Other L3")

    served_by = store.linked_l2(strm.team_id)
    serves = store.linked_l3(ops.team_id)

    # As `get` reads it: operators, folders in order, level and the links it has itself.
    assert [x.team for x in served_by] == [store.get(dops.team_id), store.get(ops.team_id)]
    assert [x.team for x in serves] == [store.get(other.team_id), store.get(strm.team_id)]
    assert served_by[1].team.folder_uids == ["ckt-api", "ckt-db"]
    assert served_by[1].team.v2_operators == ["Appchi - kafka", "Appchi - s3"]
    assert [link.team_id for link in serves[1].team.links] == [dops.team_id, ops.team_id]


def test_linked_teams_cost_the_same_queries_for_one_link_or_many(
    store: TeamStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ops = l2_team(store)
    few = l3_team(store, link(ops), name="Icecream IT Few")
    others = [l2_team(store, f"Icecream IT Serving {n}") for n in range(5)]
    many = l3_team(
        store,
        link(ops, "a-0"),
        *(link(other, f"a-{n}") for n, other in enumerate(others, 1)),
        name="Icecream IT Many",
    )
    asked: list[str] = []
    real = Database.query

    def counted(self: Database, sql: str, params: dict[str, Any] | None = None) -> Any:
        asked.append(sql)
        return real(self, sql, params)

    monkeypatch.setattr(Database, "query", counted)

    def queries(call: Callable[[], Any]) -> int:
        asked.clear()
        assert call()
        return len(asked)

    # An L3 team with 1 or 6 LVL2 teams; an L2 team serving 2 or 1 LVL3 teams.
    assert queries(lambda: store.linked_l2(few.team_id)) == queries(
        lambda: store.linked_l2(many.team_id)
    )
    assert queries(lambda: store.linked_l3(others[0].team_id)) == queries(
        lambda: store.linked_l3(ops.team_id)
    )
    assert queries(lambda: store.linked_l2(many.team_id)) <= 8


def test_a_link_with_no_applications_serves_every_application(store: TeamStore) -> None:
    ops = l2_team(store)

    strm = l3_team(store, link(ops))

    assert shape(strm.links) == [(ops.team_id, OPS, "L2", [])]
    assert store.linked_l2(strm.team_id)[0].applications == ()


def test_update_without_level_or_links_keeps_them(store: TeamStore) -> None:  # Review focus 1
    ops = l2_team(store)
    strm = l3_team(store, link(ops, "kafka"))

    kept = store.update(strm.team_id, team(STRM, v1_operators=["x"], version=1), "alice")
    again = store.update(strm.team_id, team(STRM, level="L3", version=2), "alice")

    assert (kept.level, [item.team_id for item in kept.links]) == ("L3", [ops.team_id])
    assert again.links == kept.links
    assert store.get(ops.team_id).links[0].applications == ["kafka"]  # type: ignore[union-attr]


def test_update_replaces_the_links(store: TeamStore, pool: WebDatabasePool) -> None:
    ops, dops = l2_team(store), l2_team(store, DOPS)
    strm = l3_team(store, link(ops, "Kafka", "Flink"))

    updated = store.update(
        strm.team_id, team(STRM, level="L3", links=[link(dops, " S3 ", "Kafka")], version=1), "bob"
    )

    assert shape(updated.links) == [(dops.team_id, DOPS, "L2", ["S3", "Kafka"])]
    assert store.get(ops.team_id).links == []  # type: ignore[union-attr]
    stored = rows(
        pool,
        "SELECT l2_team_id, position, application, name_key FROM team_link_applications "
        "WHERE l3_team_id = :t ORDER BY position",
        t=strm.team_id,
    )
    assert [(r["l2_team_id"], r["position"], r["application"], r["name_key"]) for r in stored] == [
        (dops.team_id, 0, "S3", "s3"),
        (dops.team_id, 1, "Kafka", "kafka"),
    ]


def test_an_empty_list_removes_every_link(store: TeamStore) -> None:
    ops = l2_team(store)
    strm = l3_team(store, link(ops, "kafka"))

    updated = store.update(strm.team_id, team(STRM, links=[], version=1), "bob")

    assert (updated.level, updated.links) == ("L3", [])
    assert store.get(ops.team_id).links == []  # type: ignore[union-attr]


def test_leaving_l2_removes_the_links_to_it(store: TeamStore, pool: WebDatabasePool) -> None:
    ops, dops = l2_team(store), l2_team(store, DOPS)
    strm = l3_team(store, link(ops, "kafka"), link(dops, "flink"))

    left = store.update(ops.team_id, team(OPS, level=None, version=1), "admin")

    assert (left.level, left.links) == (None, [])
    assert shape(store.get(strm.team_id).links) == [(dops.team_id, DOPS, "L2", ["flink"])]  # type: ignore[union-attr]
    # The application rows went with the link: the name is free for another team of this LVL3.
    moved = store.update(
        strm.team_id, team(STRM, links=[link(dops, "flink", "kafka")], version=2), "admin"
    )
    assert moved.links[0].applications == ["flink", "kafka"]


def test_becoming_l3_from_l2_removes_the_links_to_it(store: TeamStore) -> None:
    ops = l2_team(store)
    strm = l3_team(store, link(ops, "kafka"))

    store.update(ops.team_id, team(OPS, level="L3", version=1), "admin")

    assert store.get(strm.team_id).links == []  # type: ignore[union-attr]
    assert store.get(ops.team_id).links == []  # type: ignore[union-attr]


def test_leaving_l3_removes_its_links(store: TeamStore) -> None:
    ops = l2_team(store)
    strm = l3_team(store, link(ops, "kafka"))

    left = store.update(strm.team_id, team(STRM, level="L2", version=1), "admin")

    assert (left.level, left.links) == ("L2", [])
    assert store.get(ops.team_id).links == []  # type: ignore[union-attr]


def test_level_null_clears_the_level_and_absent_keeps_it(store: TeamStore) -> None:
    ops = l2_team(store)

    kept = store.update(ops.team_id, team(OPS, version=1), "a")
    cleared = store.update(ops.team_id, team(OPS, level=None, version=2), "a")

    assert (kept.level, cleared.level) == ("L2", None)


@pytest.mark.parametrize(
    "bad", ["a team with no level", "an LVL3 team", "itself", "an unknown team"]
)
def test_a_link_the_rules_refuse_saves_nothing(
    store: TeamStore, pool: WebDatabasePool, bad: str
) -> None:
    ops = l2_team(store)
    strm = l3_team(store, link(ops, "kafka"))
    target = {
        "a team with no level": store.create(team("Icecream IT Plain"), "a").team_id,
        "an LVL3 team": l3_team(store, name="Icecream IT Other L3").team_id,
        "itself": strm.team_id,
        "an unknown team": f"{ID_PREFIX}nobody",
    }[bad]
    recorded = count(pool, "team_changes")

    with pytest.raises(ApiError) as caught:
        store.update(strm.team_id, team(STRM, links=[{"team_id": target}], version=1), "bob")

    assert (caught.value.status, list(caught.value.fields or {})) == (422, ["links"])
    assert store.get(strm.team_id) == strm  # the version too
    assert count(pool, "team_changes") == recorded


def test_two_links_need_applications_and_an_application_goes_to_one(store: TeamStore) -> None:
    ops, dops = l2_team(store), l2_team(store, DOPS)
    strm = l3_team(store)

    with pytest.raises(ApiError) as bare:
        store.update(
            strm.team_id, team(STRM, links=[link(ops), link(dops, "flink")], version=1), "a"
        )
    with pytest.raises(ApiError) as twice:
        store.update(
            strm.team_id,
            team(STRM, links=[link(ops, "kafka"), link(dops, "Flink", " KAFKA")], version=1),
            "a",
        )

    assert (bare.value.fields or {})["links"].startswith("With more than one LVL2 team")
    assert (twice.value.fields or {})["links"].startswith("KAFKA is listed for two LVL2 teams")
    assert store.get(strm.team_id).links == []  # type: ignore[union-attr]


def test_links_only_with_an_l3_level(store: TeamStore) -> None:
    ops = l2_team(store)
    plain = store.create(team("Icecream IT Plain"), "a")

    with pytest.raises(ApiError) as caught:
        store.update(plain.team_id, team("Icecream IT Plain", links=[link(ops)], version=1), "a")
    with pytest.raises(ApiError) as created:
        store.create(team("Icecream IT Created", links=[link(ops)]), "a")

    assert caught.value.status == created.value.status == 422
    assert store.get(plain.team_id).links == []  # type: ignore[union-attr]


def test_an_application_may_go_to_two_lvl3_teams(store: TeamStore) -> None:
    ops = l2_team(store)

    one = l3_team(store, link(ops, "kafka"), name="Icecream IT One")
    two = l3_team(store, link(ops, "kafka"), name="Icecream IT Two")

    assert one.links[0].applications == two.links[0].applications == ["kafka"]
    assert [x.team.team_id for x in store.linked_l3(ops.team_id)] == [one.team_id, two.team_id]


def test_a_new_team_with_a_bad_link_is_not_created(store: TeamStore, pool: WebDatabasePool) -> None:
    with pytest.raises(ApiError):
        store.create(team(level="L3", links=[{"team_id": f"{ID_PREFIX}nobody"}]), "a")

    assert (count(pool, "teams"), count(pool, "team_changes")) == (0, 0)


def changes_of(pool: WebDatabasePool, team_id: str) -> list[tuple[Any, Any]]:
    """What `team_changes` kept of a team: (before, after), oldest first."""
    found = rows(
        pool,
        "SELECT [before] AS before_, after FROM team_changes WHERE team_id = :t ORDER BY id",
        t=team_id,
    )
    return [
        (json.loads(r["before_"]) if r["before_"] else None, json.loads(r["after"])) for r in found
    ]


def test_team_changes_records_level_and_links(store: TeamStore, pool: WebDatabasePool) -> None:
    ops = l2_team(store)
    strm = l3_team(store)

    store.update(
        strm.team_id, team(STRM, level="L3", links=[link(ops, "Kafka", "S3")], version=1), "bob"
    )
    store.update(ops.team_id, team(OPS, level=None, version=1), "carol")

    created, edited, released = changes_of(pool, strm.team_id)
    assert (created[1]["level"], created[1]["links"]) == ("L3", [])
    assert edited[0] == created[1]
    assert edited[1]["links"] == [{"team_id": ops.team_id, "applications": ["Kafka", "S3"]}]
    assert edited[1] != edited[0]
    # The LVL3 team's own record shows the link the LVL2 team took with it.
    assert released[0] == edited[1]
    assert (released[1]["level"], released[1]["links"]) == ("L3", [])
    # The L2 team's own change shows what leaving L2 took with it.
    ops_created, ops_left = changes_of(pool, ops.team_id)
    assert (ops_created[1]["level"], ops_created[1]["links"]) == ("L2", [])
    assert ops_left[0]["level"] == "L2"
    assert [x["team_id"] for x in ops_left[0]["links"]] == [strm.team_id]
    assert (ops_left[1]["level"], ops_left[1]["links"]) == (None, [])


def versions(store: TeamStore, *teams: Any) -> list[int]:
    return [store.get(t.team_id).version for t in teams]  # type: ignore[union-attr]


def test_leaving_l2_moves_every_affected_lvl3_team_and_records_it(
    store: TeamStore, pool: WebDatabasePool, clock: FakeClock
) -> None:
    ops, dops = l2_team(store), l2_team(store, DOPS)
    both = l3_team(store, link(ops, "kafka"), link(dops, "flink"), name="Icecream IT Both")
    only_ops = l3_team(store, link(ops), name="Icecream IT Only Ops")
    only_dops = l3_team(store, link(dops), name="Icecream IT Only Dops")
    clock.advance(60)

    store.update(ops.team_id, team(OPS, level=None, version=1), "carol")

    # Each LVL3 team that had a link to it is one version on, saved by the person who made the
    # change; the one that had none is as it was.
    assert versions(store, both, only_ops, only_dops) == [2, 2, 1]
    for moved in (both, only_ops):
        (row,) = rows(
            pool,
            "SELECT updated_by, updated_at FROM teams WHERE team_id = :t",
            t=moved.team_id,
        )
        assert (row["updated_by"], row["updated_at"]) == ("carol", utc_naive(NOW + 60))
        (change,) = rows(
            pool,
            "SELECT TOP 1 changed_by, changed_at FROM team_changes WHERE team_id = :t "
            "ORDER BY id DESC",
            t=moved.team_id,
        )
        assert (change["changed_by"], change["changed_at"]) == ("carol", utc_naive(NOW + 60))
        before, after = changes_of(pool, moved.team_id)[-1]
        assert ops.team_id in [x["team_id"] for x in before["links"]]
        assert ops.team_id not in [x["team_id"] for x in after["links"]]
        # Only the links differ.
        assert {k: v for k, v in before.items() if k != "links"} == {
            k: v for k, v in after.items() if k != "links"
        }
    assert [x["team_id"] for x in changes_of(pool, both.team_id)[-1][1]["links"]] == [dops.team_id]
    assert len(changes_of(pool, only_dops.team_id)) == 1


def test_a_link_written_while_the_lvl2_team_leaves_is_swept(
    store: TeamStore, pool: WebDatabasePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An LVL3 save that read ops as L2 before ops's UPDATE commits its link after the release
    read none: here the link is written between the release and the UPDATE. None outlives it."""
    ops = l2_team(store)
    strm = l3_team(store)
    release = icecream.teams._release_l3_teams
    calls: list[str] = []

    def racing(db: Database, l2_team_id: str, *args: Any) -> None:
        release(db, l2_team_id, *args)
        if not calls:
            db.execute(
                "INSERT INTO team_links (l3_team_id, l2_team_id) VALUES (:l3, :l2)",
                {"l3": strm.team_id, "l2": l2_team_id},
            )
        calls.append(l2_team_id)

    monkeypatch.setattr(icecream.teams, "_release_l3_teams", racing)

    store.update(ops.team_id, team(OPS, level=None, version=1), "carol")

    assert (
        rows(pool, "SELECT l3_team_id FROM team_links WHERE l2_team_id = :t", t=ops.team_id) == []
    )
    assert store.get(strm.team_id).links == []  # type: ignore[union-attr]
    # Released like any other: one version on, recorded as carol's change.
    assert versions(store, strm) == [2]
    before, after = changes_of(pool, strm.team_id)[-1]
    assert ([x["team_id"] for x in before["links"]], after["links"]) == ([ops.team_id], [])


def test_becoming_l3_moves_the_lvl3_teams_that_had_a_link_to_it_too(store: TeamStore) -> None:
    ops = l2_team(store)
    strm = l3_team(store, link(ops))

    store.update(ops.team_id, team(OPS, level="L3", version=1), "admin")

    assert versions(store, strm) == [2]


def test_a_save_that_keeps_the_level_moves_no_other_team(store: TeamStore) -> None:
    ops = l2_team(store)
    strm = l3_team(store, link(ops))

    store.update(ops.team_id, team(OPS, v1_operators=["kafka-a"], version=1), "admin")

    assert versions(store, strm) == [1]


def test_a_refused_save_of_the_lvl2_team_moves_nothing(
    store: TeamStore, pool: WebDatabasePool
) -> None:
    ops = l2_team(store)
    strm = l3_team(store, link(ops))
    other = store.create(team("Icecream IT Plain"), "a")

    with pytest.raises(ApiError):  # leaves L2, and links to a team that has no level
        store.update(
            ops.team_id,
            team(OPS, level="L3", links=[{"team_id": other.team_id}], version=1),
            "admin",
        )

    assert store.get(strm.team_id) == strm
    assert store.get(ops.team_id).level == "L2"  # type: ignore[union-attr]
    assert len(changes_of(pool, strm.team_id)) == 1


# The routes, on the same database.


@pytest.fixture
def ruler(mock: respx.MockRouter) -> respx.Route:
    """Grafana's folders, by title (not `unlisted`), and their rules; the ruler's route."""
    titles = {"ckt-api": "Checkout API", "ckt-db": "Checkout DB", "ckt-new": "Checkout New"}
    route, _ = mock_ruler(mock, [grafana_rule("r1", "Rule one", folder="ckt-api")], titles)
    return route


@pytest.fixture
def sign_in(
    sql_settings: Settings, mock: respx.MockRouter, pool: WebDatabasePool, ruler: respx.Route
) -> Iterator[Callable[[str], TestClient]]:
    """The app on the database; calling it signs `alice` in with the org role given."""
    # The real time: the test client judges the session cookie's expiry by it.
    now = FakeClock()
    app = create_app(sql_settings, clock=now, sessions=MemorySessionStore(sql_settings, now))
    with TestClient(app) as test_client:

        def sign(role: str) -> TestClient:
            mock_login(mock, role=role)
            assert login(test_client).status_code == 200
            return test_client

        yield sign


@pytest.fixture
def client(sign_in: Callable[[str], TestClient]) -> TestClient:
    return sign_in("Admin")  # an org Admin may View every folder


def body(name: str = "Icecream IT Checkout Platform", **fields: Any) -> dict[str, Any]:
    return {"name": name, "v1_operators": [], "v2_operators": [], "folders": [], **fields}


def test_routes_create_get_update(client: TestClient, pool: WebDatabasePool) -> None:
    created = client.post(
        "/api/teams",
        json=body(
            v1_operators=["Kafka-A"],
            v2_operators=["Appchi - kafka"],
            folders=[f"{G}/dashboards/f/ckt-api/checkout-api", f"{G}/folders/unlisted"],
        ),
    )

    assert created.status_code == 200
    expected = {
        "team_id": "icecream-it-checkout-platform",
        "name": "Icecream IT Checkout Platform",
        "v1_operators": ["Kafka-A"],
        "v2_operators": ["Appchi - kafka"],
        # A title from Grafana's folders; a folder it doesn't list shows its UID.
        "folders": [
            {
                "uid": "ckt-api",
                "title": "Checkout API",
                "url": f"{G}/dashboards/f/ckt-api/",
            },
            {"uid": "unlisted", "title": "unlisted", "url": f"{G}/dashboards/f/unlisted/"},
        ],
        "version": 1,
        "level": None,
        "links": [],
        "department": None,
        "group": None,
    }
    assert created.json() == expected
    assert client.get("/api/teams/icecream-it-checkout-platform").json() == expected

    saved = client.put(
        "/api/teams/icecream-it-checkout-platform",
        json=body("Icecream IT Renamed", v1_operators=["Kafka-B"], version=1),
    )

    assert saved.status_code == 200
    assert (saved.json()["team_id"], saved.json()["name"], saved.json()["version"]) == (
        "icecream-it-checkout-platform",
        "Icecream IT Renamed",
        2,
    )
    (change,) = rows(
        pool,
        "SELECT changed_by FROM team_changes WHERE team_id = :t AND [before] IS NULL",
        t="icecream-it-checkout-platform",
    )
    assert change["changed_by"] == "alice"  # the session's login


def test_routes_list_is_alphabetical_ignoring_case(client: TestClient) -> None:
    for name in ("Icecream IT zeta", "icecream IT beta", "Icecream IT Alpha"):
        assert client.post("/api/teams", json=body(name)).status_code == 200

    names = [
        t["name"] for t in client.get("/api/teams").json() if t["team_id"].startswith(ID_PREFIX)
    ]

    assert names == ["Icecream IT Alpha", "icecream IT beta", "Icecream IT zeta"]


def test_routes_errors(client: TestClient, pool: WebDatabasePool) -> None:
    client.post("/api/teams", json=body())

    taken = client.post("/api/teams", json=body(" ICECREAM IT checkout platform "))
    unknown = client.get(f"/api/teams/{ID_PREFIX}nobody")
    unknown_put = client.put(f"/api/teams/{ID_PREFIX}nobody", json=body(version=1))
    stale = client.put("/api/teams/icecream-it-checkout-platform", json=body(version=7))

    assert (taken.status_code, taken.json()) == (
        409,
        {"error": "name_taken", "message": NAME_TAKEN},
    )
    assert (unknown.status_code, unknown.json()["error"]) == (404, "not_found")
    assert (unknown_put.status_code, unknown_put.json()["error"]) == (404, "not_found")
    assert (stale.status_code, stale.json()) == (
        409,
        {"error": "version_changed", "message": VERSION_CHANGED},
    )
    assert count(pool, "teams") == 1


def test_routes_422_writes_nothing(client: TestClient, pool: WebDatabasePool) -> None:
    response = client.post(
        "/api/teams", json=body(v2_operators=["Appchi - ok", " "], folders=["ckt-api"])
    )

    assert response.status_code == 422
    assert set(response.json()["fields"]) == {"v2_operators", "folders"}
    assert (count(pool, "teams"), count(pool, "team_operators"), count(pool, "team_changes")) == (
        0,
        0,
        0,
    )


def test_routes_folder_titles_when_grafana_is_down(client: TestClient, ruler: respx.Route) -> None:
    ruler.mock(side_effect=None, return_value=httpx.Response(502))
    client.post("/api/teams", json=body(folders=[f"{G}/folders/ckt-api"]))

    read = client.get("/api/teams/icecream-it-checkout-platform")

    assert read.status_code == 200
    assert read.json()["folders"][0]["title"] == "ckt-api"


def test_policies_used_by(client: TestClient, mock: respx.MockRouter) -> None:
    client.post(
        "/api/teams",
        json=body("Icecream IT Zed", v2_operators=["Appchi - kafka", "Appchi - kafka"]),
    )
    client.post(
        "/api/teams",
        json=body("icecream IT alpha", v2_operators=["Appchi - kafka", "Appchi - redis"]),
    )
    client.post("/api/teams", json=body("Icecream IT Quiet", v1_operators=["Appchi - redis"]))
    mock.get(f"{COMPLIANCE}/api/v1/notification-policies").mock(
        return_value=httpx.Response(
            200, json={"policies": ["Appchi - kafka", "Appchi - redis", "Appchi - unused"]}
        )
    )

    response = client.get("/api/policies")

    # Whatever else the database holds, the teams of this test are the ones named so.
    by_name = {
        p["name"]: [n for n in p["used_by"] if n.casefold().startswith("icecream it ")]
        for p in response.json()
    }
    assert by_name["Appchi - kafka"] == ["icecream IT alpha", "Icecream IT Zed"]
    assert by_name["Appchi - redis"] == ["icecream IT alpha"]
    assert by_name["Appchi - unused"] == []


def test_routes_show_a_title_only_for_a_folder_the_caller_may_view(
    sign_in: Callable[[str], TestClient], mock: respx.MockRouter, store: TeamStore
) -> None:
    created = store.create(team(folders=[f"{G}/folders/ckt-api", f"{G}/folders/ckt-db"]), "alice")
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], "ckt-api")
    mock_permissions(mock, [], "ckt-db")
    viewer = sign_in("Viewer")

    read = viewer.get(f"/api/teams/{created.team_id}")

    assert read.status_code == 200
    assert {f["uid"]: f["title"] for f in read.json()["folders"]} == {
        "ckt-api": "Checkout API",
        "ckt-db": "ckt-db",
    }


def test_routes_refuse_a_new_folder_the_caller_cannot_view_and_save_nothing(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    store: TeamStore,
    pool: WebDatabasePool,
) -> None:
    created = store.create(team(v1_operators=["kept"], folders=[f"{G}/folders/ckt-db"]), "alice")
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], "ckt-api")
    mock_permissions(mock, [], "ckt-db")  # on the team already, not viewable by this caller
    mock_permissions(mock, [], "ckt-new")
    viewer = sign_in("Viewer")
    path = f"/api/teams/{created.team_id}"

    refused = viewer.put(
        path, json=body(folders=[f"{G}/folders/ckt-db", f"{G}/folders/ckt-new"], version=1)
    )
    refused_create = viewer.post(
        "/api/teams", json=body("Icecream IT Second", folders=[f"{G}/folders/ckt-new"])
    )
    saved = viewer.put(
        path,
        json=body(
            v1_operators=["changed"],
            folders=[f"{G}/folders/ckt-db", f"{G}/folders/ckt-api"],
            version=1,
        ),
    )

    for answer in (refused, refused_create):
        assert answer.status_code == 422
        assert answer.json()["fields"] == {"folders": NO_FOLDER_ACCESS}
    assert saved.status_code == 200
    assert saved.json()["version"] == 2  # the refused saves did not move it
    assert {f["uid"]: f["title"] for f in saved.json()["folders"]} == {
        "ckt-db": "ckt-db",
        "ckt-api": "Checkout API",
    }
    assert count(pool, "teams") == 1
    assert count(pool, "team_changes") == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/dashboards/f/ckt-api/x",
        # urlsplit reads the host grafana.test; a browser opens evil.example
        "http://evil.example\\@grafana.test/folders/ckt-api",
    ],
)
def test_routes_refuse_a_folder_url_of_another_host(
    client: TestClient, pool: WebDatabasePool, url: str
) -> None:
    created = client.post("/api/teams", json=body(folders=[url]))

    assert created.status_code == 422
    assert list(created.json()["fields"]) == ["folders"]
    assert count(pool, "teams") == 0


# Level and links over the routes: only an org Admin may change them.


@pytest.fixture
def linked(store: TeamStore) -> tuple[Any, Any]:
    """An LVL2 team and the LVL3 team it serves for Kafka."""
    ops = l2_team(store)
    return ops, l3_team(store, link(ops, "kafka"))


def test_a_non_admin_cannot_change_the_level_or_the_links(
    sign_in: Callable[[str], TestClient], store: TeamStore, linked: tuple[Any, Any]
) -> None:
    ops, strm = linked
    editor = sign_in("Editor")
    path = f"/api/teams/{strm.team_id}"

    for change in (
        {"level": "L2"},
        {"level": None},
        {"links": []},
        {"links": [{"team_id": ops.team_id, "applications": ["flink"]}]},
    ):
        answer = editor.put(path, json=body(STRM, version=1, **change))
        assert (answer.status_code, answer.json()) == (
            403,
            {"error": "admin_only", "message": ADMIN_ONLY},
        )
    assert ADMIN_ONLY == "Only admins can change the level and the LVL2 teams."
    assert store.get(strm.team_id) == strm  # nothing saved, not even the version


def test_a_non_admin_cannot_create_a_team_with_a_level_or_links(
    sign_in: Callable[[str], TestClient], store: TeamStore, linked: tuple[Any, Any]
) -> None:
    ops, _ = linked
    editor = sign_in("Editor")

    with_level = editor.post("/api/teams", json=body("Icecream IT New", level="L2"))
    with_links = editor.post(
        "/api/teams", json=body("Icecream IT New", links=[{"team_id": ops.team_id}])
    )
    plain = editor.post("/api/teams", json=body("Icecream IT New", level=None, links=[]))

    assert [r.status_code for r in (with_level, with_links, plain)] == [403, 403, 200]
    assert with_level.json()["error"] == "admin_only"
    assert (plain.json()["level"], plain.json()["links"]) == (None, [])


def test_a_non_admin_can_still_save_the_other_fields(
    sign_in: Callable[[str], TestClient], store: TeamStore, linked: tuple[Any, Any]
) -> None:
    ops, strm = linked
    editor = sign_in("Editor")
    path = f"/api/teams/{strm.team_id}"

    without = editor.put(path, json=body(STRM, v1_operators=["kafka-a"], version=1))
    sent_back = editor.put(
        path,
        json=body(
            STRM,
            v1_operators=["kafka-b"],
            level="L3",
            links=[{"team_id": ops.team_id, "applications": [" kafka "]}],
            version=2,
        ),
    )

    assert (without.status_code, sent_back.status_code) == (200, 200)
    saved = store.get(strm.team_id)
    assert saved is not None
    assert (saved.version, saved.v1_operators, saved.level) == (3, ["kafka-b"], "L3")
    assert shape(saved.links) == [(ops.team_id, OPS, "L2", ["kafka"])]


def test_a_stale_form_is_told_to_reload_before_anything_about_admins(
    sign_in: Callable[[str], TestClient], store: TeamStore, linked: tuple[Any, Any]
) -> None:
    _, strm = linked
    editor = sign_in("Editor")

    stale = editor.put(f"/api/teams/{strm.team_id}", json=body(STRM, level="L2", version=7))

    assert (stale.status_code, stale.json()["error"]) == (409, "version_changed")


def test_an_admin_changes_the_level_and_the_links(
    client: TestClient, store: TeamStore, linked: tuple[Any, Any]
) -> None:
    ops, strm = linked
    dops = l2_team(store, DOPS)
    path = f"/api/teams/{strm.team_id}"

    saved = client.put(
        path,
        json=body(
            STRM,
            level="L3",
            links=[
                {"team_id": ops.team_id, "applications": ["kafka"]},
                {"team_id": dops.team_id, "applications": ["flink"]},
            ],
            version=1,
        ),
    )

    assert saved.status_code == 200
    assert saved.json()["level"] == "L3"
    assert saved.json()["links"] == [
        {"team_id": dops.team_id, "name": DOPS, "level": "L2", "applications": ["flink"]},
        {"team_id": ops.team_id, "name": OPS, "level": "L2", "applications": ["kafka"]},
    ]
    assert client.get(path).json() == saved.json()
    listed = {t["team_id"]: t for t in client.get("/api/teams").json()}
    assert listed[strm.team_id]["links"] == saved.json()["links"]
    assert listed[ops.team_id]["level"] == "L2"
    assert listed[ops.team_id]["links"] == [
        {"team_id": strm.team_id, "name": STRM, "level": "L3", "applications": ["kafka"]}
    ]


def test_an_admin_creates_a_team_with_a_level_and_links(
    client: TestClient, store: TeamStore, linked: tuple[Any, Any]
) -> None:
    ops, _ = linked

    created = client.post(
        "/api/teams",
        json=body("Icecream IT Created", level="L3", links=[{"team_id": ops.team_id}]),
    )

    assert created.status_code == 200
    assert created.json()["level"] == "L3"
    assert [(x["team_id"], x["applications"]) for x in created.json()["links"]] == [
        (ops.team_id, [])
    ]


def test_the_links_the_rules_refuse_are_a_422_under_links(
    client: TestClient, store: TeamStore, linked: tuple[Any, Any], pool: WebDatabasePool
) -> None:
    ops, strm = linked
    dops = l2_team(store, DOPS)
    path = f"/api/teams/{strm.team_id}"
    recorded = count(pool, "team_changes")

    refused = client.put(
        path,
        json=body(
            STRM,
            links=[{"team_id": ops.team_id}, {"team_id": dops.team_id, "applications": ["a"]}],
            version=1,
        ),
    )
    too_long = client.put(
        path,
        json=body(STRM, links=[{"team_id": ops.team_id, "applications": ["k" * 201]}], version=1),
    )

    for answer in (refused, too_long):
        assert answer.status_code == 422
        assert list(answer.json()["fields"]) == ["links"]
    assert store.get(strm.team_id) == strm
    assert count(pool, "team_changes") == recorded


def test_a_stale_lvl3_form_is_told_to_reload_when_its_lvl2_team_left(
    sign_in: Callable[[str], TestClient], store: TeamStore, linked: tuple[Any, Any]
) -> None:
    ops, strm = linked
    editor, admin = sign_in("Editor"), sign_in("Admin")
    store.update(ops.team_id, team(OPS, level=None, version=1), "carol")
    stale = body(
        STRM,
        level="L3",
        links=[{"team_id": ops.team_id, "applications": ["kafka"]}],
        version=strm.version,
    )

    by_editor = editor.put(f"/api/teams/{strm.team_id}", json=stale)
    by_admin = admin.put(f"/api/teams/{strm.team_id}", json=stale)
    reloaded = editor.get(f"/api/teams/{strm.team_id}").json()
    again = admin.put(
        f"/api/teams/{strm.team_id}",
        json=body(STRM, level="L3", links=reloaded["links"], version=reloaded["version"]),
    )

    assert [r.status_code for r in (by_editor, by_admin)] == [409, 409]
    assert by_editor.json()["error"] == by_admin.json()["error"] == "version_changed"
    assert (reloaded["links"], reloaded["version"]) == ([], 2)
    assert again.status_code == 200


# The department and the group (migration 029): free text, an admin's to set, as the level is.


def test_department_and_group_are_stored_trimmed_kept_and_cleared(
    store: TeamStore, pool: WebDatabasePool
) -> None:
    created = store.create(team(department=" Data Platforms ", group="Streaming"), "admin")
    kept = store.update(created.team_id, team(v1_operators=["kafka-a"], version=1), "admin")
    cleared = store.update(
        created.team_id, team(department="Data Platforms", group="  ", version=2), "admin"
    )

    assert (created.department, created.group) == ("Data Platforms", "Streaming")
    assert (kept.department, kept.group) == ("Data Platforms", "Streaming")  # keys left out
    assert (cleared.department, cleared.group) == ("Data Platforms", None)
    assert store.get(created.team_id) == cleared
    assert rows(
        pool, "SELECT department, team_group FROM teams WHERE team_id = :t", t=created.team_id
    ) == [{"department": "Data Platforms", "team_group": None}]
    changes = rows(
        pool,
        "SELECT [before] AS before_, after FROM team_changes WHERE team_id = :t ORDER BY id",
        t=created.team_id,
    )
    last = changes[-1]
    assert [json.loads(last[side])["group"] for side in ("before_", "after")] == ["Streaming", None]
    assert json.loads(last["after"])["department"] == "Data Platforms"


def test_a_team_may_have_a_group_and_no_department(store: TeamStore) -> None:
    created = store.create(team(group="Streaming"), "admin")

    assert (created.department, created.group) == (None, "Streaming")


def test_only_an_admin_sets_the_department_and_the_group(
    sign_in: Callable[[str], TestClient], store: TeamStore
) -> None:
    created = store.create(team(department="Data Platforms"), "admin")
    path = f"/api/teams/{created.team_id}"
    editor = sign_in("Editor")

    refusals = [
        editor.put(path, json=body(version=1, **change))
        for change in ({"department": None}, {"department": "Other"}, {"group": "Streaming"})
    ]
    refused_create = editor.post("/api/teams", json=body("Icecream IT New", group="Streaming"))
    sent_back = editor.put(
        path, json=body(v1_operators=["kafka-a"], department=" Data Platforms ", version=1)
    )

    for answer in (*refusals, refused_create):
        assert (answer.status_code, answer.json()) == (
            403,
            {"error": "admin_only", "message": DEPARTMENT_ADMIN_ONLY},
        )
    assert DEPARTMENT_ADMIN_ONLY == "Only admins can change the department and the group."
    assert sent_back.status_code == 200
    assert sent_back.json()["department"] == "Data Platforms"

    admin = sign_in("Admin")
    too_wide = admin.put(path, json=body(department="d" * 129, version=2))
    saved = admin.put(path, json=body(department=None, group=" Streaming ", version=2))

    assert (too_wide.status_code, too_wide.json()["fields"]) == (
        422,
        {"department": too_long(128)},
    )
    assert saved.status_code == 200
    assert (saved.json()["department"], saved.json()["group"]) == (None, "Streaming")
    assert admin.get(path).json()["group"] == "Streaming"
