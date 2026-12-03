"""The same counts on every weekly screen (ICE-16) on a real SQL Server (`icecream_it`, or
`SQL_TEST_DATABASE`), with Grafana faked over HTTP.

Each sample team is read for its latest and an older week, with every application and with two of
its own, as an org Admin and as a Viewer who may not View some folders. The Overview, the Action
plan, the Rules screen, the tabs and the Alerts screen answer, and their numbers are compared
(OV-4, AP-2, FR-5, GR-2): what the Overview and the plan count is what Alerts finds, and what Rules
says is the rules' state is what the Overview's boxes say. Every disagreement of one read is
reported together.

The sample teams are two made here (a Checkout-like and a pipelines-like one with every state,
lane, category and problem; rows, prefix `icecream-it-pl-` and clean-up as test_plan_route.py) and,
with `ICECREAM_STACK=1`, those of the local stack's `icecream_local` (checkout, data, batch,
payments), which the test only reads: the stack has no Grafana, so the rules are the ones its
alerts and migrations name (see `stack_world`).
Run with `pytest -m integration -rs tests/integration/test_counts_agree.py`.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

import os
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from typing import Any

import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.main import create_app
from icecream.states import LANES, PROBLEM_OF, STATE_ORDER, Bit
from tests.conftest import FakeClock, grafana_rule, login, mock_login, mock_permissions
from tests.fakes import MemorySessionStore
from tests.integration.test_overview_route import local_pool
from tests.integration.test_plan_route import (
    API,
    DB,
    VIEWABLE,
    migrate,
    pool,  # noqa: F401 (a fixture)
    publish,
    rule,
    team,
    v1_rule,
    v2_rule,
)
from tests.integration.test_rules_route import (
    WEEK_1,
    WEEK_2,
    Grafana,
    alert,
    clock,  # noqa: F401 (a fixture)
    grafana,  # noqa: F401 (a fixture)
    sign_in,  # noqa: F401 (a fixture)
    sql_settings,  # noqa: F401 (a fixture)
)

pytestmark = pytest.mark.integration

STATES = (*STATE_ORDER, "deleted")
PROBLEMS = tuple(PROBLEM_OF.values())
G, H, S, F, R = (
    Bit.GENERIC_MESSAGE,
    Bit.HEARTBEAT,
    Bit.STUCK,
    Bit.FLAPPING,
    Bit.CRITICAL_NO_RUNBOOK,
)


@dataclass
class Sample:
    """A team: its Grafana rules, its migrations (original, copy) and the alerts of each week."""

    rules: list[dict[str, Any]]
    migrations: list[tuple[str, str]]
    weeks: dict[str, list[dict[str, Any]]]  # "old" and "latest"


def checkout() -> Sample:
    """A rule in two lanes, one alert with two problems, rules of the folder the Viewer may not
    View, a migrated rule, a v1 alert of a rule that is v2 now, a Deleted rule, every v2 category
    and alerts with no rule."""
    weeks = {
        "old": [
            *alert(rule("lat"), G, app="shop"),
            *alert(rule("noise"), S, n=2, app="cart"),
            *alert(rule("orig"), H, app="shop"),  # migrated since: it counts in Already migrated
            *alert(rule("disk"), 0, app="cart"),
            *alert(rule("lost"), H, app="shop"),
            *alert(rule("cpu"), G, schema="v2", app="shop"),
            *alert(None, 0, app="cart"),
        ],
        "latest": [
            *alert(rule("lat"), G, n=2, app="shop"),
            *alert(rule("lat"), H, app="cart"),
            *alert(rule("noise"), S, app="shop"),
            *alert(rule("noise"), F, n=2, app="cart"),
            *alert(rule("rev"), R, app="shop"),
            *alert(rule("quiet"), 0, n=2, app="shop"),
            *alert(rule("hid"), Bit.HIDDEN_IN_PANEL | G, app="cart"),
            *alert(rule("disk"), H, n=3, app="cart"),  # DB: hidden from the Viewer
            *alert(rule("orig"), 0, app="shop"),
            *alert(rule("sw"), 0, app="shop"),
            *alert(rule("lost"), H, n=2, events=50, app="shop"),  # Deleted, and the loudest
            *alert(rule("cpu"), 0, schema="v2", app="shop"),
            *alert(rule("cpu"), 0, schema="v2", checked=False, app="cart"),
            *alert(rule("cpu"), G, schema="v2", app="cart"),
            *alert(rule("cpu"), H, schema="v2", app="shop"),
            *alert(None, S, n=2, app="shop"),
            *alert(None, 0, app="cart"),
            *alert(None, 0, schema="v2", app="cart"),
        ],
    }
    return Sample(
        [
            *map(v1_rule, ("lat", "noise", "rev", "quiet", "hid", "orig", "idle")),
            v1_rule("disk", DB),
            v2_rule("orig-v2"),
            v2_rule("cpu"),
            v2_rule("sw"),  # sends to Appchi V2 now, its alerts are v1
        ],
        [("orig", "orig-v2")],
        weeks,
    )


def pipelines() -> Sample:
    """No cycles in some alerts, two migrations, a v2 rule that is gone, a v1 rule that never
    fired and one that fired in the old week only."""
    weeks = {
        "old": [
            *alert(rule("etl"), H, n=2, cycles=None, app="shop"),
            *alert(rule("old-only"), G, app="cart"),
            *alert(rule("m1"), S, app="shop"),
            *alert(rule("v2a"), 0, schema="v2", app="shop"),
        ],
        "latest": [
            *alert(rule("etl"), H, n=4, cycles=None, app="shop"),
            *alert(rule("etl"), 0, app="cart"),
            *alert(rule("loader"), S | F, n=2, app="cart"),
            *alert(rule("loader"), G | R, app="shop"),
            *alert(rule("q1"), 0, app="cart"),
            *alert(rule("q2"), 0, n=3, app="shop"),
            *alert(rule("m1"), 0, app="shop"),
            *alert(rule("m2"), H, app="cart"),
            *alert(rule("v2a"), 0, schema="v2", app="shop"),
            *alert(rule("v2a"), G, schema="v2", n=2, app="cart"),
            *alert(rule("v2a"), H | Bit.HIDDEN_IN_PANEL, schema="v2", app="shop"),
            *alert(rule("v2a"), 0, schema="v2", checked=False, app="cart"),
            *alert(rule("v2gone"), G, schema="v2", app="shop"),
            *alert(None, G, app="shop"),
        ],
    }
    return Sample(
        [
            *map(v1_rule, ("etl", "loader", "q1", "q2", "m1", "m2", "never")),
            v2_rule("m1-v2"),
            v2_rule("m2-v2"),
            v2_rule("v2a"),
        ],
        [("m1", "m1-v2"), ("m2", "m2-v2")],
        weeks,
    )


@dataclass
class World:
    """A team to read: who signs in, an older week's key and the applications to filter by."""

    team_id: str
    sign_in: Callable[[str], TestClient]
    older: str
    apps: list[str | None]  # None: every application
    name: str = ""
    hides: bool = False  # the Viewer may not View a folder of the team: his reads must show it


