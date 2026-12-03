"""GET /api/teams/{id}/plan on a real SQL Server (`icecream_it`, or `SQL_TEST_DATABASE`), with
Grafana faked over HTTP.

Rows are written with the helpers of test_rules_route.py. Every id here starts `icecream-it-pl-`
and only those rows are deleted, before and after each test, so a run of another lane that shares
the database keeps its own. `test_plan_route_equals_mock` reads the local stack's database
(`icecream_local`, built by `local/stack.py up`) and writes nothing; it runs with
`ICECREAM_STACK=1`, and then an unreadable database or a missing team is a failure.
Run with `pytest -m integration -rs tests/integration/test_plan_route.py`.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.contract.models import Plan
from icecream.grafana.access import FolderViews
from icecream.plan import build_plan
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from icecream.states import LANES, Bit
from tests.conftest import GRAFANA, FakeClock, mock_permissions
from tests.fixtures.mock_checkout import RULES
from tests.integration.test_overview_route import local_pool, stack_rules
from tests.integration.test_rules_route import (
    PREFIX,
    WEEK_1,
    WEEK_2,
    Grafana,
    alert,
    client,  # noqa: F401 (a fixture: an org Admin)
    clock,  # noqa: F401 (a fixture)
    grafana,  # noqa: F401 (a fixture)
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
from tests.test_team_rules import snapshot as mock_snapshot

pytestmark = pytest.mark.integration

PL = f"{PREFIX}pl-"
API, DB = f"{PL}api", f"{PL}db"
VIEWABLE = [grant("View", builtInRole="Viewer")]


def clean(pool: WebDatabasePool) -> None:
    """Delete this file's rows only; test_rules_route.py's `pool` would take every `icecream-it-`."""
    with pool.connect() as db, db.transaction():
        like = {"p": f"{PL}%"}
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
    return make_team(pool, f"Icecream IT Pl {name}", *folders)


def rule(name: str) -> str:
    """A rule's short name, as `alert()` takes it: every rule uid here starts `icecream-it-pl-`."""
    return f"pl-{name}"


def v1_rule(name: str, folder: str = API) -> dict[str, Any]:
    return v1(rule(name), f"Rule {name}", folder)


def v2_rule(name: str, folder: str = API) -> dict[str, Any]:
    return v2(rule(name), f"Rule {name}", folder)


def publish(
    pool: WebDatabasePool, team_id: str, run: str, end: datetime, rows: list[dict[str, Any]]
) -> str:
    publish_run(pool, team_id, f"pl-{run}", end, rows)
    return f"{PL}{run}"


def migrate(pool: WebDatabasePool, original: str, copy: str, team_id: str) -> None:
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=f"{PREFIX}{rule(original)}",
        original_title=f"Rule {original}",
        created_uid=f"{PREFIX}{rule(copy)}",
        created_title=f"Rule {copy}",
        folder_uid=API,
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id=team_id,
    )


def read(client: TestClient, team_id: str, query: str = "") -> Any:
    return client.get(f"/api/teams/{team_id}/plan{query}")


def titles(rows: list[dict[str, Any]]) -> list[str]:
    return [row["rule"]["title"].removeprefix("Rule ") for row in rows]


def lanes(body: dict[str, Any]) -> dict[str, tuple[int, list[str]]]:
    return {c["lane"]: (c["total"], titles(c["rules"])) for c in body["lanes"]}


