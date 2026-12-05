"""GET /api/teams/{id}/alerts/{alert_id} on a real SQL Server (`icecream_it`, or `SQL_TEST_DATABASE`),
with Grafana faked over HTTP.

Rows are written with the helpers of test_rules_route.py. Every id here starts `icecream-it-ap-`
and only those rows are deleted, before and after each test, so a run of another lane that shares
the database keeps its own. test_tabs.py uses the same prefix and helpers.
Run with `pytest -m integration -rs tests/integration/test_alert_page.py`.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from icecream.states import Bit
from tests.conftest import FakeClock, mock_permissions
from tests.integration.test_alerts_route import alert_id
from tests.integration.test_rules_route import (
    PREFIX,
    RUN,
    WEEK_1,
    WEEK_2,
    Grafana,
    alert,
    client,  # noqa: F401 (a fixture: an org Admin)
    clock,  # noqa: F401 (a fixture)
    grafana,  # noqa: F401 (a fixture)
    icecream_deleted,
    make_team,
    sign_in,  # noqa: F401 (a fixture)
    sql_settings,  # noqa: F401 (a fixture)
    v1,
    v2,
)
from tests.integration.test_rules_route import (
    publish as publish_run,
)
from tests.integration.test_teams_sql import CHILD_TABLES
from tests.test_permissions import grant

pytestmark = pytest.mark.integration

AP = f"{PREFIX}ap-"
API, DB = f"{AP}api", f"{AP}db"
VIEWABLE = [grant("View", builtInRole="Viewer")]
FOLDER_ACCESS = {"error": "folder_access", "message": "Some details require Grafana folder access."}


def clean(pool: WebDatabasePool) -> None:
    """Delete this prefix's rows only; test_rules_route.py's `pool` would take every `icecream-it-`."""
    with pool.connect() as db, db.transaction():
        like = {"p": f"{AP}%"}
        db.execute("DELETE FROM review_publications WHERE run_id LIKE :p", like)
        db.execute("DELETE FROM runs WHERE run_id LIKE :p", like)  # and its alerts
        for table in (*CHILD_TABLES, "teams"):
            db.execute(f"DELETE FROM {table} WHERE team_id LIKE :p", like)
        db.execute(
            """DELETE FROM rule_migrations
               WHERE original_uid LIKE :p OR created_uid LIKE :p OR folder_uid LIKE :p""",
            like,
        )


@pytest.fixture
def pool(sql_settings: Settings) -> Iterator[WebDatabasePool]:
    pool = open_pool(sql_settings)
    clean(pool)  # what a crashed run left
    try:
        yield pool
    finally:
        clean(pool)
        pool.dispose()


def team(pool: WebDatabasePool, name: str, *folders: str) -> str:
    return make_team(pool, f"Icecream IT Ap {name}", *folders)


def rule(name: str) -> str:
    """A rule's short name, as `alert()` takes it: every rule uid here starts `icecream-it-ap-`."""
    return f"ap-{name}"


def uid(name: str) -> str:
    return f"{PREFIX}{rule(name)}"


GONE, GONE_V2 = f"gone-{RUN}", f"gone-v2-{RUN}"  # rules Icecream deleted


def live(
    make: Callable[[str, str, str], dict[str, Any]],
    name: str,
    title: str,
    folder: str,
    labels: dict[str, str] | None = None,
    notes: dict[str, str] | None = None,
) -> dict[str, Any]:
    """A rule Grafana lists, with the labels and annotations given (`make` is `v1` or `v2`)."""
    base = make(rule(name), title, folder)
    return {**base, "labels": {**base["labels"], **(labels or {})}, "annotations": notes or {}}


def publish(
    pool: WebDatabasePool,
    team_id: str,
    run: str,
    rows: list[dict[str, Any]],
    end: datetime = WEEK_2,
    amend: dict[int, dict[str, Any]] | None = None,
) -> str:
    """The week's alerts, then the columns `alert()` can't give (node_name, severity, key_field,
    active_seconds, first_seen, last_seen) set on the alerts at these positions."""
    publish_run(pool, team_id, f"ap-{run}", end, rows)
    run_id = f"{AP}{run}"
    for index, columns in (amend or {}).items():
        sets = ", ".join(f"{name} = :{name}" for name in columns)
        with pool.connect() as db, db.transaction():
            db.execute(
                f"UPDATE run_icecream_alerts SET {sets} WHERE run_id = :run_id"
                " AND alert_id = :alert_id",
                {
                    **columns,
                    "run_id": run_id,
                    "alert_id": hashlib.sha256(f"{run_id}/{index}".encode()).digest(),
                },
            )
    return run_id


