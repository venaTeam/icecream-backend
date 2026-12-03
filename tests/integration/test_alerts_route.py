"""GET /api/teams/{id}/alerts on a real SQL Server (`icecream_it`, or `SQL_TEST_DATABASE`), with
Grafana faked over HTTP.

Rows are written with the helpers of test_rules_route.py. Every id here starts `icecream-it-al-`
and only those rows are deleted, before and after each test, so a run of another lane that shares
the database keeps its own. `test_opens_on_to_fix` reads the local stack's database
(`icecream_local`) and writes nothing; it runs with `ICECREAM_STACK=1`, and then an unreadable
database or a missing team is a failure.
Run with `pytest -m integration -rs tests/integration/test_alerts_route.py`.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.alerts import alerts_page
from icecream.config import Settings
from icecream.grafana.access import FolderViews
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from icecream.states import (
    PROBLEM_OF,
    PROBLEM_TAG,
    V2_STATE_OF,
    AlertFacts,
    Bit,
    RuleFacts,
    alert_lane,
    to_fix,
    v2_category,
)
from icecream.weekly import ALERTS_SQL, AlertFilters
from tests.conftest import FakeClock, mock_permissions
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

AL = f"{PREFIX}al-"
API, DB = f"{AL}api", f"{AL}db"
VIEWABLE = [grant("View", builtInRole="Viewer")]


def clean(pool: WebDatabasePool) -> None:
    """Delete this file's rows only; test_rules_route.py's `pool` would take every `icecream-it-`."""
    with pool.connect() as db, db.transaction():
        like = {"p": f"{AL}%"}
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
    return make_team(pool, f"Icecream IT Al {name}", *folders)


def rule(name: str) -> str:
    """A rule's short name, as `alert()` takes it: every rule uid here starts `icecream-it-al-`."""
    return f"al-{name}"


def uid(name: str) -> str:
    return f"{PREFIX}{rule(name)}"


def publish(
    pool: WebDatabasePool,
    team_id: str,
    run: str,
    rows: list[dict[str, Any]],
    end: datetime = WEEK_2,
) -> str:
    publish_run(pool, team_id, f"al-{run}", end, rows)
    return f"{AL}{run}"


def alert_id(run_id: str, index: int) -> str:
    """The id `publish` gives the alert at this position of the week's rows."""
    return hashlib.sha256(f"{run_id}/{index}".encode()).hexdigest()


def read(client: TestClient, team_id: str, **query: Any) -> Any:
    response = client.get(f"/api/teams/{team_id}/alerts", params=query)
    assert response.status_code == 200, response.text
    return response.json()


def ids(body: dict[str, Any]) -> list[str]:
    return [row["alert_id"] for row in body["rows"]]


# A week with a rule in every state the filters tell apart, read by an org Admin.

TITLES = {"lat": "Latency p99", "disk": "Disk full", "cpu": "CPU high", "moved": "Moved rule"}
FACTS = {
    uid("lat"): RuleFacts("v1", migrated=False, deleted=False),
    uid("disk"): RuleFacts("v1", migrated=False, deleted=False),
    uid("cpu"): RuleFacts("v2", migrated=False, deleted=False),
    uid("moved"): RuleFacts("v1", migrated=True, deleted=False),
    uid("gone"): RuleFacts("v1", migrated=False, deleted=True),  # fired, not in Grafana
}
WORLD = [
    *alert(rule("lat"), Bit.HEARTBEAT, n=2, cycles=3, events=10, app="shop", message="p99 high"),
    *alert(rule("lat"), 0, cycles=None, events=4, app="cart", message="p99 ok"),
    *alert(rule("disk"), Bit.STUCK | Bit.FLAPPING, events=50, app="shop", component="pg"),
    *alert(rule("cpu"), Bit.GENERIC_MESSAGE, schema="v2", cycles=7, events=8, app="cart"),
    *alert(rule("cpu"), 0, schema="v2", cycles=1, events=2, app="shop", component="node"),
    *alert(rule("moved"), 0, cycles=4, events=6, app="shop"),
    *alert(rule("moved"), Bit.FLAPPING, cycles=4, events=7, app="cart"),
    *alert(rule("gone"), Bit.HEARTBEAT, cycles=2, events=9, app="shop"),
    *alert(None, Bit.CRITICAL_NO_RUNBOOK, cycles=5, events=3, app="cart", message="mystery"),
]


