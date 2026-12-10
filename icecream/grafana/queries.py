"""The Grafana calls that run a rule's queries: a rule preview, a backtest, and the check that the
person may query a rule's data sources first. The replay, the query test of a new rule and the
assistant use them; the rule group reads are `GrafanaClient`'s.

All read-only, with Icecream's service account, and only after the person's folder View check.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from alerts_bi_shared.logging_setup import log as shared_log

from icecream.grafana.access import ViewCache
from icecream.grafana.client import GrafanaClient
from icecream.grafana.errors import GrafanaError, failure
from icecream.permissions import grants_allow
from icecream.urls import quote_component

if TYPE_CHECKING:
    from icecream.deps import Caller

log = logging.getLogger(__name__)

BACKTEST_PATH = "/api/v1/rule/backtest"
EVAL_PATH = "/api/v1/eval"
SETTINGS_PATH = "/api/frontend/settings"
# `buildInfo.edition` on Grafana OSS (12.3.0 locally); Enterprise says "Enterprise".
OPEN_SOURCE = "Open Source"
# Grafana's expression engine: a query step, not a data source anyone has permissions on.
EXPRESSION_DATASOURCE = "__expr__"
# A data source's lowest permission (Grafana Enterprise), the one a query needs.
QUERY_LEVEL = 1
# A backtest evaluates the rule once per step (a week at 1m is ~10k queries): its own timeout.
BACKTEST_TIMEOUT_S = 60.0


class BacktestDisabledError(GrafanaError):
    """Grafana's backtest API is switched off (feature toggle alertingBacktesting)."""


# The only use of Icecream's private client API (`_request`, `_check`, `_get`) outside its module.
class QueryGrafana(GrafanaClient):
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
            shared_log.info(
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

    async def prometheus_sources(self) -> list[tuple[str, bool]]:
        """Each Prometheus data source as (uid, whether it is Grafana's default)."""
        found = await self._get("/api/datasources", "list data sources")
        return [
            (str(source["uid"]), bool(source.get("isDefault")))
            for source in found
            if isinstance(source, dict) and source.get("type") == "prometheus"
        ]

    async def eval_rule(self, data: list[dict[str, Any]], condition: str) -> dict[str, Any]:
        """Grafana's rule preview: run a rule's own queries and condition now (read-only).

        The same call as the rule editor's Preview button; no feature toggle needed.
        """
        status, text = await self._request(
            EVAL_PATH, method="POST", body={"data": data, "condition": condition}
        )
        self._check(status, EVAL_PATH, "preview rule")
        return json.loads(text)  # type: ignore[no-any-return]


def datasources(data: Iterable[Any]) -> set[str]:
    """The data sources a rule's queries read ("" for a query that names none)."""
    return {str(query.get("datasourceUid") or "") for query in data if isinstance(query, dict)} - {
        EXPRESSION_DATASOURCE
    }


async def may_query(
    grafana: QueryGrafana, caller: Caller, sources: Iterable[str], answers: ViewCache
) -> bool:
    """Whether the caller may query every one of `sources` (A8, EA-4).

    Grafana OSS has no per-data-source permissions (the API is 404, and Grafana's edition
    says Open Source): there every org Viewer can query every data source in Explore, so
    the folder View check already made is the answer. A check that fails any other way,
    a 404 from anything but OSS included, is False (fail closed), not kept. `answers` keeps each
    (login, data source) answer 30 s.
    """
    login = caller.login
    for uid in sorted(set(sources)):
        if not uid:
            return False  # a query without a data source: nothing to check it against
        allowed = answers.get(login, uid)
        if allowed is None:
            try:
                grants = await grafana.datasource_permissions(uid)
            except Exception as exc:
                log.warning("[queries] data source check failed: %s", failure(exc))
                return False
            allowed = grants is None or grants_allow(grants, caller, QUERY_LEVEL)
            answers.put(login, uid, allowed)
        if not allowed:
            return False
    return True
