"""The assistant's usage metrics and the token-guarded route that serves them."""

from __future__ import annotations

from typing import Any

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from icecream.assistant.usage import DAY_S, Usage
from icecream.config import Settings
from tests.assistant.test_routes import LLM, ask, llm_text, llm_tool_call
from tests.conftest import USERNAME, FakeClock, memory_app, mock_schema

TOKEN = {"Authorization": "Bearer metrics-token-0123"}
METRICS = "/api/assistant/metrics"
APPLY = {"kind": "card_applied", "field": "component", "source": "user"}


def samples(body: bytes) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    """Every sample, read with the Prometheus client's own parser."""
    return {
        (sample.name, tuple(sorted(sample.labels.items()))): sample.value
        for family in text_string_to_metric_families(body.decode())
        for sample in family.samples
    }


def value(usage: Usage, name: str, **labels: str) -> float:
    return samples(usage.expose(None)[0])[(name, tuple(sorted(labels.items())))]


def scrape(client: TestClient) -> bytes:
    response = client.get(METRICS, headers=TOKEN)
    assert response.status_code == 200
    return response.content


def counts() -> dict[str, int]:
    return {"assistant": 2, "form": 5}


def boom() -> dict[str, int]:
    raise RuntimeError("sk-SQL-canary")


def chat_once(client: TestClient, mock: respx.MockRouter) -> None:
    card = {
        "field": "component",
        "location": "label",
        "proposed": "broker",
        "reason": "r",
        "evidence": {"source": "user", "quote": "component is broker"},
    }
    mock.post(LLM).mock(
        side_effect=[llm_tool_call("suggest_changes", {"items": [card]}), llm_text("Done.")]
    )
    assert client.post("/api/assistant/chat", json=ask("The component is broker.")).is_success


@pytest.fixture(autouse=True)
def _standard(mock: respx.MockRouter) -> None:
    mock_schema(mock)


# Usage itself


def test_counts_turns_cards_and_answer_times() -> None:
    usage = Usage(counts, FakeClock())
    usage.turn("alice", 1.5, 2)
    usage.turn("bob", 12.0, 0)
    usage.card_applied("site", "known_values")
    assert value(usage, "assistant_turns_total") == 2
    assert value(usage, "assistant_cards_shown_total") == 2
    assert value(usage, "assistant_cards_applied_total", field="site", source="known_values") == 1
    assert value(usage, "assistant_turn_duration_seconds_bucket", le="2.0") == 1
    assert value(usage, "assistant_turn_duration_seconds_bucket", le="+Inf") == 2
    assert value(usage, "assistant_turn_duration_seconds_count") == 2
    assert value(usage, "assistant_turn_duration_seconds_sum") == 13.5
    body = usage.expose(None)[0].decode()
    assert "alice" not in body and "bob" not in body


def test_active_users_count_each_login_once_per_window() -> None:
    clock = FakeClock()
    usage = Usage(counts, clock)
    usage.turn("alice", 1.0, 0)
    clock.advance(2 * DAY_S)
    usage.turn("bob", 1.0, 0)
    usage.turn("bob", 1.0, 0)
    assert value(usage, "assistant_active_users", window="1d") == 1
    assert value(usage, "assistant_active_users", window="7d") == 2
    clock.advance(29 * DAY_S)
    usage.turn("carol", 1.0, 0)
    assert value(usage, "assistant_active_users", window="30d") == 2
    assert set(usage.last_turn) == {"bob", "carol"}  # alice is past 30 days, so forgotten


def test_migrations_are_split_by_surface() -> None:
    usage = Usage(counts, FakeClock())
    assert value(usage, "alert_migrations_total", via="assistant") == 2
    assert value(usage, "alert_migrations_total", via="form") == 5


def test_a_failed_count_leaves_the_rest_of_the_scrape(caplog: pytest.LogCaptureFixture) -> None:
    body = Usage(boom, FakeClock()).expose(None)[0].decode()
    assert "alert_migrations" not in body and "assistant_turns_total" in body
    assert "migration counts unavailable: RuntimeError" in caplog.text
    assert "sk-SQL-canary" not in caplog.text


def test_label_values_are_escaped() -> None:
    usage = Usage(counts, FakeClock())
    usage.card_applied('a"b\\c', "none")
    assert value(usage, "assistant_cards_applied_total", field='a"b\\c', source="none") == 1


# The route


def test_metrics_need_the_token(client: TestClient) -> None:
    assert client.get(METRICS).status_code == 401
    wrong = client.get(METRICS, headers={"Authorization": "Bearer wrong"})
    assert (wrong.status_code, wrong.json()) == (
        401,
        {"error": "unauthorized", "message": "Invalid service token."},
    )
    # A non-ASCII token is refused, not a 500 (A19).
    assert (
        client.get(METRICS, headers={"Authorization": "Bearer tökén".encode()}).status_code == 401
    )
    ok = client.get(METRICS, headers=TOKEN)
    assert ok.status_code == 200 and b"assistant_turns_total" in ok.content
    assert ok.headers["content-type"].startswith("text/plain")


def test_metrics_are_off_without_a_token(
    settings: Settings, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ASSISTANT_METRICS_TOKEN")
    with TestClient(memory_app(settings)) as off:
        response = off.get(METRICS, headers=TOKEN)
    assert (response.status_code, response.json()) == (
        404,
        {"error": "not_found", "message": "Not found."},
    )


def test_every_pair_starts_at_zero(client: TestClient) -> None:
    applied = samples(scrape(client))
    key = ("assistant_cards_applied_total", (("field", "component"), ("source", "user")))
    assert applied[key] == 0


def test_metrics_speak_openmetrics_when_asked(client: TestClient) -> None:
    response = client.get(
        METRICS, headers={**TOKEN, "Accept": "application/openmetrics-text; version=1.0.0"}
    )
    assert response.headers["content-type"].startswith("application/openmetrics-text")
    assert response.text.endswith("# EOF\n")


def test_a_turn_is_counted_without_naming_anyone(
    logged_in: TestClient, mock: respx.MockRouter
) -> None:
    chat_once(logged_in, mock)
    body = scrape(logged_in).decode()
    assert "assistant_turns_total 1.0" in body and 'assistant_active_users{window="1d"} 1.0' in body
    assert "assistant_cards_shown_total 1.0" in body
    assert USERNAME not in body


def test_an_apply_is_counted(logged_in: TestClient, app: FastAPI) -> None:
    assert logged_in.post("/api/assistant/events", json=APPLY).status_code == 204
    usage = app.state.assistant.usage
    assert value(usage, "assistant_cards_applied_total", field="component", source="user") == 1


@pytest.mark.parametrize(
    "event",
    [{**APPLY, "field": "team"}, {**APPLY, "source": "whatever"}],
)
def test_a_refused_event_is_not_counted(
    logged_in: TestClient, app: FastAPI, event: dict[str, Any]
) -> None:
    assert logged_in.post("/api/assistant/events", json=event).status_code == 400
    assert b"assistant_cards_applied_total{" not in app.state.assistant.usage.expose(None)[0]


def test_a_failed_turn_is_not_counted(logged_in: TestClient, mock: respx.MockRouter) -> None:
    mock.post(LLM).respond(500, text="boom")
    assert logged_in.post("/api/assistant/chat", json=ask("hi")).status_code == 502
    assert b"assistant_turns_total 0.0" in scrape(logged_in)
