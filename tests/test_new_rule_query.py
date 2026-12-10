"""A new V2 rule with a query (NW-1, v3): the rule's data (A query, B last value, C threshold),
its data source, the query test (`POST /api/rules/preview`) and the create body's `query`.

Grafana is faked over HTTP; the team store is faked.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.actions.query import rule_data
from icecream.contract.models import NewRuleQuery
from icecream.grafana.queries import EXPRESSION_DATASOURCE
from tests.conftest import GRAFANA, RULES, USERNAME, mock_permissions, mock_ruler, mock_schema
from tests.test_linked_alerts import FakeTeams
from tests.test_linked_rules import team
from tests.test_permissions import grant

EVAL = f"{GRAFANA}/api/v1/eval"
SOURCES = f"{GRAFANA}/api/datasources"
QUERY = {"expr": "kafka_consumer_lag", "operator": "gt", "threshold": 1000, "for": "10m"}
PROMETHEUS = [
    {"uid": "prom", "type": "prometheus", "isDefault": True},
    {"uid": "logs", "type": "loki", "isDefault": False},
]


def test_the_rule_data_is_the_query_its_last_value_and_the_threshold() -> None:
    query = NewRuleQuery.model_validate({**QUERY, "operator": "lt", "threshold": 0.5})
    a, b, c = rule_data(query, "prom")
    assert (a["refId"], a["datasourceUid"], a["model"]["expr"]) == (
        "A",
        "prom",
        "kafka_consumer_lag",
    )
    assert a["model"]["instant"] is True and a["relativeTimeRange"] == {"from": 600, "to": 0}
    assert (b["datasourceUid"], b["model"]["type"], b["model"]["reducer"]) == (
        EXPRESSION_DATASOURCE,
        "reduce",
        "last",
    )
    assert c["model"]["type"] == "threshold" and c["model"]["expression"] == "B"
    assert c["model"]["conditions"] == [{"evaluator": {"params": [0.5], "type": "lt"}}]


@pytest.fixture
def grafana(app: FastAPI, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> None:
    """Team t1 (operator `Appchi - ops`, folder f1), Grafana OSS with one default Prometheus."""
    record = team("t1", "Kafka", None, "f1").model_copy(update={"v2_operators": ["Appchi - ops"]})
    monkeypatch.setattr(app.state.services, "teams", FakeTeams(record))
    mock.get(SOURCES).respond(json=PROMETHEUS)
    mock.get(f"{GRAFANA}/api/frontend/settings").respond(
        json={"buildInfo": {"edition": "Open Source", "version": "12.3.0"}}
    )
    mock.get(url__regex=rf"^{GRAFANA}/api/access-control/datasources/.*").respond(404)


def frames(*labels: dict[str, str]) -> dict[str, Any]:
    """Grafana's eval answer for step A: one frame per series."""
    return {
        "results": {
            "A": {
                "status": 200,
                "frames": [
                    {"schema": {"fields": [{"type": "time"}, {"type": "number", "labels": one}]}}
                    for one in labels
                ],
            }
        }
    }


def preview(client: TestClient, **body: Any) -> Any:
    return client.post("/api/rules/preview", json={"team_id": "t1", "expr": "up", **body})


def test_preview_lists_the_series_and_their_labels(
    logged_in: TestClient, grafana: None, mock: respx.MockRouter
) -> None:
    series = [{"__name__": "up", "instance": f"kafka-{i}", "job": "kafka"} for i in range(7)]
    evaluated = mock.post(EVAL).respond(json=frames(*series))
    response = preview(logged_in)
    assert response.status_code == 200, response.text
    assert response.json() == {"series": 7, "label_keys": ["instance", "job"], "sample": series[:5]}
    sent = json.loads(evaluated.calls[0].request.content)
    assert sent["condition"] == "A" and sent["data"][0]["datasourceUid"] == "prom"