def test_the_plan_of_the_latest_week(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = team(pool, "Full", API, DB)
    grafana.serve(
        [
            v1_rule("lat"),
            v1_rule("disk", DB),
            v1_rule("noise"),
            v1_rule("orig"),
            v2_rule("orig-v2"),
            v2_rule("msg"),
            v2_rule("del"),
            v1_rule("quiet"),
        ]
    )
    migrate(pool, "orig", "orig-v2", team_id)
    rows = [
        *alert(rule("lat"), Bit.GENERIC_MESSAGE, n=2, cycles=3, events=10),
        *alert(rule("disk"), Bit.HEARTBEAT, cycles=2, events=50, app="db"),
        *alert(rule("disk"), 0, cycles=1, events=4, app="db"),
        *alert(rule("noise"), Bit.STUCK, cycles=4, events=7),
        *alert(rule("orig"), 0),
        *alert(rule("msg"), Bit.GENERIC_MESSAGE, schema="v2", n=3),
        *alert(rule("del"), Bit.HEARTBEAT, schema="v2"),
        *alert(None, Bit.STUCK),
    ]
    publish(pool, team_id, "full", WEEK_2, rows)

    response = read(client, team_id)

    assert response.status_code == 200
    body = response.json()
    assert body["alerts"] == 11
    assert body["week"]["key"] == str(WEEK_2.date()) and body["week"]["latest"] is True
    assert body["applications"] == ["app", "db"]
    # `orig` is migrated and `quiet` fired nothing; the alert with no rule is on no card.
    assert lanes(body) == {
        "delete_first": (1, ["disk"]),
        "fix_noise_first": (1, ["noise"]),
        "review_first": (1, ["lat"]),
        "ready_to_migrate": (0, []),
    }
    assert titles(body["start"]) == ["disk", "noise", "lat"]
    disk, lat = body["lanes"][0]["rules"][0], body["lanes"][2]["rules"][0]
    assert (disk["rule"]["alerts"], disk["cycles"], disk["events"]) == (2, 3, 54)
    assert (disk["todo"], disk["rule"]["state"]) == ("delete_rule", "delete_first")
    assert disk["rule"]["elsewhere"] == {"ready_to_migrate": 1}  # AP-3, not its own lane
    assert (lat["rule"]["alerts"], lat["cycles"], lat["events"], lat["todo"]) == (
        2,
        6,
        20,
        "fix_message",
    )
    assert titles(body["v2"]) == ["del", "msg"]  # to delete first, then a better message
    assert [row["todo"] for row in body["v2"]] == ["delete_rule", "fix_message"]
    assert (body["v2_alerts"], body["v2_meeting"]) == (4, 0)
    assert body["start"][0] == body["lanes"][0]["rules"][0]  # one card, in Start here and its lane


def test_lane_totals_equal_alerts(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """AP-2, W11: a lane's total is the distinct rules of the week whose state today is that lane
    (the Rules route says which), 8 cards at most, whatever a rule's alerts in other lanes."""
    team_id = team(pool, "Totals", API)
    quiet = [f"q{i}" for i in range(9)]
    grafana.serve(
        [
            *map(v1_rule, ("lat", "disk", "orig")),
            v2_rule("orig-v2"),
            *map(v1_rule, quiet),
        ]
    )
    migrate(pool, "orig", "orig-v2", team_id)
    rows = [
        *alert(rule("lat"), Bit.GENERIC_MESSAGE, n=2),
        *alert(rule("lat"), Bit.HEARTBEAT),  # a rule in two lanes counts once, in the first
        *alert(rule("disk"), Bit.HIDDEN_IN_PANEL),
        *alert(rule("orig"), 0),
        *alert(rule("lost"), Bit.HEARTBEAT, n=2),  # fired once and was deleted from Grafana
        *[row for name in quiet for row in alert(rule(name), 0, events=len(name))],
    ]
    publish(pool, team_id, "totals", WEEK_2, rows)

    plan = read(client, team_id).json()
    states = {
        row["uid"]: row["state"]
        for section in client.get(f"/api/teams/{team_id}/rules").json()["sections"]
        for row in section["rules"]
    }
    fired = {f"{PREFIX}{rule(name)}" for name in ("lat", "disk", "orig", *quiet)}

    assert {uid: states[uid] for uid in fired if states[uid] != "migrated"} == {
        f"{PREFIX}{rule('lat')}": "delete_first",
        f"{PREFIX}{rule('disk')}": "delete_first",
        **{f"{PREFIX}{rule(name)}": "ready_to_migrate" for name in quiet},
    }
    for column in plan["lanes"]:
        expected = [uid for uid in fired if states[uid] == column["lane"]]
        assert column["total"] == len(expected), column["lane"]
        assert len(column["rules"]) == min(8, column["total"])
    # Nine in Ready to migrate, eight shown; the sum is every v1 rule of the week not migrated.
    assert [c["total"] for c in plan["lanes"]] == [2, 0, 0, 9]
    assert len(plan["lanes"][3]["rules"]) == 8
    assert sum(c["total"] for c in plan["lanes"]) == len(fired) - 1
    # The section head: the rules of the lanes, and their alerts (lat 3, disk 1, nine quiet).
    assert (plan["lane_rules"], plan["lane_alerts"]) == (11, 13)


def test_the_section_head_equals_what_alerts_finds_in_the_four_lanes(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    """AP-2: "<n> rules that fired this week, <n> alerts" is the sum of the lanes' totals, and the
    alerts the Alerts route finds in the four lanes (every filter but the bucket off, hidden rows
    counted, GR-2) less the alerts with no rule, which Alerts puts in a lane and the plan on no
    card. The same for the caller who may not View a rule, and with an application."""
    team_id = team(pool, "Head", API, DB)
    grafana.serve(
        [
            *map(v1_rule, ("lat", "noise", "quiet", "orig")),
            v1_rule("disk", DB),
            v2_rule("orig-v2"),
            v2_rule("msg"),
        ]
    )
    migrate(pool, "orig", "orig-v2", team_id)
    publish(
        pool,
        team_id,
        "head",
        WEEK_2,
        [
            *alert(rule("lat"), Bit.GENERIC_MESSAGE, n=2, app="shop"),
            *alert(rule("lat"), Bit.HEARTBEAT, app="cart"),
            *alert(rule("disk"), Bit.HEARTBEAT, n=3, app="cart"),  # in DB: hidden from the viewer
            *alert(rule("noise"), Bit.STUCK, app="shop"),
            *alert(rule("quiet"), 0, n=2, app="shop"),
            *alert(rule("orig"), 0, app="shop"),  # migrated: in no lane
            *alert(rule("lost"), Bit.HEARTBEAT, app="shop"),  # deleted: in no lane
            *alert(rule("msg"), Bit.GENERIC_MESSAGE, schema="v2", app="shop"),
            *alert(None, Bit.STUCK, n=2, app="shop"),
        ],
    )
    mock_permissions(mock, VIEWABLE, API)
    mock_permissions(mock, [], DB)

    def in_lanes(caller: TestClient, app: str | None) -> int:
        """What Alerts finds in the four lanes: the `found` of each, every filter but bucket off."""
        found = 0
        for lane in LANES:
            query = {"fix": "false", "bucket": lane} | ({} if app is None else {"app": app})
            response = caller.get(f"/api/teams/{team_id}/alerts", params=query)
            assert response.status_code == 200, response.text
            found += response.json()["found"]["alerts"]
        return found

    def hidden(caller: TestClient, app: str | None) -> int:
        """The alerts of the week Alerts finds and the caller is not shown, with the app filter."""
        query = {"fix": "false"} | ({} if app is None else {"app": app})
        response = caller.get(f"/api/teams/{team_id}/alerts", params=query)
        assert response.status_code == 200, response.text
        body = response.json()
        return int(body["found"]["alerts"] - body["visible"])

    # The head counts every rule, hidden or not. The Viewer is first: the app keeps what a login
    # may View for 30 s, and an Admin's answers, all yes, would be the Viewer's after them.
    for role in ("Viewer", "Admin"):
        caller = sign_in(role)
        for app, rules_in_lanes, alerts_in_lanes, no_rule, disk in (
            (None, 4, 9, 2, 3),  # lat, disk, noise, quiet; 3 + 3 + 1 + 2
            ("shop", 3, 5, 2, 0),  # lat's two, noise's, quiet's two
            ("cart", 2, 4, 0, 3),  # lat's one, disk's three
            ("nobody", 0, 0, 0, 0),
        ):
            body = read(caller, team_id, "" if app is None else f"?app={app}").json()
            assert sum(c["total"] for c in body["lanes"]) == body["lane_rules"] == rules_in_lanes
            assert body["lane_alerts"] == alerts_in_lanes, app
            assert in_lanes(caller, app) == body["lane_alerts"] + no_rule, app
            # The Viewer is really one: disk's alerts are not shown to him. If a login's cached
            # answers made him an Admin the loop would prove nothing about hidden rules.
            assert hidden(caller, app) == (disk if role == "Viewer" else 0), (role, app)


def test_the_application_filter_counts_only_that_app(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """AP-5: the cards and the numbers come from the filtered alerts; the lane stays the rule's
    state today (RS-6); no alerts is no cards and `alerts` 0."""
    team_id = team(pool, "Apps", API)
    grafana.serve([v1_rule("lat"), v1_rule("other")])
    publish(
        pool,
        team_id,
        "apps",
        WEEK_2,
        [
            *alert(rule("lat"), Bit.HEARTBEAT, app="cart", events=9),
            *alert(rule("lat"), 0, app="shop", events=3, cycles=1),
            *alert(rule("other"), 0, app="cart", n=2),
        ],
    )

    shop = read(client, team_id, "?app=shop").json()
    cart = read(client, team_id, "?app=cart").json()
    nobody = read(client, team_id, "?app=nobody").json()

    assert (shop["alerts"], cart["alerts"]) == (1, 3)
    assert shop["applications"] == cart["applications"] == ["cart", "shop"]
    # `lat` is Delete first today, though its shop alert has no problem: that is the lane, and the
    # To do follows it; Start here orders by the shop alert, which is Ready to migrate.
    row = shop["lanes"][0]["rules"][0]
    assert lanes(shop) == {
        "delete_first": (1, ["lat"]),
        "fix_noise_first": (0, []),
        "review_first": (0, []),
        "ready_to_migrate": (0, []),
    }
    assert (row["rule"]["alerts"], row["cycles"], row["events"], row["todo"]) == (
        1,
        1,
        3,
        "delete_rule",
    )
    assert titles(shop["start"]) == ["lat"]
    assert lanes(cart)["delete_first"] == (1, ["lat"]) and lanes(cart)["ready_to_migrate"][0] == 1
    assert nobody["alerts"] == 0 and nobody["week"]["key"] == str(WEEK_2.date())
    assert (
        nobody["start"] == [] and nobody["v2"] == [] and nobody["applications"] == ["cart", "shop"]
    )
    assert [(c["total"], c["rules"]) for c in nobody["lanes"]] == [(0, [])] * 4


def test_an_old_week_is_planned_in_the_lanes_of_today(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """RS-6, W16: `lat` fired with heartbeats in the old week and is quiet now: its card is in
    Ready to migrate, and Start here, which orders by what that week's alerts show, lists it
    first. A rule migrated or deleted since is on no card."""
    team_id = team(pool, "Old", API)
    grafana.serve([v1_rule("lat"), v1_rule("moved"), v2_rule("moved-v2")])
    migrate(pool, "moved", "moved-v2", team_id)
    publish(
        pool,
        team_id,
        "old-1",
        WEEK_1,
        [
            *alert(rule("lat"), Bit.HEARTBEAT, n=3),
            *alert(rule("lost"), Bit.HEARTBEAT),
            *alert(rule("moved"), 0),
        ],
    )
    publish(pool, team_id, "old-2", WEEK_2, alert(rule("lat"), 0))

    old = read(client, team_id, f"?week={WEEK_1.date()}").json()
    new = read(client, team_id).json()

    assert old["week"]["latest"] is False and old["alerts"] == 5
    assert lanes(old) == {
        "delete_first": (0, []),
        "fix_noise_first": (0, []),
        "review_first": (0, []),
        "ready_to_migrate": (1, ["lat"]),
    }
    card = old["lanes"][3]["rules"][0]
    assert (card["todo"], card["rule"]["alerts"], card["rule"]["elsewhere"]) == (
        "migrate",
        3,
        {"delete_first": 3},
    )
    assert titles(old["start"]) == ["lat"]
    assert lanes(new)["ready_to_migrate"] == (1, ["lat"]) and new["week"]["latest"] is True


def test_unknown_week_404(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    team_id = team(pool, "Unknown Week", API)
    publish(pool, team_id, "unknown-w", WEEK_2, alert(rule("lat"), 0))

    response = read(client, team_id, "?week=2020-01-05")

    assert (response.status_code, response.json()["error"]) == (404, "week_not_found")
    assert read(client, team_id, f"?week={WEEK_2.date()}").status_code == 200
    missing = read(client, f"{PL}nobody")
    assert (missing.status_code, missing.json()["error"]) == (404, "not_found")
    assert missing.json()["message"] == "Team not found."


def test_a_team_with_no_week_is_the_empty_form(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """No week and no key is the empty form; a key is `week_not_found` all the same (W13)."""
    team_id = team(pool, "Empty", API)
    grafana.serve([v1_rule("lat"), v2_rule("cpu")])

    empty = read(client, team_id)
    keyed = read(client, team_id, f"?week={WEEK_1.date()}")

    assert empty.status_code == 200
    body = empty.json()
    assert (body["week"], body["applications"], body["alerts"], body["start"]) == (None, [], 0, [])
    assert body["v2"] == [] and [c["total"] for c in body["lanes"]] == [0, 0, 0, 0]
    assert (keyed.status_code, keyed.json()["error"]) == (404, "week_not_found")


def hidden_team(pool: WebDatabasePool, grafana: Grafana) -> str:
    team_id = team(pool, "Hidden", API, DB)
    grafana.serve([v1_rule("lat"), v1_rule("secret", DB), v2_rule("hush", DB)])
    publish(
        pool,
        team_id,
        "hidden-w",
        WEEK_2,
        [
            *alert(rule("secret"), Bit.HEARTBEAT, n=2),
            *alert(rule("lat"), Bit.GENERIC_MESSAGE),
            *alert(rule("hush"), Bit.GENERIC_MESSAGE, schema="v2"),
        ],
    )
    return team_id


def test_the_cards_leave_out_a_rule_the_caller_cannot_view(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    """GR-2, W4: a rule in a folder the caller may not View is on no card, in no list, and its
    title is nowhere; the lane totals and `alerts` still count it."""
    team_id = hidden_team(pool, grafana)
    mock_permissions(mock, VIEWABLE, API)
    mock_permissions(mock, [], DB)

    viewer = read(sign_in("Viewer"), team_id)

    body = viewer.json()
    assert lanes(body) == {
        "delete_first": (1, []),
        "fix_noise_first": (0, []),
        "review_first": (1, ["lat"]),
        "ready_to_migrate": (0, []),
    }
    assert titles(body["start"]) == ["lat"] and body["v2"] == []
    assert body["alerts"] == 4 and (body["v2_alerts"], body["v2_meeting"]) == (1, 0)
    assert "secret" not in viewer.text and "hush" not in viewer.text


def test_a_folder_that_cannot_be_checked_hides_its_rules(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = hidden_team(pool, grafana)
    for folder in (API, DB):
        mock.get(f"{GRAFANA}/api/access-control/folders/{folder}").respond(500)

    body = read(sign_in("Viewer"), team_id).json()

    assert [(c["total"], c["rules"]) for c in body["lanes"]] == [(1, []), (0, []), (1, []), (0, [])]
    assert body["start"] == [] and body["v2"] == [] and body["alerts"] == 4


def test_an_org_admin_sees_every_card(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    body = read(client, hidden_team(pool, grafana)).json()

    assert lanes(body)["delete_first"] == (1, ["secret"])
    assert titles(body["start"]) == ["secret", "lat"] and titles(body["v2"]) == ["hush"]


# The mock's `planPage` for each team (app.js, branch backup/icecream-spec), read by running it:
# Start here's rule ids, each lane's total and first cards (rule, alerts, cycles, events, To do),
# and the v2 rules. A card in Ready to migrate has no To do on the screen; its value is `migrate`.
CHECKOUT = {key: RULES[key].uid for key in ("disk", "restarts", "lat", "queue", "nodemem")}
CHECKOUT["q11"] = RULES["q11"].uid
MOCK_CHECKOUT: dict[str, Any] = {
    "alerts": 13,
    "start": [CHECKOUT[k] for k in ("disk", "restarts", "q11", "lat", "queue")],
    "lanes": [
        ("delete_first", 1, [(CHECKOUT["disk"], 3, 5, 555, "delete_rule")]),
        (
            "fix_noise_first",
            2,
            [
                (CHECKOUT["restarts"], 1, 28, 140, "fix_noise"),
                (CHECKOUT["q11"], 1, 19, 96, "fix_noise"),
            ],
        ),
        (
            "review_first",
            2,
            [
                (CHECKOUT["lat"], 2, 20, 182, "fix_message"),
                (CHECKOUT["queue"], 2, 10, 88, "fix_message"),
            ],
        ),
        ("ready_to_migrate", 1, [(CHECKOUT["nodemem"], 2, 8, 70, "migrate")]),
    ],
    "v2": [],
    "v2 alerts": (1, 1),
}
MOCK_DATA: dict[str, Any] = {
    "alerts": 221,
    "start": [
        "svc-heartbeat",
        "pipeline-finished",
        "kafka-consumer-lag",
        "ingest-latency",
        "job-failed-generic",
    ],
    "lanes": [
        (
            "delete_first",
            4,
            [
                ("svc-heartbeat", 24, 2364, 16041, "delete_rule"),
                ("pipeline-finished", 14, 1470, 14905, "delete_rule"),
                ("loader-started", 9, 947, 6071, "delete_rule"),
                ("wh-refresh-done", 6, 383, 2812, "delete_rule"),
            ],
        ),
        (
            "fix_noise_first",
            4,
            [
                ("kafka-consumer-lag", 12, 330, 2378, "fix_noise"),
                ("ingest-latency", 11, 137, 1379, "fix_noise"),
                ("wh-disk-pressure", 5, 5, 7014, "fix_noise"),
                ("replica-delay", 4, 151, 1396, "fix_noise"),
            ],
        ),
        (
            "review_first",
            5,
            [
                ("job-failed-generic", 22, 96, 784, "fix_message"),
                ("stream-backpressure", 10, 39, 320, "fix_message"),
                ("loader-error", 8, 43, 328, "fix_message"),
                ("sla-breach", 7, 30, 281, "add_runbook"),
                ("export-check", 6, 21, 197, "fix_message"),
            ],
        ),
        (
            "ready_to_migrate",
            6,
            [
                ("etl-duration", 16, 79, 535, "migrate"),
                ("dq-null-rate", 12, 44, 354, "migrate"),
                ("wh-query-errors", 9, 33, 314, "migrate"),
                ("stream-throughput", 8, 43, 316, "migrate"),
                ("schema-drift", 6, 36, 260, "migrate"),
                ("backfill-stalled", 4, 18, 168, "migrate"),
            ],
        ),
    ],
    "v2": ["ingest-node-alive", "consumer-stalled"],
    "v2 alerts": (20, 8),
}


def shape(plan: Plan) -> dict[str, Any]:
    return {
        "alerts": plan.alerts,
        "start": [row.rule.uid for row in plan.start],
        "lanes": [
            (
                column.lane,
                column.total,
                [
                    (row.rule.uid, row.rule.alerts, row.cycles, row.events, row.todo)
                    for row in column.rules
                ],
            )
            for column in plan.lanes
        ],
        "v2": [row.rule.uid for row in plan.v2],
        "v2 alerts": (plan.v2_alerts, plan.v2_meeting),
    }


def test_plan_route_equals_mock() -> None:
    """Checkout Platform and Data Pipelines, as the mock's `planPage` shows them, from the sample
    the local stack holds (the rules of Checkout are the mock's, those of Data Pipelines the ones
    its alerts name), through the code the route runs."""
    if os.environ.get("ICECREAM_STACK") != "1":
        pytest.skip("ICECREAM_STACK=1 is not set: the local stack's database is not read")
    local = local_pool()
    try:
        built = {}
        for team_id, fixed in (("checkout", mock_snapshot()), ("data", None)):
            _, weekly, rules, groups, week = stack_rules(local, team_id, fixed)
            built[team_id] = build_plan(
                rules,
                week,
                groups,
                True,
                FolderViews({}, admin=True),
                weekly.applications(week.run_id),
            )
    finally:
        local.dispose()

    assert shape(built["checkout"]) == MOCK_CHECKOUT
    assert shape(built["data"]) == MOCK_DATA