SAMPLES = {"checkout": checkout, "pipelines": pipelines}
STACK = ("checkout", "data", "batch", "payments")  # the local stack's sample teams with weeks
# What the local stack's sample holds, for the Grafana that is not there: where each team's alerts
# say its rules are. Read only.
STACK_FOLDERS_SQL = "SELECT team_id, folder_uid FROM team_folders ORDER BY team_id, position"
STACK_RULES_SQL = """SELECT w.team_id, a.rule_uid, MAX(a.alert_schema) AS alert_schema
FROM icecream_alerts AS a JOIN icecream_weeks AS w ON w.run_id = a.run_id
WHERE a.rule_uid IS NOT NULL GROUP BY w.team_id, a.rule_uid"""
STACK_COPIES_SQL = """SELECT team_id, created_uid FROM rule_migrations
WHERE team_id IS NOT NULL AND created_uid IS NOT NULL"""
STACK_WEEKS_SQL = """SELECT window_end FROM icecream_weeks WHERE team_id = :team_id
ORDER BY window_end DESC"""
STACK_APPS_SQL = """SELECT DISTINCT application FROM icecream_alerts WHERE team_id = :team_id
AND window_end = (SELECT MAX(window_end) FROM icecream_weeks WHERE team_id = :team_id)
ORDER BY application"""
OUTSIDE = "stack-outside"  # where the rules of a team with no folder are