def get(
    http: TestClient, team_id: str, run_id: str, index: int, status: int = 200, **query: Any
) -> Any:
    response = http.get(f"/api/teams/{team_id}/alerts/{alert_id(run_id, index)}", params=query)
    assert response.status_code == status, response.text
    return response.json()


def listed(http: TestClient, team_id: str, **query: Any) -> dict[str, dict[str, Any]]:
    """The Alerts screen's rows by alert id, every alert of the week."""
    response = http.get(f"/api/teams/{team_id}/alerts", params={"fix": False, **query})
    assert response.status_code == 200, response.text
    return {row["alert_id"]: row for row in response.json()["rows"]}


def values(page: dict[str, Any]) -> dict[str, str | None]:
    return {field["name"]: field["value"] for field in page["fields"]}


FIELD_NAMES = [
    "application",
    "component",
    "message",
    "severity",
    "node_name",
    "environment",
    "impact",
    "Runbook_url",
]
SEEN = {
    "node_name": "node-1",
    "severity": "high",
    "key_field": "shop/p99-high",
    "active_seconds": 3600,
    "first_seen": datetime(2026, 11, 24, 8, 0),
    "last_seen": datetime(2026, 11, 29, 10, 30),
}


# The tests.


def test_v1_alert_page(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    team_id = team(pool, "V1", API)
    grafana.serve(
        [
            live(
                v1,
                "lat",
                "Latency p99",
                API,
                {"severity": "critical", "environment": "production"},
                {"impact": "Checkout is down", "Runbook_url": "https://wiki/run"},
            ),
            v1(rule("disk"), "Disk full", API),
        ]
    )
    run_id = publish(
        pool,
        team_id,
        "v1",
        [
            *alert(
                rule("lat"),
                Bit.GENERIC_MESSAGE,
                cycles=3,
                events=10,
                app="shop",
                component="gateway",
                message="p99 high",
            ),
            *alert(rule("lat"), 0, events=40, message="p99 ok"),
            *alert(rule("lat"), 0, events=5, message="p99 meh"),
            *alert(rule("lat"), 0, events=5, message="p99 meh too"),
            *alert(rule("disk"), 0, events=99, message="disk"),
        ],
        amend={0: SEEN},
    )

    page = get(client, team_id, run_id, 0)

    assert page["week"]["key"] == str(WEEK_2.date()) and page["week"]["latest"] is True
    # PG-3: the eight fields in the mock's order; severity is the live rule's, not the alert's.
    assert [f["name"] for f in page["fields"]] == FIELD_NAMES
    assert values(page) == {
        "application": "shop",
        "component": "gateway",
        "message": "p99 high",
        "severity": "critical",
        "node_name": "node-1",
        "environment": "production",
        "impact": "Checkout is down",
        "Runbook_url": "https://wiki/run",
    }
    # PG-4: the alert's own columns.
    assert (page["severity"], page["node_name"], page["key"]) == ("high", "node-1", "shop/p99-high")
    assert page["active_seconds"] == 3600
    assert (page["first_seen"], page["last_seen"]) == (
        "2026-11-24T08:00:00Z",
        "2026-11-29T10:30:00Z",
    )
    assert page["week"]["window_start"].endswith("Z")
    assert page["what_to_fix"] == ["generic_message"]
    # PG-2: the rule, and the week's other alerts of it, most events first (ties: first seen, id).
    assert (page["rule"]["uid"], page["rule"]["title"]) == (uid("lat"), "Latency p99")
    assert (page["rule"]["state"], page["rule"]["schema"], page["rule"]["alerts"]) == (
        "review_first",
        "v1",
        4,
    )
    tied = sorted([alert_id(run_id, 2), alert_id(run_id, 3)])
    assert [s["alert_id"] for s in page["siblings"]] == [alert_id(run_id, 1), *tied]
    assert page["siblings"][0] == {"alert_id": alert_id(run_id, 1), "message": "p99 ok"}
    # The row is the one Alerts lists, letter and lane included.
    row = page["alert"]
    assert (row["lane"], row["category"], row["letter"], row["migratable"]) == (
        "review_first",
        None,
        "A",
        True,
    )
    assert row == listed(client, team_id)[alert_id(run_id, 0)]


def test_v2_alert_page(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    team_id = team(pool, "V2", API)
    grafana.serve(
        [
            live(
                v2,
                "cpu",
                "CPU high",
                API,
                {"severity": "warning"},
                {"Runbook_url": "https://wiki/cpu"},
            )
        ]
    )
    run_id = publish(
        pool,
        team_id,
        "v2",
        [
            *alert(rule("cpu"), Bit.GENERIC_MESSAGE, schema="v2", events=8, message="cpu high"),
            *alert(rule("cpu"), 0, schema="v2", events=2, message="cpu ok"),
        ],
        amend={0: {"severity": "high"}},
    )

    page = get(client, team_id, run_id, 0)

    row = page["alert"]
    assert (row["schema"], row["lane"], row["category"]) == ("v2", None, "better_message")
    assert (row["migratable"], row["letter"], row["problems"]) == (False, "A", ["generic_message"])
    assert (page["rule"]["schema"], page["rule"]["state"]) == ("v2", "v2_better_message")
    assert values(page) == {
        "application": "app",
        "component": None,
        "message": "cpu high",
        "severity": "warning",  # the live rule's, not the alert's "high"
        "node_name": None,
        "environment": None,
        "impact": None,
        "Runbook_url": "https://wiki/cpu",
    }
    assert [s["message"] for s in page["siblings"]] == ["cpu ok"]


def test_no_rule_alert_page(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    team_id = team(pool, "No Rule", API)
    run_id = publish(
        pool,
        team_id,
        "norule",
        [*alert(None, Bit.STUCK, n=2, message="orphan")],
        amend={0: {"severity": "warning", "node_name": "n1"}},
    )

    page = get(client, team_id, run_id, 0)

    assert (page["rule"], page["siblings"]) == (None, [])
    assert (page["alert"]["no_rule"], page["alert"]["rule"]) == (True, None)
    assert (page["alert"]["rule_deleted"], page["alert"]["letter"]) == (False, None)
    # Nothing live to read: the alert's own severity, and the live fields not set.
    assert values(page) == {
        "application": "app",
        "component": None,
        "message": "orphan",
        "severity": "warning",
        "node_name": "n1",
        "environment": None,
        "impact": None,
        "Runbook_url": None,
    }
    assert page["what_to_fix"] == ["stuck"]


def test_deleted_rule_alert_page(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    """WK-10, PG-2: `gone` fired and Icecream deleted it, `gone-v2` is a v2 rule deleted the same
    way. Their alerts open for the team, even one with no View on any folder, without a rule,
    siblings or live fields."""
    team_id = team(pool, "Deleted", API)
    grafana.serve([v1(rule("lat"), "Latency", API)])
    run_id = publish(
        pool,
        team_id,
        "deleted",
        [
            *alert(rule(GONE), 0, n=2, message="lost disk"),
            *alert(rule(GONE_V2), Bit.GENERIC_MESSAGE, schema="v2", n=2, message="lost cpu"),
            *alert(rule("lat"), 0, message="slow"),
        ],
        amend={0: {"severity": "warning"}},
    )
    icecream_deleted(pool, uid(GONE), uid(GONE_V2))
    mock_permissions(mock, [], API)
    viewer = sign_in("Viewer")

    v1_page, v2_page = get(viewer, team_id, run_id, 0), get(viewer, team_id, run_id, 2)

    for page in (v1_page, v2_page):
        assert (page["rule"], page["siblings"]) == (None, [])
        assert (page["alert"]["rule"], page["alert"]["rule_deleted"]) == (None, True)
        assert (page["alert"]["letter"], page["alert"]["migratable"]) == (None, False)
        assert [values(page)[n] for n in ("environment", "impact", "Runbook_url")] == [None] * 3
    assert (v1_page["alert"]["lane"], v1_page["fields"][3]["value"]) == ("deleted", "warning")
    # A v2 alert of a deleted rule keeps its category.
    assert (v2_page["alert"]["lane"], v2_page["alert"]["category"]) == (None, "better_message")


def test_values_with_html_verbatim(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """The page escapes; the API gives every value as it was set, padding and all."""
    html = {
        "message": "<b>{{ $labels.x }}</b> & \"quoted\" 'single'",
        "component": "  <i>gateway</i>  ",
        "node_name": "<script>alert(1)</script>",
    }
    team_id = team(pool, "Html", API)
    grafana.serve(
        [
            live(
                v1,
                "lat",
                "Latency",
                API,
                {"severity": "<critical>", "environment": "<em>prod</em>"},
                {"impact": "<u>big</u> & more", "Runbook_url": "https://x/?a=1&b=<2>"},
            )
        ]
    )
    run_id = publish(
        pool,
        team_id,
        "html",
        [
            *alert(
                rule("lat"), 0, app="<app>", message=html["message"], component=html["component"]
            ),
            *alert(rule("lat"), 0, message="<sibling> & co"),
        ],
        amend={0: {"node_name": html["node_name"], "key_field": "<k>/&"}},
    )

    page = get(client, team_id, run_id, 0)

    assert values(page) == {
        "application": "<app>",
        "component": html["component"],
        "message": html["message"],
        "severity": "<critical>",
        "node_name": html["node_name"],
        "environment": "<em>prod</em>",
        "impact": "<u>big</u> & more",
        "Runbook_url": "https://x/?a=1&b=<2>",
    }
    assert (page["alert"]["message"], page["alert"]["component"]) == (
        html["message"],
        html["component"],
    )
    assert (page["key"], page["alert"]["application"]) == ("<k>/&", "<app>")
    assert page["siblings"][0]["message"] == "<sibling> & co"


def test_long_message(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    long = "x" * 511 + "y"
    team_id = team(pool, "Long", API)
    grafana.serve([v1(rule("lat"), "Latency", API)])
    run_id = publish(
        pool,
        team_id,
        "long",
        [*alert(rule("lat"), 0, message=long), *alert(rule("lat"), 0, message=long[::-1])],
    )

    page = get(client, team_id, run_id, 0)

    assert len(long) == 512
    assert page["alert"]["message"] == long and values(page)["message"] == long
    assert page["siblings"][0]["message"] == long[::-1]


def test_week_without_cycles(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    """A week the model never counted: cycles and active time are None, not 0."""
    team_id = team(pool, "No Cycles", API)
    grafana.serve([v1(rule("lat"), "Latency", API)])
    run_id = publish(pool, team_id, "nocycles", alert(rule("lat"), 0, cycles=None, message="m"))

    page = get(client, team_id, run_id, 0)

    assert (page["alert"]["cycles"], page["active_seconds"]) == (None, None)
    assert page["alert"]["events"] == 5


def test_other_team_alert_404(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    mine, theirs = team(pool, "Mine", API), team(pool, "Theirs", DB)
    grafana.serve([v1(rule("lat"), "Latency", API), v1(rule("secret"), "Classified", DB)])
    publish(pool, mine, "mine", alert(rule("lat"), 0, message="mine"))
    other = publish(pool, theirs, "theirs", alert(rule("secret"), 0, message="classified"))

    # The same answer for another team's alert and for one that never existed.
    foreign = client.get(f"/api/teams/{mine}/alerts/{alert_id(other, 0)}")
    unknown = client.get(f"/api/teams/{mine}/alerts/{alert_id(other, 99)}")

    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json() == {"error": "not_found", "message": "Alert not found."}
    assert "classified" not in foreign.text and "Classified" not in foreign.text


@pytest.mark.parametrize(
    "bad",
    [
        "x",
        "1234",
        "A" * 64,
        "a" * 63,
        "a" * 65,
        "g" * 64,
        " " + "a" * 63,
        "a" * 63 + "%0A",
        "é" * 64,
    ],
    ids=repr,
)
def test_malformed_alert_id_404(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana, bad: str
) -> None:
    """Not 64 lowercase hex: no alert's id, so 404 like any unknown alert, never 422."""
    team_id = team(pool, "Malformed", API)
    publish(pool, team_id, "malformed", alert(None, 0))

    response = client.get(f"/api/teams/{team_id}/alerts/{bad}")

    assert response.status_code == 404
    assert response.json() == {"error": "not_found", "message": "Alert not found."}


def test_alert_of_a_rule_gone_from_grafana_has_no_rule(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    """`ghost` fired from a folder the team didn't add, and Grafana no longer has it. Only
    Icecream's deletes are Deleted, so the list still names it; its alert opens, for anyone of
    the team, with no rule, siblings or live fields."""
    team_id = team(pool, "Gone From Grafana", API)
    run_id = publish(pool, team_id, "gonegr", alert(rule("ghost"), 0, n=2, message="broker down"))
    mock_permissions(mock, VIEWABLE, API)
    viewer = sign_in("Viewer")

    page = get(viewer, team_id, run_id, 0)

    assert (page["rule"], page["siblings"]) == (None, [])
    assert (page["alert"]["rule"]["uid"], page["alert"]["rule_deleted"]) == (uid("ghost"), False)
    assert [values(page)[n] for n in ("environment", "impact", "Runbook_url")] == [None] * 3


@dataclass
class Run:
    team_id: str
    run_id: str


@pytest.fixture
def outside(pool: WebDatabasePool, grafana: Grafana) -> Run:
    """`broker` fired from DB, a folder the team didn't add. Alerts 0-1 are its."""
    team_id = team(pool, "Outside", API)
    grafana.serve([live(v1, "broker", "Kafka broker down", DB, {"environment": "production"})])
    return Run(team_id, publish(pool, team_id, "outside", alert(rule("broker"), 0, n=2)))


def test_a_rule_outside_the_team_folders_opens_for_a_viewer_of_its_folder(
    sign_in: Callable[[str], TestClient], mock: respx.MockRouter, outside: Run
) -> None:
    """Its alert reads the rule once and checks View on DB, the rule's own folder."""
    mock_permissions(mock, VIEWABLE, DB)
    viewer = sign_in("Viewer")

    page = get(viewer, outside.team_id, outside.run_id, 0)

    assert (page["rule"]["title"], page["rule"]["folder"]["uid"]) == ("Kafka broker down", DB)
    assert values(page)["environment"] == "production"
    assert [s["alert_id"] for s in page["siblings"]] == [alert_id(outside.run_id, 1)]


def test_a_rule_outside_the_team_folders_is_403_without_view_on_its_folder(
    sign_in: Callable[[str], TestClient], mock: respx.MockRouter, outside: Run
) -> None:
    mock_permissions(mock, [], DB)
    viewer = sign_in("Viewer")

    refused = viewer.get(f"/api/teams/{outside.team_id}/alerts/{alert_id(outside.run_id, 0)}")

    assert (refused.status_code, refused.json()) == (403, FOLDER_ACCESS)
    assert "Kafka broker down" not in refused.text and "production" not in refused.text


@pytest.fixture
def hidden(pool: WebDatabasePool, grafana: Grafana) -> Run:
    """`secret` sits in the folder DB, `lat` in API; `gone` is Deleted. Alerts 0-1 are `secret`'s,
    2-3 `lat`'s, 4 `gone`'s and 5 has no rule."""
    team_id = team(pool, "Hidden", API, DB)
    grafana.serve(
        [
            live(v1, "lat", "Latency", API, {"environment": "production"}),
            live(v1, "secret", "Classified rule", DB, {"environment": "vault"}),
        ]
    )
    run_id = publish(
        pool,
        team_id,
        "hidden",
        [
            *alert(
                rule("secret"), Bit.HEARTBEAT, n=2, events=99, message="classified", app="vault"
            ),
            *alert(rule("lat"), 0, n=2, events=5, message="slow"),
            *alert(rule(GONE), 0, message="lost disk"),
            *alert(None, 0, message="orphan"),
        ],
    )
    icecream_deleted(pool, uid(GONE))
    return Run(team_id, run_id)


def test_hidden_folder_alert_403(
    sign_in: Callable[[str], TestClient], mock: respx.MockRouter, hidden: Run
) -> None:
    """GR-2: the viewer may not View `secret`'s folder. Its alert answers 403 with nothing of it;
    the alerts of a rule the viewer may View, of no rule and of a Deleted rule open."""
    mock_permissions(mock, VIEWABLE, API)
    mock_permissions(mock, [], DB)
    viewer = sign_in("Viewer")

    refused = viewer.get(f"/api/teams/{hidden.team_id}/alerts/{alert_id(hidden.run_id, 0)}")

    assert (refused.status_code, refused.json()) == (403, FOLDER_ACCESS)
    for text in ("classified", "Classified", "vault", "secret"):
        assert text not in refused.text
    lat = get(viewer, hidden.team_id, hidden.run_id, 2)
    assert values(lat)["environment"] == "production" and lat["rule"]["title"] == "Latency"
    # The letters are over every rule of the list (no View filter there): `secret` is A.
    assert lat["alert"]["letter"] == "B"
    assert get(viewer, hidden.team_id, hidden.run_id, 4)["alert"]["rule_deleted"] is True
    assert get(viewer, hidden.team_id, hidden.run_id, 5)["alert"]["no_rule"] is True


def test_admin_opens_every_folder(client: TestClient, hidden: Run) -> None:
    page = get(client, hidden.team_id, hidden.run_id, 0)

    assert page["alert"]["message"] == "classified"
    assert (page["rule"]["title"], values(page)["environment"]) == ("Classified rule", "vault")
    assert page["alert"]["letter"] == "A"  # `secret` is the loudest rule, so it is first


@pytest.fixture
def migrated_original(pool: WebDatabasePool, grafana: Grafana) -> Run:
    """`orig` was migrated and is gone from Grafana: it is named (Migrated), but the registry
    doesn't say where the original was."""
    team_id = team(pool, "Unknown Folder", API)
    grafana.serve([v2(rule("orig-v2"), "Payment errors v2", API)])
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=uid("orig"),
        original_title="Payment errors",
        created_uid=uid("orig-v2"),
        created_title="Payment errors v2",
        folder_uid=API,
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id=team_id,
    )
    return Run(team_id, publish(pool, team_id, "unknown", alert(rule("orig"), 0, n=2)))


def test_unknown_folder_fails_closed(
    sign_in: Callable[[str], TestClient], mock: respx.MockRouter, migrated_original: Run
) -> None:
    mock_permissions(mock, VIEWABLE, API)
    viewer = sign_in("Viewer")

    response = viewer.get(
        f"/api/teams/{migrated_original.team_id}/alerts/{alert_id(migrated_original.run_id, 0)}"
    )

    assert (response.status_code, response.json()) == (403, FOLDER_ACCESS)


def test_unknown_folder_opens_for_an_admin(client: TestClient, migrated_original: Run) -> None:
    page = get(client, migrated_original.team_id, migrated_original.run_id, 0)

    assert (page["rule"]["state"], page["alert"]["rule_migrated"]) == ("migrated", True)


def test_week_key_picks_the_week(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = team(pool, "Weeks", API)
    grafana.serve([v1(rule("lat"), "Latency", API)])
    old = publish(pool, team_id, "old", alert(rule("lat"), 0, message="old"), end=WEEK_1)
    new = publish(pool, team_id, "new", alert(rule("lat"), 0, message="new"))
    key = str(WEEK_1.date())

    page = get(client, team_id, old, 0, week=key)

    assert (page["alert"]["message"], page["week"]["latest"]) == ("old", False)
    assert page["week"]["key"] == key
    # An alert is of its own week: the latest week has no such alert, and the other way round.
    for run_id, query in ((old, {}), (new, {"week": key})):
        missing = client.get(f"/api/teams/{team_id}/alerts/{alert_id(run_id, 0)}", params=query)
        assert (missing.status_code, missing.json()["error"]) == (404, "not_found")
    assert get(client, team_id, new, 0)["week"]["latest"] is True


def test_unknown_team_week_and_no_week(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    some = alert_id(f"{AP}x", 0)
    missing = client.get(f"/api/teams/{AP}nobody/alerts/{some}", params={"week": "2020-01-05"})
    assert (missing.status_code, missing.json()) == (
        404,
        {"error": "not_found", "message": "Team not found."},
    )
    empty = team(pool, "Empty", API)
    assert client.get(f"/api/teams/{empty}/alerts/{some}").json() == {
        "error": "not_found",
        "message": "Alert not found.",
    }
    keyed = client.get(f"/api/teams/{empty}/alerts/{some}", params={"week": str(WEEK_1.date())})
    assert (keyed.status_code, keyed.json()["error"]) == (404, "week_not_found")
    team_id = team(pool, "One Week", API)
    run_id = publish(pool, team_id, "oneweek", alert(None, 0))
    unknown = client.get(
        f"/api/teams/{team_id}/alerts/{alert_id(run_id, 0)}", params={"week": "2020-01-05"}
    )
    assert (unknown.status_code, unknown.json()["error"]) == (404, "week_not_found")
