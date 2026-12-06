"""Checks that a suggested value is backed by the rule's evidence (spec Addendum 6)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from icecream.assistant.evidence.application import is_blocked_application, split_application
from icecream.assistant.evidence.extract import (
    EVIDENCE_FIELDS,
    LABELLED_FIELDS,
    Evidence,
    LabelStats,
    is_http_url,
)
from icecream.assistant.evidence.names import (
    PART_NAMES,
    Match,
    match_label,
    ranked_keys,
    template_key,
)
from icecream.standard import StandardSchema


def allowed_values(schema: StandardSchema, name: str) -> list[str] | None:
    for f in schema.get("fields", []):
        if f.get("name") == name:
            allowed = (f.get("constraints") or {}).get("allowed_values")
            return [str(v) for v in allowed] if allowed else None
    return None


def allowed_match(value: str, allowed: list[str]) -> str | None:
    """The allowed value `value` stands for: equal ignoring case, or else the single allowed
    value it is a prefix of (`prod` -> `production`). None when there's no such value."""
    wanted = value.strip().casefold()
    if not wanted:
        return None
    for option in allowed:
        if option.casefold() == wanted:
            return option
    prefixed = [option for option in allowed if option.casefold().startswith(wanted)]
    return prefixed[0] if len(prefixed) == 1 else None


# --- Evidence checks for the assistant's suggestions -------------------------------------

RULE_BOUND = frozenset({"v1_label", "query", "message", "query_filter", "sibling"})
SOURCES = RULE_BOUND | {"user", "known_values", "guide", "draft"}
STATES_IMPACT = "the rule states its impact; quote it"
GENERIC_APPLICATION = (
    "the V1 application is generic; put the best-fit product on the card as a draft and say "
    "which of the alert's values it comes from"
)
SEVERAL_VALUES = (
    "the series carry several values; use the template, or put the best-fit value on the card "
    "as a draft and say which of the alert's values it comes from"
)
GATHER_FIRST = "gather_evidence for this rule first"


@dataclass
class TurnEvidence:
    """What this answer has gathered so far; nothing carries over between answers."""

    by_rule: dict[str, Evidence] = field(default_factory=dict)
    known_values: dict[str, list[str]] | None = None
    user_texts: list[str] = field(default_factory=list)
    # How many visible rules use each known value, for the card ("Used on 9 rules").
    known_counts: dict[str, dict[str, int]] = field(default_factory=dict)


Result = tuple[dict[str, Any] | None, str | None]


def _flat(text: str) -> str:
    return " ".join(text.split())


def check_evidence(
    field_name: str,
    proposed: str,
    evidence: Any,
    rule_uid: str | None,
    turn: TurnEvidence,
    schema: StandardSchema,
) -> Result:
    """(resolved evidence for the card, None) when accepted; (None, reason) when not.

    Fields outside EVIDENCE_FIELDS need no evidence: (None, None), or a draft when cited as
    one. LABELLED_FIELDS need none either, but evidence given for them is checked. Any field may
    be the assistant's draft, which the card marks for the user to confirm.
    """
    drafted = isinstance(evidence, dict) and evidence.get("source") == "draft"
    if field_name == "impact" and (evidence is None or drafted):
        # An impact with no source is the assistant's own draft, and says so (Addendum 8).
        found = turn.by_rule.get(rule_uid or "")
        if found is not None and (found.impact_line or "impact" in found.texts):
            return None, STATES_IMPACT
        return {"source": "draft"}, None
    if field_name in LABELLED_FIELDS and evidence is None:
        return None, None
    if field_name not in EVIDENCE_FIELDS and field_name not in LABELLED_FIELDS:
        return ({"source": "draft"} if drafted else None), None
    if not isinstance(evidence, dict) or evidence.get("source") not in SOURCES:
        return None, (
            f"evidence is required for {field_name}; call gather_evidence and cite it as "
            "{source: v1_label|query|message|user|known_values, label?, quote?}"
            + (', or {source: "guide"} for your own judgement' if field_name == "severity" else "")
        )
    value = proposed.strip()
    source = evidence["source"]
    allowed = allowed_values(schema, field_name)
    if source == "guide":
        # The assistant's own judgement, per the guide: severity only (Addendum 7).
        if field_name != "severity":
            return None, "the guide can back a severity only; cite the rule's evidence"
        return {"source": "guide"}, None
    if field_name == "Runbook_url" and not is_http_url(value):
        return None, "a runbook must be an http(s) URL"
    if field_name == "application" and source != "user" and is_blocked_application(value):
        return None, GENERIC_APPLICATION
    if "{{" in value and source not in ("query", "sibling"):
        return None, "a template can only come from the query's series labels"
    if source == "draft":
        return {"source": "draft"}, None
    if source in RULE_BOUND:
        found = turn.by_rule.get(rule_uid or "")
        if found is None:
            return None, GATHER_FIRST
        if source == "v1_label" and evidence.get("split"):
            return _split(field_name, value, found)
        if source == "v1_label" and field_name == "application" and found.blocked_application:
            return None, GENERIC_APPLICATION
        if source == "v1_label":
            resolved, reason = _v1_label(field_name, value, evidence, found, allowed)
            if resolved is not None and field_name == "Runbook_url":
                resolved["annotation"] = True
            return resolved, reason
        if source == "query":
            return _query(field_name, value, evidence, found, allowed)
        if source == "query_filter":
            return _query_filter(field_name, value, evidence, found, allowed)
        if source == "sibling":
            return _sibling(field_name, value, found)
        return _quoted(
            value, evidence, found.texts, allowed, "message", exact_url=field_name == "Runbook_url"
        )
    if source == "user":
        said = {str(i): text for i, text in enumerate(turn.user_texts)}
        return _quoted(
            value, evidence, said, allowed, "user", exact_url=field_name == "Runbook_url"
        )
    known = turn.known_values
    if known is None:
        return None, "call list_known_values before citing it"
    if value not in known.get(field_name, []):
        return None, f"{value!r} is not among the known values for {field_name}"
    count = turn.known_counts.get(field_name, {}).get(value)
    return (
        {"source": "known_values", "count": count} if count else {"source": "known_values"}
    ), None