def synthetic_world(request: pytest.FixtureRequest, name: str) -> World:
    pool: WebDatabasePool = request.getfixturevalue("pool")
    sample = SAMPLES[name]()
    team_id = team(pool, f"Counts {name}", API, DB)
    request.getfixturevalue("grafana").serve(sample.rules)
    for original, copy in sample.migrations:
        migrate(pool, original, copy, team_id)
    publish(pool, team_id, "counts-old", WEEK_1, sample.weeks["old"])
    publish(pool, team_id, "counts-latest", WEEK_2, sample.weeks["latest"])
    mock_permissions(request.getfixturevalue("mock"), VIEWABLE, API)
    mock_permissions(request.getfixturevalue("mock"), [], DB)
    return World(
        team_id,
        request.getfixturevalue("sign_in"),
        str(WEEK_1.date()),
        [None, "shop", "cart"],
        name,
        hides=True,
    )


def stack_world(request: pytest.FixtureRequest, team_id: str) -> World:
    """A sample team of `icecream_local`, which holds no Grafana: the rules are those the alerts
    and the migrations name, one in seven gone, spread over the team's folders, of which the
    Viewer may View every other one. Needs ICECREAM_STACK=1; nothing is written."""
    if os.environ.get("ICECREAM_STACK") != "1":
        pytest.skip("ICECREAM_STACK=1 is not set: the local stack's database is not read")
    local = local_pool()
    try:
        with local.connect() as db:
            folders: dict[str, list[str]] = {}
            for row in db.query(STACK_FOLDERS_SQL):
                folders.setdefault(row["team_id"], []).append(row["folder_uid"])
            rules = {
                (r["team_id"], r["rule_uid"]): r["alert_schema"] for r in db.query(STACK_RULES_SQL)
            }
            rules |= {(r["team_id"], r["created_uid"]): "v2" for r in db.query(STACK_COPIES_SQL)}
            weeks = [r["window_end"] for r in db.query(STACK_WEEKS_SQL, {"team_id": team_id})]
            apps = [r["application"] for r in db.query(STACK_APPS_SQL, {"team_id": team_id})]
    finally:
        local.dispose()
    assert len(weeks) > 1 and apps, f"icecream_local has no weeks for {team_id!r}"

    def folder_of(owner: str, uid: str) -> str:
        mine = folders.get(owner) or [OUTSIDE]
        return mine[zlib.crc32(uid.encode()) % len(mine)]

    def live(owner: str, uid: str, schema: str) -> dict[str, Any]:
        found = grafana_rule(uid, uid, folder=folder_of(owner, uid))
        return {**found, "labels": {"Appchi - x": "true"}} if schema == "v2" else found

    every_folder = [f for mine in folders.values() for f in mine] + [OUTSIDE]
    grafana: Grafana = request.getfixturevalue("grafana")
    grafana.serve(
        [live(o, uid, schema) for (o, uid), schema in rules.items() if zlib.crc32(uid.encode()) % 7]
    )
    grafana.folders.respond(
        json=[{"uid": f, "title": f, "type": "dash-folder"} for f in every_folder]
    )
    mock = request.getfixturevalue("mock")
    for position, uid in enumerate(every_folder):  # every other folder is out of the Viewer's reach
        mock_permissions(mock, VIEWABLE if position % 2 == 0 and uid != OUTSIDE else [], uid)
    return World(
        team_id,
        request.getfixturevalue("stack_sign_in"),
        str(weeks[1].date()),
        [None, apps[0], apps[-1]],
    )


@pytest.fixture
def stack_sign_in(
    sql_settings: Settings, mock: respx.MockRouter, clock: FakeClock
) -> Iterator[Callable[[str], TestClient]]:
    """The app on the local stack's database, sessions in memory: it reads what the routes read."""
    settings = replace(sql_settings, sql_database="icecream_local")
    app = create_app(settings, clock=clock, sessions=MemorySessionStore(settings, clock))
    with TestClient(app) as test_client:

        def sign(role: str = "Admin") -> TestClient:
            mock_login(mock, role=role)
            assert login(test_client).status_code == 200
            return test_client

        yield sign


