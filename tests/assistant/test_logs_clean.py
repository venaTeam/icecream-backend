"""At DEBUG, a whole assistant turn logs no chat text, no model key, no session cookie and no rule
labels or annotations (NF-5, NF-6). The turn stops at the card shown: the card's create needs SQL,
so its clean log is checked in `integration/test_card_migrate_sql.py` (A1)."""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest
import respx
from fastapi.testclient import TestClient

from icecream.config import Settings
from tests.assistant.test_routes import DRAFT, LLM, ask, llm_text, llm_tool_call, mock_rule
from tests.conftest import GRAFANA, grafana_rule, mock_schema

MESSAGE = "sk-MESSAGE-canary"
ANSWER = "sk-ANSWER-canary"
METRICS_TOKEN = "metrics-token-0123"  # ASSISTANT_METRICS_TOKEN in ASSISTANT_ENV
CANARIES = (
    MESSAGE,
    ANSWER,
    "sk-LLMKEY-canary",
    "sk-ANNOTATION-canary",
    "sk-LABEL-canary",
    METRICS_TOKEN,
)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return replace(settings, log_level="debug")


def test_a_whole_turn_logs_no_chat_value_or_secret(
    logged_in: TestClient,
    mock: respx.MockRouter,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    rule = grafana_rule("o1", "Broker down")
    rule["labels"] = {**rule["labels"], "owner": "sk-LABEL-canary"}
    rule["annotations"] = {"message": "Broker is down", "runbook": "sk-ANNOTATION-canary"}
    mock_schema(mock)
    mock_rule(mock, rule)
    item = {
        "field": "component",
        "location": "label",
        "proposed": "broker",
        "reason": "required",
        "evidence": {"source": "user", "quote": MESSAGE},
    }
    mock.post(LLM).mock(
        side_effect=[
            llm_tool_call("get_rule_definition", {"rule_url": "o1"}),
            llm_tool_call("suggest_changes", {"items": [item]}),
            llm_tool_call("propose_migration", DRAFT),
            llm_text(ANSWER),
        ]
    )
    response = logged_in.post(
        "/api/assistant/chat",
        json=ask(
            f"Migrate o1, component broker, operator Appchi - ops. {MESSAGE}",
            rule_url=f"{GRAFANA}/alerting/grafana/o1/view",
            team="t1",
        ),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert [s["tool"] for s in body["steps"]] == [
        "get_rule_definition",
        "suggest_changes",
        "propose_migration",
    ]
    assert body["reply"] == ANSWER and len(body["migrations"]) == 1
    scrape = logged_in.get(
        "/api/assistant/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"}
    )
    assert scrape.status_code == 200
    text = "\n".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
    stderr = capsys.readouterr().err
    [turn] = [line for line in stderr.splitlines() if "assistant.turn" in line]
    assert "steps=3" in turn, "the turn was logged"
    text += stderr
    assert not [c for c in CANARIES if c in text]
    assert not [v for v in logged_in.cookies.values() if v in text]


def test_context_search_text_never_reaches_the_log(
    logged_in: TestClient,
    mock: respx.MockRouter,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """M2: the typed text travels in the body, so the request log (which writes the URL, at
    INFO for a 400) never holds it."""
    caplog.set_level(logging.DEBUG)
    # A word that names none of the team's rules is not asked of Grafana: its URL would be logged.
    body = {"q": "sk-SEARCH-canary", "team": "t1"}
    found = logged_in.post("/api/assistant/context-search", json=body)
    too_long = logged_in.post(
        "/api/assistant/context-search", json={**body, "q": "sk-SEARCH-canary" * 9}
    )
    assert (found.status_code, too_long.status_code) == (200, 400)
    text = "\n".join(r.getMessage() for r in caplog.records) + capsys.readouterr().err
    assert "/api/assistant/context-search" in text, "the requests were logged"
    assert "sk-SEARCH-canary" not in text
