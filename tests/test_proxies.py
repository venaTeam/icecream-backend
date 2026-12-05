"""The compliance proxies: the backtest and the notification policies, with the compliance service
mocked."""

from __future__ import annotations

import json

import respx
from fastapi.testclient import TestClient

from tests.conftest import ADMIN_TOKEN, COMPLIANCE


class TestProxies:
    def test_backtest_validates_and_uses_the_admin_account(
        self, logged_in: TestClient, mock: respx.MockRouter
    ) -> None:
        route = mock.post(f"{COMPLIANCE}/api/v1/backtest").respond(json={"fired": 0})
        for bad in (
            {"rule_query": "up", "threshold": True},
            {"rule_query": "up", "threshold": 1, "window_hours": 0},
            {"rule_query": "", "threshold": 1},
        ):
            response = logged_in.post("/api/backtest", json=bad)
            assert (response.status_code, response.json()["message"]) == (
                400,
                "Invalid backtest payload.",
            )
        response = logged_in.post(
            "/api/backtest", json={"rule_query": "up", "threshold": 0.5, "window_hours": 48.0}
        )
        assert (response.status_code, response.json()) == (200, {"fired": 0})
        request = route.calls.last.request
        assert request.headers["X-Grafana-Token"] == ADMIN_TOKEN
        assert json.loads(request.content) == {
            "rule_query": "up",
            "threshold": 0.5,
            "condition": "gt",
            "for_duration_seconds": 0,
            "window_hours": 48,
        }

    def test_policies(self, logged_in: TestClient, mock: respx.MockRouter) -> None:
        route = mock.get(f"{COMPLIANCE}/api/v1/notification-policies").respond(
            json={"policies": []}
        )
        logged_in.get("/api/notification-policies", params={"prefix": "Team & Co"})
        assert route.calls.last.request.url.query == b"prefix=Team%20%26%20Co"
        assert route.calls.last.request.headers["X-Grafana-Token"] == ADMIN_TOKEN
        logged_in.get("/api/notification-policies?prefix=a&prefix=b")
        assert route.calls.last.request.url.query == b"prefix=Appchi%20-%20"
        route.respond(401, json={})
        response = logged_in.get("/api/notification-policies")
        assert (response.status_code, response.json()["error"]) == (502, "grafana_admin_error")