@pytest.fixture(params=[*SAMPLES, *(f"stack-{team}" for team in STACK)])
def world(request: pytest.FixtureRequest) -> World:
    name: str = request.param
    if name in SAMPLES:
        return synthetic_world(request, name)
    return stack_world(request, name.removeprefix("stack-"))


def get(caller: TestClient, team_id: str, screen: str, **query: str | None) -> Any:
    params = {name: value for name, value in query.items() if value is not None}
    response = caller.get(f"/api/teams/{team_id}/{screen}", params=params)
    assert response.status_code == 200, (screen, params, response.text)
    return response.json()


def rows_of(caller: TestClient, team_id: str, **query: str | None) -> tuple[int, list[Any]]:
    """What Alerts finds with `query`, and every row it shows, page after page."""
    first = get(caller, team_id, "alerts", **query)
    rows, page = first["rows"], 1
    while len(rows) < first["visible"]:
        page += 1
        more = get(caller, team_id, "alerts", **query, page=str(page))["rows"]
        assert more, (query, page)
        rows += more
    return first["found"]["alerts"], rows


def found(caller: TestClient, team_id: str, **query: str | None) -> int:
    """How many alerts Alerts finds with To fix off, as the Overview counts."""
    return int(get(caller, team_id, "alerts", **query, fix="false")["found"]["alerts"])