def state_of(row: dict[str, Any]) -> str:
    facts = FACTS.get(row["rule_uid"])
    if row["alert_schema"] == "v1":
        return alert_lane(AlertFacts("v1", row["problem_mask"], row["checked"]), facts)
    return V2_STATE_OF[v2_category(row["problem_mask"], row["checked"])]


def expected(
    *,
    app: str | None = None,
    fix: bool = True,
    schema: str | None = None,
    bucket: str | None = None,
    problem: str | None = None,
    rule: str | None = None,
    q: str | None = None,
) -> list[int]:
    """The positions in WORLD the filters keep, by states.py and the mock's search (AL-2)."""
    kept = []
    for i, row in enumerate(WORLD):
        facts = FACTS.get(row["rule_uid"])
        titled = facts is not None and not facts.deleted
        text = [row["message"] or "", row["application"], row["component"] or ""]
        text += [TITLES[row["rule_uid"].removeprefix(f"{PREFIX}al-")]] if titled else []
        open_bits = row["problem_mask"] & ~(facts.fixed_mask if facts else 0)  # WK-8
        text += [tag for bit, tag in PROBLEM_TAG.items() if open_bits & bit]
        if (
            (app is None or row["application"] == app)
            and (
                not fix or to_fix(AlertFacts(row["alert_schema"], row["problem_mask"], True), facts)
            )
            and (schema is None or row["alert_schema"] == schema)
            and (bucket is None or state_of(row) == bucket)
            and (
                problem is None
                or any(PROBLEM_OF[b] == problem for b in Bit if row["problem_mask"] & b)
            )
            and (rule is None or row["rule_uid"] == rule)
            and (q is None or any(q.casefold() in t.casefold() for t in text))
        ):
            kept.append(i)
    return kept


@dataclass
class World:
    team_id: str
    run_id: str


@pytest.fixture
def world(pool: WebDatabasePool, grafana: Grafana) -> World:
    team_id = team(pool, "World", API, DB)
    grafana.serve(
        [
            v1(rule("lat"), TITLES["lat"], API),
            v1(rule("disk"), TITLES["disk"], DB),
            v2(rule("cpu"), TITLES["cpu"], API),
            v1(rule("moved"), TITLES["moved"], API),
            v2(rule("moved-v2"), "Moved rule v2", API),
        ]
    )
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=uid("moved"),
        original_title=TITLES["moved"],
        created_uid=uid("moved-v2"),
        created_title="Moved rule v2",
        folder_uid=API,
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id=team_id,
    )
    return World(team_id, publish(pool, team_id, "world", WORLD))


CASES: list[dict[str, Any]] = [
    {"fix": True},
    {"fix": False},
    {"fix": False, "app": "shop"},
    {"fix": False, "schema": "v1"},
    {"fix": False, "schema": "v2"},
    *({"fix": False, "bucket": b} for b in ("delete_first", "fix_noise_first", "review_first")),
    *({"fix": False, "bucket": b} for b in ("ready_to_migrate", "migrated", "deleted")),
    *({"fix": False, "bucket": b} for b in ("v2_better_message", "v2")),
    {"fix": False, "problem": "flapping"},
    {"fix": False, "problem": "heartbeat"},
    {"fix": False, "rule": uid("lat")},
    {"fix": False, "q": "p99"},
    {"fix": False, "q": "PG"},
    {
        "fix": True,
        "app": "shop",
        "schema": "v1",
        "bucket": "delete_first",
        "problem": "heartbeat",
        "rule": uid("lat"),
        "q": "latency",
    },
]


@pytest.mark.parametrize("case", CASES, ids=str)
def test_each_filter_alone_and_all_together(
    client: TestClient, world: World, case: dict[str, Any]
) -> None:
    body = read(client, world.team_id, **case)

    want = expected(**case)
    assert want, "every case keeps something"
    assert body["visible"] == body["found"]["alerts"] == len(want)  # an Admin sees every row
    assert sorted(ids(body)) == sorted(alert_id(world.run_id, i) for i in want)
    rows = [WORLD[i] for i in want]
    cycles = None if any(r["cycles"] is None for r in rows) else sum(r["cycles"] for r in rows)
    assert body["found"]["cycles"] == cycles
    assert body["found"]["events"] == sum(r["events"] for r in rows)


