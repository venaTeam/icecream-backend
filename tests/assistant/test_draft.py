"""validate_draft: a complete V2 draft checked against every rule of the standard."""

from __future__ import annotations

from typing import Any

import pytest

from icecream.assistant.draft import validate_draft

SCHEMA: dict[str, Any] = {
    "version": "0.1.0",
    "fields": [
        {
            "name": "Send-Alert",
            "location": "label",
            "required": True,
            "constraints": {"exact_value": "true"},
        },
        {
            "name": "Appchi-$operator",
            "location": "label",
            "required": True,
            "constraints": {"starts_with": "Appchi - "},
        },
        {
            "name": "component",
            "location": "label",
            "required": True,
            "constraints": {"min_length": 2, "max_length": 10},
        },
        {
            "name": "severity",
            "location": "label",
            "required": False,
            "constraints": {"allowed_values": ["critical", "high", "warning"]},
        },
        {
            "name": "message",
            "location": "annotation",
            "required": True,
            "constraints": {"min_length": 2, "max_length": 800},
        },
    ],
}
OPERATORS = ["Appchi - payments", "Appchi - platform"]
GOOD_LABELS = {
    "Send-Alert": "true",
    "Appchi - payments": "true",
    "component": "api",
    "severity": "high",
}
GOOD_ANNOTATIONS = {"message": "CPU above 90% for 10m on api"}


def problems_by_field(labels: dict[str, Any], annotations: dict[str, Any]) -> dict[str, str]:
    found = validate_draft(labels, annotations, SCHEMA, OPERATORS, shown=OPERATORS)
    return {p["field"]: p["problem"] for p in found}


def test_valid_draft_has_no_problems() -> None:
    assert validate_draft(GOOD_LABELS, GOOD_ANNOTATIONS, SCHEMA, OPERATORS, shown=[]) == []


def test_reports_every_problem() -> None:
    labels = {"Send-Alert": "yes", "Appchi - payments": "true", "component": "a", "severity": "low"}
    found = problems_by_field(labels, {})
    assert set(found) == {"Send-Alert", "component", "severity", "message"}
    assert "true" in found["Send-Alert"]
    assert "at least 2" in found["component"]
    assert "critical, high, warning" in found["severity"]
    assert "required" in found["message"]
    too_long = problems_by_field({**GOOD_LABELS, "component": "x" * 11}, GOOD_ANNOTATIONS)
    assert "at most 10" in too_long["component"]


def test_blank_required_value_is_missing() -> None:
    found = problems_by_field({**GOOD_LABELS, "component": "   "}, GOOD_ANNOTATIONS)
    assert "required" in found["component"]


def test_operator_label_must_be_single_real_and_true() -> None:
    no_operator = {k: v for k, v in GOOD_LABELS.items() if k != "Appchi - payments"}
    assert "required" in problems_by_field(no_operator, GOOD_ANNOTATIONS)["Appchi-$operator"]
    invented = {**no_operator, "Appchi - nobody": "true"}
    assert "Appchi - payments" in problems_by_field(invented, GOOD_ANNOTATIONS)["Appchi-$operator"]
    two = {**GOOD_LABELS, "Appchi - platform": "true"}
    assert "only one" in problems_by_field(two, GOOD_ANNOTATIONS)["Appchi-$operator"]
    not_true = {**no_operator, "Appchi - payments": "yes"}
    assert "true" in problems_by_field(not_true, GOOD_ANNOTATIONS)["Appchi-$operator"]


def test_non_string_values_are_problems() -> None:
    found = problems_by_field({**GOOD_LABELS, "component": 5}, GOOD_ANNOTATIONS)
    assert "text" in found["component"]


def test_label_in_the_wrong_place_is_reported() -> None:
    found = problems_by_field(GOOD_LABELS, {**GOOD_ANNOTATIONS, "component": "api"})
    assert "label" in found["component"]


def test_an_unknown_operator_names_only_the_shown_operators() -> None:
    labels = {**GOOD_LABELS, "Appchi - nope": "true"}
    del labels["Appchi - payments"]
    problems = validate_draft(
        labels, GOOD_ANNOTATIONS, SCHEMA, OPERATORS, shown=["Appchi - payments"]
    )
    problem = next(p["problem"] for p in problems if p["field"] == "Appchi-$operator")
    assert "Appchi - payments" in problem
    # Other tenants' operators are never named.
    assert "Appchi - platform" not in problem


def test_with_no_operator_to_show_it_says_to_ask() -> None:
    labels = {**GOOD_LABELS, "Appchi - nope": "true"}
    del labels["Appchi - payments"]
    problems = validate_draft(labels, GOOD_ANNOTATIONS, SCHEMA, OPERATORS, shown=[])
    problem = next(p["problem"] for p in problems if p["field"] == "Appchi-$operator")
    assert "Appchi - platform" not in problem and "Appchi - payments" not in problem
    assert "ask" in problem.lower()


def test_an_unknown_operator_with_nothing_shown_names_no_operator() -> None:
    labels = {**GOOD_LABELS, "Appchi - nope": "true"}
    del labels["Appchi - payments"]
    problems = validate_draft(labels, GOOD_ANNOTATIONS, SCHEMA, OPERATORS, shown=[])
    problem = next(p["problem"] for p in problems if p["field"] == "Appchi-$operator")
    assert not any(operator in problem for operator in OPERATORS)


def test_shown_has_no_default() -> None:
    # A caller that forgets it must fail, not echo every operator there is.
    with pytest.raises(TypeError):
        validate_draft(GOOD_LABELS, GOOD_ANNOTATIONS, SCHEMA, OPERATORS)  # type: ignore[call-arg]


def test_validation_still_uses_the_full_list() -> None:
    # A team's first migration: its operator is on no visible rule yet.
    labels = {**GOOD_LABELS}
    del labels["Appchi - payments"]
    labels["Appchi - platform"] = "true"
    assert validate_draft(labels, GOOD_ANNOTATIONS, SCHEMA, OPERATORS, shown=[]) == []