def test_preview_of_a_query_grafana_cannot_run(
    logged_in: TestClient, grafana: None, mock: respx.MockRouter
) -> None:
    mock.post(EVAL).respond(json={"results": {"A": {"status": 500, "error": "parse error: x"}}})
    response = preview(logged_in, expr="sum((")
    assert (response.status_code, response.json()["error"]) == (400, "query_failed")
    assert "parse error" not in response.text  # Icecream's text, never Grafana's


def test_preview_refuses_a_data_source_that_is_not_prometheus(
    logged_in: TestClient, grafana: None, mock: respx.MockRouter
) -> None:
    response = preview(logged_in, datasource_uid="logs")
    assert (response.status_code, response.json()["error"]) == (400, "datasource")
    assert "datasource_uid" in response.json()["fields"]


def test_several_prometheus_sources_and_no_default_must_be_named(
    logged_in: TestClient, grafana: None, mock: respx.MockRouter
) -> None:
    mock.get(SOURCES).respond(
        json=[
            {"uid": "p1", "type": "prometheus", "isDefault": False},
            {"uid": "p2", "type": "prometheus", "isDefault": False},
        ]
    )
    assert preview(logged_in).json()["error"] == "datasource"
    mock.post(EVAL).respond(json=frames())
    named = preview(logged_in, datasource_uid="p2")
    assert named.json() == {"series": 0, "label_keys": [], "sample": []}


def test_one_query_test_per_person(
    app: FastAPI, logged_in: TestClient, grafana: None, mock: respx.MockRouter
) -> None:
    app.state.services.previews.add(USERNAME)
    response = preview(logged_in)
    assert (response.status_code, response.json()["error"]) == (429, "busy")


def test_preview_of_an_unknown_team(logged_in: TestClient, grafana: None) -> None:
    assert preview(logged_in, team_id="nope").status_code == 404


# --- the create body's query -------------------------------------------------------------------


def create(client: TestClient, **query: Any) -> Any:
    return client.post(
        "/api/rules",
        json={
            "team": "t1",
            "folder_url": f"{GRAFANA}/dashboards/f/f1/kafka",
            "title": "Kafka consumer lag",
            "values": {"Send-Alert": "true", "component": "consumer", "message": "Lag is high"},
            "query": {**QUERY, **query},
        },
    )


@pytest.fixture
def writable(grafana: None, mock: respx.MockRouter) -> respx.Route:
    """Edit on f1, which has no rule yet; the POST of the rule, answered as Grafana does."""
    mock_schema(mock)
    mock_permissions(mock, [grant("Edit", teamId=7, team="ops")])
    mock_ruler(mock, [], {"f1": "Kafka"})

    def made(request: Any) -> Any:
        return respx.MockResponse(201, json=json.loads(request.content))

    return mock.post(RULES).mock(side_effect=made)


def test_create_builds_the_rule_from_its_query(
    logged_in: TestClient, writable: respx.Route
) -> None:
    response = create(logged_in)
    assert response.status_code == 200, response.text
    sent = json.loads(writable.calls[0].request.content)
    assert (sent["condition"], sent["for"]) == ("C", "10m")
    assert [step["refId"] for step in sent["data"]] == ["A", "B", "C"]
    assert sent["data"][0]["datasourceUid"] == "prom"  # the default Prometheus
    assert sent["labels"]["Appchi - ops"] == "true"  # the team's operator, as without a query


def test_create_refuses_a_pending_period_grafana_does_not_take(
    logged_in: TestClient, writable: respx.Route
) -> None:
    response = create(logged_in, **{"for": "soon"})
    assert (response.status_code, response.json()["error"]) == (400, "for")
    assert not writable.called


def test_create_refuses_an_operator_grafana_has_none_of(
    logged_in: TestClient, writable: respx.Route
) -> None:
    # The body's own schema refuses it, as any body field (422, with the field named).
    response = create(logged_in, operator="above")
    assert response.status_code == 422 and "query.operator" in response.json()["fields"]
    assert not writable.called
