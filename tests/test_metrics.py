"""GET /metrics: every request counted by route template, in the Prometheus text format."""

from __future__ import annotations

from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from icecream.config import Settings
from tests.conftest import memory_app


def samples(body: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    return {
        (sample.name, tuple(sorted(sample.labels.items()))): sample.value
        for family in text_string_to_metric_families(body)
        for sample in family.samples
    }


def test_requests_are_counted_by_route_template_and_status(settings: Settings) -> None:
    with TestClient(memory_app(settings)) as client:
        assert client.get("/api/rules/uid-one").status_code == 401
        assert client.get("/api/rules/uid-two").status_code == 401
        assert client.get("/no/such/page").status_code == 404
        client.request("MADEUP", "/healthz")
        response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    found = samples(response.text)
    rule = (("method", "GET"), ("route", "/api/rules/{uid}"), ("status", "401"))
    assert found[("http_requests_total", rule)] == 2
    unmatched = (("method", "GET"), ("route", "unmatched"), ("status", "404"))
    assert found[("http_requests_total", unmatched)] == 1
    timed = (("method", "GET"), ("route", "/api/rules/{uid}"))
    assert found[("http_request_duration_seconds_count", timed)] == 2
    assert "uid-one" not in response.text
    assert "MADEUP" not in response.text
    assert any(dict(labels).get("method") == "other" for _, labels in found)
    # The assistant's usage metrics keep their token: none here.
    assert "assistant_" not in response.text
