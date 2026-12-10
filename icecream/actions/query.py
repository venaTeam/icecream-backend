"""A new rule's query (NW-1, v3): the data it is built from, its data source, and the query test
("Test the query") through Grafana's rule preview.

Read-only but the rule itself; the person may query the data source (`may_query`), as for a replay.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from icecream.actions.reads import get_team, unavailable
from icecream.contract.models import NewRuleQuery, PreviewIn, QueryPreview
from icecream.errors import ApiError
from icecream.fixes import ConditionError, parse_for
from icecream.grafana.queries import EXPRESSION_DATASOURCE, may_query

if TYPE_CHECKING:
    from icecream.deps import Caller, Services

log = logging.getLogger(__name__)

PREVIEW_TIMEOUT_S = 20.0
SAMPLE_SERIES = 5
NO_DATASOURCE = "Grafana has no Prometheus data source to query."
CHOOSE_DATASOURCE = "Grafana has several Prometheus data sources and none is the default: name one."
UNKNOWN_DATASOURCE = "That is not a Prometheus data source of this Grafana."
QUERY_FORBIDDEN = "You may not query this data source in Grafana."
QUERY_FAILED = "The query did not run in Grafana. Try it in Grafana's Explore."
BUSY = "A query test of yours is still running. Try again when it ends."


async def query_datasource(services: Services, given: str | None) -> str:
    """The data source a new rule queries: the one given, if it is one of Grafana's Prometheus
    data sources, else the only one, else Grafana's default one.

    shortcut: the team's data source is Grafana's (only or default) Prometheus; read it from the
    team's own rules if teams ever query different ones."""
    try:
        sources = await services.queries.prometheus_sources()
    except Exception as exc:
        raise unavailable(exc) from exc
    if given is not None:
        if given not in {uid for uid, _ in sources}:
            raise ApiError(
                400, "datasource", UNKNOWN_DATASOURCE, {"datasource_uid": UNKNOWN_DATASOURCE}
            )
        return given
    if not sources:
        raise ApiError(400, "datasource", NO_DATASOURCE, {"datasource_uid": NO_DATASOURCE})
    if len(sources) == 1:
        return sources[0][0]
    default = [uid for uid, is_default in sources if is_default]
    if not default:
        raise ApiError(400, "datasource", CHOOSE_DATASOURCE, {"datasource_uid": CHOOSE_DATASOURCE})
    return default[0]


async def checked_datasource(services: Services, caller: Caller, given: str | None) -> str:
    """`query_datasource`, once the caller may query it (fail closed)."""
    datasource = await query_datasource(services, given)
    if not await may_query(services.queries, caller, {datasource}, services.query_access):
        raise ApiError(403, "query_access", QUERY_FORBIDDEN)
    return datasource


def query_step(expr: str, datasource: str) -> dict[str, Any]:
    """Step A: the query, instant, over the last 10 minutes, as Grafana's rule editor writes it."""
    return {
        "refId": "A",
        "queryType": "",
        "relativeTimeRange": {"from": 600, "to": 0},
        "datasourceUid": datasource,
        "model": {
            "expr": expr,
            "instant": True,
            "intervalMs": 1000,
            "maxDataPoints": 43200,
            "refId": "A",
        },
    }


def rule_data(query: NewRuleQuery, datasource: str) -> list[dict[str, Any]]:
    """A (the query), B (its last value) and C (B against the threshold): the condition is C."""
    expression = {"queryType": "", "relativeTimeRange": {"from": 0, "to": 0}}
    return [
        query_step(query.expr, datasource),
        {
            **expression,
            "refId": "B",
            "datasourceUid": EXPRESSION_DATASOURCE,
            "model": {"type": "reduce", "expression": "A", "reducer": "last", "refId": "B"},
        },
        {
            **expression,
            "refId": "C",
            "datasourceUid": EXPRESSION_DATASOURCE,
            "model": {
                "type": "threshold",
                "expression": "B",
                "conditions": [
                    {"evaluator": {"params": [query.threshold], "type": query.operator}}
                ],
                "refId": "C",
            },
        },
    ]


def checked_for(query: NewRuleQuery) -> str:
    """The pending period as given, once it is one Grafana takes: 400 `for` otherwise."""
    try:
        parse_for(query.for_)
    except ConditionError as exc:
        raise ApiError(400, "for", str(exc), {"for": str(exc)}) from None
    return query.for_


def _series(result: Any) -> list[dict[str, str]]:
    """The labels of every series step A returned (a frame's value fields)."""
    frames = ((result.get("results") or {}).get("A") or {}).get("frames") or []
    return [
        {str(k): str(v) for k, v in (field.get("labels") or {}).items()}
        for frame in frames
        if isinstance(frame, dict)
        for field in (frame.get("schema") or {}).get("fields") or []
        if isinstance(field, dict) and field.get("type") != "time"
    ]


def _failed(result: Any) -> bool:
    """Grafana answers 200 with a per-query error when the query fails."""
    found = (result.get("results") or {}).get("A") if isinstance(result, dict) else None
    return (
        not isinstance(found, dict)
        or bool(found.get("error"))
        or int(found.get("status") or 200) >= 400
    )


async def preview(services: Services, caller: Caller, body: PreviewIn) -> QueryPreview:
    """The series the query returns now (Grafana's rule preview), one test per person at a time."""
    await get_team(services, body.team_id)  # an unknown team is a 404 before any check (A4)
    datasource = await checked_datasource(services, caller, body.datasource_uid)
    if caller.login in services.previews:
        raise ApiError(429, "busy", BUSY)
    services.previews.add(caller.login)
    try:
        # A hard limit: httpx's timeout applies per phase, not to the whole call.
        result = await asyncio.wait_for(
            services.queries.eval_rule([query_step(body.expr, datasource)], "A"), PREVIEW_TIMEOUT_S
        )
    except TimeoutError:
        raise ApiError(502, "query_failed", QUERY_FAILED) from None
    except Exception as exc:
        raise unavailable(exc) from exc
    finally:
        services.previews.discard(caller.login)
    if _failed(result):
        raise ApiError(400, "query_failed", QUERY_FAILED)
    series = _series(result)
    keys = sorted({key for labels in series for key in labels} - {"__name__"})
    return QueryPreview(series=len(series), label_keys=keys, sample=series[:SAMPLE_SERIES])