def test_the_rows_say_what_their_rule_is(client: TestClient, world: World) -> None:
    body = read(client, world.team_id, fix=False)
    rows = {row["alert_id"]: row for row in body["rows"]}

    def row(i: int) -> dict[str, Any]:
        return rows[alert_id(world.run_id, i)]

    lat, moved, gone, cpu = row(0), row(6), row(8), row(4)
    assert lat["rule"] == {"uid": uid("lat"), "title": "Latency p99"} and lat["migratable"]
    assert (lat["lane"], lat["category"], lat["problems"]) == ("delete_first", None, ["heartbeat"])
    assert (moved["lane"], moved["rule_migrated"], moved["migratable"]) == ("migrated", True, False)
    assert (cpu["lane"], cpu["category"], cpu["migratable"]) == (None, "better_message", False)
    # WK-10: a Deleted rule is not named, and its alert has no letter though it has no sibling.
    assert (gone["rule"], gone["rule_deleted"], gone["letter"], gone["lane"]) == (
        None,
        True,
        None,
        "deleted",
    )
    # AL-1: most cycles first (none last), then most events.
    order = [(r["cycles"] if r["cycles"] is not None else -1, r["events"]) for r in body["rows"]]
    assert order == sorted(order, reverse=True)
    assert body["applications"] == ["cart", "shop"] and body["omitted_folders"] == 0
    assert body["week"]["key"] == str(WEEK_2.date()) and body["week"]["latest"] is True
    # The Rule filter: the week's rules by title, not the deleted one, each with its schema (the
    # mock's `<title> (v1)`).
    assert [(r["title"], r["schema"]) for r in body["rules"]] == [
        ("CPU high", "v2"),
        ("Disk full", "v1"),
        ("Latency p99", "v1"),
        ("Moved rule", "v1"),
    ]
    assert set(body["rules"][0]) == {"uid", "title", "schema"}


