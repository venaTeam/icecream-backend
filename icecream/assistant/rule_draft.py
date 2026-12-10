"""Draft a rule's V2 application, component and message (v3, the review table's "Draft with the
assistant"): one model call, no tools, over the rule's evidence (`gather_evidence`'s) and its alerts
of the newest week (`rule_alerts`'). Each value is checked as a migration card's is
(`check_evidence`) and against the standard (`validate_draft`): a value its evidence does not back,
or the standard refuses, is left out, never shown as found.
"""

from __future__ import annotations

import json
from typing import Any

from icecream.assistant.draft import validate_draft
from icecream.assistant.evidence.checks import TurnEvidence, check_evidence
from icecream.assistant.evidence.extract import Evidence, evidence_json
from icecream.standard import StandardSchema

FIELDS = ("application", "component", "message")
MAX_VALUE_CHARS = 1000
SYSTEM_PROMPT = (
    "You draft the V2 values of one Grafana alert rule: its application, its component and its "
    "message. The rule's evidence and the alerts it sent last week follow as JSON. The message "
    "says what broke, where and by how much, in one sentence, and may use the series labels as "
    "{{ $labels.<label> }}. Answer with one JSON object and nothing else: "
    '{"application": {"value": "...", "source": "...", "label": "...", "quote": "..."}, '
    '"component": {...}, "message": {"value": "..."}}. source says where a value comes from: '
    "v1_label (label: the V1 label), query (label: the series label), query_filter (label: a key "
    "the query filters on), sibling (the value the V2 rules in its group agree on), message "
    "(quote: exact text from the rule's title or annotations), or draft (your best fit, which "
    "the person confirms). Leave out a field you cannot fill."
)


def draft_messages(evidence: Evidence, alerts: dict[str, Any]) -> list[dict[str, Any]]:
    """The one call's messages: the instructions, then the facts as data."""
    facts = {"evidence": evidence_json(evidence), "alerts": alerts.get("shown", [])}
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(facts, ensure_ascii=False, default=str)},
    ]


def _answer(content: str | None) -> dict[str, Any]:
    """The JSON object in the answer, fences or prose around it ignored; {} when there is none."""
    text = content or ""
    start, end = text.find("{"), text.rfind("}")
    try:
        found = json.loads(text[start : end + 1]) if 0 <= start < end else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def checked_draft(
    content: str | None, evidence: Evidence, schema: StandardSchema
) -> dict[str, Any]:
    """`{application, component, message, sources}`: each value the model gave, once its cited
    evidence backs it; None for a value it left out or one that is refused. `sources` holds the
    evidence of each value kept, as a migration card shows it (`{"source": "draft"}` and the
    like)."""
    turn = TurnEvidence(by_rule={evidence.rule_uid: evidence})
    answer = _answer(content)
    drafted: dict[str, Any] = dict.fromkeys(FIELDS)
    sources: dict[str, Any] = {}
    for name in FIELDS:
        given = answer.get(name)
        value = given.get("value") if isinstance(given, dict) else None
        if not isinstance(given, dict) or not isinstance(value, str) or not value.strip():
            continue
        value = value.strip()[:MAX_VALUE_CHARS]
        cited = {k: v for k, v in given.items() if k != "value"} or None
        resolved, problem = check_evidence(name, value, cited, evidence.rule_uid, turn, schema)
        if problem is not None:
            continue
        drafted[name] = value
        sources[name] = resolved or {"source": "draft"}
    for name in _refused_by_standard(drafted, schema):
        drafted[name] = None
        sources.pop(name, None)
    return {**drafted, "sources": sources}


def _refused_by_standard(drafted: dict[str, Any], schema: StandardSchema) -> set[str]:
    """The drafted fields the standard refuses (a value not allowed, too long, ...): each put
    where the standard keeps it, the problems of fields not drafted here ignored."""
    given = {name: value for name, value in drafted.items() if value is not None}
    where = {str(f.get("name")): f.get("location") for f in schema.get("fields", [])}
    labels = {n: v for n, v in given.items() if where.get(n) == "label"}
    annotations = {n: v for n, v in given.items() if where.get(n) != "label"}
    problems = validate_draft(labels, annotations, schema, [])
    return {p["field"] for p in problems} & set(given)
