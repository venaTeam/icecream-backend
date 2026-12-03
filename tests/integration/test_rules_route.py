"""GET /api/teams/{id}/rules on a real SQL Server (`icecream_it`, or `SQL_TEST_DATABASE`), with
Grafana faked over HTTP.

Every row these tests write has an id that starts with `icecream-it-`: teams (their names start
"Icecream IT"), runs with their publications and alerts, and registry rows (by their uids). They
are deleted by that prefix before and after each test; the schema and every other row stay.
Run with `pytest -m integration -rs tests/integration/test_rules_route.py`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

import pytest
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.contract.models import TeamIn
from icecream.main import create_app
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from icecream.states import Bit
from icecream.teams import TeamStore
from tests.conftest import (
    GRAFANA,
    RULES,
    FakeClock,
    grafana_rule,
    login,
    mock_login,
    mock_permissions,
)
from tests.fakes import MemorySessionStore
from tests.integration.test_registry_sql import delete_test_rows as delete_registry_rows
from tests.integration.test_teams_sql import delete_test_rows as delete_team_rows
from tests.test_permissions import grant

pytestmark = pytest.mark.integration

PREFIX = "icecream-it-"
SEARCH = f"{GRAFANA}/api/search"
FOLDER_TITLES = {
    f"{PREFIX}api": "Checkout API",
    f"{PREFIX}db": "Checkout DB",
    f"{PREFIX}empty": "Checkout Empty",
    f"{PREFIX}shared": "Shared Infra",
    f"{PREFIX}pay": "Payments Core",
}
API, DB, EMPTY, SHARED, PAY = FOLDER_TITLES
WEEK_1 = datetime(2026, 11, 23)  # window_end of the older week; the week before it starts
WEEK_2 = datetime(2026, 11, 30)


@pytest.fixture
def sql_settings(settings: Settings) -> Settings:
    return replace(settings, sql_database=load_sql_config().test_database)


def delete_weeks(pool: WebDatabasePool) -> None:
    with pool.connect() as db, db.transaction():
        db.execute("DELETE FROM review_publications WHERE run_id LIKE :p", {"p": f"{PREFIX}%"})
        db.execute("DELETE FROM runs WHERE run_id LIKE :p", {"p": f"{PREFIX}%"})  # and its alerts


def clean(pool: WebDatabasePool) -> None:
    delete_weeks(pool)
    delete_team_rows(pool)
    delete_registry_rows(pool)


@pytest.fixture
def pool(sql_settings: Settings) -> Iterator[WebDatabasePool]:
    pool = open_pool(sql_settings)
    clean(pool)  # what a crashed run left
    try:
        yield pool
    finally:
        clean(pool)
        pool.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()  # the real time: the test client judges the session cookie by it


@dataclass
class Grafana:
    rules: respx.Route
    folders: respx.Route

    def serve(self, rules: list[dict[str, Any]]) -> None:
        self.rules.respond(json=rules)


@pytest.fixture
def grafana(mock: respx.MockRouter) -> Grafana:
    found = Grafana(mock.get(RULES), mock.get(SEARCH))
    found.serve([])
    found.folders.respond(
        json=[
            {"uid": uid, "title": title, "type": "dash-folder"}
            for uid, title in FOLDER_TITLES.items()
        ]
    )
    return found


@pytest.fixture
def sign_in(
    sql_settings: Settings, mock: respx.MockRouter, pool: WebDatabasePool, clock: FakeClock
) -> Iterator[Callable[[str], TestClient]]:
    """The app on the database; calling it signs `alice` in with the org role given."""
    app = create_app(sql_settings, clock=clock, sessions=MemorySessionStore(sql_settings, clock))
    with TestClient(app) as test_client:

        def sign(role: str = "Admin") -> TestClient:
            mock_login(mock, role=role)
            assert login(test_client).status_code == 200
            return test_client

        yield sign


@pytest.fixture
def client(sign_in: Callable[[str], TestClient]) -> TestClient:
    return sign_in("Admin")  # an org Admin may View every folder


# The data.


def make_team(pool: WebDatabasePool, name: str = "Icecream IT Checkout", *folders: str) -> str:
    store = TeamStore(pool, GRAFANA)
    record = store.create(
        TeamIn(
            name=name,
            v1_operators=[],
            v2_operators=[],
            folders=[f"{GRAFANA}/dashboards/f/{uid}/x" for uid in folders],
        ),
        "alice",
    )
    assert record.team_id.startswith(PREFIX)
    return record.team_id


def v1(uid: str, title: str, folder: str) -> dict[str, Any]:
    return grafana_rule(f"{PREFIX}{uid}", title, folder=folder)


def v2(uid: str, title: str, folder: str) -> dict[str, Any]:
    return {**v1(uid, title, folder), "labels": {"Appchi - checkout": "true"}}


def alert(
    rule: str | None,
    mask: int = 0,
    *,
    checked: bool = True,
    schema: str = "v1",
    n: int = 1,
    cycles: int | None = 2,
    app: str = "app",
    events: int = 5,
    message: str | None = None,
    component: str | None = None,
) -> list[dict[str, Any]]:
    """`n` alerts of the rule (a short name; None: an alert with no rule), as `run_icecream_alerts`."""
    return [
        {
            "rule_uid": None if rule is None else f"{PREFIX}{rule}",
            "alert_schema": schema,
            "problem_mask": int(mask),
            "checked": checked,
            "cycles": cycles,
            "events": events,
            "application": app,
            "message": message,
            "component": component,
        }
    ] * n


def publish(
    pool: WebDatabasePool,
    team_id: str,
    run: str,
    end: datetime,
    alerts: list[dict[str, Any]],
    *,
    withdrawn: bool = False,
) -> None:
    """A completed run with its alerts, published (or published and withdrawn)."""
    run_id, start, now = f"{PREFIX}{run}", end - timedelta(days=7), datetime(2026, 12, 1, 9, 0)
    with pool.connect() as db, db.transaction():
        db.execute(
            """INSERT INTO runs (run_id, run_at, team_id, team_display_name, window_start,
                                 window_end, registry_version, registry_sha256,
                                 registry_entry_snapshot, ruleset_version, prompt_version,
                                 llm_assessed, phase_derived, app_version, status, started_at,
                                 completed_at)
               VALUES (:run_id, :now, :team_id, N'Icecream IT', :start, :end, N'v', N'0',
                       N'{}', N'r', N'p', 1, N'phase_0', N'test', N'completed', :now, :now)""",
            {"run_id": run_id, "now": now, "team_id": team_id, "start": start, "end": end},
        )
        db.execute(
            """INSERT INTO review_publications (run_id, team_id, window_start, window_end,
                                                published_at, published_by, withdrawn_at,
                                                withdrawn_by, withdrawn_reason)
               VALUES (:run_id, :team_id, :start, :end, :now, N'it',
                       :withdrawn_at, :withdrawn_by, :withdrawn_reason)""",
            {
                "run_id": run_id,
                "team_id": team_id,
                "start": start,
                "end": end,
                "now": now,
                "withdrawn_at": now if withdrawn else None,
                "withdrawn_by": "it" if withdrawn else None,
                "withdrawn_reason": "test" if withdrawn else None,
            },
        )
        for i, row in enumerate(alerts):
            db.execute(
                """INSERT INTO run_icecream_alerts (run_id, alert_id, alert_schema, application,
                                                    key_field, component, message, rule_uid,
                                                    problem_mask, checked, cycles, events,
                                                    first_seen, last_seen)
                   VALUES (:run_id, :alert_id, :alert_schema, :application, :key, :component,
                           :message, :rule_uid, :problem_mask, :checked, :cycles, :events, :now,
                           :now)""",
                {
                    **row,
                    "run_id": run_id,
                    "alert_id": hashlib.sha256(f"{run_id}/{i}".encode()).digest(),
                    "key": f"k{i}",
                    "now": now,
                },
            )


def rules_of(response: Any) -> dict[str, dict[str, Any]]:
    return {
        row["uid"].removeprefix(PREFIX): row
        for section in response.json()["sections"]
        for row in section["rules"]
    }


def section_uids(response: Any) -> list[str | None]:
    return [s["folder"] and s["folder"]["uid"] for s in response.json()["sections"]]


def read(client: TestClient, team_id: str, query: str = "") -> Any:
    return client.get(f"/api/teams/{team_id}/rules{query}")


@pytest.fixture
def checkout(pool: WebDatabasePool, grafana: Grafana) -> str:
    """Checkout: folders api, db and empty (in this order); a rule in each of api and db, one in a
    folder it never added that fired, and a v2 and a migrated pair."""
    team_id = make_team(pool, "Icecream IT Checkout", DB, API, EMPTY)
    grafana.serve(
        [
            v1("lat", "Checkout latency", API),
            v1("disk", "Postgres disk", DB),
            v2("cpu", "Gateway CPU", API),
            v1("mem", "Node memory", SHARED),
            v1("orig", "Payment errors", API),
            v2("orig-v2", "Payment errors v2", API),
        ]
    )
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=f"{PREFIX}orig",
        original_title="Payment errors",
        created_uid=f"{PREFIX}orig-v2",
        created_title="Payment errors v2",
        folder_uid=API,
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id=team_id,
    )
    publish(
        pool,
        team_id,
        "checkout-w2",
        WEEK_2,
        [
            *alert("lat", Bit.GENERIC_MESSAGE, n=2),
            *alert("disk", Bit.HEARTBEAT),
            *alert("disk", 0, checked=False),
            *alert("cpu", 0, schema="v2"),
            *alert("mem", 0),
            *alert("orig", 0),
        ],
    )
    return team_id


# The tests.


def test_sections_order(client: TestClient, checkout: str) -> None:
    response = read(client, checkout)

    assert response.status_code == 200
    # Not in your folders first (it has `mem`), then the team's folders in the team's order, the
    # empty one too.
    assert section_uids(response) == [None, DB, API, EMPTY]
    sections = {s["folder"] and s["folder"]["uid"]: s for s in response.json()["sections"]}
    assert [r["uid"] for r in sections[EMPTY]["rules"]] == []
    assert sections[EMPTY]["folder"] == {
        "uid": EMPTY,
        "title": "Checkout Empty",
        "url": f"{GRAFANA}/dashboards/f/{EMPTY}/",
    }
    assert [r["uid"] for r in sections[None]["rules"]] == [f"{PREFIX}mem"]
    # By state, then title: Review first, Ready to migrate (two), Migrated, then the V2 ones.
    assert [r["state"] for r in sections[API]["rules"]] == [
        "review_first",
        "migrated",
        "v2",
        "v2",
    ]
    assert [r["uid"].removeprefix(PREFIX) for r in sections[API]["rules"]][:2] == ["lat", "orig"]
    # The numbers of the section: v1 left, migrated, v2 (the copy is listed, not counted).
    assert [(s["v1_left"], s["migrated"], s["v2"]) for s in response.json()["sections"]] == [
        (1, 0, 0),
        (1, 0, 0),
        (1, 1, 1),
        (0, 0, 0),
    ]
    assert response.json()["stale"] is False


def test_no_outside_section_without_outside_rules(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream IT Quiet", API)
    grafana.serve([v1("lat", "Checkout latency", API)])
    assert section_uids(read(client, team_id)) == [API]


def test_a_team_with_no_folders_and_no_rules_has_no_sections(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream IT Nothing")
    page = read(client, team_id).json()
    assert (page["sections"], page["counts"], page["rule_count"]) == ([], {}, 0)


def test_a_team_without_folders_that_fired_sees_its_rules_outside(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream IT No Folders")
    grafana.serve([v1("lat", "Checkout latency", API)])
    publish(pool, team_id, "nf-w", WEEK_2, alert("lat", Bit.HEARTBEAT))
    response = read(client, team_id)
    assert section_uids(response) == [None]
    assert rules_of(response)["lat"]["state"] == "delete_first"


def test_state_filter_and_counts(client: TestClient, checkout: str) -> None:
    everything = read(client, checkout)
    counts = everything.json()["counts"]

    # Every listed rule once, copies too; the tab number leaves the copy out.
    assert counts == {
        "delete_first": 1,
        "review_first": 1,
        "ready_to_migrate": 1,
        "migrated": 1,
        "v2": 2,
    }
    assert everything.json()["rule_count"] == 5
    assert set(rules_of(everything)) == {"lat", "disk", "cpu", "mem", "orig", "orig-v2"}

    filtered = read(client, checkout, "?state=delete_first")
    assert set(rules_of(filtered)) == {"disk"}
    # The counts and the section numbers don't follow the filter; the empty sections stay.
    assert filtered.json()["counts"] == counts
    assert [s["v1_left"] for s in filtered.json()["sections"]] == [
        s["v1_left"] for s in everything.json()["sections"]
    ]
    assert read(client, checkout, "?state=all").json() == everything.json()
    assert rules_of(read(client, checkout, "?state=migrated")).keys() == {"orig"}
    assert read(client, checkout, "?state=bogus").status_code == 422


def test_a_row(client: TestClient, checkout: str) -> None:
    rows = rules_of(read(client, checkout))

    disk = rows["disk"]
    assert (disk["schema"], disk["state"], disk["alerts"]) == ("v1", "delete_first", 2)
    assert disk["problems"] == ["heartbeat"]
    assert disk["checked"] is False  # one of its alerts was not checked
    assert disk["elsewhere"] == {"ready_to_migrate": 1}
    assert disk["url"] == f"{GRAFANA}/alerting/grafana/{PREFIX}disk/view"
    assert disk["folder"] == {
        "uid": DB,
        "title": "Checkout DB",
        "url": f"{GRAFANA}/dashboards/f/{DB}/",
    }
    assert rows["lat"]["checked"] is True and rows["lat"]["alerts"] == 2

    orig, copy = rows["orig"], rows["orig-v2"]
    assert orig["migrated"]["copy_uid"] == f"{PREFIX}orig-v2"
    assert orig["migrated"]["copy_title"] == "Payment errors v2"  # the live rule's title
    assert copy["copy_of"] == {"uid": f"{PREFIX}orig", "title": "Payment errors"}
    assert (orig["new"], copy["new"], copy["migrated"]) == (False, False, None)


def test_a_new_rule_made_here_is_listed_outside_before_it_fires(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream IT Makers", API)
    grafana.serve([v2("fresh", "Brand new", PAY), v2("other", "Not ours", PAY)])
    registry = SqlRegistry(pool, FakeClock())
    for created, team in (("fresh", team_id), ("other", f"{PREFIX}someone-else")):
        registry.record_migration(
            original_uid=None,
            original_title=None,
            created_uid=f"{PREFIX}{created}",
            created_title="",
            folder_uid=PAY,
            deleted_original=False,
            created_via="create",
            migrated_by=None,
            team_id=team,
        )

    response = read(client, team_id)  # the team has no published week at all

    assert section_uids(response) == [None, API]
    rows = rules_of(response)
    assert set(rows) == {"fresh"}
    assert (rows["fresh"]["new"], rows["fresh"]["state"]) == (True, "v2")
    assert rows["fresh"]["folder"]["title"] == "Payments Core"


def test_shared_rule_two_teams_own_states(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """One rule, two teams, each team's published week as its own review found it (WK-1)."""
    grafana.serve([v1("shared", "Shared rule", SHARED)])
    loud = make_team(pool, "Icecream IT Loud", SHARED)
    noisy = make_team(pool, "Icecream IT Noisy")
    publish(pool, loud, "loud-w", WEEK_2, alert("shared", Bit.HEARTBEAT))
    publish(pool, noisy, "noisy-w", WEEK_2, alert("shared", Bit.FLAPPING | Bit.STUCK, n=3))

    one, two = rules_of(read(client, loud)), rules_of(read(client, noisy))

    assert (one["shared"]["state"], one["shared"]["alerts"]) == ("delete_first", 1)
    assert (two["shared"]["state"], two["shared"]["alerts"]) == ("fix_noise_first", 3)
    assert two["shared"]["problems"] == ["stuck", "flapping"]


