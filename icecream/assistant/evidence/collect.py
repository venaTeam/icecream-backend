"""Collecting a V1 rule's evidence. The one part of the evidence package that talks to Grafana."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from icecream.assistant.evidence.application import is_blocked_application, split_application
from icecream.assistant.evidence.cache import Preview, PreviewCache
from icecream.assistant.evidence.extract import (
    Evidence,
    QueryEvidence,
    Sibling,
    impact_line,
    label_refs,
    query_filters,
    rule_texts,
    series_evidence,
    v1_carry,
)
from icecream.assistant.evidence.names import template_key
from icecream.assistant.grafana import AssistantGrafana
from icecream.cant_fire import query_can_never_fire
from icecream.grafana.errors import GrafanaAdminAuthError, GrafanaAPIError, failure
from icecream.standard import StandardSchema, classify_rule_against_schema

log = logging.getLogger(__name__)

PREVIEW_TIMEOUT_S = 15.0
# The same-folder spelling lookup reads Grafana's rule list: never let it hold up a load.
SPELLING_TIMEOUT_S = 3.0
# Fields a rule usually shares with the other rules in its group (Addendum 8).
SIBLING_FIELDS = ("application", "site", "environment")


async def rule_evidence(
    grafana: AssistantGrafana,
    rule: dict[str, Any],
    *,
    schema: StandardSchema,
    timeout: float = PREVIEW_TIMEOUT_S,
    may_query: bool = True,
    previews: PreviewCache | None = None,
) -> Evidence:
    """The evidence for a rule the caller may already VIEW (checked by the caller of this).

    The preview runs the rule's stored queries with Icecream's service account (Yarin,
    2026-12-03: as Icecream's own screens, after the View check), and only when the caller
    may query the rule's data sources (`may_query`, EA-4 I4): otherwise it is "forbidden".
    Any failure of the preview leaves the rest of the evidence. With `previews`, a rule version
    is previewed once; the rest (siblings, spellings, the schema's parts) is read afresh.
    """
    labels = {str(k): str(v) for k, v in (rule.get("labels") or {}).items()}
    annotations = {str(k): str(v) for k, v in (rule.get("annotations") or {}).items()}
    carried = v1_carry(labels, schema, annotations)
    # One read of the rule's group, for the spellings and the siblings (Addendum 8).
    group = await _group_v2_rules(grafana, rule, schema)
    split, blocked = None, None
    application = (carried.get("application") or ("", ""))[1].strip()
    if application and is_blocked_application(application):
        blocked = application
        carried.pop("application", None)
    elif application and split_application(application) is not None:
        spellings = [
            str((r.get("labels") or {}).get("application")).strip()
            for r in group
            if (r.get("labels") or {}).get("application")
        ]
        split = split_application(application, spellings)
        carried.pop("application", None)
    texts = rule_texts(rule)
    condition = str(rule.get("condition") or "")
    query: QueryEvidence | None
    unavailable: str | None
    if not may_query:
        query, unavailable = None, "forbidden"  # never run as the service account for this caller
    elif previews is None:
        query, unavailable = await _preview(grafana, rule, condition, timeout)
    else:
        query, unavailable = await previews.get_or_run(
            str(rule.get("uid") or ""),
            rule.get("updated"),
            lambda: _preview(grafana, rule, condition, timeout),
        )
    return Evidence(
        rule_uid=str(rule.get("uid") or ""),
        v1_labels=carried,
        query=query,
        query_unavailable=unavailable,
        texts=texts,
        label_refs=label_refs(texts),
        query_filters=query_filters(rule),
        siblings=_siblings(group, str(rule.get("ruleGroup") or "")),
        impact_line=impact_line(texts),
        classic=_is_classic(rule, condition),
        query_can_never_fire=query_can_never_fire(rule),
        application_split=split,
        blocked_application=blocked,
    )


async def _preview(
    grafana: AssistantGrafana, rule: dict[str, Any], condition: str, timeout: float
) -> Preview:
    """Grafana's rule preview as (the series' labels, why there are none)."""
    query = None
    unavailable: str | None = None
    try:
        # A hard limit: httpx's timeout applies per phase, not to the whole call.
        result = await asyncio.wait_for(
            grafana.eval_rule(list(rule.get("data") or []), condition), timeout
        )
        if _has_error(result):
            unavailable = "error"
        else:
            query = series_evidence(result, condition)
            unavailable = None if query is not None else "no_series"
    except GrafanaAdminAuthError:
        # The service account's 401/403: as a 403 to the person's own token was.
        unavailable = "forbidden"
    except GrafanaAPIError as exc:
        unavailable = {403: "forbidden", 504: "timeout"}.get(exc.status_code, "error")
    except TimeoutError:
        unavailable = "timeout"
    except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
        unavailable = "error"
    except Exception as exc:
        log.warning("[evidence] preview failed for %s: %s", rule.get("uid"), failure(exc))
        unavailable = "error"
    return query, unavailable


async def _group_v2_rules(
    grafana: AssistantGrafana, rule: dict[str, Any], schema: StandardSchema
) -> list[dict[str, Any]]:
    """The V2 rules (by the local check) in the rule's own group, without the rule itself.

    Only the group is read, never the folder or Grafana; capped, and none on any error.
    """
    try:
        rules = await asyncio.wait_for(
            grafana.get_rule_group(
                str(rule.get("folderUID") or ""), str(rule.get("ruleGroup") or "")
            ),
            SPELLING_TIMEOUT_S,
        )
    except Exception as exc:
        log.warning("[evidence] couldn't read the rule's group: %s", failure(exc))
        return []
    return [
        other
        for other in rules
        if other.get("uid") != rule.get("uid")
        and not classify_rule_against_schema(
            schema, other.get("labels") or {}, other.get("annotations") or {}
        )
    ]


def _siblings(group: list[dict[str, Any]], name: str) -> dict[str, Sibling]:
    """Per field, the one value every sibling holding the field agrees on."""
    agreed: dict[str, Sibling] = {}
    for field_name in SIBLING_FIELDS:
        values = [
            str((r.get("labels") or {}).get(field_name)).strip()
            for r in group
            if str((r.get("labels") or {}).get(field_name) or "").strip()
        ]
        # A template in any form but the two accepted ones is never offered.
        values = [v for v in values if "{{" not in v or template_key(v) is not None]
        if values and len(set(values)) == 1:
            agreed[field_name] = Sibling(
                value=values[0],
                count=len(values),
                group=name,
                template=template_key(values[0]) is not None,
            )
    return agreed


def _has_error(result: Any) -> bool:
    """Grafana answers 200 with a per-query error when a query fails."""
    results = result.get("results") if isinstance(result, dict) else None
    return isinstance(results, dict) and any(
        isinstance(r, dict) and (r.get("error") or int(r.get("status") or 200) >= 400)
        for r in results.values()
    )


def _is_classic(rule: dict[str, Any], condition: str) -> bool:
    for step in rule.get("data") or []:
        if isinstance(step, dict) and step.get("refId") == condition:
            return ((step.get("model") or {}).get("type")) == "classic_conditions"
    return False
