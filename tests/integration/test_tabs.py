"""GET /api/teams/{id}/tabs on a real SQL Server (`icecream_it`, or `SQL_TEST_DATABASE`), with
Grafana faked over HTTP.

The rows, the prefix (`icecream-it-ap-`) and the clean-up are those of test_alert_page.py.
Run with `pytest -m integration -rs tests/integration/test_tabs.py`.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.registry.store import SqlRegistry
from icecream.states import AlertFacts, Bit, RuleFacts, to_fix
from tests.conftest import FakeClock, mock_permissions
from tests.integration.test_alert_page import (
    API,
    DB,
    GONE,
    VIEWABLE,
    live,
    pool,  # noqa: F401 (a fixture)
    publish,
    rule,
    team,
    uid,
)
from tests.integration.test_rules_route import (
    WEEK_1,
    Grafana,
    alert,
    client,  # noqa: F401 (a fixture: an org Admin)
    clock,  # noqa: F401 (a fixture)
    grafana,  # noqa: F401 (a fixture)
    icecream_deleted,
    sign_in,  # noqa: F401 (a fixture)
    sql_settings,  # noqa: F401 (a fixture)
    v1,
    v2,
)

pytestmark = pytest.mark.integration

FACTS = {
    uid("lat"): RuleFacts("v1", migrated=False, deleted=False),
    uid("moved"): RuleFacts("v1", migrated=True, deleted=False),
    uid("cpu"): RuleFacts("v2", migrated=False, deleted=False),
    uid("secret"): RuleFacts("v1", migrated=False, deleted=False),
    uid(GONE): RuleFacts("v1", migrated=False, deleted=True),  # fired, Icecream deleted it
}
# Each kind of alert To fix counts or leaves out (FR-5).
WORLD = [
    *alert(rule("lat"), Bit.HEARTBEAT),  # to fix
    *alert(rule("lat"), 0),  # to fix: a v1 alert of a rule not migrated
    *alert(rule("moved"), 0),
    *alert(rule("moved"), Bit.GENERIC_MESSAGE),  # to fix: an open problem, migrated or not
    *alert(rule("cpu"), 0, schema="v2"),
    *alert(rule("cpu"), Bit.GENERIC_MESSAGE, schema="v2"),  # to fix
    *alert(rule("cpu"), Bit.STUCK, schema="v2"),  # a pattern, not a defect
    *alert(rule("secret"), Bit.HEARTBEAT, n=2),  # to fix, in a folder some may not View
    *alert(rule(GONE), Bit.HEARTBEAT),  # a Deleted rule is never To fix
    *alert(None, 0),  # to fix: a v1 alert with no rule
    *alert(None, 0, schema="v2"),
]
TO_FIX = 7
RULES = 4  # lat, moved, cpu and secret: the copy `moved-v2` and the Deleted `gone` are not counted


@dataclass
class World:
    team_id: str
    run_id: str


@pytest.fixture
def world(pool: WebDatabasePool, grafana: Grafana) -> World:
    team_id = team(pool, "Tabs", API, DB)
    grafana.serve(
        [
            live(v1, "lat", "Latency", API),
            live(v1, "moved", "Moved", API),
            live(v2, "moved-v2", "Moved v2", API),
            live(v2, "cpu", "CPU", API),
            live(v1, "secret", "Classified", DB),
        ]
    )
    SqlRegistry(pool, FakeClock()).record_migration(
        original_uid=uid("moved"),
        original_title="Moved",
        created_uid=uid("moved-v2"),
        created_title="Moved v2",
        folder_uid=API,
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id=team_id,
    )
    icecream_deleted(pool, uid(GONE))
    return World(team_id, publish(pool, team_id, "tabs", WORLD))


def tabs(http: TestClient, team_id: str, **query: Any) -> dict[str, int]:
    response = http.get(f"/api/teams/{team_id}/tabs", params=query)
    assert response.status_code == 200, response.text
    return response.json()


def found(http: TestClient, team_id: str, **query: Any) -> tuple[int, int]:
    """Alerts' defaults (To fix, every application): how many it shows and how many it found."""
    response = http.get(f"/api/teams/{team_id}/alerts", params=query)
    assert response.status_code == 200, response.text
    body = response.json()
    return body["visible"], body["found"]["alerts"]


def rule_count(http: TestClient, team_id: str) -> int:
    response = http.get(f"/api/teams/{team_id}/rules")
    assert response.status_code == 200, response.text
    return response.json()["rule_count"]


def test_tabs_equal_alerts_and_rules(client: TestClient, world: World) -> None:
    expected = sum(
        to_fix(AlertFacts(r["alert_schema"], r["problem_mask"], True), FACTS.get(r["rule_uid"]))
        for r in WORLD
    )
    assert expected == TO_FIX  # the numbers above are the rules of FR-5, worked by hand

    body = tabs(client, world.team_id)

    # The tab is the list's count under its defaults, and the Rules screen's.
    assert body == {"to_fix": TO_FIX, "rules": RULES, "requests": 0}
    assert found(client, world.team_id) == (TO_FIX, TO_FIX)
    assert rule_count(client, world.team_id) == RULES


def test_a_viewer_reads_the_same_tabs_and_rows(
    sign_in: Callable[[str], TestClient], mock: respx.MockRouter, world: World
) -> None:
    """A list has no View filter: `secret`'s folder is not the Viewer's, and its alerts are
    shown and counted, as for an Admin."""
    mock_permissions(mock, VIEWABLE, API)
    mock_permissions(mock, [], DB)
    viewer = sign_in("Viewer")

    assert tabs(viewer, world.team_id) == {"to_fix": TO_FIX, "rules": RULES, "requests": 0}
    assert found(viewer, world.team_id) == (TO_FIX, TO_FIX)
    assert rule_count(viewer, world.team_id) == RULES


def test_tabs_read_the_week_asked_for(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = team(pool, "Two Weeks", API)
    grafana.serve([live(v1, "lat", "Latency", API)])
    publish(pool, team_id, "old", alert(rule("lat"), Bit.HEARTBEAT), end=WEEK_1)
    publish(pool, team_id, "new", alert(rule("lat"), Bit.HEARTBEAT, n=3))

    assert tabs(client, team_id) == {"to_fix": 3, "rules": 1, "requests": 0}
    # The week's own alerts, today's rules.
    assert tabs(client, team_id, week=str(WEEK_1.date())) == {
        "to_fix": 1,
        "rules": 1,
        "requests": 0,
    }
    unknown = client.get(f"/api/teams/{team_id}/tabs", params={"week": "2020-01-05"})
    assert (unknown.status_code, unknown.json()["error"]) == (404, "week_not_found")


def test_tabs_without_a_week_or_a_team(
    client: TestClient, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """No week: nothing to fix, and the rules are still the Rules screen's."""
    grafana.serve([live(v1, "lat", "Latency", API)])
    nothing, ruled = team(pool, "Nothing", DB), team(pool, "Ruled", API)

    assert tabs(client, nothing) == {"to_fix": 0, "rules": 0, "requests": 0}
    # The Rules screen lists the team's live rules though no week was published.
    assert rule_count(client, ruled) == 1
    assert tabs(client, ruled) == {"to_fix": 0, "rules": 1, "requests": 0}
    keyed = client.get(f"/api/teams/{ruled}/tabs", params={"week": str(WEEK_1.date())})
    assert (keyed.status_code, keyed.json()["error"]) == (404, "week_not_found")
    missing = client.get(f"/api/teams/{uid('nobody')}/tabs")
    assert (missing.status_code, missing.json()) == (
        404,
        {"error": "not_found", "message": "Team not found."},
    )
