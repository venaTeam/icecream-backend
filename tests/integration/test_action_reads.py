"""Resolve a URL, the folder page and the rule form (ICE-17 Task 3) on a real SQL Server
(`icecream_it`, or `SQL_TEST_DATABASE`), with Grafana and the compliance service faked over HTTP.

Every row these tests write has an id that starts with `icecream-ar-`, not `icecream-it-`: other
suites delete that prefix, so a parallel run would lose its rows. They are teams (their names
start "Icecream AR"), runs with their publications and alerts, and registry rows (by their uids),
deleted by that prefix before and after each test; the schema and every other row stay.
Run with `pytest -m integration -rs tests/integration/test_action_reads.py`.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.contract.models import TeamIn, TeamLinkIn
from icecream.main import create_app
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from icecream.states import Bit
from icecream.teams import TeamStore
from tests.conftest import (
    COMPLIANCE,
    GRAFANA,
    RULES,
    FakeClock,
    grafana_rule,
    login,
    mock_login,
    mock_permissions,
    mock_ruler,
)
from tests.fakes import MemorySessionStore
from tests.test_permissions import grant
from tests.test_standard_fields import REAL_SCHEMA

pytestmark = pytest.mark.integration

PREFIX = "icecream-ar-"
FOLDER_TITLES = {
    f"{PREFIX}api": "Checkout API",
    f"{PREFIX}db": "Checkout DB",
    f"{PREFIX}empty": "Checkout Empty",
    f"{PREFIX}other": "Shared Infra",
    f"{PREFIX}secret": "Secret Folder",
}
API, DB, EMPTY, OTHER, SECRET = FOLDER_TITLES
SCHEMA_URL = f"{COMPLIANCE}/api/v1/standard/schema"
WEEK_1 = datetime(2026, 11, 23)  # window_end of the older week
WEEK_2 = datetime(2026, 11, 30)
VIEWABLE = [grant("View", builtInRole="Viewer")]
SECRET_LABEL = "s3cr3t-label-value"


@pytest.fixture
def sql_settings(settings: Settings) -> Settings:
    return replace(settings, sql_database=load_sql_config().test_database)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()  # the real time: the test client judges the session cookie by it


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


def clean(pool: WebDatabasePool) -> None:
    like = {"p": f"{PREFIX}%"}
    with pool.connect() as db, db.transaction():
        db.execute("DELETE FROM review_publications WHERE run_id LIKE :p", like)
        db.execute("DELETE FROM runs WHERE run_id LIKE :p", like)  # and its alerts
        db.execute("DELETE FROM team_links WHERE l3_team_id LIKE :p OR l2_team_id LIKE :p", like)
        for table in ("team_operators", "team_folders", "team_changes", "teams"):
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


class Grafana:
    """Each folder's rules, the rules one by one, the folders and the compliance service."""

    def __init__(self, mock: respx.MockRouter) -> None:
        self.mock = mock
        self.listed: list[dict[str, Any]] = []
        self.list, _ = mock_ruler(mock, self.listed, FOLDER_TITLES, others_404=False)
        self.rules: dict[str, respx.Route] = {}
        self.schema = mock.get(SCHEMA_URL)
        self.schema.respond(json=REAL_SCHEMA)

    def route(self, uid: str) -> respx.Route:
        """The route of one rule's own read (short name)."""
        if uid not in self.rules:
            self.rules[uid] = self.mock.get(f"{RULES}/{PREFIX}{uid}")
        return self.rules[uid]

    def serve(self, *listed: dict[str, Any], only_read: tuple[dict[str, Any], ...] = ()) -> None:
        """`listed` are in their folders and can be read; `only_read` can be read but are in no
        folder's answer."""
        self.listed[:] = listed
        for rule in (*listed, *only_read):
            self.route(rule["uid"].removeprefix(PREFIX)).respond(json=rule)

    def down(self) -> None:
        for route in (self.list, *self.rules.values()):
            route.mock(side_effect=httpx.ConnectError("down"))


@pytest.fixture
def grafana(mock: respx.MockRouter) -> Grafana:
    return Grafana(mock)


def rule(
    uid: str,
    title: str,
    folder: str = API,
    *,
    labels: dict[str, str] | None = None,
    annotations: dict[str, str] | None = None,
    v2: bool = False,
    updated: str = "2026-01-01T00:00:00Z",
) -> dict[str, Any]:
    if labels is None:
        labels = {"Appchi - checkout": "true"} if v2 else {"team": "ops"}
    found = grafana_rule(f"{PREFIX}{uid}", title, folder=folder)
    return {**found, "labels": labels, "annotations": annotations or {}, "updated": updated}


def make_team(
    pool: WebDatabasePool, name: str, *folders: str, v2_operators: tuple[str, ...] = ()
) -> str:
    record = TeamStore(pool, GRAFANA).create(
        TeamIn(
            name=name,
            v1_operators=[],
            v2_operators=list(v2_operators),
            folders=[f"{GRAFANA}/dashboards/f/{uid}/x" for uid in folders],
        ),
        "alice",
    )
    assert record.team_id.startswith(PREFIX)
    return record.team_id


