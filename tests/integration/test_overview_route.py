"""GET /api/teams/{id}/overview on a real SQL Server (`icecream_it`, or `SQL_TEST_DATABASE`), with
Grafana faked over HTTP.

Rows are written with the helpers of test_rules_route.py. Every id here starts `icecream-it-ov-`
and only those rows are deleted, before and after each test, so a run of another lane that shares
the database keeps its own. `test_overview_equals_mock` reads the local stack's database
(`icecream_local`, built by `local/stack.py up`) and writes nothing; it runs with
`ICECREAM_STACK=1`, and then an unreadable database or a missing team is a failure.
Run with `pytest -m integration -rs tests/integration/test_overview_route.py`.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient
from starlette.concurrency import run_in_threadpool

from icecream.config import Settings
from icecream.contract.models import Overview
from icecream.deps import Services
from icecream.grafana.access import FolderAccess, FolderViews
from icecream.grafana.rule_cache import LiveRule, Snapshot
from icecream.overview import build_overview
from icecream.registry.store import SqlRegistry
from icecream.rules import TeamRules, load_team_rules, viewable_uids
from icecream.sql import open_pool
from icecream.states import Bit
from icecream.teams import TeamRecord, TeamStore
from icecream.weekly import LOUDEST_SQL, RuleGroup, Week, WeeklyReader
from tests.conftest import GRAFANA, FakeClock, mock_permissions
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

pytestmark = pytest.mark.integration

OV = f"{PREFIX}ov-"
API, DB = f"{OV}api", f"{OV}db"
VIEWABLE = [grant("View", builtInRole="Viewer")]


def clean(pool: WebDatabasePool) -> None:
    """Delete this file's rows only; test_rules_route.py's `pool` would take every `icecream-it-`."""
    with pool.connect() as db, db.transaction():
        like = {"p": f"{OV}%"}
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
    return make_team(pool, f"Icecream IT Ov {name}", *folders)


def rule(name: str) -> str:
    """A rule's short name, as `alert()` takes it: every rule uid here starts `icecream-it-ov-`."""
    return f"ov-{name}"


def v1_rule(name: str, folder: str = API) -> dict[str, Any]:
    return v1(rule(name), f"Rule {name}", folder)


def v2_rule(name: str, folder: str = API) -> dict[str, Any]:
    return v2(rule(name), f"Rule {name}", folder)


def publish(
    pool: WebDatabasePool,
    team_id: str,
    run: str,
    end: datetime,
    rows: list[dict[str, Any]],
    phase: str = "phase_0",
) -> str:
    publish_run(pool, team_id, f"ov-{run}", end, rows)
    with pool.connect() as db, db.transaction():
        db.execute(
            "UPDATE runs SET phase_derived = :phase WHERE run_id = :run",
            {"phase": phase, "run": f"{OV}{run}"},
        )
    return f"{OV}{run}"


def alert_id(run_id: str, index: int) -> str:
    """The id `publish` gives the alert at this position of the week's rows."""
    return hashlib.sha256(f"{run_id}/{index}".encode()).hexdigest()


def migrate(
    pool: WebDatabasePool, original: str, copy: str, team_id: str | None, via: str = "clone"
) -> None:
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=f"{PREFIX}{rule(original)}",
        original_title=f"Rule {original}",
        created_uid=f"{PREFIX}{rule(copy)}",
        created_title=f"Rule {copy}",
        folder_uid=API,
        deleted_original=via == "clone-and-delete",
        created_via=via,
        migrated_by="alice",
        team_id=team_id,
    )


def read(client: TestClient, team_id: str, query: str = "") -> Any:
    return client.get(f"/api/teams/{team_id}/overview{query}")


def boxes(panel: dict[str, Any]) -> list[tuple[str, int, int | None]]:
    return [(b["key"], b["alerts"], b["rules_now"]) for b in panel["boxes"]]


def panels(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["schema"]: p for p in body["panels"]}


