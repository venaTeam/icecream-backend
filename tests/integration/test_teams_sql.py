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
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

import icecream.teams
from icecream.config import Settings
from icecream.contract.models import TeamIn
from icecream.errors import ApiError, DatabaseUnavailableError
from icecream.main import create_app
from icecream.sql import open_pool, utc_naive
from icecream.teams import NAME_TAKEN, NO_FOLDER_ACCESS, VERSION_CHANGED, TeamStore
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
    }
    assert (second["changed_by"], second["changed_at"]) == ("bob", utc_naive(NOW + 60))
    assert second["before_"] == first["after"]
    assert json.loads(second["after"]) == {
        "name": "Icecream IT Checkout Renamed",
        "v1_operators": ["kafka-a", "kafka-b"],
        "v2_operators": [],
        "folders": [f"{G}/dashboards/f/a/", f"{G}/dashboards/f/b/"],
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
