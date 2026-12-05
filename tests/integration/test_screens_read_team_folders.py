"""Each team screen reads only the team's folders, when it opens: one ruler GET and one
`get_folder` per folder, kept 60 s for the whole team (the spec's Amendment; Review Focus 2, 3, 5).

On a real SQL Server (`alerts_bi_test`), with Grafana faked over HTTP; every Grafana call after
login is counted. Rows are written and removed by the `icecream-it-` prefix, as in
test_rules_route.py.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.teams import TeamRecord
from tests.conftest import FakeClock, grafana_rule, mock_ruler, ruler_answer
from tests.integration.test_rules_route import (
    PREFIX,
    WEEK_2,
    alert,
    clock,  # noqa: F401 (a fixture)
    make_team,
    pool,  # noqa: F401 (a fixture)
    publish,
    rules_of,
    sign_in,  # noqa: F401 (a fixture)
    sql_settings,  # noqa: F401 (a fixture)
)

pytestmark = pytest.mark.integration

SCREENS = ["rules", "overview", "plan", "alerts", "tabs"]
KAFKA, ORDERS = "kafka-ops", "orders"
TITLES = {KAFKA: "Kafka Ops", ORDERS: "Orders"}


class Grafana:
    """The team's folders in Grafana, and the calls made to Grafana since sign-in."""

    def __init__(self, mock: respx.MockRouter, client: TestClient, team_id: str) -> None:
        self.mock, self.client, self.team_id = mock, client, team_id
        self.rules = [
            grafana_rule(f"{PREFIX}kafka-broker-down", "Kafka broker down", folder=KAFKA),
            grafana_rule(f"{PREFIX}orders-consumer-lag", "Orders consumer lag", folder=ORDERS),
        ]
        self.ruler, _ = mock_ruler(mock, self.rules, TITLES)
        self.start = len(mock.calls)

    @property
    def calls(self) -> int:
        return len(self.mock.calls) - self.start

    def get(self, screen: str) -> httpx.Response:
        return self.client.get(f"/api/teams/{self.team_id}/{screen}")

    def fail(self, failing: str) -> None:
        """Grafana answers 500 for this folder's rules from now on."""

        def answer(_request: httpx.Request, folder: str) -> httpx.Response:
            if folder == failing:
                return httpx.Response(500)
            return httpx.Response(202, json=ruler_answer(self.rules, folder))

        self.ruler.mock(side_effect=answer)


@pytest.fixture
def team_id(pool: WebDatabasePool) -> str:
    return make_team(pool, "Icecream IT Kafka", KAFKA, ORDERS)


@pytest.fixture
def grafana(mock: respx.MockRouter, sign_in: Callable[[str], TestClient], team_id: str) -> Grafana:
    client = sign_in("Viewer")
    return Grafana(mock, client, team_id)


@pytest.fixture
def week(pool: WebDatabasePool, team_id: str) -> None:
    publish(pool, team_id, "kafka-w", WEEK_2, [*alert("kafka-broker-down", app="payments-api")])


FOLDERS = len(TITLES)


@pytest.mark.parametrize("screen", SCREENS)
@pytest.mark.usefixtures("week")
def test_screen_reads_each_team_folder_twice_then_nothing_for_60_s(
    screen: str, grafana: Grafana, clock: FakeClock
) -> None:
    assert grafana.get(screen).status_code == 200 and grafana.calls == 2 * FOLDERS
    clock.advance(59)
    assert grafana.get(screen).status_code == 200 and grafana.calls == 2 * FOLDERS
    clock.advance(2)
    assert grafana.get(screen).status_code == 200 and grafana.calls == 4 * FOLDERS


@pytest.mark.usefixtures("week")
def test_every_screen_shares_the_one_read(grafana: Grafana) -> None:
    for screen in SCREENS:
        assert grafana.get(screen).status_code == 200
    assert grafana.calls == 2 * FOLDERS


@pytest.mark.usefixtures("week")
def test_weeks_and_history_read_no_grafana(grafana: Grafana) -> None:
    response = grafana.get("weeks")
    assert response.status_code == 200 and response.json()["weeks"]
    assert grafana.calls == 0


@pytest.mark.usefixtures("week")
def test_two_people_of_a_team_share_one_read(
    grafana: Grafana, sign_in: Callable[[str], TestClient]
) -> None:
    """An org Admin, then a Viewer: one read of the team's folders, and no View check."""
    assert grafana.get("rules").status_code == 200
    sign_in("Admin")
    calls = grafana.calls  # the folders' read and the second sign-in
    assert grafana.get("rules").status_code == 200
    assert grafana.calls == calls


@pytest.mark.usefixtures("week")
def test_concurrent_first_opens_read_once(grafana: Grafana) -> None:
    """Five opens at the same moment: the first reads, the others wait for it (Review Focus 3)."""

    async def slow(_request: httpx.Request, folder: str) -> httpx.Response:
        await asyncio.sleep(0.01)  # the others start while this read is on its way
        return httpx.Response(202, json=ruler_answer(grafana.rules, folder))

    grafana.ruler.mock(side_effect=slow)
    services: Any = grafana.client.app.state.services  # type: ignore[attr-defined]
    team: TeamRecord = services.teams.get(grafana.team_id)

    async def five() -> list[Any]:
        return await asyncio.gather(*(services.rule_cache.snapshot(team) for _ in range(5)))

    snapshots = asyncio.run(five())
    assert grafana.calls == 2 * FOLDERS
    assert all(s is snapshots[0] for s in snapshots)


@pytest.mark.usefixtures("week")
def test_a_failed_folder_serves_the_last_snapshot_stale(grafana: Grafana, clock: FakeClock) -> None:
    first = grafana.get("rules").json()
    assert first["stale"] is False
    clock.advance(61)
    grafana.fail(ORDERS)
    again = grafana.get("rules")
    assert again.status_code == 200
    assert again.json()["stale"] is True and again.json()["as_of"] == first["as_of"]
    assert set(rules_of(again)) == set(rules_of(grafana.get("rules")))  # nothing partial kept
    calls = grafana.calls
    clock.advance(30)
    grafana.get("rules")
    assert grafana.calls == calls  # the stale snapshot is kept one TTL, not read again


def test_a_failed_folder_with_no_snapshot_is_503(grafana: Grafana) -> None:
    grafana.fail(ORDERS)
    response = grafana.get("rules")
    assert (response.status_code, response.json()["error"]) == (503, "grafana_unavailable")


def test_team_with_no_week_lists_its_quiet_rules(grafana: Grafana) -> None:
    """No published week: the screens answer, the quiet rules are listed in their folders, and
    Grafana is read for the team's folders only (Review Focus 5)."""
    for screen in SCREENS:
        assert grafana.get(screen).status_code == 200, screen
    page = grafana.get("rules")
    sections = page.json()["sections"]
    assert [s["folder"]["uid"] for s in sections] == [KAFKA, ORDERS]
    assert [s["folder"]["title"] for s in sections] == ["Kafka Ops", "Orders"]
    assert set(rules_of(page)) == {"kafka-broker-down", "orders-consumer-lag"}
    folders = {str(call.request.url).rsplit("/", 1)[-1] for call in grafana.mock.calls}
    assert folders <= {KAFKA, ORDERS, "user", "teams", "orgs", "org"}
    assert grafana.calls == 2 * FOLDERS