def test_an_older_week_shows_its_numbers_and_todays_state(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    grafana.serve([v1("lat", "Checkout latency", API)])
    team_id = make_team(pool, "Icecream IT Weeks", API)
    publish(pool, team_id, "wk-old", WEEK_1, alert("lat", 0, n=7))
    publish(pool, team_id, "wk-new", WEEK_2, alert("lat", Bit.GENERIC_MESSAGE, n=2))

    latest = rules_of(read(client, team_id))["lat"]
    older = rules_of(read(client, team_id, f"?week={WEEK_1.date()}"))["lat"]
    same = rules_of(read(client, team_id, f"?week={WEEK_2.date()}"))["lat"]

    assert (latest["alerts"], latest["state"]) == (2, "review_first")
    assert (older["alerts"], older["problems"]) == (7, [])
    assert older["state"] == "review_first"  # today's (RS-6), not the older week's
    assert same == latest
    unknown = read(client, team_id, f"?week={date(2026, 1, 1)}")
    assert (unknown.status_code, unknown.json()["error"]) == (404, "week_not_found")


def test_unviewable_folder_rows_omitted_counts_kept(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    checkout: str,
    clock: FakeClock,
) -> None:
    full = read(sign_in("Admin"), checkout).json()
    clock.advance(31)  # an answer about `alice` is kept 30 s, whatever her role was
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], API)
    mock_permissions(mock, [], DB)  # nobody may View db...
    mock_permissions(mock, [], SHARED)  # ...and the shared folder
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], EMPTY)

    response = read(sign_in("Viewer"), checkout)

    assert response.status_code == 200
    page = response.json()
    sections = {s["folder"] and s["folder"]["uid"]: s for s in page["sections"]}
    # The sections stay, in the same order; the rows of db and Not in your folders are gone.
    assert section_uids(response) == [None, DB, API, EMPTY]
    assert sections[DB]["rules"] == [] and sections[None]["rules"] == []
    assert sections[DB]["folder"] == {
        "uid": DB,
        "title": DB,
        "url": f"{GRAFANA}/dashboards/f/{DB}/",
    }
    assert sections[API]["folder"]["title"] == "Checkout API"
    assert page["omitted_folders"] == 2
    # Nothing is subtracted from the numbers.
    assert page["counts"] == full["counts"] and page["rule_count"] == full["rule_count"]
    assert [(s["v1_left"], s["migrated"], s["v2"]) for s in page["sections"]] == [
        (s["v1_left"], s["migrated"], s["v2"]) for s in full["sections"]
    ]
    for hidden in ("Checkout DB", "Shared Infra", "Postgres disk", "Node memory"):
        assert hidden not in response.text


