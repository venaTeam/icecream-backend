"""The Grafana calls only the assistant makes: a rule preview, a backtest and a data source's
permissions. The rule group reads are `GrafanaClient`'s.

All read-only, with Icecream's service account, and only after the person's folder View check.
"""

from __future__ import annotations

import json
from typing import Any

from alerts_bi_shared.logging_setup import log

from icecream.grafana.client import GrafanaClient
from icecream.grafana.errors import GrafanaError
from icecream.urls import quote_component

BACKTEST_PATH = "/api/v1/rule/backtest"
EVAL_PATH = "/api/v1/eval"
SETTINGS_PATH = "/api/frontend/settings"
# `buildInfo.edition` on Grafana OSS (12.3.0 locally); Enterprise says "Enterprise".
OPEN_SOURCE = "Open Source"


class BacktestDisabledError(GrafanaError):
    """Grafana's backtest API is switched off (feature toggle alertingBacktesting)."""


# The only use of Icecream's private client API (`_request`, `_check`, `_get`) outside its package.
class AssistantGrafana(GrafanaClient):
    async def backtest(self, body: dict[str, Any]) -> dict[str, Any]:
        """Grafana's backtest of a rule definition over a past range (read-only).

        Needs the alertingBacktesting feature toggle; without it Grafana answers 404.
        """
        status, text = await self._request(BACKTEST_PATH, method="POST", body=body)
        if status == 404:
            raise BacktestDisabledError("Grafana backtesting is not enabled")
        self._check(status, BACKTEST_PATH, "backtest rule")
        return json.loads(text)  # type: ignore[no-any-return]

    # Read once per process (the runtime's client): an edition doesn't change while it runs.
    _open_source: bool | None = None

    async def is_open_source(self) -> bool:
        """Whether Grafana says it is the Open Source edition. Raises when it can't be read; only
        a successful answer is kept."""
        if self._open_source is None:
            settings = await self._get(SETTINGS_PATH, "read Grafana's edition")
            build = settings.get("buildInfo") or {}
            self._open_source = build.get("edition") == OPEN_SOURCE
            # Once per process: the backtest answer's form follows Grafana's version, so a
            # mismatch can be told from the logs.
            log.info(
                "assistant.grafana",
                "Grafana {version} ({edition})",
                version=str(build.get("version") or "unknown"),
                edition=str(build.get("edition") or "unknown"),
            )
        return self._open_source

    async def datasource_permissions(self, uid: str) -> list[dict[str, Any]] | None:
        """Every grant on a data source, or None on Grafana OSS, which has no per-data-source
        permissions (the API is 404 there). A 404 from anything else (Enterprise without this
        route, a proxy) raises: the caller treats it as forbidden."""
        path = f"/api/access-control/datasources/{quote_component(uid)}"
        status, text = await self._request(path)
        if status == 404 and await self.is_open_source():
            return None
        self._check(status, path, "fetch data source permissions")
        grants = json.loads(text)
        if not isinstance(grants, list):
            raise TypeError("Grafana returned a non-list for the data source permissions")
        return grants

    async def eval_rule(self, data: list[dict[str, Any]], condition: str) -> dict[str, Any]:
        """Grafana's rule preview: run a rule's own queries and condition now (read-only).

        The same call as the rule editor's Preview button; no feature toggle needed.
        """
        status, text = await self._request(
            EVAL_PATH, method="POST", body={"data": data, "condition": condition}
        )
        self._check(status, EVAL_PATH, "preview rule")
        return json.loads(text)  # type: ignore[no-any-return]
