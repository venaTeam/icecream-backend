"""validate_draft: check a complete V2 draft (labels and annotations) against the standard.

A pre-check the assistant runs before proposing a migration, so the card it shows can be
created as it is. It applies every constraint of the live schema; the compliance engine
stays the final word on the rule once it exists.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from icecream.standard import OPERATOR_FIELD, OPERATOR_LABEL_PREFIX, StandardSchema

ARTICLE = {"label": "a label", "annotation": "an annotation"}


def validate_draft(
    labels: Mapping[str, Any],
    annotations: Mapping[str, Any],
    schema: StandardSchema,
    operators: list[str],
    *,
    shown: list[str],
) -> list[dict[str, str]]:
    """Every problem as {field, location, problem}; an empty list means the draft is valid.

    `operators` is every operator that exists and decides validity; `shown` is the operators
    the person can see, and the only ones a problem may name. It has no default: a caller that
    forgot it would otherwise echo every team's and vendor's operator names.
    """
    problems: list[dict[str, str]] = []

    def add(field: str, location: str, problem: str) -> None:
        problems.append({"field": field, "location": location, "problem": problem})

    for field in schema.get("fields", []):
        name = str(field.get("name"))
        location = str(field.get("location"))
        required = bool(field.get("required"))
        constraints = field.get("constraints") or {}
        if name == OPERATOR_FIELD:
            problem = _operator_problem(labels, operators, required, shown)
            if problem:
                add(name, location, problem)
            continue
        own, other = (labels, annotations) if location == "label" else (annotations, labels)
        if name in other:
            add(
                name,
                location,
                f"{name} must be {ARTICLE.get(location, location)}, not in the other map",
            )
        value = own.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            if required:
                add(name, location, f"{name} is required")
            continue
        if not isinstance(value, str):
            add(name, location, f"{name} must be text")
            continue
        problem = _constraint_problem(name, value, constraints)
        if problem:
            add(name, location, problem)
    return problems


def _constraint_problem(name: str, value: str, constraints: Mapping[str, Any]) -> str | None:
    exact = constraints.get("exact_value")
    if exact is not None and value != str(exact):
        return f"{name} must be exactly '{exact}'"
    allowed = constraints.get("allowed_values")
    if allowed and value not in allowed:
        return f"{name} must be one of: {', '.join(str(v) for v in allowed)}"
    minimum = constraints.get("min_length")
    if minimum is not None and len(value) < int(minimum):
        return f"{name} must be at least {minimum} characters"
    maximum = constraints.get("max_length")
    if maximum is not None and len(value) > int(maximum):
        return f"{name} must be at most {maximum} characters"
    prefix = constraints.get("starts_with")
    if prefix and not value.startswith(str(prefix)):
        return f"{name} must start with '{prefix}'"
    return None


def _operator_problem(
    labels: Mapping[str, Any], operators: list[str], required: bool, shown: list[str]
) -> str | None:
    keys = [key for key in labels if key.startswith(OPERATOR_LABEL_PREFIX)]
    if not keys:
        return (
            f"{OPERATOR_FIELD} is required: add one label named after an operator"
            if required
            else None
        )
    if len(keys) > 1:
        return f"only one '{OPERATOR_LABEL_PREFIX}' label is allowed, found {len(keys)}"
    key = keys[0]
    if key not in operators:
        # Name only operators the user can already see: the full list holds every
        # team's and vendor's name.
        if shown:
            return (
                f"'{key}' is not an existing operator; operators on your rules: {', '.join(shown)}"
            )
        return (
            f"'{key}' is not an existing operator; ask the user which operator "
            "(notification policy) their team uses"
        )
    if labels[key] != "true":
        return f"the label '{key}' must have the value 'true'"
    return None
