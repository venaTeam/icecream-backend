"""GET /api/rules/{uid} on a real SQL Server (`icecream_it`, or `SQL_TEST_DATABASE`), with Grafana
faked over HTTP. Rows, prefix and clean-up are those of test_rules_route.py.

Run with `pytest -m integration -rs tests/integration/test_rule_page.py`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.registry.store import SqlRegistry
from icecream.states import Bit
from tests.conftest import GRAFANA, FakeClock, mock_permissions
from tests.integration.test_rules_route import (
    API,
    DB,
    PREFIX,
    RUN,
    SHARED,
    WEEK_1,
    WEEK_2,
    Grafana,
    alert,
    client,  # noqa: F401 (a fixture: an org Admin)
    clock,  # noqa: F401 (a fixture)
    grafana,  # noqa: F401 (a fixture)
    icecream_deleted,
    make_team,
    pool,  # noqa: F401 (a fixture)
    publish,
    read,
    rules_of,
    sign_in,  # noqa: F401 (a fixture)
    sql_settings,  # noqa: F401 (a fixture)
    v1,
    v2,
)
from tests.test_permissions import grant

pytestmark = pytest.mark.integration

VIEWABLE = [grant("View", builtInRole="Viewer")]
MESSAGE = '<b>{{ $labels.x }}</b> "quoted"'
FULL = {
    "application": "Checkout",
    "object": "gateway",
    "severity": "critical",
    "site": "dc1",
    "environment": "prod",
    "operator": "ops-1",
}


def labelled(
    rule: dict[str, Any], labels: dict[str, str], annotations: dict[str, str] | None = None
) -> dict[str, Any]:
    return {**rule, "labels": labels, "annotations": annotations or {}}


def get(http: TestClient, team_id: str, uid: str, query: str = "") -> Any:
    return http.get(f"/api/rules/{PREFIX}{uid}?team={team_id}{query}")


def registry_of(db: WebDatabasePool) -> SqlRegistry:
    return SqlRegistry(db, FakeClock())


def migrate(
    db: WebDatabasePool,
    team_id: str,
    original: str,
    copy: str,
    *,
    original_title: str = "Payment errors",
    copy_title: str = "Payment errors v2",
    folder: str = API,
    via: str = "clone",
) -> None:
    registry_of(db).record_migration(
        original_uid=f"{PREFIX}{original}",
        original_title=original_title,
        created_uid=f"{PREFIX}{copy}",
        created_title=copy_title,
        folder_uid=folder,
        deleted_original=via == "clone-and-delete",
        created_via=via,
        migrated_by="alice",
        team_id=team_id,
    )


def paths(mock: respx.MockRouter, start: int = 0) -> list[str]:
    """The paths of the Grafana calls made since call `start`."""
    return [call.request.url.path for call in mock.calls[start:]]


# One rule at a time.


def test_rule_page_reads_the_rule_once_and_never_a_list(
    client: TestClient,  # noqa: F811
    mock: respx.MockRouter,
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
) -> None:
    """`broker` fired from SHARED, a folder the team didn't add: its page reads it once, its
    folder's title once, and never SHARED's rules or the full list."""
    team_id = make_team(pool, "Icecream IT One Read", API)
    grafana.serve([v1("lat", "Checkout latency", API), v1("broker", "Kafka broker down", SHARED)])
    publish(pool, team_id, "or-w", WEEK_2, alert("broker", 0, message="Broker down"))
    start = len(mock.calls)

    response = get(client, team_id, "broker")

    assert response.status_code == 200, response.text
    called = paths(mock, start)
    assert called.count(f"/api/v1/provisioning/alert-rules/{PREFIX}broker") == 1
    assert "/api/v1/provisioning/alert-rules" not in called
    assert not any("ruler" in path and SHARED in path for path in called)
    rule = response.json()["rule"]
    assert (rule["title"], rule["folder"]["uid"]) == ("Kafka broker down", SHARED)
    assert rule["folder"]["title"] == "Shared Infra"  # not a team folder: `get_folder`


@pytest.fixture
def copy_elsewhere(pool: WebDatabasePool, grafana: Grafana) -> str:  # noqa: F811
    """`orig` was migrated plain into SHARED, a folder the team didn't add, and the copy was then
    deleted directly in Grafana. Returns the team's id."""
    team_id = make_team(pool, "Icecream IT Copy Elsewhere", API)
    grafana.serve([v1("orig", "Payment errors", API)])
    migrate(pool, team_id, "orig", "orig-v2", folder=SHARED)
    publish(pool, team_id, "ce-w", WEEK_2, alert("orig", 0))
    return team_id