@pytest.mark.parametrize("age", ["latest", "older"])
@pytest.mark.parametrize("which", [0, 1, 2], ids=["every-app", "one-app", "another-app"])
def test_counts_agree_across_screens(world: World, age: str, which: int) -> None:
    team_id, app = world.team_id, world.apps[which]
    week = world.older if age == "older" else None  # None: the latest
    # The totals count what the caller may not View (GR-2). The Viewer is first: the app keeps what
    # a login may View for 30 s, and an Admin's answers, all yes, would be the Viewer's after them.
    seen: dict[str, dict[str, Any]] = {}  # what each role reads, to compare them (GR-2)
    open_loudest = False  # the Admin's loudest alert has no rule or a Deleted rule
    for role in ("Viewer", "Admin"):
        caller = world.sign_in(role)
        on = {"week": week, "app": app}
        overview = get(caller, team_id, "overview", **on)
        plan = get(caller, team_id, "plan", **on)
        rules = get(caller, team_id, "rules", week=week)
        tabs = get(caller, team_id, "tabs", week=week)

        everything = get(caller, team_id, "alerts", **on, fix="false")
        agree: dict[str, tuple[Any, Any]] = {  # what a screen says, what Alerts finds
            "overview alerts": (overview["alerts"], everything["found"]["alerts"]),
            "plan alerts": (plan["alerts"], everything["found"]["alerts"]),
            # What the caller may see with only the application filter (hidden rules' alerts are
            # in `found`, not here), so for an Admin all of them.
            "alerts of the week": (everything["week_alerts"], everything["visible"]),
        }
        if role == "Admin":
            agree["nothing hidden"] = (everything["visible"], everything["found"]["alerts"])
        if role == "Viewer" and world.hides:  # the Viewer really is one, not the Admin of a cache
            agree["viewer is restricted"] = (everything["omitted_folders"] > 0, True)
        if role == "Viewer" and world.name == "checkout":  # `disk`, in DB, fired in cart only
            hidden = 0 if app == "shop" else (3 if age == "latest" else 1)
            agree["viewer hides disk"] = (
                everything["found"]["alerts"] - everything["visible"],
                hidden,
            )

        # Alerts of the four lanes, with their rows: the plan's lanes, and the alerts with no rule,
        # which it has no card for.
        lane_found, lane_rows = {}, {}
        for lane in LANES:
            lane_found[lane], lane_rows[lane] = rows_of(
                caller, team_id, **on, fix="false", bucket=lane
            )
        boxes = {b["key"]: b for panel in overview["panels"] for b in panel["boxes"]}
        for state in STATES:
            alerts = (
                lane_found[state] if state in LANES else found(caller, team_id, **on, bucket=state)
            )
            agree[f"box {state}"] = (boxes.get(state, {"alerts": 0})["alerts"], alerts)
        problems = {row["problem"]: row["alerts"] for row in overview["problems"]}
        for problem in PROBLEMS:
            agree[f"problem {problem}"] = (
                problems.get(problem, 0),
                found(caller, team_id, **on, problem=problem),
            )

        # Rules says how many rules are in each state now; the Overview says it on its boxes.
        for state, box in boxes.items():
            if box["rules_now"] is not None:
                agree[f"rules {state}"] = (rules["counts"].get(state, 0), box["rules_now"])

        agree["boxes add up"] = (sum(b["alerts"] for b in boxes.values()), overview["alerts"])
        no_rule = sum(row["no_rule"] for lane in LANES for row in lane_rows[lane])
        agree["lane alerts"] = (plan["lane_alerts"] + no_rule, sum(lane_found.values()))
        totals = {column["lane"]: column["total"] for column in plan["lanes"]}
        agree["lane rules"] = (plan["lane_rules"], sum(totals.values()))
        if role == "Admin":  # Alerts lists no rule the caller may not View
            # A lane's rules are the rules Alerts finds in the four lanes whose state today is the
            # lane: a rule with alerts in two lanes counts once, in the first (AP-2), and a week's
            # rules are in the lanes of today (RS-6).
            state_of = {r["uid"]: r["state"] for s in rules["sections"] for r in s["rules"]}
            fired = {r["rule"]["uid"] for lane in LANES for r in lane_rows[lane] if r["rule"]}
            for lane in LANES:
                agree[f"lane {lane}"] = (totals[lane], sum(state_of[uid] == lane for uid in fired))
        for lane in LANES:
            # The plan has the rules of the week in a lane, the Rules screen all the rules in it.
            # In the latest week with every application the first three lanes' rules all fired in
            # it (a state comes from the latest week's alerts), so there they are the same.
            same = week is None and app is None and lane != "ready_to_migrate"
            count = rules["counts"].get(lane, 0)
            agree[f"lane {lane} in rules"] = (
                totals[lane] == count if same else totals[lane] <= count,
                True,
            )

        # The tabs: Alerts' defaults (To fix, every application) and the Rules screen's number.
        defaults = get(caller, team_id, "alerts", week=week)
        agree["to fix tab"] = (tabs["to_fix"], defaults["found"]["alerts"])
        agree["rules tab"] = (tabs["rules"], rules["rule_count"])

        assert {name: pair for name, pair in agree.items() if pair[0] != pair[1]} == {}, role

        loudest = overview["side"]["loudest"]
        if role == "Admin" and loudest:
            row = get(caller, team_id, f"alerts/{loudest['alert_id']}", week=week)["alert"]
            open_loudest = bool(row["no_rule"] or row["rule_deleted"])
        seen[role] = {
            "overview": {**overview, "side": {**overview["side"], "loudest": None}},
            "plan": {k: plan[k] for k in ("alerts", "lane_rules", "lane_alerts", "v2_alerts")}
            | {"v2_meeting": plan["v2_meeting"]}
            | {c["lane"]: c["total"] for c in plan["lanes"]},
            "rules": (rules["counts"], rules["rule_count"]),
            "tabs": tabs,
            "found": everything["found"],
            "loudest": loudest,
        }

    # GR-2: what the caller may not View is left off the cards and the rows, and out of no total,
    # so the Viewer reads the Admin's numbers. The loudest alert is the one thing his View decides,
    # and an alert with no rule, or of a Deleted rule, is open to the team (WK-10): the same for both.
    viewer, admin = seen["Viewer"], seen["Admin"]
    assert [n for n in admin if n != "loudest" and viewer[n] != admin[n]] == []
    if open_loudest:
        assert viewer["loudest"] == admin["loudest"]
    if world.name == "checkout" and age == "latest" and app != "cart":
        assert open_loudest, (
            "the sample's Deleted rule is its loudest alert: the check is not vacuous"
        )
