"""The Grafana calls only the assistant makes: a rule group, a rule preview, a backtest and a
data source's permissions.

All read-only, with Icecream's service account, and only after the person's folder View check.
"""

from __future__ import annotations

import json
from typing import Any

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


def _group_path(folder_uid: str, group: str) -> str:
    return (
        f"/api/v1/provisioning/folder/{quote_component(folder_uid)}"
        f"/rule-groups/{quote_component(group)}"
    )


# The only use of Icecream's private client API (`_request`, `_check`, `_get`) outside its package.
class AssistantGrafana(GrafanaClient):
    async def get_rule_group(self, folder_uid: str, group: str) -> list[dict[str, Any]]:
        """One rule group's rules (spellings and siblings, spec Addendum 8)."""
        path = _group_path(folder_uid, group)
        status, body = await self._request(path)
        if status == 404:
            return []
        self._check(status, path, "read rule group")
        return [
            {**rule, "folderUID": folder_uid, "ruleGroup": group}
            for rule in (json.loads(body) or {}).get("rules") or []
        ]

    async def rule_group_interval(self, folder_uid: str, group: str) -> int:
        """The rule group's evaluation interval in seconds."""
        group_info = await self._get(_group_path(folder_uid, group), "fetch rule group")
        return int(group_info.get("interval") or 0)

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
            self._open_source = (settings.get("buildInfo") or {}).get("edition") == OPEN_SOURCE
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
