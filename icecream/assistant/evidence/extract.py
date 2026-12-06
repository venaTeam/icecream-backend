"""Facts about a V1 rule: its own labels, its query's series labels, and its texts.

Nothing here chooses a value; the assistant does that.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from icecream.assistant.evidence.application import Split
from icecream.assistant.evidence.names import KEY_WORDS, PART_NAMES, match_label, ranked_keys
from icecream.standard import StandardSchema

EVIDENCE_FIELDS: tuple[str, ...] = (
    "site",
    "application",
    "component",
    "network",
    "environment",
    "node_name",
    "Runbook_url",
)
# Evidence optional, checked when given (the assistant may also judge these, Addendum 7).
LABELLED_FIELDS: tuple[str, ...] = ("severity", "impact")
# V1 annotation names (lowercased) that hold a runbook link.
_RUNBOOK_NAMES = frozenset({"runbook_url", "runbook", "runbookurl"})
# References a text makes to labels: {{ $labels.dc }} or {{ .Labels.dc }}.
_LABEL_REF_RE = re.compile(r"\{\{\s*(?:\$labels|\.Labels)\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
# V1 label keys carried to a differently named V2 field (Icecream MG-6, OQ-15).
_RENAMED = {"object": "component"}

MAX_VALUES = 20
MAX_KEYS = 50
MAX_TEXT_CHARS = 2000
# The text annotations most likely to carry values come first.
_TEXT_ORDER = ("message", "summary", "description")
# The model's copy of the evidence stays well under the tool result limit.
MODEL_VIEW_CHARS = 9000


@dataclass(frozen=True)
class LabelStats:
    present_on: int
    values: list[str]
    # All the distinct values, before the MAX_VALUES cap (for "+N more"); not compared.
    distinct: int = field(default=0, compare=False)


@dataclass(frozen=True)
class QueryEvidence:
    series_count: int
    labels: dict[str, LabelStats]
    query_only: dict[str, LabelStats]
    other_series_count: int = 0  # series on the other queries, for query_only's present_on


@dataclass(frozen=True)
class Sibling:
    """The value every V2 rule in the rule's group agrees on for one field."""

    value: str
    count: int
    group: str
    template: bool


@dataclass(frozen=True)
class Evidence:
    rule_uid: str
    v1_labels: dict[str, tuple[str, str]]
    query: QueryEvidence | None
    query_unavailable: str | None
    texts: dict[str, str]
    label_refs: list[str]
    weekly: None = field(default=None)
    # Addendum 7: a V1 application that names a part, split into product and part.
    application_split: Split | None = None
    # Addendum 7: a V1 application that can't be one (generic word or template).
    blocked_application: str | None = None
    # Addendum 8: exact label filters in the rule's queries (key -> its one value).
    query_filters: dict[str, str] = field(default_factory=dict)
    # Addendum 8: values the V2 rules in the rule's group agree on, by field.
    siblings: dict[str, Sibling] = field(default_factory=dict)
    # Addendum 8: an "Impact: …" line in the rule's texts, as (text name, value).
    impact_line: tuple[str, str] | None = None
    # The condition is classic_conditions: its alerts carry no series labels, so no template.
    classic: bool = False
    # The rule's condition reads no data at all (`icecream.cant_fire`).
    query_can_never_fire: bool = False


def is_http_url(value: str) -> bool:
    text = value.strip()
    if not text or any(ch.isspace() for ch in text):
        return False
    parsed = urlparse(text)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def v1_carry(
    rule_labels: dict[str, str],
    schema: StandardSchema,
    annotations: dict[str, str] | None = None,
) -> dict[str, tuple[str, str]]:
    """V2 field -> (V1 label or annotation name, value) for what carries over."""
    names = {str(f.get("name")) for f in schema.get("fields", [])}
    carried: dict[str, tuple[str, str]] = {}
    for key, target in _RENAMED.items():
        value = rule_labels.get(key)
        if target in names and isinstance(value, str) and value.strip():
            carried[target] = (key, value.strip())
    for name in (*EVIDENCE_FIELDS, *LABELLED_FIELDS):
        value = rule_labels.get(name)
        if name in names and name != "Runbook_url" and isinstance(value, str) and value.strip():
            carried[name] = (name, value.strip())  # its own name wins over a renamed key
    # Loose names (Addendum 8): nodeName -> node_name, Env -> environment. A component
    # label matched through a part word (db_name) gives the part's name, not its value.
    for name in KEY_WORDS:
        if name not in names or name in carried:
            continue
        for key in ranked_keys(name, rule_labels):
            value = rule_labels.get(key)
            if not isinstance(value, str) or not value.strip():
                continue
            found = match_label(name, key)
            if name == "component" and found is not None and found.word in PART_NAMES:
                carried[name] = (key, PART_NAMES[found.word])
            else:
                carried[name] = (key, value.strip())
            break
    if "Runbook_url" in names:
        for key in sorted(annotations or {}):
            value = (annotations or {})[key]
            if key.casefold() in _RUNBOOK_NAMES and isinstance(value, str) and is_http_url(value):
                carried["Runbook_url"] = (key, value.strip())
                break
    return carried


