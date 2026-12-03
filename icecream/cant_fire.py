"""Whether a rule's query can never fire: its condition reads no data at all.

Pure. True only when certain: every query the condition depends on is a constant, such as
`vector(0)`, `vector(1) == 2`, math over such queries, or `__expr__` math with no data source
query. A quiet query on a real series is never this. Anything not understood is False.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

EXPRESSION_DATASOURCE = "__expr__"
# PromQL functions that give a constant from constants. `time()` and the like are not.
_CONSTANT_FUNCTIONS = frozenset(
    {"vector", "scalar", "abs", "ceil", "floor", "round", "sqrt", "exp", "ln", "sgn", "bool"}
)
_NUMBER = re.compile(r"(?<![\w.])(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_WORD = re.compile(r"[A-Za-z_:][\w:]*")
# What is left of a constant PromQL expression once its numbers and allowed words are gone.
_OPERATORS = re.compile(r"[\s()+\-*/%^<>=!,]*")
# A reference in a Grafana math expression: $A or ${A name}.
_MATH_REF = re.compile(r"\$\{([^}]*)\}|\$([A-Za-z_]\w*)")


def query_can_never_fire(rule: Mapping[str, Any]) -> bool:
    data, condition = rule.get("data"), rule.get("condition")
    if not isinstance(data, list) or not isinstance(condition, str) or not condition:
        return False
    queries = {q.get("refId"): q for q in data if isinstance(q, dict)}
    seen: set[str] = set()
    todo = [condition]
    while todo:
        ref = todo.pop()
        if ref in seen:
            continue
        seen.add(ref)
        query = queries.get(ref) or {}
        model = query.get("model")
        if not isinstance(model, dict):
            return False
        if query.get("datasourceUid") != EXPRESSION_DATASOURCE:
            if not _constant_promql(model.get("expr")):
                return False
            continue
        refs = _expression_refs(model)
        if refs is None:
            return False
        todo += refs
    return True


def _constant_promql(expr: Any) -> bool:
    """A PromQL expression with no metric selector: numbers, operators and constant functions."""
    if not isinstance(expr, str) or not expr.strip():
        return False
    rest = _NUMBER.sub(" ", expr)
    if any(word not in _CONSTANT_FUNCTIONS for word in _WORD.findall(rest)):
        return False
    return _OPERATORS.fullmatch(_WORD.sub(" ", rest)) is not None


def _expression_refs(model: Mapping[str, Any]) -> list[str] | None:
    """The refIds a server-side expression reads, or None for one not understood."""
    kind, expression = model.get("type"), model.get("expression")
    if kind == "math" and isinstance(expression, str):
        return [a or b for a, b in _MATH_REF.findall(expression)]
    if kind in ("reduce", "resample", "threshold") and isinstance(expression, str) and expression:
        return [expression.removeprefix("$")]
    if kind == "classic_conditions" and isinstance(model.get("conditions"), list):
        refs = []
        for item in model["conditions"]:
            params = (item.get("query") or {}).get("params") if isinstance(item, dict) else None
            if not isinstance(params, list) or not params or not isinstance(params[0], str):
                return None
            refs.append(params[0])
        return refs or None
    return None