def test_a_viewer_who_cannot_be_checked_sees_no_rows(
    sign_in: Callable[[str], TestClient], mock: respx.MockRouter, checkout: str
) -> None:
    """Grafana failing the permission check is no View (fail closed), not an error."""
    for folder in (API, DB, EMPTY, SHARED):
        mock.get(f"{GRAFANA}/api/access-control/folders/{folder}").respond(500)
        mock.get(f"{GRAFANA}/api/folders/{folder}").respond(200, json={})
    response = read(sign_in("Viewer"), checkout)
    assert response.status_code == 200
    assert rules_of(response) == {}
    # db, api and shared hold rules; the empty folder shows a UID too, and the note explains it.
    assert response.json()["omitted_folders"] == 4
    for title in (*FOLDER_TITLES.values(), "Postgres disk", "Node memory"):
        assert title not in response.text


def test_no_published_week(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    grafana.serve([v1("lat", "Checkout latency", API), v2("cpu", "Gateway CPU", API)])
    team_id = make_team(pool, "Icecream IT Fresh", API)

    response = read(client, team_id)

    assert response.status_code == 200
    rows = rules_of(response)
    assert (rows["lat"]["state"], rows["lat"]["alerts"]) == ("ready_to_migrate", 0)
    assert (rows["cpu"]["state"], rows["cpu"]["checked"]) == ("v2", True)
    assert response.json()["stale"] is False
    # A key can't name a week the team doesn't have.
    asked = read(client, team_id, "?week=2026-11-30")
    assert (asked.status_code, asked.json()["error"]) == (404, "week_not_found")


def test_withdrawn_week_ignored(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    grafana.serve([v1("lat", "Checkout latency", API), v1("old", "Old rule", API)])
    team_id = make_team(pool, "Icecream IT Withdrawn", API)
    publish(pool, team_id, "wd-old", WEEK_1, alert("old", Bit.GENERIC_MESSAGE))
    publish(pool, team_id, "wd-new", WEEK_2, alert("lat", Bit.HEARTBEAT), withdrawn=True)

    response = read(client, team_id)

    rows = rules_of(response)
    # The older week is the latest published one; the withdrawn week's alert is nowhere.
    assert (rows["old"]["state"], rows["lat"]["state"]) == ("review_first", "ready_to_migrate")
    assert rows["lat"]["alerts"] == 0
    withdrawn = read(client, team_id, f"?week={WEEK_2.date()}")
    assert (withdrawn.status_code, withdrawn.json()["error"]) == (404, "week_not_found")


def test_rule_without_uid_not_listed(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """An alert with no usable rule link has no rule (WK-11): it is on no row and in no count."""
    grafana.serve([v1("lat", "Checkout latency", API)])
    team_id = make_team(pool, "Icecream IT Stray", API)
    publish(
        pool,
        team_id,
        "stray-w",
        WEEK_2,
        [*alert(None, Bit.HEARTBEAT, n=4), *alert("lat", 0)],
    )

    response = read(client, team_id)

    assert set(rules_of(response)) == {"lat"}
    page = response.json()
    assert (page["counts"], page["rule_count"]) == ({"ready_to_migrate": 1}, 1)
    assert section_uids(response) == [API]


def test_grafana_down_stale(
    client: TestClient, checkout: str, grafana: Grafana, clock: FakeClock
) -> None:
    first = read(client, checkout).json()
    assert first["stale"] is False

    grafana.rules.respond(500)  # Grafana stops answering; the list is 31 s old
    clock.advance(31)
    second = read(client, checkout)

    assert second.status_code == 200
    page = second.json()
    assert page["stale"] is True
    assert page["as_of"] == first["as_of"]  # from when the list is
    # No rule turned to "not migrated", and none to Deleted, because Grafana is down.
    assert page["counts"] == first["counts"]
    assert rules_of(second)["orig"]["state"] == "migrated"
    assert rules_of(second)["orig"]["migrated"] is not None


def test_grafana_down_with_no_list_yet_is_502(
    client: TestClient, checkout: str, grafana: Grafana
) -> None:
    grafana.rules.respond(500)
    response = read(client, checkout)
    assert (response.status_code, response.json()["error"]) == (502, "grafana_unavailable")


def test_unknown_team(client: TestClient) -> None:
    response = read(client, f"{PREFIX}nobody")
    assert (response.status_code, response.json()["error"]) == (404, "not_found")


def test_a_gone_original_with_a_live_copy_is_listed_and_a_deleted_rule_is_not(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream IT Gone", API)
    grafana.serve([v2("kept-v2", "Kept v2", API)])  # `kept` itself is gone, so is `lost`
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=f"{PREFIX}kept",
        original_title="Kept rule",
        created_uid=f"{PREFIX}kept-v2",
        created_title="Kept v2",
        folder_uid=API,
        deleted_original=True,
        created_via="clone-and-delete",
        migrated_by="alice",
        team_id=team_id,
    )
    publish(pool, team_id, "gone-w", WEEK_2, [*alert("kept", Bit.HEARTBEAT), *alert("lost", 0)])

    response = read(client, team_id)

    rows = rules_of(response)
    assert set(rows) == {"kept", "kept-v2"}  # `lost` was deleted: no row, no count
    assert (rows["kept"]["state"], rows["kept"]["title"]) == ("migrated", "Kept rule")
    assert rows["kept"]["folder"]["uid"] == API  # the registry's
    assert response.json()["counts"] == {"migrated": 1, "v2": 1}
    assert response.json()["rule_count"] == 1


def plain_clone(pool: WebDatabasePool, grafana: Grafana) -> str:
    """`secret` was in SHARED, cloned plain into API, then deleted: the registry's `folder_uid` is
    the copy's (API), so it is no clue to where the original was. Returns the team's id."""
    team_id = make_team(pool, "Icecream IT Clone", API)
    grafana.serve([v2("copy-v2", "Copy v2", API)])
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=f"{PREFIX}secret",
        original_title="Secret payroll alert",
        created_uid=f"{PREFIX}copy-v2",
        created_title="Copy v2",
        folder_uid=API,
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id=team_id,
    )
    publish(pool, team_id, "clone-w", WEEK_2, alert("secret", Bit.HEARTBEAT))
    return team_id


@pytest.mark.parametrize("role", ["Viewer", "Editor"])
def test_a_plain_clone_of_a_rule_from_a_hidden_folder_tells_a_viewer_nothing_of_it(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
    role: str,
) -> None:
    """The caller may View API but not SHARED, where `secret` was; nothing says it was."""
    team_id = plain_clone(pool, grafana)
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], API)
    mock_permissions(mock, [], SHARED)

    response = read(sign_in(role), team_id)

    assert response.status_code == 200
    rows = rules_of(response)
    assert set(rows) == {"copy-v2"}  # `secret` is in no section, API's included
    assert rows["copy-v2"]["copy_of"] is None
    assert "Secret payroll alert" not in response.text
    # Its numbers stay and the page says a row was left out.
    assert response.json()["counts"] == {"migrated": 1, "v2": 1}
    assert response.json()["omitted_folders"] == 1