def alert(
    uid: str,
    mask: int = 0,
    *,
    schema: str = "v1",
    events: int = 5,
    message: str | None = None,
) -> dict[str, Any]:
    return {
        "rule_uid": f"{PREFIX}{uid}",
        "alert_schema": schema,
        "problem_mask": int(mask),
        "checked": True,
        "cycles": 2,
        "events": events,
        "application": "app",
        "message": message,
        "component": None,
    }


def publish(
    pool: WebDatabasePool, team_id: str, run: str, end: datetime, *alerts: dict[str, Any]
) -> None:
    """A completed run with its alerts, published."""
    run_id, start, now = f"{PREFIX}{run}", end - timedelta(days=7), datetime(2026, 12, 1, 9, 0)
    with pool.connect() as db, db.transaction():
        db.execute(
            """INSERT INTO runs (run_id, run_at, team_id, team_display_name, window_start,
                                 window_end, registry_version, registry_sha256,
                                 registry_entry_snapshot, ruleset_version, prompt_version,
                                 llm_assessed, phase_derived, app_version, status, started_at,
                                 completed_at)
               VALUES (:run_id, :now, :team_id, N'Icecream AR', :start, :end, N'v', N'0',
                       N'{}', N'r', N'p', 1, N'phase_0', N'test', N'completed', :now, :now)""",
            {"run_id": run_id, "now": now, "team_id": team_id, "start": start, "end": end},
        )
        db.execute(
            """INSERT INTO review_publications (run_id, team_id, window_start, window_end,
                                                published_at, published_by)
               VALUES (:run_id, :team_id, :start, :end, :now, N'it')""",
            {"run_id": run_id, "team_id": team_id, "start": start, "end": end, "now": now},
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


def migrate(
    pool: WebDatabasePool,
    original: str | None,
    copy: str,
    *,
    team_id: str,
    original_title: str | None = "Payment errors",
    copy_title: str = "Payment errors v2",
    folder: str = API,
    via: str = "clone",
    on: datetime = datetime(2026, 11, 12, 10, 0, tzinfo=UTC),
) -> None:
    SqlRegistry(pool, FakeClock(on.timestamp())).record_migration(
        original_uid=None if original is None else f"{PREFIX}{original}",
        original_title=original_title,
        created_uid=f"{PREFIX}{copy}",
        created_title=copy_title,
        folder_uid=folder,
        deleted_original=False,
        created_via=via,
        migrated_by="alice",
        team_id=team_id,
    )


def resolve(http: TestClient, url: str) -> Any:
    return http.post("/api/rules/resolve", json={"url": url})


def folder_page(http: TestClient, team_id: str, folder: str) -> Any:
    return http.get(f"/api/folders/{folder}/rules?team={team_id}")


def form(http: TestClient, team_id: str, uid: str) -> Any:
    return http.get(f"/api/rules/{PREFIX}{uid}/form?team={team_id}")


def uids(rows: list[dict[str, Any]]) -> list[str]:
    return [row["uid"].removeprefix(PREFIX) for row in rows]


def error(response: Any) -> tuple[int, str, str]:
    body = response.json()
    return response.status_code, body["error"], body["message"]


def a_viewer(
    sign_in: Any, mock: respx.MockRouter, *, viewable: tuple[str, ...], hidden: tuple[str, ...] = ()
) -> TestClient:
    """alice as a Viewer who may View `viewable` folders and no other."""
    for folder in viewable:
        mock_permissions(mock, VIEWABLE, folder)
    for folder in hidden:
        mock_permissions(mock, [], folder)
    viewer: TestClient = sign_in("Viewer")
    return viewer


# Resolve: each kind of URL.


@pytest.mark.parametrize(
    "shape",
    [
        "{g}/alerting/grafana/{uid}/view",
        "{g}/alerting/grafana/{uid}/view?orgId=1#x",
        "{g}/alerting/grafana/{uid}/edit",
        "{g}/alerting/grafana/{uid}?orgId=1",
        "{uid}",
        "  {uid}\n",
    ],
)
def test_a_rule_url_or_uid_resolves(client: TestClient, grafana: Grafana, shape: str) -> None:
    grafana.serve(rule("lat", "Checkout latency"))

    response = resolve(client, shape.format(g=GRAFANA, uid=f"{PREFIX}lat"))

    assert response.status_code == 200
    assert response.json() == {
        "kind": "rule",
        "uid": f"{PREFIX}lat",
        "schema": "v1",
        "migrated": None,
    }


def test_a_v2_rule_resolves_to_edit(client: TestClient, grafana: Grafana) -> None:
    grafana.serve(rule("cpu", "Gateway CPU", v2=True))

    answer = resolve(client, f"{GRAFANA}/alerting/grafana/{PREFIX}cpu/view").json()

    assert (answer["kind"], answer["schema"], answer["migrated"]) == ("rule", "v2", None)


@pytest.mark.parametrize(
    "shape",
    [
        "{g}/dashboards/f/{uid}",
        "{g}/dashboards/f/{uid}/checkout-api",
        "{g}/dashboards/f/{uid}/checkout-api?orgId=1",
        "{g}/dashboards/f/{uid}?orgId=1#x",
        "{g}/folders/{uid}",
    ],
)
def test_a_folder_url_resolves(client: TestClient, grafana: Grafana, shape: str) -> None:
    response = resolve(client, shape.format(g=GRAFANA, uid=API))

    assert response.json() == {"kind": "folder", "uid": API, "schema": None, "migrated": None}


@pytest.mark.parametrize(
    "text",
    [
        "https://evil.test/dashboards/f/abc123/checkout-api",  # another host
        "http://user:pw@grafana.test/dashboards/f/abc123/checkout-api",  # user info
        f"{GRAFANA}/dashboards/f/abc123/../checkout-api",  # a dot segment
        f"{GRAFANA}/dashboards/f/abc123/%2e%2e/checkout-api",  # the same, encoded
        "https://evil.test/folders/abc123",
    ],
)
def test_a_folder_url_that_is_not_this_grafanas_is_not_read_as_a_rule(
    client: TestClient, grafana: Grafana, text: str
) -> None:
    # Its last segment is a valid UID, but the URL is a folder's: nothing is read from Grafana.
    grafana.serve(rule("checkout-api", "Checkout API rule"))

    response = resolve(client, text)

    assert error(response)[:2] == (400, "not_grafana")
    assert grafana.route("checkout-api").call_count == 0


def test_a_rule_url_of_another_host_is_still_read_as_a_rule(
    client: TestClient, grafana: Grafana
) -> None:
    # As the compliance service reads it (A14): only a folder-shaped URL is refused.
    grafana.serve(rule("lat", "Checkout latency"))

    response = resolve(client, f"https://other.test/alerting/grafana/{PREFIX}lat/view")

    assert (response.status_code, response.json()["uid"]) == (200, f"{PREFIX}lat")


@pytest.mark.parametrize("text", ["", "   ", "\n"])
def test_an_empty_paste_is_refused(client: TestClient, text: str) -> None:
    assert error(resolve(client, text)) == (
        400,
        "empty",
        "Paste the URL of a rule or a folder from Grafana.",
    )


@pytest.mark.parametrize(
    "text", ["not a url", "ftp://grafana.test/alerting/grafana/x/view", f"{GRAFANA}/", "a/b c"]
)
def test_anything_else_is_not_a_grafana_url(client: TestClient, text: str) -> None:
    assert error(resolve(client, text)) == (
        400,
        "not_grafana",
        "That isn't a Grafana alert rule or folder URL. Copy it from the rule's page in Grafana.",
    )


def test_each_paste_reads_its_one_rule(client: TestClient, grafana: Grafana) -> None:
    """A rule in no team folder is read by itself, once a paste, as Grafana's UI would."""
    grafana.serve(rule("lat", "Listed"), only_read=(rule("new", "Made a moment ago"),))

    first = resolve(client, f"{PREFIX}new")
    second = resolve(client, f"{PREFIX}new")

    assert (first.status_code, first.json()["uid"]) == (200, f"{PREFIX}new")
    assert second.status_code == 200
    assert grafana.route("new").call_count == 2


def test_a_rule_grafana_does_not_have_was_deleted(client: TestClient, grafana: Grafana) -> None:
    grafana.route("gone").respond(404)

    assert error(resolve(client, f"{PREFIX}gone")) == (
        404,
        "rule_deleted",
        "This rule was deleted.",
    )


# Resolve: who may View.


def test_no_view_on_a_folder_or_a_rule(
    sign_in: Any, mock: respx.MockRouter, grafana: Grafana
) -> None:
    grafana.serve(rule("hidden", "Secret title", SECRET), rule("lat", "Checkout latency"))
    viewer = a_viewer(sign_in, mock, viewable=(API,), hidden=(SECRET,))

    folder = resolve(viewer, f"{GRAFANA}/dashboards/f/{SECRET}/x")
    hidden = resolve(viewer, f"{GRAFANA}/alerting/grafana/{PREFIX}hidden/view")
    fine = resolve(viewer, f"{PREFIX}lat")

    assert error(folder) == (403, "folder_access", "This folder requires Grafana folder access.")
    assert error(hidden) == (403, "folder_access", "This rule requires Grafana folder access.")
    assert "Secret title" not in hidden.text
    assert fine.status_code == 200


# Resolve: an already migrated v1 rule.


def test_a_migrated_v1_rule_is_refused_with_the_day(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Migrated", API)
    # The copy is not in the list (made a moment ago, by a legacy route): the read confirms it.
    grafana.serve(
        rule("orig", "Payment errors"), only_read=(rule("orig-v2", "Payment errors v2", v2=True),)
    )
    migrate(pool, "orig", "orig-v2", team_id=team_id)

    response = resolve(client, f"{PREFIX}orig")

    assert error(response) == (
        409,
        "already_migrated",
        "“Payment errors” was already migrated on 12 Nov 2026.",
    )
    assert grafana.route("orig-v2").call_count == 1


def test_a_copy_that_is_gone_does_not_block(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Gone", API)
    grafana.serve(rule("orig", "Payment errors"))
    grafana.route("orig-v2").respond(404)
    migrate(pool, "orig", "orig-v2", team_id=team_id)

    assert resolve(client, f"{PREFIX}orig").status_code == 200


def test_a_row_of_the_old_tool_with_no_known_copy_does_not_block(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    make_team(pool, "Icecream AR Old Tool", API)
    grafana.serve(rule("orig", "Payment errors"))
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=f"{PREFIX}orig",
        original_title="Payment errors",
        created_uid=None,
        created_title="",
        folder_uid=API,
        deleted_original=False,
        created_via="clone",
        migrated_by=None,
        team_id=None,
    )

    assert resolve(client, f"{PREFIX}orig").status_code == 200


def test_an_older_live_copy_counts_when_the_newest_is_gone(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Older", API)
    grafana.serve(rule("orig", "Payment errors"), only_read=(rule("old-copy", "Old copy"),))
    grafana.route("new-copy").respond(404)
    migrate(pool, "orig", "old-copy", team_id=team_id, on=datetime(2026, 10, 3, tzinfo=UTC))
    migrate(pool, "orig", "new-copy", team_id=team_id, on=datetime(2026, 11, 20, tzinfo=UTC))

    response = resolve(client, f"{PREFIX}orig")

    assert error(response)[1:] == (
        "already_migrated",
        "“Payment errors” was already migrated on 3 Oct 2026.",
    )
    assert grafana.route("new-copy").call_count == 1  # the newest was asked first


def test_a_copy_that_cannot_be_confirmed_blocks(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Unsure", API)
    grafana.serve(rule("orig", "Payment errors"))
    grafana.route("orig-v2").respond(500, text="boom: internal detail")
    migrate(pool, "orig", "orig-v2", team_id=team_id)

    response = resolve(client, f"{PREFIX}orig")

    # Neither "migrated" nor "not migrated": the answer says so, without Grafana's text.
    assert error(response) == (502, "grafana_unavailable", "Grafana can't be reached. Try again.")
    assert "boom" not in response.text


# Grafana down.


@pytest.mark.parametrize("read", ["resolve", "folder", "form"])
def test_grafana_down_is_grafana_unavailable(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
    read: str,
) -> None:
    team_id = make_team(pool, "Icecream AR Down", API)
    grafana.serve(rule("lat", "Checkout latency"))
    grafana.down()

    response = {
        "resolve": lambda: resolve(client, f"{PREFIX}lat"),
        "folder": lambda: folder_page(client, team_id, API),
        "form": lambda: form(client, team_id, "lat"),
    }[read]()

    # A team's folders not read is 503 (`GrafanaUnavailable`); one rule not read is 502.
    status = 503 if read == "folder" else 502
    assert error(response) == (
        status,
        "grafana_unavailable",
        "Grafana can't be reached. Try again.",
    )


# The folder page.


def test_an_empty_folder(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    team_id = make_team(pool, "Icecream AR Empty", EMPTY)
    grafana.serve(rule("lat", "Checkout latency"))

    response = folder_page(client, team_id, EMPTY)

    assert response.status_code == 200
    page = response.json()
    assert (page["v1"], page["v2"], page["v1_left"], page["v1_migrated"]) == ([], [], 0, 0)
    assert page["folder"] == {
        "uid": EMPTY,
        "title": "Checkout Empty",
        "url": f"{GRAFANA}/dashboards/f/{EMPTY}/",
    }
    assert datetime.fromisoformat(page["as_of"]).year >= 2026


def test_a_folder_with_every_v1_rule_migrated(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR All Done", API)
    grafana.serve(
        rule("a", "Alpha"),
        rule("a-v2", "Alpha v2", v2=True),
        rule("b", "Beta"),
        rule("b-v2", "Beta v2", v2=True),
    )
    migrate(pool, "a", "a-v2", team_id=team_id, original_title="Alpha", copy_title="Alpha v2")
    migrate(pool, "b", "b-v2", team_id=team_id, original_title="Beta", copy_title="Beta v2")

    page = folder_page(client, team_id, API).json()

    assert (page["v1_left"], page["v1_migrated"]) == (0, 2)
    assert [(r["uid"], r["state"]) for r in page["v1"]] == [
        (f"{PREFIX}a", "migrated"),
        (f"{PREFIX}b", "migrated"),
    ]
    assert page["v1"][0]["migrated"] == {
        "copy_uid": f"{PREFIX}a-v2",
        "copy_title": "Alpha v2",
        "migrated_at": page["v1"][0]["migrated"]["migrated_at"],
    }
    assert datetime.fromisoformat(page["v1"][0]["migrated"]["migrated_at"]).day == 12
    # The copies are the v2 lane's, each naming its original.
    assert uids(page["v2"]) == ["a-v2", "b-v2"]
    assert page["v2"][0]["copy_of"] == {"uid": f"{PREFIX}a", "title": "Alpha"}


def test_both_lanes_in_order(client: TestClient, pool: WebDatabasePool, grafana: Grafana) -> None:
    team_id = make_team(pool, "Icecream AR Lanes", API)
    grafana.serve(
        rule("zeta-ready", "Zeta quiet rule"),
        rule("alpha-delete", "Alpha heartbeat"),
        rule("mid-noise", "Mid stuck"),
        rule("review", "Zz review"),
        rule("done", "Aaa done"),
        rule("done-v2", "Aaa done v2", v2=True),
        rule("v2-ok", "beta ok", v2=True),
        rule("v2-ok-2", "Alpha ok", v2=True),
        rule("v2-bad", "Zulu heartbeat", v2=True),
        rule("v2-msg", "Mike message", v2=True),
        rule("made", "Brand new", v2=True),
    )
    migrate(pool, "done", "done-v2", team_id=team_id, original_title="Aaa done")
    migrate(pool, None, "made", team_id=team_id, via="create", copy_title="Brand new")
    publish(
        pool,
        team_id,
        "lanes-w",
        WEEK_2,
        alert("alpha-delete", Bit.HEARTBEAT),
        alert("mid-noise", Bit.STUCK),
        alert("review", Bit.GENERIC_MESSAGE),
        alert("v2-bad", Bit.HEARTBEAT, schema="v2"),
        alert("v2-msg", Bit.GENERIC_MESSAGE, schema="v2"),
    )

    page = folder_page(client, team_id, API).json()

    # Ready to migrate, Review, Fix the noise, Delete, then the migrated one.
    assert uids(page["v1"]) == ["zeta-ready", "review", "mid-noise", "alpha-delete", "done"]
    assert [r["state"] for r in page["v1"]] == [
        "ready_to_migrate",
        "review_first",
        "fix_noise_first",
        "delete_first",
        "migrated",
    ]
    assert (page["v1_left"], page["v1_migrated"]) == (4, 1)
    # The v2 lane: by state, then title (case ignored: "Aaa done v2", "Alpha ok", "beta ok").
    assert [(r["uid"].removeprefix(PREFIX), r["state"]) for r in page["v2"]] == [
        ("v2-bad", "v2_delete"),
        ("v2-msg", "v2_better_message"),
        ("done-v2", "v2"),
        ("v2-ok-2", "v2"),
        ("v2-ok", "v2"),
        ("made", "v2"),
    ]
    by_uid = {r["uid"].removeprefix(PREFIX): r for r in page["v2"]}
    assert by_uid["made"]["new"] is True and by_uid["made"]["copy_of"] is None
    assert by_uid["done-v2"]["new"] is False
    assert by_uid["done-v2"]["copy_of"] == {"uid": f"{PREFIX}done", "title": "Aaa done"}


def test_a_folder_the_team_does_not_own_has_the_teams_states(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Guest", API)
    other_team = make_team(pool, "Icecream AR Guest Two", DB)
    grafana.serve(
        rule("lat", "Checkout latency"), rule("far", "Far away", OTHER), rule("calm", "Calm", OTHER)
    )
    publish(pool, team_id, "guest-w", WEEK_2, alert("far", Bit.HEARTBEAT))
    # Another team's week for the same rule says something else: it must not leak across.
    publish(pool, other_team, "guest-w2", WEEK_2, alert("far", Bit.GENERIC_MESSAGE, events=7))

    response = folder_page(client, team_id, OTHER)
    second = folder_page(client, other_team, OTHER)

    # Its rules are not the team's, yet they have states (A12): a rule that fired for the team
    # has its lane, one that never fired is quiet.
    assert response.status_code == 200
    assert [(r["uid"], r["state"], r["alerts"]) for r in response.json()["v1"]] == [
        (f"{PREFIX}calm", "ready_to_migrate", 0),
        (f"{PREFIX}far", "delete_first", 1),
    ]
    assert [(r["uid"], r["state"], r["alerts"]) for r in second.json()["v1"]] == [
        (f"{PREFIX}calm", "ready_to_migrate", 0),
        (f"{PREFIX}far", "review_first", 1),
    ]
    assert uids(folder_page(client, team_id, API).json()["v1"]) == ["lat"]


def test_an_unknown_team_is_404_before_anything_is_read(
    client: TestClient,
    grafana: Grafana,
) -> None:
    grafana.serve(rule("lat", "Checkout latency"))

    for response in (
        folder_page(client, f"{PREFIX}nobody", API),
        form(client, f"{PREFIX}nobody", "lat"),
    ):
        assert error(response) == (404, "not_found", "Team not found.")
    assert not grafana.list.called and grafana.route("lat").call_count == 0


def test_an_unknown_folder_is_404_when_grafana_says_so(
    client: TestClient, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream AR Nowhere", API)
    asked = mock.get(f"{GRAFANA}/api/folders/{PREFIX}nowhere").respond(404)

    response = folder_page(client, team_id, f"{PREFIX}nowhere")  # an org Admin may View any

    assert error(response) == (404, "not_found", "Folder not found.")
    assert asked.call_count == 1


def test_an_unknown_folder_is_403_for_a_caller_who_may_not_view_it(
    sign_in: Any, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream AR Nowhere 2", API)
    # Grafana has no such folder: for a caller it is the same as a hidden one (no hint).
    mock.get(f"{GRAFANA}/api/access-control/folders/{PREFIX}nowhere").respond(404)
    asked = mock.get(f"{GRAFANA}/api/folders/{PREFIX}nowhere").respond(404)
    viewer = a_viewer(sign_in, mock, viewable=(API,))

    response = folder_page(viewer, team_id, f"{PREFIX}nowhere")

    assert error(response) == (403, "folder_access", "This folder requires Grafana folder access.")
    assert asked.call_count == 0


def test_a_viewable_folder_made_after_the_list_was_read_opens(
    sign_in: Any, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream AR Fresh Folder", API)
    fresh = f"{PREFIX}fresh"  # not in the folder list
    mock.get(f"{GRAFANA}/api/folders/{fresh}").respond(json={"uid": fresh, "title": "Brand New"})
    viewer = a_viewer(sign_in, mock, viewable=(API, fresh))

    response = folder_page(viewer, team_id, fresh)

    assert response.status_code == 200
    page = response.json()
    assert page["folder"] == {
        "uid": fresh,
        "title": "Brand New",
        "url": f"{GRAFANA}/dashboards/f/{fresh}/",
    }
    assert (page["v1"], page["v2"]) == ([], [])


def test_a_folder_grafana_fails_to_confirm_is_502(
    client: TestClient, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream AR Unsure Folder", API)
    mock.get(f"{GRAFANA}/api/folders/{PREFIX}nowhere").respond(500, text="boom: detail")

    response = folder_page(client, team_id, f"{PREFIX}nowhere")

    assert error(response) == (502, "grafana_unavailable", "Grafana can't be reached. Try again.")
    assert "boom" not in response.text


@pytest.mark.parametrize("read", ["resolve folder", "resolve rule", "folder", "form"])
def test_a_view_check_that_cannot_be_made_is_502_not_a_refusal(
    sign_in: Any, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana, read: str
) -> None:
    team_id = make_team(pool, "Icecream AR View Down", API)
    grafana.serve(rule("lat", "Checkout latency"))
    viewer = a_viewer(sign_in, mock, viewable=())
    mock_permissions(mock, VIEWABLE, API).mock(side_effect=httpx.ConnectError("down"))

    response = {
        "resolve folder": lambda: resolve(viewer, f"{GRAFANA}/dashboards/f/{API}/x"),
        "resolve rule": lambda: resolve(viewer, f"{PREFIX}lat"),
        "folder": lambda: folder_page(viewer, team_id, API),
        "form": lambda: form(viewer, team_id, "lat"),
    }[read]()

    # Not "requires Grafana folder access": Grafana did not say no.
    assert error(response) == (502, "grafana_unavailable", "Grafana can't be reached. Try again.")


def test_no_view_on_the_folder_shows_nothing_of_it(
    sign_in: Any, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream AR Locked", API)
    grafana.serve(rule("hidden", "Secret title", SECRET, labels={"x": SECRET_LABEL}))
    viewer = a_viewer(sign_in, mock, viewable=(API,), hidden=(SECRET,))

    response = folder_page(viewer, team_id, SECRET)

    assert error(response) == (403, "folder_access", "This folder requires Grafana folder access.")
    assert set(response.json()) == {"error", "message"} and "Secret title" not in response.text


def test_a_title_in_a_folder_the_caller_cannot_view_stays_hidden(
    sign_in: Any, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream AR Hidden Title", API)
    grafana.serve(
        rule("orig", "Payment errors"),
        rule("orig-v2", "Secret copy title", SECRET, v2=True),
        rule("later", "Later copy", v2=True),
        rule("later-from", "Secret original title", SECRET),
    )
    migrate(pool, "orig", "orig-v2", team_id=team_id, copy_title="Secret copy title", folder=SECRET)
    migrate(
        pool,
        "later-from",
        "later",
        team_id=team_id,
        original_title="Secret original title",
        copy_title="Later copy",
    )
    viewer = a_viewer(sign_in, mock, viewable=(API,), hidden=(SECRET,))

    response = folder_page(viewer, team_id, API)

    page = response.json()
    assert page["v1"][0]["migrated"]["copy_uid"] == f"{PREFIX}orig-v2"
    assert page["v1"][0]["migrated"]["copy_title"] == f"{PREFIX}orig-v2"  # the uid, not the title
    assert page["v2"][0]["copy_of"] is None  # an original that can't be seen is not named
    assert "Secret copy title" not in response.text
    assert "Secret original title" not in response.text


# The form.


V1_LABELS = {
    "application": "Checkout",
    "object": "gateway",
    "severity": "critical",
    "site": "dc1",
    "environment": "production",
    "operator": "ops-1",
}


def test_the_form_starts_from_the_live_rule(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(
        pool, "Icecream AR Form", API, v2_operators=("Appchi - checkout", "Appchi - other")
    )
    grafana.serve(
        rule(
            "lat",
            "Checkout latency",
            labels=V1_LABELS,
            annotations={"message": "Latency is high", "runbook": "https://x.test/r"},
            updated="2026-03-04T05:06:07Z",
        )
    )
    publish(
        pool,
        team_id,
        "form-w",
        WEEK_2,
        alert("lat", Bit.GENERIC_MESSAGE, events=9, message="Latency is high"),
        alert("lat", Bit.HEARTBEAT, events=2, message="No heartbeat"),
        alert("other", Bit.STUCK, message="Another rule's"),
    )

    response = form(client, team_id, "lat")

    assert response.status_code == 200
    page = response.json()
    assert page["values"] == {
        "Send-Alert": None,
        "Appchi-$operator": None,
        "component": "gateway",
        "application": "Checkout",
        "node_name": None,
        "severity": "critical",
        "network": None,
        "site": "dc1",
        "environment": "production",
        "message": "Latency is high",
        "impact": None,
        "Runbook_url": None,
    }
    assert page["carried"] == [
        "component",
        "application",
        "severity",
        "site",
        "environment",
        "message",
    ]
    assert page["updated"] == "2026-03-04T05:06:07Z"
    assert page["policy"] == "Appchi - checkout"  # the team's first v2 operator
    assert [a["message"] for a in page["alerts"]] == ["Latency is high", "No heartbeat"]
    assert all(len(a["alert_id"]) == 64 for a in page["alerts"])
    assert (page["rule"]["uid"], page["rule"]["state"]) == (f"{PREFIX}lat", "delete_first")
    assert page["folder"]["uid"] == API and page["folder"]["title"] == "Checkout API"


def test_form_component_from_object(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Object", API)
    grafana.serve(rule("lat", "Checkout latency", labels={"object": "gateway"}))

    page = form(client, team_id, "lat").json()

    assert page["values"]["component"] == "gateway"
    assert "component" in page["carried"]


@pytest.mark.parametrize("labels", [{"application": "Checkout"}, {"object": ""}])
def test_form_no_object_component_empty(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
    labels: dict[str, str],
) -> None:
    team_id = make_team(pool, "Icecream AR No Object", API)
    grafana.serve(rule("lat", "Checkout latency", labels=labels))

    page = form(client, team_id, "lat").json()

    assert page["values"]["component"] is None
    assert "component" not in page["carried"]


def test_a_v2_rule_keeps_its_own_policy_and_component(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR V2 Form", API, v2_operators=("Appchi - checkout",))
    grafana.serve(
        rule("cpu", "Gateway CPU", labels={"Appchi - kafka": "true", "component": "broker"})
    )

    page = form(client, team_id, "cpu").json()

    assert page["policy"] == "Appchi - kafka"
    assert page["values"]["component"] == "broker"
    assert page["values"]["Appchi-$operator"] == "Appchi - kafka"
    assert page["rule"]["schema"] == "v2"


def test_the_policy_is_none_for_a_team_with_no_v2_operator(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR No Policy", API)
    grafana.serve(rule("lat", "Checkout latency"))

    assert form(client, team_id, "lat").json()["policy"] is None


def test_the_policy_is_the_one_migrate_gives_the_copy(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    """A rule carrying a linked LVL2 team's V1 operator: that team's V2 operator (`copy_operator`)."""
    store = TeamStore(pool, GRAFANA)
    ops = store.create(
        TeamIn(
            name="Icecream AR Ops",
            v1_operators=["CLOUD-OPS"],
            v2_operators=["Appchi - cloud-ops"],
            folders=[],
            level="L2",
        ),
        "alice",
    )
    strm = store.create(
        TeamIn(
            name="Icecream AR Strm",
            v1_operators=["STREAMING"],
            v2_operators=["Appchi - streaming"],
            folders=[f"{GRAFANA}/dashboards/f/{API}/x"],
            level="L3",
            links=[TeamLinkIn(team_id=ops.team_id)],
        ),
        "alice",
    )
    grafana.serve(rule("lat", "Checkout latency", labels={"operator": "CLOUD-OPS"}))

    assert form(client, strm.team_id, "lat").json()["policy"] == "Appchi - cloud-ops"


def test_the_alerts_are_the_latest_weeks(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Weeks", API)
    quiet = make_team(pool, "Icecream AR No Week", API)
    grafana.serve(rule("lat", "Checkout latency"))
    publish(pool, team_id, "wk-old", WEEK_1, alert("lat", message="Last week's"))
    publish(pool, team_id, "wk-new", WEEK_2, alert("lat", message="This week's"))

    assert [a["message"] for a in form(client, team_id, "lat").json()["alerts"]] == ["This week's"]
    assert form(client, quiet, "lat").json()["alerts"] == []  # a team with no week


def test_the_form_reads_the_rule_fresh(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Fresh", API)
    listed = rule(
        "lat", "Checkout latency", labels={"object": "old"}, updated="2026-01-01T00:00:00Z"
    )
    grafana.serve(listed)
    grafana.route("lat").respond(
        json=rule(
            "lat", "Checkout latency", labels={"object": "new"}, updated="2026-02-02T00:00:00Z"
        )
    )

    page = form(client, team_id, "lat").json()

    # What the 30 s list holds may be older than Grafana: `updated` is the one the values are of.
    assert (page["values"]["component"], page["updated"]) == ("new", "2026-02-02T00:00:00Z")


def test_the_form_of_a_rule_outside_the_teams_folders(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Outside", API)
    grafana.serve(rule("far", "Far away", OTHER, labels={"object": "x"}))

    response = form(client, team_id, "far")

    assert response.status_code == 200
    assert response.json()["rule"]["state"] == "ready_to_migrate"
    assert response.json()["folder"]["uid"] == OTHER


def test_the_form_of_a_rule_grafana_does_not_have(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Form Gone", API)
    grafana.route("gone").respond(404)

    assert error(form(client, team_id, "gone")) == (404, "rule_deleted", "This rule was deleted.")


def test_no_view_means_no_form(
    sign_in: Any, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream AR Form Locked", API)
    grafana.serve(
        rule(
            "hidden",
            "Secret title",
            SECRET,
            labels={"object": SECRET_LABEL},
            annotations={"message": SECRET_LABEL},
        )
    )
    publish(pool, team_id, "lock-w", WEEK_2, alert("hidden", message=SECRET_LABEL))
    viewer = a_viewer(sign_in, mock, viewable=(API,), hidden=(SECRET,))

    response = form(viewer, team_id, "hidden")

    assert error(response) == (403, "folder_access", "This rule requires Grafana folder access.")
    assert "Secret title" not in response.text and SECRET_LABEL not in response.text


def test_compliance_down_the_form_still_loads_with_the_cached_standard(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
    clock: FakeClock,
) -> None:
    team_id = make_team(pool, "Icecream AR Compliance", API)
    grafana.serve(rule("lat", "Checkout latency", labels={"object": "gateway"}))
    first = form(client, team_id, "lat")
    clock.advance(700)  # the standard is kept 10 minutes: the next read asks again
    grafana.schema.mock(side_effect=httpx.ConnectError("down"))

    second = form(client, team_id, "lat")

    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json()["values"] == first.json()["values"]
    assert grafana.schema.call_count == 2  # it did ask, and failed


def test_compliance_down_with_no_standard_kept_is_502(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR No Standard", API)
    grafana.serve(rule("lat", "Checkout latency"))
    grafana.schema.mock(side_effect=httpx.ConnectError("down"))

    assert error(form(client, team_id, "lat")) == (
        502,
        "compliance_error",
        "The compliance service failed.",
    )


def test_reading_logs_no_labels_or_annotations(
    client: TestClient,
    pool: WebDatabasePool,
    grafana: Grafana,
    caplog: pytest.LogCaptureFixture,
) -> None:
    team_id = make_team(pool, "Icecream AR Logs", API)
    grafana.serve(
        rule(
            "lat",
            "Checkout latency",
            labels={"object": SECRET_LABEL},
            annotations={"message": SECRET_LABEL},
        )
    )
    caplog.set_level(logging.DEBUG)

    assert form(client, team_id, "lat").status_code == 200
    assert resolve(client, f"{PREFIX}lat").status_code == 200
    assert folder_page(client, team_id, API).status_code == 200

    assert SECRET_LABEL not in caplog.text


def test_reads_change_nothing(
    client: TestClient,
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
) -> None:
    team_id = make_team(pool, "Icecream AR Read Only", API)
    grafana.serve(rule("lat", "Checkout latency"), only_read=(rule("new", "Only read"),))
    migrate(pool, "lat", "lat-v2", team_id=team_id)
    grafana.route("lat-v2").respond(404)

    resolve(client, f"{PREFIX}new")
    resolve(client, f"{PREFIX}lat")
    resolve(client, f"{GRAFANA}/dashboards/f/{API}/x")
    folder_page(client, team_id, API)
    form(client, team_id, "lat")

    sent = {call.request.method for call in mock.calls}
    assert sent == {"GET"}  # no POST, PUT or DELETE reached Grafana or the compliance service