def _series(frames: Any) -> list[dict[str, str]]:
    """The label set of every series in a refId's frames (a field without labels counts).

    Every field but a time field is a series: query frames start with a time column,
    expression frames (reduce, threshold, math) hold a single number field.
    """
    found: list[dict[str, str]] = []
    for frame in frames if isinstance(frames, list) else []:
        fields = ((frame or {}).get("schema") or {}).get("fields") or []
        for value_field in fields:
            if not isinstance(value_field, dict) or _is_time(value_field):
                continue
            labels = value_field.get("labels")
            found.append(
                {str(k): str(v) for k, v in labels.items()} if isinstance(labels, dict) else {}
            )
    return found


def _is_time(value_field: dict[str, Any]) -> bool:
    kind = value_field.get("type")
    if kind is not None:
        return bool(kind == "time")
    return str(value_field.get("name", "")).lower() == "time"


def _stats(series: list[dict[str, str]]) -> dict[str, LabelStats]:
    counts: dict[str, Counter[str]] = {}
    present: Counter[str] = Counter()
    for labels in series:
        for key, value in labels.items():
            if key == "__name__":
                continue
            present[key] += 1
            counts.setdefault(key, Counter())[value] += 1
    keys = sorted(present, key=lambda k: (-present[k], k))[:MAX_KEYS]
    return {
        key: LabelStats(
            present_on=present[key],
            values=[v for v, _ in sorted(counts[key].items(), key=lambda kv: (-kv[1], kv[0]))][
                :MAX_VALUES
            ],
            distinct=len(counts[key]),
        )
        for key in sorted(keys)
    }


def series_evidence(result: dict[str, Any], condition: str) -> QueryEvidence | None:
    """Labels on the condition step's series (what each alert carries), and the labels seen
    only on the other queries' series. None when the preview returned no frames at all.

    The labels are the query's own, even when the rule has a label of the same key: the preview
    is asked for the queries and the condition only, so the rule's labels are never in it."""
    results = result.get("results") if isinstance(result, dict) else None
    if not isinstance(results, dict) or not any(
        isinstance(r, dict) and r.get("frames") for r in results.values()
    ):
        return None
    on_condition = _series((results.get(condition) or {}).get("frames"))
    others = [
        labels
        for ref, r in results.items()
        if ref != condition and isinstance(r, dict)
        for labels in _series(r.get("frames"))
    ]
    labels = _stats(on_condition)
    other_stats = _stats(others)
    return QueryEvidence(
        series_count=len(on_condition),
        labels=labels,
        query_only={k: v for k, v in other_stats.items() if k not in labels},
        other_series_count=len(others),
    )


def rule_texts(rule: dict[str, Any]) -> dict[str, str]:
    """The title, then text annotations by name, within MAX_TEXT_CHARS in total."""
    candidates: list[tuple[str, str]] = []
    title = rule.get("title")
    if isinstance(title, str) and title.strip():
        candidates.append(("title", title))
    annotations = rule.get("annotations") or {}
    names = [n for n in _TEXT_ORDER if n in annotations] + sorted(
        n for n in annotations if n not in _TEXT_ORDER
    )
    for name in names:
        text = annotations[name]
        # Grafana's own annotations (__dashboardUid__, __panelId__…) are not the team's text.
        if str(name).startswith("__"):
            continue
        if isinstance(text, str) and text.strip():
            candidates.append((str(name), text))
    texts: dict[str, str] = {}
    left = MAX_TEXT_CHARS
    for name, text in candidates:
        if left <= 0:
            break
        texts[name] = text[:left]
        left -= len(texts[name])
    return texts


_MATCHER = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)\s*(=~|!=|!~|=)\s*"((?:[^"\\]|\\.)*)"')
_UNESCAPE = re.compile(r"\\(.)")
_IMPACT = re.compile(r"(?im)^\s*impact\s*:\s*(.+?)\s*$")


