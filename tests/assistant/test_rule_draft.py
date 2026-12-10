"""The rule page's draft (`POST /api/rules/{uid}/draft`, v3): one model call over the rule's
evidence and alerts, each value checked as a card's is, within the chat's limits.

The model and Grafana are faked over HTTP; the team store and the weekly reader are faked.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.assistant.evidence.extract import Evidence
from icecream.assistant.rule_draft import checked_draft
from tests.assistant.helpers import SCHEMA
from tests.assistant.test_backend import NEWEST, Alerts
from tests.conftest import RULES, grafana_rule, mock_permissions, mock_schema
from tests.test_linked_alerts import FakeTeams
from tests.test_linked_rules import team
from tests.test_permissions import grant

LLM = "http://llm.test/v1/chat/completions"
VIEW = [grant("View", teamId=7, team="ops")]
EVIDENCE = Evidence(
    rule_uid="o1",
    v1_labels={"component": ("object", "consumer")},
    query=None,
    query_unavailable=None,
    texts={"title": "Kafka consumer lag on orders"},
    label_refs=[],
)


def answer(**fields: Any) -> str:
    return "Here it is:\n```json\n" + json.dumps(fields) + "\n```"


def test_values_the_evidence_backs_are_kept_with_their_source() -> None:
    drafted = checked_draft(
        answer(
            component={"value": "consumer", "source": "v1_label", "label": "object"},
            message={"value": "Consumer lag on {{ $labels.topic }} is above 1000"},
        ),
        EVIDENCE,
        SCHEMA,
    )
    assert drafted == {
        "application": None,
        "component": "consumer",
        "message": "Consumer lag on {{ $labels.topic }} is above 1000",
        "sources": {
            "component": {"source": "v1_label", "label": "object"},
            "message": {"source": "draft"},
        },
    }


def test_a_value_its_evidence_does_not_back_is_left_out() -> None:
    drafted = checked_draft(
        answer(
            # The rule has no such label, and a component needs evidence.
            component={"value": "producer", "source": "v1_label", "label": "object"},
            application={"value": "orders"},
        ),
        EVIDENCE,
        SCHEMA,
    )
    assert (drafted["component"], drafted["application"], drafted["sources"]) == (None, None, {})


def test_a_value_the_standard_refuses_is_left_out() -> None:
    # SCHEMA's component is at least 2 characters long.
    drafted = checked_draft(answer(component={"value": "x", "source": "draft"}), EVIDENCE, SCHEMA)
    assert drafted["component"] is None and "component" not in drafted["sources"]


@pytest.mark.parametrize("content", [None, "", "no json here", "[1, 2]", "{broken"])
def test_an_answer_with_no_object_drafts_nothing(content: str | None) -> None:
    assert checked_draft(content, EVIDENCE, SCHEMA) == {
        "application": None,
        "component": None,
        "message": None,
        "sources": {},
    }


# --- the route ---------------------------------------------------------------------------------


@pytest.fixture
def world(app: FastAPI, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> Alerts:
    weekly = Alerts(NEWEST, count=2)
    monkeypatch.setattr(app.state.services, "teams", FakeTeams(team("t1", "Kafka", None, "f1")))
    monkeypatch.setattr(app.state.services, "weekly", weekly)
    mock_schema(mock)
    rule = {**grafana_rule("o1", "Kafka consumer lag"), "labels": {"object": "consumer"}}
    mock.get(f"{RULES}/o1").respond(json=rule)
    return weekly


def draft(client: TestClient, team_id: str = "t1") -> Any:
    return client.post("/api/rules/o1/draft", json={"team_id": team_id})


def test_the_draft_is_one_model_call_over_the_evidence_and_alerts(
    logged_in: TestClient, world: Alerts, mock: respx.MockRouter
) -> None:
    mock_permissions(mock, VIEW)
    reply = answer(component={"value": "consumer", "source": "v1_label", "label": "object"})
    llm = mock.post(LLM).respond(
        json={"choices": [{"index": 0, "message": {"role": "assistant", "content": reply}}]}
    )
    response = draft(logged_in)
    assert response.status_code == 200, response.text
    assert response.json()["component"] == "consumer"
    (call,) = llm.calls
    sent = json.loads(call.request.content)
    assert "tools" not in sent  # one call, no tools
    facts = json.loads(sent["messages"][-1]["content"])
    assert facts["evidence"]["rule_uid"] == "o1" and len(facts["alerts"]) == 2


def test_the_draft_needs_view_and_a_team(
    logged_in: TestClient, world: Alerts, mock: respx.MockRouter
) -> None:
    llm = mock.post(LLM).respond(500)
    mock_permissions(mock, [grant("Edit", teamId=99, team="other")])
    hidden = draft(logged_in)
    assert (hidden.status_code, hidden.json()["error"]) == (404, "rule_deleted")
    assert draft(logged_in, team_id="nope").status_code == 404
    assert not llm.called


def test_the_draft_shares_the_chats_limits(
    app: FastAPI, logged_in: TestClient, world: Alerts, mock: respx.MockRouter
) -> None:
    llm = mock.post(LLM).respond(500)
    app.state.assistant.in_flight.add("alice")
    busy = draft(logged_in)
    assert (busy.status_code, busy.json()["error"]) == (429, "busy")
    app.state.assistant.in_flight.clear()

    mock_permissions(mock, VIEW)
    failed = draft(logged_in)
    assert (failed.status_code, failed.json()["error"]) == (502, "assistant_error")
    assert llm.called and app.state.assistant.in_flight == set()


def test_the_draft_is_not_in_the_contract(app: FastAPI) -> None:
    assert "/api/rules/{uid}/draft" not in app.openapi()["paths"]