def test_rule_alerts_is_the_weeks_count_whatever_the_filters(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """The rule cell's "N alerts" (AL-4): the rule's alerts of the whole week, every application,
    on every page and under every filter. A row with no letter has none: a rule with one alert,
    an alert with no rule, an alert of a Deleted rule."""
    team_id = team(pool, "Rule Alerts", API)
    grafana.serve([v1(rule(n), n.title(), API) for n in ("many", "lone", "other")])
    publish(
        pool,
        team_id,
        "rule-alerts",
        [
            *alert(rule("many"), Bit.HEARTBEAT, n=18, app="shop", events=9, message="many"),
            *alert(rule("many"), 0, n=12, app="cart", events=9, message="many"),
            *alert(rule("lone"), 0, app="shop", message="lone"),
            *alert(rule("other"), 0, n=2, app="cart", message="other"),
            *alert(None, 0, n=2, app="shop", message="none"),
            *alert(rule("gone"), 0, n=3, app="shop", message="gone"),  # not in Grafana: Deleted
        ],
    )

    def counts(**query: Any) -> dict[str, set[int | None]]:
        """`rule_alerts` of the rows of a page, by message."""
        found: dict[str, set[int | None]] = {}
        for row in read(client, team_id, fix=False, **query)["rows"]:
            found.setdefault(row["message"], set()).add(row["rule_alerts"])
        return found

    assert counts() == {"many": {30}}  # page 1 is 25 of the 30
    assert counts(page=2) == {
        "many": {30},
        "lone": {None},
        "other": {2},
        "none": {None},
        "gone": {None},
    }
    # 18 of the rule's 30 alerts are in shop, 12 in cart: the count is the 30 under either.
    assert counts(app="shop")["many"] == counts(app="cart")["many"] == {30}
    assert counts(app="cart")["other"] == {2}
    assert counts(q="many") == counts(q="many", page=2) == {"many": {30}}
    assert counts(problem="heartbeat") == counts(bucket="delete_first") == {"many": {30}}
    assert counts(rule=uid("other")) == {"other": {2}}


def test_rule_alerts_never_tells_of_a_rule_the_caller_cannot_view(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    """GR-2: the count is of a named rule only; a hidden rule's alerts are not rows for a viewer,
    and the Rule filter's choices never name it."""
    team_id = team(pool, "Rule Alerts Hidden", API, DB)
    grafana.serve([v1(rule("lat"), "Latency", API), v1(rule("secret"), "Classified rule", DB)])
    publish(
        pool,
        team_id,
        "rule-alerts-hidden",
        [
            *alert(rule("secret"), 0, n=7, message="classified"),
            *alert(rule("lat"), 0, n=2, message="slow"),
        ],
    )
    mock_permissions(mock, VIEWABLE, API)
    mock_permissions(mock, [], DB)

    viewer = read(sign_in("Viewer"), team_id, fix=False)

    assert {(row["message"], row["rule_alerts"]) for row in viewer["rows"]} == {("slow", 2)}
    assert [r["uid"] for r in viewer["rules"]] == [uid("lat")]
    assert "7" not in {str(row["rule_alerts"]) for row in viewer["rows"]}


def test_week_alerts_is_the_alerts_the_caller_sees_in_the_week_under_the_app_only(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """The screen tells "No alerts this week" from "No alerts match these filters": `week_alerts`
    moves with the application and with nothing else."""
    team_id = team(pool, "Week Alerts", API)
    grafana.serve([v1(rule("lat"), "Latency", API)])
    publish(
        pool,
        team_id,
        "week-alerts",
        [
            *alert(rule("lat"), Bit.HEARTBEAT, n=3, app="shop", message="slow"),
            *alert(rule("lat"), 0, n=2, app="cart", message="ok"),
            *alert(None, 0, app="shop", message="orphan"),
        ],
    )

    def week_alerts(**query: Any) -> int:
        return int(read(client, team_id, **query)["week_alerts"])

    assert week_alerts() == 6
    for query in (
        {"fix": False},
        {"q": "slow"},
        {"q": "nothing like it"},
        {"bucket": "ready_to_migrate"},
        {"problem": "heartbeat"},
        {"rule": uid("lat")},
        {"schema": "v2"},  # nothing matches, and the week still has its alerts
        {"page": 30},
    ):
        assert week_alerts(**query) == 6, query
    assert read(client, team_id, schema="v2")["found"]["alerts"] == 0
    assert (week_alerts(app="shop"), week_alerts(app="cart"), week_alerts(app="nobody")) == (
        4,
        2,
        0,
    )
    assert week_alerts(app="shop", q="slow", fix=False) == 4


def test_week_alerts_of_an_empty_week_and_of_no_week(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    no_week = team(pool, "No Week", API)
    empty = team(pool, "Empty Week", API)
    publish(pool, empty, "week-empty", [])

    assert read(client, no_week)["week_alerts"] == 0
    body = read(client, empty)
    assert (body["week"] is not None, body["visible"], body["week_alerts"]) == (True, 0, 0)


def test_paging_ties_stable(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    team_id = team(pool, "Ties", API)
    grafana.serve([v1(rule("tie"), "Tie", API)])
    run_id = publish(pool, team_id, "ties", alert(rule("tie"), 0, n=60, cycles=2, events=5))

    pages = [read(client, team_id, page=n) for n in (1, 2, 3)]
    beyond = read(client, team_id, page=4)

    seen = [i for body in pages for i in ids(body)]
    assert [len(body["rows"]) for body in pages] == [25, 25, 10]
    assert sorted(seen) == sorted(alert_id(run_id, i) for i in range(60))
    assert seen == sorted(seen)  # ties go to the lowest id
    assert {body["page"] for body in pages} == {1, 2, 3}
    # A page beyond the end has no rows and the totals all the same.
    assert beyond["rows"] == [] and beyond["page"] == 4
    assert (beyond["visible"], beyond["found"]) == (
        60,
        {"alerts": 60, "cycles": 120, "events": 300},
    )


def test_letters_same_on_every_page_and_filter(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """AL-4: the loudest rule first, then its UID; a rule with one alert has none."""
    team_id = team(pool, "Letters", API)
    grafana.serve([v1(rule(n), n.title(), API) for n in ("quiet", "loud", "lone", "tie")])
    publish(
        pool,
        team_id,
        "letters",
        [
            *alert(rule("quiet"), 0, n=30, events=9, app="shop"),
            *alert(rule("loud"), 0, n=2, events=20, cycles=50, app="cart"),
            *alert(rule("lone"), 0, events=99, app="shop"),
            *alert(rule("tie"), 0, n=2, events=9, app="shop"),
        ],
    )
    want = {uid("loud"): "A", uid("quiet"): "B", uid("tie"): "C"}

    for query in ({}, {"page": 2}, {"app": "shop"}, {"app": "shop", "page": 2}, {"q": "Tie"}):
        body = read(client, team_id, fix=False, **query)
        assert body["rows"], query
        for row in body["rows"]:
            assert row["letter"] == want.get(row["rule"]["uid"]), query


def test_search_wildcards_literal(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = team(pool, "Search", API)
    messages = ["a\\b", "axb", "50%", "500", "x_y", "xzy", "[a]", "a", "checkout down"]
    rows = [m for message in messages for m in alert(None, 0, message=message)]
    rows += alert(None, 0, app="checkout", message="other")
    run_id = publish(pool, team_id, "search", rows)

    def found(q: str) -> list[str]:
        body = read(client, team_id, fix=False, q=q)
        assert body["visible"] == body["found"]["alerts"] == len(body["rows"])
        return sorted(ids(body))

    def at(*positions: int) -> list[str]:
        return sorted(alert_id(run_id, i) for i in positions)

    assert found("a\\b") == at(0)
    assert found("50%") == at(2)
    assert found("x_y") == at(4)
    assert found("[a]") == at(6)
    # Case is ignored on the message and on the (binary) application alike.
    assert found("CHECKOUT") == at(8, 9)
    assert found("  axb ") == at(1)  # trimmed
    assert len(found("   ")) == 10  # nothing to search: every alert


def test_search_finds_rule_title_and_problem(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = team(pool, "Titles", API)
    grafana.serve([v1(rule("disk"), "Disk full", API), v1(rule("lat"), "Latency", API)])
    run_id = publish(
        pool,
        team_id,
        "titles",
        [
            *alert(rule("disk"), 0, message="sda1 at 99"),
            *alert(rule("lat"), Bit.FLAPPING, n=2, message="slow"),
            *alert(None, Bit.FLAPPING | Bit.STUCK, message="who"),
            *alert(rule("lat"), Bit.CRITICAL_NO_RUNBOOK, message="slow"),
        ],
    )

    def found(q: str) -> list[str]:
        return sorted(ids(read(client, team_id, fix=False, q=q)))

    assert found("flapping") == sorted(alert_id(run_id, i) for i in (1, 2, 3))
    assert found("DISK F") == [alert_id(run_id, 0)]
    assert found("no runbook") == [alert_id(run_id, 4)]


# `ALERTS_SQL` before its title search joined the titles by HASH: the same rows, but SQL Server
# parsed the JSON again for each alert (4.6 s for 50,000 alerts and 2,500 titles that match).
TITLE_JOIN = re.compile(
    r"LEFT HASH JOIN OPENJSON\(:title_uids\)\s+WITH \(.*?'\$'\) AS tm ON tm\.uid = a\.rule_uid\s+",
    re.DOTALL,
)
TITLE_IN_FORM = """a.rule_uid IN (SELECT uid COLLATE Latin1_General_100_BIN2
                                    FROM OPENJSON(:title_uids) WITH (uid NVARCHAR(256) '$'))"""


def test_title_search_answers_as_before_its_hash_join(pool: WebDatabasePool) -> None:
    """The statement of AL-2 gives the same rows and totals with the HASH join of the titles as with
    the IN it had: for text that matches a message, an application, a title or nothing, titles of
    shown rules, of a hidden one (the totals count it by the other filters only), of a rule twice
    asked for under a different case and of none, with and without the other filters."""
    team_id = team(pool, "Title Join", API)
    run_id = publish(
        pool,
        team_id,
        "title-join",
        [
            *alert(rule("a"), 0, n=3, app="shop", message="alpha"),
            *alert(rule("b"), Bit.STUCK, n=2, app="cart", message="beta"),
            *alert(rule("c"), 0, n=2, app="shop", message="gamma"),
            *alert(rule("d"), 0, n=2, app="cart", message="delta"),  # not visible, below
            *alert(rule("Case"), 0, app="shop", message="epsilon"),
            *alert(None, 0, n=2, app="cart", message="alpha orphan"),
        ],
    )
    old, joins = TITLE_JOIN.subn("", ALERTS_SQL)
    assert joins == 1 and ALERTS_SQL.count("tm.uid IS NOT NULL") == 1
    old = old.replace("tm.uid IS NOT NULL", TITLE_IN_FORM)
    uids = {name: uid(name) for name in ("a", "b", "c", "d", "Case")}
    visible = [uid for name, uid in uids.items() if name != "d"]
    base = {
        "run_id": run_id,
        "facts": "[]",
        "visible": json.dumps(visible),
        "problem_bits": 0,
        "schema": None,
        "fix": 0,
        "problem": 0,
        "rule": None,
        "bucket": None,
        "offset": 0,
    }
    title_sets = [
        [],
        [uids["a"]],
        [uids["a"], uids["c"]],
        [uids["d"]],  # a hidden rule's title is never asked for, but a hit there must count nothing
        [uids["Case"].lower()],  # the binary collation: not `Case`
        [uids["Case"]],
        [*uids.values(), "icecream-it-al-unknown"],
    ]
    seen = set()
    for titles in title_sets:
        for pattern in (None, "%alpha%", "%nothing%", "%a%"):
            for extra in ({"app": None}, {"app": "shop"}, {"app": None, "problem_bits": 8}):
                params = base | {"title_uids": json.dumps(titles), "pattern": pattern} | extra
                with pool.connect() as db:
                    now, before = db.query(ALERTS_SQL, params), db.query(old, params)
                assert now == before, (titles, pattern, extra)
                seen.add((now[0]["found_alerts"], now[0]["visible"], len(now)))
    assert len(seen) >= 8  # the answers differ: the cases are not all one


def test_a_problem_tag_search_finds_open_problems_only(pool: WebDatabasePool) -> None:
    """WK-8: a problem the rule's check fixed is in no filter and on no row, so the search for its
    tag doesn't find the alert either (`fixed_mask` is 0 until ICE-19, so the facts are given)."""
    team_id = team(pool, "Tag Fixed", API)
    run_id = publish(
        pool,
        team_id,
        "tag-fixed",
        [
            *alert(rule("a"), Bit.STUCK | Bit.FLAPPING, app="shop"),  # a's check fixed STUCK
            *alert(rule("b"), Bit.STUCK, app="shop"),
        ],
    )
    fixed = {"migrated": False, "deleted": False, "ready": False, "fixed_mask": int(Bit.STUCK)}
    params = {
        "run_id": run_id,
        "facts": json.dumps([{"uid": uid("a"), **fixed}]),
        "visible": json.dumps([uid("a"), uid("b")]),
        "title_uids": "[]",
        "pattern": "%no text has this%",  # only the problem tag decides
        "app": None,
        "schema": None,
        "fix": 0,
        "problem": 0,
        "rule": None,
        "bucket": None,
        "offset": 0,
    }
    with pool.connect() as db:
        stuck = db.query(ALERTS_SQL, params | {"problem_bits": int(Bit.STUCK)})
        flapping = db.query(ALERTS_SQL, params | {"problem_bits": int(Bit.FLAPPING)})

    assert stuck[0]["visible"] == flapping[0]["visible"] == 1
    assert bytes(stuck[0]["alert_id"]).hex() == alert_id(run_id, 1)  # b's, not a's
    assert bytes(flapping[0]["alert_id"]).hex() == alert_id(run_id, 0)  # a's: FLAPPING is open


def test_deleted_rule_hidden_from_rule_filter_and_search(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """WK-10: `gone` fired and is no longer in Grafana; `gone-v2` is a v2 rule gone the same way."""
    team_id = team(pool, "Deleted", API)
    grafana.serve([v1(rule("lat"), "Latency", API)])
    run_id = publish(
        pool,
        team_id,
        "deleted",
        [
            *alert(rule("gone"), 0, n=2, message="disk"),
            *alert(rule("gone-v2"), Bit.GENERIC_MESSAGE, schema="v2", message="cpu"),
            *alert(rule("lat"), 0, message="lat"),
        ],
    )

    body = read(client, team_id, fix=False)
    by_uid = read(client, team_id, fix=False, q="al-gone")  # its UID is all the title it has

    assert [r["uid"] for r in body["rules"]] == [uid("lat")]
    gone = [row for row in body["rows"] if row["alert_id"] != alert_id(run_id, 3)]
    assert len(gone) == 3
    assert all(row["rule"] is None and row["rule_deleted"] for row in gone)
    assert all(row["letter"] is None and not row["migratable"] for row in gone)
    # A v2 alert of a deleted rule keeps its category.
    assert {row["category"] for row in gone} == {None, "better_message"}
    assert (by_uid["visible"], by_uid["rows"]) == (0, [])
    # Its alerts are still in the numbers (WK-10), never in To fix (FR-5).
    assert body["found"]["alerts"] == 4
    assert read(client, team_id)["visible"] == 1
    # Nor is it a choice of the Rule filter, asked for by hand (WK-10).
    chosen = read(client, team_id, fix=False, rule=uid("gone"))
    assert (chosen["visible"], chosen["found"]["alerts"], chosen["rows"]) == (0, 0, [])


def test_no_rule_row(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    team_id = team(pool, "No Rule", API)
    run_id = publish(pool, team_id, "norule", alert(None, Bit.STUCK, n=2, message="orphan"))

    body = read(client, team_id)
    row = body["rows"][0]

    assert row["alert_id"] in (alert_id(run_id, 0), alert_id(run_id, 1))
    assert (row["rule"], row["no_rule"], row["rule_deleted"]) == (None, True, False)
    assert (row["letter"], row["migratable"], row["lane"]) == (None, False, "fix_noise_first")
    assert body["rules"] == [] and body["visible"] == 2  # a v1 alert with no rule is To fix


def test_hidden_folder_rows_left_out_totals_kept(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    """GR-2, allow-list: `secret` sits in a folder the viewer may not View; it is never named, and
    no count can tell what its alerts say. `gone` is Deleted: its alerts are shown to everyone,
    without their rule (WK-10), as the Overview's "Rule deleted" box counts them."""
    team_id = team(pool, "Hidden", API, DB)
    grafana.serve([v1(rule("lat"), "Latency", API), v1(rule("secret"), "Classified rule", DB)])
    publish(
        pool,
        team_id,
        "hidden",
        [
            *alert(
                rule("secret"), Bit.HEARTBEAT, n=3, events=99, message="classified", app="vault"
            ),
            *alert(rule("gone"), 0, n=2, events=50, message="lost disk"),
            *alert(rule("lat"), 0, n=2, events=5, message="slow"),
            *alert(None, 0, events=1, message="orphan"),
        ],
    )
    mock_permissions(mock, VIEWABLE, API)
    mock_permissions(mock, [], DB)
    viewer = sign_in("Viewer")

    def page(**query: Any) -> dict[str, Any]:
        return read(viewer, team_id, fix=False, **query)

    body = page()
    assert body["visible"] == 5 and body["found"]["alerts"] == 8
    # The whole week as the viewer may see it: the same under any search, whatever a hidden alert says.
    assert body["week_alerts"] == 5
    assert {page(q=q)["week_alerts"] for q in ("classified", "al-secret", "slow", "zz")} == {5}
    assert {row["message"] for row in body["rows"]} == {"slow", "orphan", "lost disk"}
    gone = [row for row in body["rows"] if row["message"] == "lost disk"]
    assert [(row["rule"], row["rule_deleted"], row["letter"]) for row in gone] == [
        (None, True, None)
    ] * 2
    assert body["rules"] == [{"uid": uid("lat"), "title": "Latency", "schema": "v1"}]
    assert body["omitted_folders"] == 1  # DB (`gone` is Deleted: no listed rule, no folder)
    # The letters are over the rules the viewer may View: `lat` is A, whatever is louder.
    assert {row["letter"] for row in body["rows"]} == {"A", None}
    text = str(body)
    assert "secret" not in text and "Classified" not in text and "classified" not in text
    # Search can't probe: a hidden alert's message, title or uid moves no count.
    probe = [page(q=q) for q in ("classified", "Classified rule", "al-secret", "zz-nothing")]
    assert {(p["visible"], p["found"]["alerts"]) for p in probe} == {(0, 3)}
    # A shown title finds its own rows; the hidden ones are counted by the other filters, as ever.
    titled = page(q="LATENCY")
    assert (titled["visible"], titled["found"]["alerts"]) == (2, 5)
    assert {row["message"] for row in titled["rows"]} == {"slow"}
    # Nor can the Rule filter: a hidden rule finds what a made-up one does.
    assert page(rule=uid("secret"))["found"] == page(rule=uid("nobody"))["found"]
    assert page(rule=uid("secret"))["found"]["alerts"] == 0
    # The non-text filters count hidden rows (GR-2): 3 heartbeat alerts, none shown.
    heart = page(problem="heartbeat")
    assert (heart["visible"], heart["found"]["alerts"], heart["rows"]) == (0, 3, [])


def test_unknown_team_week_and_the_empty_form(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    empty_team = team(pool, "Empty", API)
    empty = read(client, empty_team)
    assert (empty["week"], empty["rows"], empty["visible"], empty["rules"]) == (None, [], 0, [])
    keyed = client.get(f"/api/teams/{empty_team}/alerts", params={"week": str(WEEK_1.date())})
    assert (keyed.status_code, keyed.json()["error"]) == (404, "week_not_found")
    missing = client.get(f"/api/teams/{AL}nobody/alerts", params={"week": "2020-01-05"})
    assert (missing.status_code, missing.json()) == (
        404,
        {"error": "not_found", "message": "Team not found."},
    )
    team_id = team(pool, "Old Week", API)
    publish(pool, team_id, "old", alert(None, 0, n=3), end=WEEK_1)
    publish(pool, team_id, "new", alert(None, 0))
    old = read(client, team_id, week=str(WEEK_1.date()))
    assert (old["visible"], old["week"]["latest"]) == (3, False)


# The local stack's sample (`icecream_local`), read with ICECREAM_STACK=1.


def _stack() -> None:
    if os.environ.get("ICECREAM_STACK") != "1":
        pytest.skip("ICECREAM_STACK=1 is not set: the local stack's database is not read")


def test_opens_on_to_fix() -> None:
    """The mock's Checkout Platform opens Alerts on To fix: 12 of its 13 alerts."""
    _stack()
    local = local_pool()
    try:
        record, weekly, rules, _, week = stack_rules(local, "checkout", mock_snapshot())
        page = alerts_page(weekly, record, rules, week, AlertFilters(), FolderViews({}, admin=True))
    finally:
        local.dispose()

    assert (page.visible, page.found.alerts, len(page.rows)) == (12, 12, 12)


# 50,000 numbers, 0 to 49,999, from a cross join of digits: one set-based INSERT.
BIG_WEEK_SQL = """WITH d AS (SELECT n FROM (VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9))
                   AS d (n)),
     s AS (SELECT a.n + 10 * b.n + 100 * c.n + 1000 * e.n + 10000 * g.n AS i
           FROM d AS a CROSS JOIN d AS b CROSS JOIN d AS c CROSS JOIN d AS e
           CROSS JOIN (SELECT n FROM d WHERE n < 5) AS g)
INSERT INTO run_icecream_alerts (run_id, alert_id, alert_schema, application, key_field, component,
                                 message, rule_uid, problem_mask, checked, cycles, events,
                                 first_seen, last_seen)
SELECT :run_id, HASHBYTES('SHA2_256', CONCAT(:run_id, N'/', i)),
       CASE WHEN i % 5 = 0 THEN N'v2' ELSE N'v1' END, CONCAT(N'app-', i % 7), CONCAT(N'k', i),
       N'node', CONCAT(N'alert ', i), CONCAT(:rule, i % 20), i % 64, 1, i % 9, i % 101 + 1,
       :now, :now
FROM s"""


def test_50000_alerts_returns_25(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """NF-3: a week of 50,000 alerts sends 25 rows, and counts them all in the database."""
    team_id = team(pool, "Big", API)
    grafana.serve([v1(rule(f"big-{n}"), f"Big {n}", API) for n in range(20)])
    run_id = publish(pool, team_id, "big", [])
    with pool.connect() as db, db.transaction():
        db.execute(BIG_WEEK_SQL, {"run_id": run_id, "rule": uid("big-"), "now": WEEK_2})

    read(client, team_id, fix=False)  # warm up
    start = time.perf_counter()
    body = read(client, team_id, fix=False)
    took = time.perf_counter() - start
    deep = read(client, team_id, fix=False, page=2000, q="ALERT 4")

    print(f"50,000 alerts: one page through the route in {took * 1000:.0f} ms")
    assert len(body["rows"]) == 25
    assert body["visible"] == body["found"]["alerts"] == 50_000
    assert len({row["letter"] for row in body["rows"]}) > 1  # 20 rules, 2,500 alerts each
    # "alert 4", "alert 4x", ... "alert 4xxxx": 1 + 10 + 100 + 1,000 + 10,000; the last page.
    assert (deep["visible"], len(deep["rows"])) == (11_111, 0)