def _split(field_name: str, value: str, found: Evidence) -> Result:
    split = found.application_split
    if split is None:
        return None, "the V1 application doesn't split into product and part"
    expected = {"application": split.product, "component": split.part, "node_name": split.node}
    # The rule's own component and node come first (Addendum 7): the split never overrides them.
    if field_name == "component" and "component" in found.v1_labels:
        return None, "the V1 rule already has a component; the split doesn't replace it"
    if field_name == "node_name" and (
        "node_name" in found.v1_labels or _node_series_label(found) is not None
    ):
        return None, "the V1 rule or its series already name the node; the split doesn't"
    if field_name not in expected:
        return None, f"a split gives application, component and node_name, not {field_name}"
    if value != expected[field_name]:
        return None, f"the split gives {field_name} = {expected[field_name]!r}, exactly"
    return {"source": "v1_split", "v1": split.v1, "part": split.part}, None


def _node_series_label(found: Evidence) -> str | None:
    query = found.query
    if query is None or not query.series_count:
        return None
    for key in ranked_keys("node_name", query.labels):
        stats = query.labels.get(key)
        if stats and stats.present_on == query.series_count:
            return key
    return None


def _v1_label(
    field_name: str,
    value: str,
    evidence: dict[str, Any],
    found: Evidence,
    allowed: list[str] | None,
) -> Result:
    carried = found.v1_labels.get(field_name)
    if carried is None or carried[0] != evidence.get("label"):
        return None, f"the V1 rule has no label {evidence.get('label')!r} for {field_name}"
    v1_value = carried[1]
    if allowed is not None:
        if allowed_match(v1_value, allowed) != value:
            return None, f"the V1 label is {v1_value!r}, which doesn't stand for {value!r}"
        resolved: dict[str, Any] = {"source": "v1_label", "label": carried[0]}
        if v1_value != value:
            resolved["mapped_from"] = v1_value
        return resolved, None
    if v1_value != value:
        return None, f"the V1 label {carried[0]!r} is {v1_value!r}, not {value!r}"
    return {"source": "v1_label", "label": carried[0]}, None


def _query(
    field_name: str,
    value: str,
    evidence: dict[str, Any],
    found: Evidence,
    allowed: list[str] | None,
) -> Result:
    query = found.query
    if "{{" in value:
        key = template_key(value)
        if key is None:
            return (
                None,
                'a template must be exactly {{ $labels.<label> }} or {{ index $labels "<label>" }}',
            )
        if allowed is not None:
            return None, "this field has allowed values, so it can't be a template"
        if found.classic:
            return None, "the rule's condition is classic_conditions: its alerts carry no labels"
        if query is None:
            # Only when the preview ran and returned no series; a failed preview proves nothing.
            if found.query_unavailable == "no_series" and key in found.label_refs:
                return {"source": "message_ref", "label": key}, None
            return None, (
                f"the query's series couldn't be read ({found.query_unavailable}); put the "
                "best-fit value on the card as a draft and say which of the alert's values it "
                "comes from"
            )
        stats = query.labels.get(key)
        if stats is None or stats.present_on != query.series_count:
            return None, f"label {key!r} isn't on every series the rule's alerts come from"
        matched = match_label(field_name, key)
        if matched is None and key not in found.label_refs:
            return None, f"label {key!r} isn't a name for {field_name}"
        # The V1 label the template takes the place of, for the card to say so (not when the
        # V1 value is the template itself).
        fixed = found.v1_labels.get(field_name)
        replaces = (
            {"replaces": {"label": fixed[0], "value": fixed[1]}}
            if fixed and fixed[1] != value
            else {}
        )
        return {
            "source": "query",
            "label": key,
            **_detail(stats, query.series_count),
            **_match(matched),
            **replaces,
        }, None
    key = str(evidence.get("label") or "")
    matched = match_label(field_name, key)
    if matched is None:
        return None, f"label {key!r} isn't a name for {field_name}"
    if query is None:
        return None, "the query showed no series"
    on_condition = key in query.labels
    stats = query.labels.get(key) if on_condition else query.query_only.get(key)
    if stats is None:
        return None, f"no series carries label {key!r}"
    total = query.series_count if on_condition else query.other_series_count
    if field_name == "component" and matched.word in PART_NAMES:
        # A topic/queue/db label names the part, never its value (Addendum 8).
        part = PART_NAMES[matched.word]
        if value != part:
            return None, f"label {key!r} names the part: component is {part!r}"
        return {"source": "query", "label": key, **_match(matched)}, None
    if len(stats.values) > 1:
        return None, SEVERAL_VALUES
    if stats.present_on != total:
        return None, f"label {key!r} isn't on every series"
    series_value = stats.values[0]
    resolved: dict[str, Any] = {
        "source": "query",
        "label": key,
        **_detail(stats, total),
        **_match(matched),
    }
    if allowed is not None:
        if allowed_match(series_value, allowed) != value:
            return None, f"label {key!r} is {series_value!r}, which doesn't stand for {value!r}"
        if series_value != value:
            resolved["mapped_from"] = series_value
        return resolved, None
    if field_name == "application":
        series_value = _application_value(series_value)
    if series_value.casefold() != value.casefold():
        return None, f"label {key!r} gives {series_value!r}, not {value!r}"
    return resolved, None