def test_copy_outside_the_folders_deleted_in_grafana_answers_rule_deleted(
    client: TestClient,  # noqa: F811
    copy_elsewhere: str,
) -> None:
    """Review Focus 4: Icecream didn't delete it, so lists still count it; opened, it is gone."""
    response = get(client, copy_elsewhere, "orig-v2")

    assert (response.status_code, response.json()["error"]) == (404, "rule_deleted")


def test_its_original_shows_not_migrated(
    client: TestClient,  # noqa: F811
    copy_elsewhere: str,
) -> None:
    """Review Focus 4: the list keeps the registry's Migrated; the original's page asks Grafana
    for the copy (`live_copy`) and shows it not migrated, so it can be migrated again."""
    assert rules_of(read(client, copy_elsewhere))["orig"]["state"] == "migrated"

    response = get(client, copy_elsewhere, "orig")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["migration"]["migrated"] is None
    assert (body["rule"]["state"], body["rule"]["migrated"]) == ("ready_to_migrate", None)


def test_copy_in_a_team_folder_deleted_in_grafana_shows_deleted_after_the_ttl(
    client: TestClient,  # noqa: F811
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
    clock: FakeClock,  # noqa: F811
) -> None:
    """Review Focus 4: a copy in the team's folder, deleted directly in Grafana, is Deleted on
    the team's next read; its page answers `rule_deleted` and its original is not migrated."""
    team_id = make_team(pool, "Icecream IT Copy Here", API)
    grafana.serve([v1("orig", "Payment errors", API), v2("orig-v2", "Payment errors v2", API)])
    migrate(pool, team_id, "orig", "orig-v2")
    publish(pool, team_id, "ch-w", WEEK_2, alert("orig", 0))
    assert rules_of(read(client, team_id))["orig"]["state"] == "migrated"

    grafana.serve([v1("orig", "Payment errors", API)])
    clock.advance(61)
    listed = rules_of(read(client, team_id))
    copy = get(client, team_id, "orig-v2")
    original = get(client, team_id, "orig").json()

    assert "orig-v2" not in listed and listed["orig"]["state"] == "ready_to_migrate"
    assert (copy.status_code, copy.json()["error"]) == (404, "rule_deleted")
    assert (original["migration"]["migrated"], original["rule"]["state"]) == (
        None,
        "ready_to_migrate",
    )


# The migration block.