def test_an_org_admin_sees_a_gone_plain_clone_original(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """An org Admin may View every folder, so the folder nobody can name is viewable to them."""
    team_id = plain_clone(pool, grafana)

    response = read(client, team_id)  # `client` is signed in as an org Admin

    rows = rules_of(response)
    assert set(rows) == {"secret", "copy-v2"}
    assert (rows["secret"]["title"], rows["secret"]["state"]) == (
        "Secret payroll alert",
        "migrated",
    )
    assert rows["secret"]["folder"] is None  # still unknown; the row is outside the folders
    assert rows["copy-v2"]["copy_of"] == {"uid": f"{PREFIX}secret", "title": "Secret payroll alert"}
    assert response.json()["counts"] == {"migrated": 1, "v2": 1}
    assert response.json()["omitted_folders"] == 0


def old_tool_team(pool: WebDatabasePool, grafana: Grafana) -> str:
    """A row of the old tool has no folder and no team."""
    team_id = make_team(pool, "Icecream IT Old", API)
    grafana.serve([v2("kept-v2", "Kept v2", API)])
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=f"{PREFIX}kept",
        original_title="Kept rule",
        created_uid=f"{PREFIX}kept-v2",
        created_title="Kept v2",
        folder_uid=None,
        deleted_original=True,
        created_via="clone-and-delete",
        migrated_by="alice",
    )
    publish(pool, team_id, "old-w", WEEK_2, alert("kept", Bit.HEARTBEAT))
    return team_id