def test_the_overview_of_the_latest_week(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = team(pool, "Full", API, DB)
    grafana.serve(
        [
            v1_rule("lat"),
            v1_rule("disk", DB),
            v1_rule("orig"),
            v2_rule("orig-v2"),
            v2_rule("cpu"),
            v1_rule("quiet"),
        ]
    )
    migrate(pool, "orig", "orig-v2", team_id)
    rows = [
        *alert(rule("lat"), Bit.GENERIC_MESSAGE, n=2, cycles=3, events=10),
        *alert(
            rule("disk"),
            Bit.HEARTBEAT,
            cycles=2,
            events=50,
            app="db",
            component="postgres",
            message="Disk at 98%",
        ),
        *alert(rule("orig"), 0, cycles=2),
        *alert(rule("cpu"), 0, schema="v2", checked=True, events=7),
        *alert(rule("cpu"), 0, schema="v2", checked=False, events=7),
        *alert(None, Bit.STUCK, cycles=1, events=20),
    ]
    run_id = publish(pool, team_id, "full", WEEK_2, rows, "phase_1")

    response = read(client, team_id)

    assert response.status_code == 200
    body = response.json()
    assert body["alerts"] == 7 and body["has_rules"] is True
    assert body["week"]["key"] == str(WEEK_2.date()) and body["week"]["latest"] is True
    assert body["applications"] == ["app", "db"]
    one, two = panels(body)["v1"], panels(body)["v2"]
    # lat, disk and orig fired: an alert with no rule is in the numbers, not among the rules.
    assert (one["rules"], one["totals"], one["meeting"]) == (
        3,
        {"alerts": 5, "cycles": 11, "events": 95},
        None,
    )
    assert boxes(one) == [
        ("delete_first", 1, 1),
        ("fix_noise_first", 1, 0),
        ("review_first", 2, 1),
        ("migrated", 1, 1),
    ]
    assert (two["rules"], two["totals"]["alerts"], two["meeting"]) == (1, 2, 1)
    # `cpu` has an unchecked alert, so it is Not checked; its sibling copy is plain V2.
    assert boxes(two) == [("v2", 1, 1), ("v2_not_checked", 1, 1)]
    assert [(p["problem"], p["alerts"], p["rules"]) for p in body["problems"]] == [
        ("generic_message", 2, 1),
        ("heartbeat", 1, 1),
        ("stuck", 1, 0),
    ]
    side = body["side"]
    # v1 rules left: lat, disk and quiet; the migrated original is not.
    assert (side["phase"], side["v1_left"], side["migrated_all_time"]) == ("phase_1", 3, 1)
    assert (side["v1_operators"], side["v2_operators"]) == ([], [])
    assert side["loudest"] == {
        "alert_id": alert_id(run_id, 2),
        "application": "db",
        "component": "postgres",
        "events": 50,
        "message": "Disk at 98%",
    }


def test_app_filter_counts_only_that_app(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = team(pool, "Apps", API)
    grafana.serve([v1_rule("lat"), v1_rule("quiet")])
    publish(
        pool,
        team_id,
        "apps-old",
        WEEK_1,
        [*alert(rule("lat"), 0, n=4, app="shop"), *alert(rule("lat"), 0, n=5, app="cart")],
    )
    publish(
        pool,
        team_id,
        "apps-new",
        WEEK_2,
        [
            *alert(rule("lat"), Bit.HEARTBEAT, app="cart", events=9),
            *alert(rule("lat"), 0, app="shop", events=3),
        ],
    )

    everything = read(client, team_id).json()
    shop = read(client, team_id, "?app=shop").json()
    cart = read(client, team_id, "?app=cart").json()
    none = read(client, team_id, "?app=nobody").json()
    old_shop = read(client, team_id, f"?week={WEEK_1.date()}&app=shop").json()

    assert everything["alerts"] == 2
    assert (shop["alerts"], cart["alerts"]) == (1, 1)
    # The applications of the week are the filter's choices, whichever is chosen.
    assert shop["applications"] == cart["applications"] == everything["applications"]
    assert everything["applications"] == ["cart", "shop"]
    # `lat` has a heartbeat alert in cart: Delete first today, whatever application is asked for
    # (the state is the unfiltered latest week's); `quiet` is the one Ready to migrate.
    assert boxes(panels(shop)["v1"]) == [("ready_to_migrate", 1, 1)]
    assert boxes(panels(cart)["v1"]) == [("delete_first", 1, 1)]
    assert [p["problem"] for p in shop["problems"]] == []
    assert [(p["problem"], p["alerts"]) for p in cart["problems"]] == [("heartbeat", 1)]
    assert (shop["side"]["loudest"]["events"], cart["side"]["loudest"]["events"]) == (3, 9)
    # Nothing fired in that application: the week is still there, with no panels.
    assert (none["alerts"], none["panels"], none["problems"]) == (0, [], [])
    assert none["week"]["key"] == str(WEEK_2.date()) and none["side"]["loudest"] is None
    assert none["applications"] == ["cart", "shop"]
    # An older week with the filter: that week's alerts of that application, and today's states.
    assert old_shop["alerts"] == 4 and old_shop["week"]["latest"] is False
    assert boxes(panels(old_shop)["v1"]) == [("ready_to_migrate", 4, 1)]


def test_the_application_filter_leaves_the_live_numbers_alone(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """OV-5: the numbers of rules are live. `outside` is in no folder of the team and fired in the
    old week only, in another application: asking for `shop` must not make it vanish."""
    team_id = team(pool, "Live", API)
    grafana.serve([v1_rule("lat"), v1_rule("outside", f"{OV}shared")])
    publish(
        pool,
        team_id,
        "live-1",
        WEEK_1,
        [*alert(rule("lat"), 0, n=2, app="shop"), *alert(rule("outside"), 0, app="cart")],
    )
    publish(pool, team_id, "live-2", WEEK_2, alert(rule("lat"), 0, app="shop"))
    old = f"?week={WEEK_1.date()}"

    every = read(client, team_id, old).json()
    shop = read(client, team_id, f"{old}&app=shop").json()

    assert (every["alerts"], shop["alerts"]) == (3, 2)
    assert every["side"]["v1_left"] == shop["side"]["v1_left"] == 2
    assert shop["has_rules"] is True
    # Both rules are quiet today, in or out of the filter.
    assert boxes(panels(every)["v1"]) == [("ready_to_migrate", 3, 2)]
    assert boxes(panels(shop)["v1"]) == [("ready_to_migrate", 2, 2)]
    # A team whose only rule fired in another application still has rules under the filter.
    other = team(pool, "Live Other")
    grafana.serve([v1_rule("lat"), v1_rule("outside", f"{OV}shared")])
    publish(pool, other, "live-3", WEEK_1, alert(rule("outside"), 0, app="cart"))
    publish(pool, other, "live-4", WEEK_2, alert(rule("lat"), 0, app="shop"))
    assert read(client, other, f"{old}&app=shop").json()["has_rules"] is True


def test_the_week_is_read_once_and_knows_if_it_is_the_latest(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team_id = team(pool, "Once", API)
    grafana.serve([v1_rule("lat")])
    publish(pool, team_id, "once-1", WEEK_1, alert(rule("lat"), 0))
    publish(pool, team_id, "once-2", WEEK_2, alert(rule("lat"), 0))
    asked: list[Any] = []
    real = WeeklyReader._find

    def counting(self: WeeklyReader, team_id: str, key: Any) -> Any:
        asked.append(key)
        return real(self, team_id, key)

    monkeypatch.setattr(WeeklyReader, "_find", counting)

    newest = read(client, team_id, f"?week={WEEK_2.date()}").json()["week"]
    assert (newest["latest"], asked) == (True, [None])  # the latest week, asked for by its key
    asked.clear()
    older = read(client, team_id, f"?week={WEEK_1.date()}").json()["week"]
    assert (older["latest"], asked) == (False, [None, WEEK_1.date()])
    asked.clear()
    assert read(client, team_id).json()["week"]["latest"] is True and asked == [None]


def test_the_folder_check_runs_beside_the_reads(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The View check waits for the week's other reads to start, which it can only do if it runs
    with them and not before them."""
    team_id = team(pool, "Beside", API)
    grafana.serve([v1_rule("lat")])
    publish(pool, team_id, "beside-w", WEEK_2, alert(rule("lat"), 0))
    started = threading.Event()
    overlapped: list[bool] = []
    check, applications = FolderAccess.can_view_all, WeeklyReader.applications

    async def can_view_all(self: FolderAccess, folder_uids: Any) -> FolderViews:
        overlapped.append(await run_in_threadpool(started.wait, 2))
        return await check(self, folder_uids)

    def starting(self: WeeklyReader, run_id: str) -> list[str]:
        started.set()
        return applications(self, run_id)

    monkeypatch.setattr(FolderAccess, "can_view_all", can_view_all)
    monkeypatch.setattr(WeeklyReader, "applications", starting)

    assert read(client, team_id).status_code == 200
    assert overlapped == [True]


def test_an_old_week_shows_its_alerts_in_todays_states(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """RS-6: a rule migrated or deleted since is Already migrated or Rule deleted in an old week,
    though it is no longer in any week that decides the states; the rest is that week's own."""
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
            *alert(rule("lost"), Bit.HEARTBEAT, n=2),  # fired once, then deleted from Grafana
            *alert(rule("moved"), 0),
        ],
        "phase_0",
    )
    publish(pool, team_id, "old-2", WEEK_2, alert(rule("lat"), 0), "phase_2")

    old = read(client, team_id, f"?week={WEEK_1.date()}").json()
    new = read(client, team_id).json()

    assert old["week"]["latest"] is False and old["side"]["phase"] == "phase_0"
    assert old["alerts"] == 6
    # `lat` is quiet today, so no rule is in Delete first now; `moved` and `lost` are today's.
    assert boxes(panels(old)["v1"]) == [
        ("delete_first", 3, 0),
        ("migrated", 1, 1),
        ("deleted", 2, None),
    ]
    # Its deleted rule's alerts stay in Problems this week (WK-10); the rules are counted by uid.
    assert [(p["problem"], p["alerts"], p["rules"]) for p in old["problems"]] == [
        ("heartbeat", 5, 2)
    ]
    assert new["side"]["phase"] == "phase_2" and new["week"]["latest"] is True
    assert boxes(panels(new)["v1"]) == [("ready_to_migrate", 1, 1)]


def test_an_original_deleted_with_its_migration_stays_migrated(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """X5, WK-10: `gone` fired in no week and is not in Grafana, but its copy is, and the old tool
    recorded the clone-and-delete in a folder of the team (no team id): it keeps its rule."""
    team_id = team(pool, "Gone", API)
    grafana.serve([v2_rule("gone-v2"), v1_rule("lat")])
    migrate(pool, "gone", "gone-v2", None, via="clone-and-delete")
    publish(pool, team_id, "gone-w", WEEK_2, alert(rule("lat"), 0))

    side = read(client, team_id).json()["side"]

    assert (side["migrated_all_time"], side["v1_left"]) == (1, 1)  # `lat` is the one left


def test_unknown_week_404(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    team_id = team(pool, "Unknown Week", API)
    publish(pool, team_id, "unknown-w", WEEK_2, alert(rule("lat"), 0))

    response = read(client, team_id, "?week=2020-01-05")

    assert (response.status_code, response.json()["error"]) == (404, "week_not_found")
    assert read(client, team_id, f"?week={WEEK_2.date()}").status_code == 200
    missing = read(client, f"{OV}nobody")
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
    assert (body["week"], body["applications"], body["alerts"], body["panels"]) == (None, [], 0, [])
    assert body["problems"] == [] and body["has_rules"] is True
    # The numbers of rules are live, week or none.
    assert (body["side"]["phase"], body["side"]["v1_left"]) == ("no_data", 1)
    assert (keyed.status_code, keyed.json()["error"]) == (404, "week_not_found")
    assert read(client, team(pool, "No Rules")).json()["has_rules"] is False


def hidden_loudest(pool: WebDatabasePool, grafana: Grafana) -> str:
    team_id = team(pool, "Loud", API, DB)
    grafana.serve([v1_rule("lat"), v1_rule("disk", DB), v1_rule("secret", DB)])
    publish(
        pool,
        team_id,
        "loud-w",
        WEEK_2,
        [
            *alert(rule("disk"), 0, events=99, component="postgres", message="disk detail"),
            *alert(rule("lat"), 0, events=10, component="api", message="api detail"),
            *alert(None, 0, events=5, component="mystery"),
        ],
    )
    return team_id


def test_the_loudest_alert_leaves_out_a_rule_the_caller_cannot_view(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    """GR-2: the loudest alert is of a rule in a folder the caller may View, or of no rule; every
    total still counts every alert."""
    team_id = hidden_loudest(pool, grafana)
    mock_permissions(mock, VIEWABLE, API)
    mock_permissions(mock, [], DB)  # nobody may View db

    viewer = read(sign_in("Viewer"), team_id).json()

    assert viewer["side"]["loudest"]["component"] == "api"  # not disk's 99 events
    assert viewer["side"]["loudest"]["message"] == "api detail"
    assert viewer["alerts"] == 3 and panels(viewer)["v1"]["totals"]["events"] == 114
    assert "postgres" not in str(viewer) and "disk detail" not in str(viewer)


def test_an_alert_with_no_rule_can_be_the_loudest_of_a_viewer_who_sees_no_folder(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = hidden_loudest(pool, grafana)
    for folder in (API, DB):
        mock.get(f"{GRAFANA}/api/access-control/folders/{folder}").respond(500)  # fails closed

    viewer = read(sign_in("Viewer"), team_id).json()

    assert viewer["side"]["loudest"]["component"] == "mystery"
    assert viewer["side"]["loudest"]["message"] == ""  # an alert with no message: the empty string
    assert viewer["alerts"] == 3


def test_an_org_admin_sees_the_loudest_of_every_folder(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = hidden_loudest(pool, grafana)

    loudest = read(client, team_id).json()["side"]["loudest"]
    assert (loudest["component"], loudest["message"]) == ("postgres", "disk detail")


def test_a_deleted_rules_alert_is_the_loudest_of_a_viewer_as_of_an_admin(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    """WK-10, GR-2: a Deleted rule's alert is open to the team like one with no rule, so when it is
    the week's loudest a Viewer is told it as an Admin is, and what is hidden stays hidden."""
    team_id = team(pool, "Gone Loud", API, DB)
    grafana.serve([v1_rule("lat"), v1_rule("secret", DB)])  # `gone` is in no Grafana: Deleted
    publish(
        pool,
        team_id,
        "gone-w",
        WEEK_2,
        [
            *alert(rule("gone"), 0, events=99, component="disk", message="disk detail"),
            *alert(rule("secret"), 0, events=50, component="postgres", message="secret detail"),
            *alert(rule("lat"), 0, events=10, component="api", message="api detail"),
        ],
    )
    mock_permissions(mock, VIEWABLE, API)
    mock_permissions(mock, [], DB)

    # The Viewer is first: the app keeps what a login may View for 30 s, and an Admin's answers,
    # all yes, would be the Viewer's after them.
    viewer = read(sign_in("Viewer"), team_id).json()["side"]["loudest"]
    admin = read(sign_in("Admin"), team_id).json()["side"]["loudest"]

    assert (admin["component"], admin["message"], admin["events"]) == ("disk", "disk detail", 99)
    assert viewer == admin


# `LOUDEST_SQL` before it joined the visible rules by HASH: the same rows, but SQL Server parsed the
# JSON again for each alert (36 s for 50,000 alerts and 2,500 rules).
LOUDEST_IN_FORM = """SELECT TOP 1 alert_id, application, component, events, message
FROM icecream_alerts
WHERE run_id = :run_id AND (:app IS NULL OR application = :app)
  AND (rule_uid IS NULL OR rule_uid IN
       (SELECT uid COLLATE Latin1_General_100_BIN2
        FROM OPENJSON(:visible) WITH (uid NVARCHAR(256) '$')))
ORDER BY events DESC, first_seen, alert_id"""


def test_the_loudest_statement_answers_as_before_its_hash_join(pool: WebDatabasePool) -> None:
    """Every filter of OV-5 gives the same row (or none) with the HASH join as with the IN: the
    ties of events (the earliest seen, then the lowest id), an alert with no rule, a rule that is
    not visible, a uid that differs by case only, the empty list and an application with none."""
    team_id = team(pool, "Hash Join", API)
    rows = [
        *alert(rule("a"), 0, n=3, events=40, app="shop", message="a"),
        *alert(rule("b"), 0, n=2, events=40, app="cart", message="b"),  # ties with `a`
        *alert(rule("c"), 0, events=90, app="cart", message="c"),
        *alert(None, 0, n=2, events=30, app="shop"),
        *alert(rule("Case"), 0, events=80, app="shop", message="Case"),
        *alert(rule("d"), 0, events=95, app="shop", message="d"),
    ]
    run_id = publish(pool, team_id, "hash", WEEK_2, rows)
    uids = {name: f"{PREFIX}{rule(name)}" for name in ("a", "b", "c", "d", "Case")}
    visible_sets = [
        [],
        [uids["a"]],
        [uids["a"], uids["b"]],
        [uids["c"], uids["d"]],
        [*uids.values()],
        [uids["Case"].lower()],  # the binary collation: not `Case`
        [uids["Case"]],
        [uids["a"], uids["a"], "icecream-it-ov-unknown"],  # a rule twice, one that is nowhere
    ]
    seen = set()
    for visible in visible_sets:
        for app in (None, "shop", "cart", "nobody"):
            params = {"run_id": run_id, "app": app, "visible": json.dumps(visible)}
            with pool.connect() as db:
                now, before = (
                    db.query_one(LOUDEST_SQL, params),
                    db.query_one(LOUDEST_IN_FORM, params),
                )
            assert now == before, (visible, app)
            seen.add(None if now is None else bytes(now["alert_id"]).hex())
    # The cases were not all one answer: some alert of each kind, and no alert at all.
    assert len(seen) >= 5 and None in seen


def local_pool() -> WebDatabasePool:
    return WebDatabasePool(load_sql_config(), "icecream_local")


async def _snapshot(snapshot: Snapshot) -> Snapshot:
    return snapshot


def stack_rules(
    local: WebDatabasePool, team_id: str, fixed: Snapshot | None
) -> tuple[TeamRecord, WeeklyReader, TeamRules, list[RuleGroup], Week]:
    """One sample team of the local stack, as the routes load it: its record, the reader, its rules
    with today's states, the latest week's groups and that week. The stack has no Grafana that
    matches the sample, so the rules come from `fixed`; with None they are the rules the sample's
    alerts and migrations name, each live."""
    weekly, registry = WeeklyReader(local), SqlRegistry(local, time.time)
    record = TeamStore(local, GRAFANA).get(team_id)
    assert record is not None, f"icecream_local has no team {team_id!r}: run `local/stack.py up`"
    latest = weekly.week(team_id, None)
    assert latest is not None, f"icecream_local has no week for {team_id!r}"
    if fixed is None:
        fired = weekly.rule_groups(latest.run_id)
        schema_of = {g.rule_uid: g.schema for g in reversed(fired) if g.rule_uid}
        copies = [
            row.created_uid
            for row in registry.originals_of_team(team_id, record.folder_uids)
            if row.created_uid
        ]
        folder = record.folder_uids[0]
        fixed = Snapshot(
            {
                uid: LiveRule(uid, uid, folder, {}, {}, "", cast(Any, schema))
                for uid, schema in {**schema_of, **dict.fromkeys(copies, "v2")}.items()
            },
            {},
            datetime(2026, 11, 23),
            False,
        )
    services = SimpleNamespace(
        rule_cache=SimpleNamespace(snapshot=lambda: _snapshot(cast(Snapshot, fixed))),
        weekly=weekly,
        registry=registry,
        settings=SimpleNamespace(grafana_url=GRAFANA),
    )
    rules, _, groups, week = asyncio.run(load_team_rules(cast(Services, services), record, None))
    assert week is not None
    return record, weekly, rules, groups, week


def stack_overview(local: WebDatabasePool, team_id: str, fixed: Snapshot | None) -> Overview:
    """The Overview of one sample team, built from the local stack's reads and the code the route
    runs."""
    record, weekly, rules, groups, week = stack_rules(local, team_id, fixed)
    everyone = viewable_uids(rules, FolderViews({}, admin=True))
    return build_overview(
        record,
        rules,
        week,
        groups,
        weekly.phase(team_id, week.run_id),
        weekly.loudest(week.run_id, None, everyone),
        True,
        weekly.applications(week.run_id),
    )


def shape(result: Overview) -> dict[str, Any]:
    v1 = next(p for p in result.panels if p.schema_ == "v1")
    v2 = next(p for p in result.panels if p.schema_ == "v2")
    return {
        "alerts": result.alerts,
        "v1": (v1.rules, v1.totals.alerts, v1.totals.cycles, v1.totals.events),
        "v1 alerts": [(b.key, b.alerts) for b in v1.boxes],
        "v2": (v2.rules, v2.totals.alerts, v2.totals.cycles, v2.totals.events, v2.meeting),
        "v2 alerts": [(b.key, b.alerts) for b in v2.boxes],
        "problems": [(p.problem, p.alerts, p.rules) for p in result.problems],
        "phase": result.side.phase,
        "migrated": result.side.migrated_all_time,
        "loudest": result.side.loudest
        and (
            result.side.loudest.application,
            result.side.loudest.component,
            result.side.loudest.events,
        ),
    }


# The mock's `overviewPage` for each team (app.js, branch backup/icecream-spec), read by running it.
MOCK_CHECKOUT = {
    "alerts": 13,
    "v1": (7, 12, 93, 1152),
    "v1 alerts": [
        ("delete_first", 2),
        ("fix_noise_first", 2),
        ("review_first", 4),
        ("ready_to_migrate", 3),
        ("migrated", 1),
    ],
    "v2": (1, 1, 14, 12, 1),
    "v2 alerts": [("v2", 1)],
    "problems": [
        ("generic_message", 4, 2),
        ("flapping", 3, 3),
        ("hidden_in_panel", 2, 1),
        ("heartbeat", 1, 1),
        ("stuck", 1, 1),
        ("critical_no_runbook", 1, 1),
    ],
    "phase": "phase_1",
    "migrated": 4,
    "loudest": ("payments-db", "postgres", 342),
}
MOCK_DATA = {
    "alerts": 221,
    "v1": (21, 201, 6304, 56206),
    "v1 alerts": [
        ("delete_first", 53),
        ("fix_noise_first", 24),
        ("review_first", 53),
        ("ready_to_migrate", 63),
        ("migrated", 8),
    ],
    "v2": (4, 20, 338, 637, 8),
    "v2 alerts": [("v2", 8), ("v2_better_message", 5), ("v2_delete", 3), ("v2_not_checked", 4)],
    "problems": [
        ("heartbeat", 56, 5),
        ("generic_message", 51, 5),
        ("flapping", 19, 3),
        ("critical_no_runbook", 7, 1),
        ("stuck", 5, 1),
        ("hidden_in_panel", 3, 1),
    ],
    "phase": "phase_1",
    "migrated": 5,
    "loudest": ("billing-etl", "scheduler", 1911),
}


def test_overview_equals_mock() -> None:
    """Checkout Platform and Data Pipelines, as the mock shows them, from the sample the local
    stack holds. Checkout's rules are the mock's (its fixture); Data Pipelines' are the ones its
    alerts and migrations name, so the numbers of rules the alerts don't name (v1 rules left, the
    rules in each state now) are compared for Checkout only."""
    if os.environ.get("ICECREAM_STACK") != "1":
        pytest.skip("ICECREAM_STACK=1 is not set: the local stack's database is not read")
    from tests.test_team_rules import snapshot as mock_snapshot

    local = local_pool()
    try:
        checkout = stack_overview(local, "checkout", mock_snapshot())
        data = stack_overview(local, "data", None)
    finally:
        local.dispose()

    assert shape(checkout) == MOCK_CHECKOUT
    assert shape(data) == MOCK_DATA
    assert checkout.week is not None and checkout.week.latest
    assert [(b.key, b.rules_now) for b in checkout.panels[0].boxes] == [
        ("delete_first", 1),
        ("fix_noise_first", 2),
        ("review_first", 2),
        ("ready_to_migrate", 7),
        ("migrated", 4),
    ]
    assert [(b.key, b.rules_now) for b in checkout.panels[1].boxes] == [("v2", 9)]
    assert checkout.side.v1_left == 12
    assert checkout.applications == [
        "api-gw",
        "cart",
        "checkout",
        "payments",
        "payments-db",
        "refunds",
        "settlements",
    ]
    assert checkout.side.v1_operators == ["checkout-team", "CHECKOUT", "cart_svc"]
    assert checkout.side.v2_operators == ["Appchi - checkout", "Appchi - cart"]