def _application_value(value: str) -> str:
    """An application from a label or filter goes through the Addendum 7 split:
    kafka-broker -> kafka."""
    cut = split_application(value)
    return cut.product if cut is not None else value


def _query_filter(
    field_name: str,
    value: str,
    evidence: dict[str, Any],
    found: Evidence,
    allowed: list[str] | None,
) -> Result:
    key = str(evidence.get("label") or "")
    if key not in found.query_filters:
        return None, f"the rule's queries don't filter on {key!r}"
    matched = match_label(field_name, key)
    if matched is None:
        return None, f"label {key!r} isn't a name for {field_name}"
    filtered = found.query_filters[key]
    if field_name == "component" and matched.word in PART_NAMES:
        expected = PART_NAMES[matched.word]
    elif field_name == "application":
        expected = _application_value(filtered)
    elif allowed is not None:
        expected = allowed_match(filtered, allowed) or ""
    else:
        expected = filtered
    if value != expected:
        return None, f"the query filters {key}={filtered!r}, which gives {expected!r}"
    return {
        "source": "query_filter",
        "label": key,
        "filter_value": filtered,
        **_match(matched),
    }, None


def _sibling(field_name: str, value: str, found: Evidence) -> Result:
    sibling = found.siblings.get(field_name)
    if sibling is None:
        return None, f"the V2 rules in this group don't agree on {field_name}"
    if value != sibling.value:
        return None, f"the V2 rules in this group use {sibling.value!r}"
    if sibling.template:
        key = template_key(sibling.value)
        query = found.query
        stats = query.labels.get(key) if query and key else None
        if not (query and stats and stats.present_on == query.series_count):
            return None, f"this rule's series don't carry {key!r}"
    return {"source": "sibling", "count": sibling.count, "group": sibling.group}, None


def _match(matched: Match | None) -> dict[str, Any]:
    return {"match": {"layer": matched.layer, "word": matched.word}} if matched else {}


def _quoted(
    value: str,
    evidence: dict[str, Any],
    texts: dict[str, str],
    allowed: list[str] | None,
    source: str,
    *,
    exact_url: bool = False,
) -> Result:
    quote = evidence.get("quote")
    if not isinstance(quote, str) or not quote.strip():
        return None, "a quote is required"
    flat = _flat(quote)
    where = next((name for name, text in texts.items() if flat in _flat(text)), None)
    if where is None:
        place = "the user's messages" if source == "user" else "the rule's title or annotations"
        return None, f"the quote isn't in {place}"
    resolved: dict[str, Any] = {"source": source, "quote": flat}
    if source == "message":
        resolved["text"] = where
    if exact_url:
        # A link must be one the quote holds exactly: not a re-cased or cut-short version.
        urls = [u.rstrip(".,;:!?)]}>'\"") for u in re.findall(r"https?://\S+", flat)]
        if value in urls:
            return resolved, None
        return None, "the runbook must be a link the quote holds exactly"
    # The value as a whole word of the quote: "TLV" in "[TLV]", but not "LV".
    if re.search(rf"(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])", flat, re.IGNORECASE):
        return resolved, None
    if allowed is not None:
        for token in re.split(r"[^A-Za-z0-9]+", flat):
            if token and allowed_match(token, allowed) == value:
                return {**resolved, "mapped_from": token}, None
    return None, f"{value!r} isn't in the quote"


def _detail(stats: LabelStats, series_count: int) -> dict[str, Any]:
    return {
        "present_on": stats.present_on,
        "series_count": series_count,
        "values": stats.values[:5],
        "distinct": stats.distinct,
    }