@pytest.mark.parametrize("role", ["Viewer", "Editor"])
def test_a_gone_rule_with_no_known_folder_is_left_out_and_counted_for_an_editor_or_viewer(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
    role: str,
) -> None:
    """Nobody but an org Admin can be shown to have View on a folder that is unknown."""
    team_id = old_tool_team(pool, grafana)
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], API)

    response = read(sign_in(role), team_id)

    rows = rules_of(response)
    assert set(rows) == {"kept-v2"}
    assert rows["kept-v2"]["copy_of"] is None
    assert "Kept rule" not in response.text
    assert response.json()["counts"] == {"migrated": 1, "v2": 1}
    assert response.json()["omitted_folders"] == 1


def test_a_gone_rule_with_no_known_folder_is_listed_for_an_org_admin(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    response = read(client, old_tool_team(pool, grafana))

    rows = rules_of(response)
    assert set(rows) == {"kept", "kept-v2"}
    assert (rows["kept"]["title"], rows["kept"]["folder"]) == ("Kept rule", None)
    assert rows["kept-v2"]["copy_of"] == {"uid": f"{PREFIX}kept", "title": "Kept rule"}
    assert response.json()["counts"] == {"migrated": 1, "v2": 1}
    assert response.json()["omitted_folders"] == 0