def query_filters(rule: dict[str, Any]) -> dict[str, str]:
    """Exact label filters (name="value") inside the {...} selectors of the rule's PromQL
    queries, kept when every query that filters the key uses the same value. A key that
    also has a regex or negative matcher anywhere is unsettled and left out, as are values
    holding a variable or a template."""
    seen: dict[str, set[str]] = {}
    unsettled: set[str] = set()
    for step in rule.get("data") or []:
        expr = ((step or {}).get("model") or {}).get("expr") if isinstance(step, dict) else None
        if not isinstance(expr, str):
            continue
        for selector in _selectors(expr):
            for name, op, raw in _MATCHER.findall(selector):
                if op != "=":
                    unsettled.add(name)
                    continue
                value = _UNESCAPE.sub(r"\1", raw)
                if "$" in value or "{{" in value or not value:
                    continue
                seen.setdefault(name, set()).add(value)
    return {
        name: next(iter(values))
        for name, values in seen.items()
        if len(values) == 1 and name not in unsettled
    }


def _selectors(expr: str) -> list[str]:
    """The text inside each {...} label selector, skipping string literals ("...", '...',
    `...`) outside selectors."""
    found: list[str] = []
    quote: str | None = None
    start = -1
    i = 0
    while i < len(expr):
        ch = expr[i]
        if quote:
            if ch == "\\" and quote != "`":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
        elif ch == "{" and start < 0:
            start = i + 1
        elif ch == "}" and start >= 0:
            found.append(expr[start:i])
            start = -1
        i += 1
    return found


def impact_line(texts: dict[str, str]) -> tuple[str, str] | None:
    """The first "Impact: …" line in the description, summary or message."""
    for name in ("description", "summary", "message"):
        found = _IMPACT.search(texts.get(name) or "")
        if found:
            return name, found.group(1)
    return None


def label_refs(texts: dict[str, str]) -> list[str]:
    return sorted({m for text in texts.values() for m in _LABEL_REF_RE.findall(text)})


def evidence_json(evidence: Evidence) -> dict[str, Any]:
    """The model's copy of the evidence (gather_evidence): the rule's own labels and texts
    first, then the series labels, trimmed to MODEL_VIEW_CHARS. The server's checks always
    use the full evidence."""
    data: dict[str, Any] = {
        "rule_uid": evidence.rule_uid,
        "v1_labels": {
            name: {"label": key, "value": value}
            for name, (key, value) in evidence.v1_labels.items()
        },
        "texts": evidence.texts,
        "label_refs": evidence.label_refs,
        "classic_condition": evidence.classic,
        "query_can_never_fire": evidence.query_can_never_fire,
        "application_split": (
            {
                "product": evidence.application_split.product,
                "part": evidence.application_split.part,
                "node": evidence.application_split.node,
            }
            if evidence.application_split
            else None
        ),
        "blocked_application": evidence.blocked_application,
        "query_filters": evidence.query_filters,
        "siblings": {
            name: {"value": s.value, "count": s.count, "group": s.group}
            for name, s in evidence.siblings.items()
        },
        "impact_line": (
            {"text": evidence.impact_line[0], "value": evidence.impact_line[1]}
            if evidence.impact_line
            else None
        ),
        "query_unavailable": evidence.query_unavailable,
        "weekly": evidence.weekly,
    }
    query = evidence.query
    if query is None:
        data["query"] = None
        return data
    keep = {
        k for k in [*query.labels, *query.query_only] if any(match_label(f, k) for f in KEY_WORDS)
    } | set(evidence.label_refs)
    for values in (5, 3, 1):
        data["query"] = _query_view(query, values, None)
        if len(json.dumps(data)) <= MODEL_VIEW_CHARS:
            return data
    data["query"] = _query_view(query, 1, keep)
    data["query"]["trimmed"] = True
    return data


def _query_view(query: QueryEvidence, values: int, keep: set[str] | None) -> dict[str, Any]:
    def view(stats: dict[str, LabelStats]) -> dict[str, Any]:
        return {
            key: {"present_on": s.present_on, "values": s.values[:values]}
            for key, s in stats.items()
            if keep is None or key in keep
        }

    return {
        "series_count": query.series_count,
        "labels": view(query.labels),
        "query_only": view(query.query_only),
        "other_series_count": query.other_series_count,
    }