def test_migrated_page(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:  # noqa: F811
    team_id = make_team(pool, "Icecream IT Migrated", API)
    grafana.serve([v1("orig", "Payment errors", API), v2("orig-v2", "Payment errors v2", API)])
    migrate(pool, team_id, "orig", "orig-v2")
    publish(pool, team_id, "mig-w", WEEK_2, alert("orig", Bit.GENERIC_MESSAGE))

    response = get(client, team_id, "orig")

    assert response.status_code == 200
    page = response.json()
    migration = page["migration"]
    assert migration["original"] is None and migration["new"] is False
    assert set(migration["migrated"]) == {"copy_uid", "copy_title", "migrated_at"}
    assert migration["migrated"]["copy_uid"] == f"{PREFIX}orig-v2"
    assert migration["migrated"]["copy_title"] == "Payment errors v2"
    assert datetime.fromisoformat(migration["migrated"]["migrated_at"]).year >= 2026
    assert (page["rule"]["state"], page["rule"]["uid"]) == ("migrated", f"{PREFIX}orig")
    # Nobody who migrated it is named, and no field is called for one (LM-2).
    assert "alice" not in response.text and "migrated_by" not in response.text


def test_copy_page(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:  # noqa: F811
    team_id = make_team(pool, "Icecream IT Copy", API)
    grafana.serve([v1("orig", "Payment errors", API), v2("orig-v2", "Payment errors v2", API)])
    migrate(pool, team_id, "orig", "orig-v2")
    publish(pool, team_id, "cp-w", WEEK_2, alert("orig-v2", 0, schema="v2"))

    page = get(client, team_id, "orig-v2").json()

    assert page["migration"] == {
        "migrated": None,
        "original": {"uid": f"{PREFIX}orig", "title": "Payment errors"},
        "new": False,
    }
    assert page["rule"]["copy_of"] == page["migration"]["original"]


def test_new_page(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:  # noqa: F811
    team_id = make_team(pool, "Icecream IT New", API)
    grafana.serve([v2("fresh", "Brand new", API)])
    registry_of(pool).record_migration(
        original_uid=None,
        original_title=None,
        created_uid=f"{PREFIX}fresh",
        created_title="Brand new",
        folder_uid=API,
        deleted_original=False,
        created_via="create",
        migrated_by=None,
        team_id=team_id,
    )

    response = get(client, team_id, "fresh")  # it has not fired: the team has no week at all

    assert response.status_code == 200
    assert response.json()["migration"] == {"migrated": None, "original": None, "new": True}


# The alerts and what to fix.


def test_no_alerts(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:  # noqa: F811
    team_id = make_team(pool, "Icecream IT Quiet", API)
    grafana.serve([v1("lat", "Checkout latency", API), v1("quiet", "Quiet rule", API)])
    publish(pool, team_id, "q-w", WEEK_2, alert("lat", Bit.HEARTBEAT))

    page = get(client, team_id, "quiet").json()

    assert (page["alerts"], page["what_to_fix"], page["rule"]["alerts"]) == ([], [], 0)
    assert page["rule"]["state"] == "ready_to_migrate"


def test_a_team_with_no_week_has_a_page_with_no_alerts(
    client: TestClient,  # noqa: F811
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
) -> None:
    team_id = make_team(pool, "Icecream IT No Week", API)
    grafana.serve([v1("lat", "Checkout latency", API)])

    response = get(client, team_id, "lat")

    assert response.status_code == 200 and response.json()["alerts"] == []
    assert get(client, team_id, "lat", "&week=2026-11-30").json()["error"] == "week_not_found"


def test_alerts_most_events_first_with_a_lane_or_a_category(
    client: TestClient,  # noqa: F811
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
) -> None:
    team_id = make_team(pool, "Icecream IT Alerts", API)
    grafana.serve([v1("old", "V1 rule", API), v2("new", "V2 rule", API)])
    publish(
        pool,
        team_id,
        "al-w",
        WEEK_2,
        [
            *alert("old", Bit.HEARTBEAT, events=3, message="Heartbeat", component="db"),
            *alert("old", Bit.GENERIC_MESSAGE, events=9, message="Disk is full", app="shop"),
            *alert("old", 0, events=6, checked=False, cycles=None),
            *alert("old", 0, events=100, schema="v2"),  # a v2 alert of a v1 rule: its category
            *alert("new", Bit.GENERIC_MESSAGE, events=2, schema="v2"),
            *alert("new", 0, events=8, schema="v2", checked=False),
            *alert("new", 0, events=1, schema="v2"),
            *alert("other", Bit.STUCK, events=50),  # another rule's alert
        ],
    )

    old = get(client, team_id, "old").json()
    new = get(client, team_id, "new").json()

    assert [(a["events"], a["lane"], a["category"]) for a in old["alerts"]] == [
        (100, None, "meets_standard"),
        (9, "review_first", None),
        (6, "ready_to_migrate", None),
        (3, "delete_first", None),
    ]
    first = old["alerts"][1]
    assert (first["message"], first["application"], first["component"], first["cycles"]) == (
        "Disk is full",
        "shop",
        "",
        2,
    )
    assert len(first["alert_id"]) == 64 and int(first["alert_id"], 16) >= 0  # hex
    assert old["alerts"][2]["cycles"] is None
    assert [(a["events"], a["lane"], a["category"]) for a in new["alerts"]] == [
        (8, None, "not_checked"),
        (2, None, "better_message"),
        (1, None, "meets_standard"),
    ]
    assert old["rule"]["alerts"] == 4 and old["rule"]["state"] == "delete_first"


def test_what_to_fix_is_the_open_problems_of_the_weeks_alerts(
    client: TestClient,  # noqa: F811
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
) -> None:
    team_id = make_team(pool, "Icecream IT Fix", API)
    grafana.serve([v1("lat", "Checkout latency", API)])
    publish(
        pool,
        team_id,
        "fx-old",
        WEEK_1,
        alert("lat", Bit.CRITICAL_NO_RUNBOOK, n=2, events=4),
    )
    publish(
        pool,
        team_id,
        "fx-new",
        WEEK_2,
        [
            *alert("lat", Bit.GENERIC_MESSAGE | Bit.STUCK, events=7),
            *alert("lat", Bit.HEARTBEAT, events=2),
        ],
    )

    latest = get(client, team_id, "lat").json()
    older = get(client, team_id, "lat", f"&week={WEEK_1.date()}").json()

    assert latest["what_to_fix"] == ["heartbeat", "stuck", "generic_message"]
    assert [a["events"] for a in latest["alerts"]] == [7, 2]
    assert older["what_to_fix"] == ["critical_no_runbook"]
    assert [a["events"] for a in older["alerts"]] == [4, 4]
    assert older["rule"]["state"] == latest["rule"]["state"] == "delete_first"  # today's (RS-6)
    unknown = get(client, team_id, "lat", f"&week={date(2026, 1, 1)}")
    assert (unknown.status_code, unknown.json()["error"]) == (404, "week_not_found")


# The labels.


def test_labels_only_set_in_order(
    client: TestClient,  # noqa: F811
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
) -> None:
    team_id = make_team(pool, "Icecream IT Labels", API)
    old = labelled(
        v1("old", "V1 rule", API),
        {**FULL, "environment": "", "team": "ops"},  # an empty value is not set
        {"message": "Disk is full", "runbook": "https://example.test/runbook"},
    )
    del old["labels"]["site"]  # not set at all
    new = labelled(
        v2("new", "V2 rule", API),
        {
            "Appchi - checkout": "true",
            "component": "gateway",
            "object": "ignored by a v2 rule",
            "application": "Checkout",
            "operator": "ignored too",
            "site": "dc2",
        },
        {"message": "CPU is high"},
    )
    full = labelled(v1("full", "Full rule", API), FULL, {"message": "Everything is set"})
    full_v2 = labelled(
        v2("full-v2", "Full v2 rule", API),
        {**FULL, "component": "gateway", "Appchi - checkout": "true"},
        {"message": "Everything is set"},
    )
    grafana.serve(
        [old, new, full, full_v2, labelled(v1("bare", "Bare rule", API), {"team": "ops"})]
    )

    def names(uid: str) -> list[tuple[str, str]]:
        return [
            (label["name"], label["value"]) for label in get(client, team_id, uid).json()["labels"]
        ]

    assert names("old") == [
        ("application", "Checkout"),
        ("object", "gateway"),
        ("severity", "critical"),
        ("message", "Disk is full"),
        ("operator", "ops-1"),
    ]
    assert names("new") == [
        ("application", "Checkout"),
        ("component", "gateway"),
        ("site", "dc2"),
        ("message", "CPU is high"),
        ("operator", "Appchi - checkout"),  # the label's key: its value is "true"
    ]
    assert names("bare") == []
    every_name = ["application", "severity", "site", "environment", "message", "operator"]
    assert [name for name, _ in names("full")] == [
        "application",
        "object",
        *every_name[1:],
    ]
    assert [name for name, _ in names("full-v2")] == [
        "application",
        "component",
        *every_name[1:],
    ]


def test_values_verbatim(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:  # noqa: F811
    team_id = make_team(pool, "Icecream IT Verbatim", API)
    grafana.serve(
        [
            labelled(
                v1("lat", "Checkout latency", API),
                {**FULL, "application": "  <i>Checkout</i> & co  "},
                {"message": MESSAGE},
            )
        ]
    )
    publish(pool, team_id, "vb-w", WEEK_2, alert("lat", 0, message=MESSAGE))

    page = get(client, team_id, "lat").json()

    values = {label["name"]: label["value"] for label in page["labels"]}
    assert values["message"] == MESSAGE  # escaping is the frontend's
    assert values["application"] == "  <i>Checkout</i> & co  "
    assert page["alerts"][0]["message"] == MESSAGE


# The errors.


def test_deleted_rule_page(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:  # noqa: F811
    """Icecream deleted `lost`: 404. `ghost` fired and no team folder holds it: the list doesn't
    call it Deleted (it may live in a folder the team didn't add), but opened, Grafana has no such
    rule: 404 too."""
    team_id, lost = make_team(pool, "Icecream IT Deleted", API), f"lost-{RUN}"
    grafana.serve([v1("lat", "Checkout latency", API)])
    publish(
        pool,
        team_id,
        "dl-w",
        WEEK_2,
        [*alert(lost, Bit.HEARTBEAT), *alert("ghost", 0, message="Broker down"), *alert("lat", 0)],
    )
    icecream_deleted(pool, f"{PREFIX}{lost}")

    response = get(client, team_id, lost)

    assert response.status_code == 404
    assert response.json() == {"error": "rule_deleted", "message": "This rule was deleted."}
    assert get(client, team_id, "lat").status_code == 200
    assert rules_of(read(client, team_id))["ghost"]["title"] == "Broker down"
    ghost = get(client, team_id, "ghost")
    assert (ghost.status_code, ghost.json()["error"]) == (404, "rule_deleted")


def test_a_deleted_rule_with_a_live_copy_still_has_a_page(
    client: TestClient,  # noqa: F811
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
) -> None:
    team_id = make_team(pool, "Icecream IT Gone Original", API)
    grafana.serve([v2("kept-v2", "Kept v2", API)])
    migrate(pool, team_id, "kept", "kept-v2", original_title="Kept rule", via="clone-and-delete")
    publish(pool, team_id, "go-w", WEEK_2, alert("kept", Bit.HEARTBEAT))

    response = get(client, team_id, "kept")

    assert response.status_code == 200
    page = response.json()
    assert (page["rule"]["state"], page["rule"]["title"]) == ("migrated", "Kept rule")
    assert page["labels"] == []  # there is no live rule to read them from
    assert page["migration"]["migrated"]["copy_uid"] == f"{PREFIX}kept-v2"


def test_unknown_rule_404(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:  # noqa: F811
    """A rule Grafana doesn't have is 404 `rule_deleted` (it is opened by one read, as Grafana's
    page). `shared` is not this team's (not in its folders, never fired, not made here), but
    Grafana has it and the caller may View it: it opens, with the team's state, as its form does."""
    team_id = make_team(pool, "Icecream IT Unknown", API)
    grafana.serve([v1("lat", "Checkout latency", API), v1("shared", "Shared rule", SHARED)])
    publish(pool, team_id, "un-w", WEEK_2, alert("lat", 0))

    response = get(client, team_id, "nothing")
    assert response.status_code == 404
    assert response.json() == {"error": "rule_deleted", "message": "This rule was deleted."}
    shared = get(client, team_id, "shared").json()
    assert (shared["rule"]["title"], shared["rule"]["alerts"]) == ("Shared rule", 0)
    unknown_team = get(client, f"{PREFIX}nobody", "lat")
    assert (unknown_team.status_code, unknown_team.json()["error"]) == (404, "not_found")
    assert unknown_team.json()["message"] == "Team not found."
    missing = client.get(f"/api/rules/{PREFIX}lat")
    assert (missing.status_code, missing.json()["fields"]) == (
        422,
        {"query.team": "Field required"},
    )


def test_no_view_403(
    sign_in: Callable[[str], TestClient],  # noqa: F811
    mock: respx.MockRouter,
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
) -> None:
    team_id = make_team(pool, "Icecream IT No View", API, DB)
    grafana.serve(
        [
            labelled(v1("lat", "Checkout latency", API), FULL, {"message": MESSAGE}),
            v1("disk", "Postgres disk", DB),
        ]
    )
    publish(
        pool, team_id, "nv-w", WEEK_2, [*alert("lat", 0, message="Secret text"), *alert("disk", 0)]
    )
    mock_permissions(mock, [], API)
    mock_permissions(mock, VIEWABLE, DB)
    viewer = sign_in("Viewer")

    refused = get(viewer, team_id, "lat")

    assert refused.status_code == 403
    assert refused.json() == {
        "error": "folder_access",
        "message": "Some details require Grafana folder access.",
    }
    for text in ("Checkout latency", "Checkout API", "gateway", MESSAGE, "Secret text", "ops-1"):
        assert text not in refused.text
    assert get(viewer, team_id, "disk").status_code == 200  # the other folder is viewable


def test_a_view_check_that_fails_is_a_502(
    sign_in: Callable[[str], TestClient],  # noqa: F811
    mock: respx.MockRouter,
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
) -> None:
    team_id = make_team(pool, "Icecream IT Check Fails", API)
    grafana.serve([labelled(v1("lat", "Checkout latency", API), FULL)])
    mock.get(f"{GRAFANA}/api/access-control/folders/{API}").respond(500)
    mock.get(f"{GRAFANA}/api/folders/{API}").respond(200, json={})

    refused = get(sign_in("Viewer"), team_id, "lat")

    # "No access" must mean Grafana said so (`open_rule`): a check that can't be made is 502.
    assert (refused.status_code, refused.json()["error"]) == (502, "grafana_unavailable")
    assert "ops-1" not in refused.text


def test_a_copy_names_an_original_only_where_its_folder_is_viewable(
    sign_in: Callable[[str], TestClient],  # noqa: F811
    mock: respx.MockRouter,
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
) -> None:
    """The caller may View API, not SHARED: a rule there has no title, on this page or another."""
    team_id = make_team(pool, "Icecream IT Hidden Pair", API)
    grafana.serve(
        [
            v1("secret", "Secret payroll alert", SHARED),
            v2("secret-v2", "Public copy", API),
            v1("plain", "Plain rule", API),
            v2("plain-v2", "Secret copy title", SHARED),
        ]
    )
    migrate(pool, team_id, "secret", "secret-v2", original_title="Secret payroll alert")
    migrate(pool, team_id, "plain", "plain-v2", copy_title="Secret copy title", folder=SHARED)
    publish(pool, team_id, "hp-w", WEEK_2, [*alert("secret", 0), *alert("plain", 0)])
    mock_permissions(mock, VIEWABLE, API)
    mock_permissions(mock, [], SHARED)
    viewer = sign_in("Viewer")

    copy = get(viewer, team_id, "secret-v2")
    original = get(viewer, team_id, "plain")

    assert copy.status_code == 200 and original.status_code == 200
    assert copy.json()["migration"]["original"] is None
    assert original.json()["migration"]["migrated"]["copy_title"] == f"{PREFIX}plain-v2"
    assert "Secret payroll alert" not in copy.text and "Secret copy title" not in original.text
    assert get(viewer, team_id, "secret").status_code == 403


@pytest.fixture
def plain_clone(pool: WebDatabasePool, grafana: Grafana) -> str:  # noqa: F811
    """`secret` was cloned plain into API and then deleted: the record's folder is the copy's, so
    where it was is unknown. Returns the team's id."""
    team_id = make_team(pool, "Icecream IT Plain Clone", API)
    grafana.serve([v2("copy-v2", "Copy v2", API)])
    migrate(pool, team_id, "secret", "copy-v2", original_title="Secret payroll alert")
    publish(pool, team_id, "pc-w", WEEK_2, alert("secret", Bit.HEARTBEAT))
    return team_id


def test_an_org_admin_sees_the_page_of_a_gone_plain_clone_original(
    client: TestClient,  # noqa: F811
    plain_clone: str,
) -> None:
    """An org Admin may View every folder, an unknown one too."""
    original = get(client, plain_clone, "secret")
    copy = get(client, plain_clone, "copy-v2")

    assert original.status_code == 200
    assert original.json()["rule"]["title"] == "Secret payroll alert"
    assert original.json()["labels"] == []
    assert copy.json()["migration"]["original"] == {
        "uid": f"{PREFIX}secret",
        "title": "Secret payroll alert",
    }


@pytest.mark.parametrize("role", ["Viewer", "Editor"])
def test_an_editor_or_viewer_cannot_open_a_gone_plain_clone_original(
    sign_in: Callable[[str], TestClient],  # noqa: F811
    mock: respx.MockRouter,
    plain_clone: str,
    role: str,
) -> None:
    mock_permissions(mock, VIEWABLE, API)
    signed_in = sign_in(role)

    original = get(signed_in, plain_clone, "secret")
    copy = get(signed_in, plain_clone, "copy-v2")

    assert (original.status_code, original.json()["error"]) == (403, "folder_access")
    assert "Secret payroll alert" not in original.text
    assert copy.status_code == 200 and copy.json()["migration"]["original"] is None
    assert "Secret payroll alert" not in copy.text


# Grafana down.


def test_grafana_down_uses_last_list(
    client: TestClient,  # noqa: F811
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
    clock: FakeClock,  # noqa: F811
) -> None:
    """The team's folders fail: the page is the rule, read on open, with the team's last read
    (stale). Grafana down altogether: the rule can't be opened, 502; the list is stale."""
    team_id = make_team(pool, "Icecream IT Down", API)
    grafana.serve([labelled(v1("lat", "Checkout latency", API), FULL, {"message": MESSAGE})])
    publish(pool, team_id, "dn-w", WEEK_2, [*alert("lat", 0), *alert("ghost", Bit.HEARTBEAT)])
    first = get(client, team_id, "lat").json()
    assert first["stale"] is False

    grafana.rules.mock(side_effect=None, return_value=httpx.Response(500))
    clock.advance(61)  # the team's read is 61 s old
    second = get(client, team_id, "lat")

    assert second.status_code == 200
    page = second.json()
    assert page["stale"] is True and page["as_of"] == first["as_of"]
    assert page["labels"] == first["labels"] and page["rule"]["title"] == "Checkout latency"

    grafana.down()
    down = get(client, team_id, "lat")
    assert (down.status_code, down.json()["error"]) == (502, "grafana_unavailable")
    assert "Checkout latency" not in down.text and MESSAGE not in down.text
    listed = read(client, team_id)
    assert listed.status_code == 200 and listed.json()["stale"] is True


def test_grafana_down_with_no_read_yet_is_503(
    client: TestClient,  # noqa: F811
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
) -> None:
    """The rule reads, but the team's folders never did: no rules to answer with (LM-3)."""
    team_id = make_team(pool, "Icecream IT No List", API)
    grafana.serve([v1("lat", "Checkout latency", API)])
    grafana.rules.mock(side_effect=None, return_value=httpx.Response(500))

    response = get(client, team_id, "lat")

    assert (response.status_code, response.json()["error"]) == (503, "grafana_unavailable")


# Logs.


def test_nothing_of_the_rule_is_logged(
    client: TestClient,  # noqa: F811
    pool: WebDatabasePool,  # noqa: F811
    grafana: Grafana,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    team_id = make_team(pool, "Icecream IT Logs", API)
    grafana.serve(
        [labelled(v1("lat", "Checkout latency", API), FULL, {"message": "sk-ANNOTATION text"})]
    )
    publish(pool, team_id, "lg-w", WEEK_2, alert("lat", 0, message="sk-ALERT message"))

    assert get(client, team_id, "lat").status_code == 200
    assert get(client, team_id, "nothing").status_code == 404

    logged = caplog.text + capsys.readouterr().err
    for secret in ("sk-ANNOTATION", "sk-ALERT", "ops-1", "gateway"):
        assert secret not in logged
