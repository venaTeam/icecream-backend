"""Reading and changing a rule's threshold and pending period ('for')."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from icecream.assistant.rule_condition import (
    ConditionError,
    apply_condition,
    condition_of,
    parse_for,
)


def rule_with(condition_model: dict[str, Any], for_: str = "5m") -> dict[str, Any]:
    return {
        "uid": "o1",
        "title": "CPU high",
        "condition": "C",
        "for": for_,
        "data": [
            {"refId": "A", "datasourceUid": "prom", "model": {"expr": "cpu"}},
            {
                "refId": "B",
                "datasourceUid": "__expr__",
                "model": {"type": "reduce", "expression": "A"},
            },
            {"refId": "C", "datasourceUid": "__expr__", "model": condition_model},
        ],
    }


THRESHOLD = {
    "type": "threshold",
    "expression": "B",
    "conditions": [{"evaluator": {"params": [80], "type": "gt"}}],
}
CLASSIC = {
    "type": "classic_conditions",
    "conditions": [{"evaluator": {"params": [3], "type": "lt"}, "query": {"params": ["A"]}}],
}
MATH = {"type": "math", "expression": "$B > 80"}


def test_reads_a_threshold_expression() -> None:
    assert condition_of(rule_with(THRESHOLD)) == {
        "threshold": 80.0,
        "comparison": "gt",
        "editable": True,
        "reason": None,
    }


def test_reads_a_single_classic_condition() -> None:
    assert condition_of(rule_with(CLASSIC))["threshold"] == 3.0
    assert condition_of(rule_with(CLASSIC))["comparison"] == "lt"


def test_threshold_refused_for_math_condition() -> None:
    info = condition_of(rule_with(MATH))
    assert info["editable"] is False
    assert "can't be changed safely" in str(info["reason"])
    with pytest.raises(ConditionError, match="can't be changed safely"):
        apply_condition(rule_with(MATH), threshold=90, for_=None)


@pytest.mark.parametrize(
    "model",
    [
        {**THRESHOLD, "conditions": [{"evaluator": {"params": [10, 20], "type": "within_range"}}]},
        {**THRESHOLD, "unloadEvaluator": {"params": [70], "type": "lt"}},
        {
            **THRESHOLD,
            "conditions": [
                {
                    "evaluator": {"params": [80], "type": "gt"},
                    "unloadEvaluator": {"params": [70], "type": "lt"},
                }
            ],
        },
        {**CLASSIC, "conditions": CLASSIC["conditions"] * 2},
    ],
)
def test_refuses_ranges_recovery_thresholds_and_several_conditions(model: dict[str, Any]) -> None:
    assert condition_of(rule_with(model))["editable"] is False


def test_apply_changes_only_threshold_and_for() -> None:
    original = rule_with(THRESHOLD)
    before = copy.deepcopy(original)
    changed = apply_condition(original, threshold=90, for_="10m")
    assert original == before
    assert changed["for"] == "10m"
    assert changed["data"][2]["model"]["conditions"][0]["evaluator"] == {
        "params": [90.0],
        "type": "gt",
    }
    assert changed["data"][:2] == original["data"][:2]
    assert apply_condition(original, threshold=None, for_=None) == original
    classic = apply_condition(rule_with(CLASSIC), threshold=5, for_=None)
    assert classic["data"][2]["model"]["conditions"][0]["evaluator"]["params"] == [5.0]


def test_parse_for() -> None:
    assert parse_for("0s") == 0
    assert parse_for("30s") == 30
    assert parse_for("5m") == 300
    assert parse_for("1h30m") == 5400
    for bad in ("abc", "-5m", "48h", "", "5", "1m1h"):
        with pytest.raises(ConditionError):
            parse_for(bad)


@pytest.mark.parametrize(
    "expr", ["cpu > 80", "rate(x[5m]) >= 1", "up == 0", "x != 1", "a > bool 3"]
)
def test_refuses_comparison_inside_query(expr: str) -> None:
    rule = rule_with(THRESHOLD)
    rule["data"][0]["model"]["expr"] = expr
    info = condition_of(rule)
    assert info["editable"] is False
    assert "query" in str(info["reason"])
    with pytest.raises(ConditionError):
        apply_condition(rule, threshold=90, for_=None)
    # The pending period can still change: it doesn't depend on where the comparison is.
    assert apply_condition(rule, threshold=None, for_="10m")["for"] == "10m"


def test_parse_for_is_cores() -> None:
    """Moved to core for Edit's settings (V2-3; Icecream may not import the assistant)."""
    from icecream import fixes
    from icecream.assistant import rule_condition

    assert rule_condition.parse_for is fixes.parse_for
    assert rule_condition.ConditionError is fixes.ConditionError
