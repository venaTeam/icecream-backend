"""GET /api/teams/{id}/linked-rules/{id} on a real SQL Server (`SQL_TEST_DATABASE`, migrated to 028),
with Grafana faked over HTTP: the real team store (links), registry and requests behind the route.

Every row these tests write has an id that starts with `icecream-it-` (teams, rule uids); the
teams and the registry are cleaned by `test_rules_route`'s fixtures, the requests here.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.contract.models import TeamIn, TeamLinkIn
from icecream.registry.store import SqlRegistry
from icecream.requests import Draft, SqlRequests
from icecream.teams import TeamStore
from tests.conftest import GRAFANA
from tests.integration.test_rules_route import (
    API,
    PREFIX,
    Grafana,
    client,  # noqa: F401 (a fixture)
    clock,  # noqa: F401 (a fixture)
    grafana,  # noqa: F401 (a fixture)
    pool,  # noqa: F401 (a fixture)
    sign_in,  # noqa: F401 (a fixture)
    sql_settings,  # noqa: F401 (a fixture)
    v1,
)

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def clean_requests(pool: WebDatabasePool) -> Iterator[None]:
    def delete() -> None:
        with pool.connect() as db, db.transaction():
            db.execute("DELETE FROM migration_requests WHERE rule_uid LIKE :p", {"p": f"{PREFIX}%"})

    delete()
    yield
    delete()


def team(name: str, level: str, **fields: Any) -> TeamIn:
    return TeamIn(
        **{"name": name, "v1_operators": [], "v2_operators": [], "folders": [], "level": level}
        | fields
    )


def kafka(uid: str, title: str, **labels: str) -> dict[str, Any]:
    return {**v1(uid, title, API), "labels": {"application": "kafka", **labels}}


def test_the_route_reads_links_registry_and_requests_from_sql(
    pool: WebDatabasePool, client: TestClient, grafana: Grafana
) -> None:
    teams = TeamStore(pool, GRAFANA)
    ops = teams.create(team("Icecream IT Ops", "L2"), "admin")
    strm = teams.create(
        team(
            "Icecream IT Streaming",
            "L3",
            folders=[f"{GRAFANA}/dashboards/f/{API}/x"],
            links=[TeamLinkIn(team_id=ops.team_id, applications=["kafka"])],
        ),
        "admin",
    )
    grafana.serve(
        [
            kafka("down", "Kafka broker down"),
            kafka("lag", "Kafka consumer lag"),
            kafka("copy", "Kafka consumer lag (v2)", **{"Appchi - streaming": "true"}),
            {**v1("flink", "Flink job lag", API), "labels": {"application": "flink"}},
        ]
    )
    SqlRequests(pool).send(
        rule_uid=f"{PREFIX}down",
        rule_title="Kafka broker down",
        folder_uid=API,
        from_team_id=ops.team_id,
        to_team_id=strm.team_id,
        asked=Draft({}, {}),
        note=None,
        by="alice",
    )
    SqlRegistry(pool, time.time).record_migration(
        original_uid=f"{PREFIX}lag",
        original_title="Kafka consumer lag",
        created_uid=f"{PREFIX}copy",
        created_title="Kafka consumer lag (v2)",
        folder_uid=API,
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id=strm.team_id,
    )

    response = client.get(f"/api/teams/{ops.team_id}/linked-rules/{strm.team_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["team"]["team_id"] == strm.team_id
    assert body["applications"] == ["kafka"]
    rows = {row["uid"].removeprefix(PREFIX): row for row in body["rules"]}
    assert list(rows) == ["down", "lag", "copy"]  # V1 not migrated first; no flink rule
    assert rows["down"]["request"]["from_team"]["team_id"] == ops.team_id
    assert rows["down"]["request"]["state"] == "requested"
    assert rows["lag"]["migrated"]["copy_uid"] == f"{PREFIX}copy"
    assert rows["lag"]["request"] is None

    # The LVL3 team is not served by itself, and the LVL2 team by no link of the other way round.
    assert client.get(f"/api/teams/{strm.team_id}/linked-rules/{ops.team_id}").status_code == 404
