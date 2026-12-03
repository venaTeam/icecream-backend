"""A rule's threshold and pending period ('for'): read them, and change them safely.

Only two condition shapes have a threshold that can be changed without understanding the
rest of the rule: a `threshold` expression, and `classic_conditions` with one condition,
each comparing with a single value (greater / less than) and with no separate recovery
threshold. Anything else is reported as not editable.
"""

from __future__ import annotations

import copy
import re
from typing import Any

SINGLE_VALUE_COMPARISONS = ("gt", "lt")
MAX_FOR_SECONDS = 24 * 3600
NOT_SAFE = (
    "The threshold can't be changed safely: this rule's condition is not a single simple threshold."
)
_FOR = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")
IN_QUERY = (
    "The threshold can't be changed safely: the comparison is inside the query itself, "
    "so the condition step's threshold is not the real one."
)
# Label matchers ({job!="x"}), ranges ([5m]) and strings are not comparisons.
_NOT_COMPARISONS = re.compile(r'\{[^}]*\}|\[[^\]]*\]|"[^"]*"|\'[^\']*\'')
_COMPARISON = re.compile(r"(>=|<=|==|!=|>|<)|\bbool\b")


class ConditionError(ValueError):
    """A threshold or pending period that can't be applied to this rule."""


def _condition_model(rule: dict[str, Any]) -> dict[str, Any] | None:
    ref = rule.get("condition")
    for query in rule.get("data") or []:
        if isinstance(query, dict) and query.get("refId") == ref:
            model = query.get("model")
            return model if isinstance(model, dict) else None
    return None


def _evaluator(model: dict[str, Any] | None) -> dict[str, Any] | None:
    """The one editable evaluator of a condition step, or None."""
    if model is None or model.get("type") not in ("threshold", "classic_conditions"):
        return None
    if model.get("unloadEvaluator"):
        return None
    conditions = model.get("conditions")
    if (
        not isinstance(conditions, list)
        or len(conditions) != 1
        or not isinstance(conditions[0], dict)
    ):
        return None
    if conditions[0].get("unloadEvaluator"):
        # A separate recovery threshold: changing one without the other breaks the rule.
        return None
    evaluator = conditions[0].get("evaluator")
    if not isinstance(evaluator, dict) or evaluator.get("type") not in SINGLE_VALUE_COMPARISONS:
        return None
    params = evaluator.get("params")
    if not isinstance(params, list) or len(params) != 1 or not isinstance(params[0], int | float):
        return None
    return evaluator


def _comparison_in_query(rule: dict[str, Any]) -> bool:
    for query in rule.get("data") or []:
        model = query.get("model") if isinstance(query, dict) else None
        expr = model.get("expr") if isinstance(model, dict) else None
        if isinstance(expr, str) and _COMPARISON.search(_NOT_COMPARISONS.sub(" ", expr)):
            return True
    return False


def condition_of(rule: dict[str, Any]) -> dict[str, Any]:
    """{threshold, comparison, editable, reason} for the rule's condition step."""
    if _comparison_in_query(rule):
        return {"threshold": None, "comparison": None, "editable": False, "reason": IN_QUERY}
    evaluator = _evaluator(_condition_model(rule))
    if evaluator is None:
        return {"threshold": None, "comparison": None, "editable": False, "reason": NOT_SAFE}
    return {
        "threshold": float(evaluator["params"][0]),
        "comparison": evaluator["type"],
        "editable": True,
        "reason": None,
    }


def parse_for(value: str) -> int:
    """Seconds in a Go-style duration ("30s", "5m", "1h30m"), from 0 to 24h."""
    match = _FOR.match(value) if isinstance(value, str) else None
    if not value or match is None:
        raise ConditionError(f"'{value}' is not a duration like 30s, 5m or 1h30m.")
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    total = hours * 3600 + minutes * 60 + seconds
    if total > MAX_FOR_SECONDS:
        raise ConditionError("The pending period can be at most 24h.")
    return total


def apply_condition(
    rule: dict[str, Any], *, threshold: float | None, for_: str | None
) -> dict[str, Any]:
    """A copy of the rule with the new threshold and/or pending period; the input is untouched."""
    if threshold is None and for_ is None:
        return rule
    changed = copy.deepcopy(rule)
    if threshold is not None:
        if _comparison_in_query(changed):
            raise ConditionError(IN_QUERY)
        evaluator = _evaluator(_condition_model(changed))
        if evaluator is None:
            raise ConditionError(NOT_SAFE)
        evaluator["params"] = [float(threshold)]
    if for_ is not None:
        parse_for(for_)
        changed["for"] = for_
    return changed
