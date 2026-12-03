"""The payload builders the actions share: the legacy two, and the form's labels (MG-6)."""

from __future__ import annotations

from typing import Any

import pytest

from icecream.actions.payloads import build_cloned_rule, build_labels, build_skeleton_rule
from tests.fixtures.frontend_rule_helpers import CASES, SCHEMA
from tests.test_standard_fields import REAL_SCHEMA


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_build_labels_equals_frontend(case: dict[str, Any]) -> None:
    values = case["values"]
    # The frontend takes the operator as a field; the backend takes it as the policy.
    policy = values.get("Appchi-$operator", "")
    assert build_labels(SCHEMA, values, policy) == (case["labels"], case["annotations"])


def test_the_policy_is_a_label_and_the_operator_field_is_not() -> None:
    labels, annotations = build_labels(
        REAL_SCHEMA,
        {"component": "api", "application": "shop", "message": "down", "unknown": "x"},
        "Appchi - Znif",
    )
    assert labels == {
        "component": "api",
        "application": "shop",
        "Appchi - Znif": "true",
        "Send-Alert": "true",
    }
    # A key the standard does not name is not carried.
    assert annotations == {"message": "down"}


def test_a_value_is_kept_as_typed() -> None:
    message = '{{ $labels.instance }} says "x"  '
    _, annotations = build_labels(REAL_SCHEMA, {"message": message}, "Appchi - Znif")
    assert annotations == {"message": message}


def test_the_legacy_builders_moved_unchanged() -> None:
    original = {
        "uid": "o1",
        "id": 7,
        "updated": "t",
        "provenance": "api",
        "title": "CPU High",
        "folderUID": "f1",
        "annotations": {"message": "old", "runbook": "r"},
    }
    cloned = build_cloned_rule(original, {"site": "il01"}, {"message": "new"}, "f2")
    assert cloned == {
        "title": "CPU High-v2",
        "folderUID": "f2",
        "labels": {"site": "il01"},
        "annotations": {"message": "new", "runbook": "r"},
    }
    skeleton = build_skeleton_rule("f1", "New rule", {"a": "b"}, {"c": "d"})
    assert (skeleton["title"], skeleton["folderUID"], skeleton["ruleGroup"]) == (
        "New rule",
        "f1",
        "default",
    )
    assert (skeleton["labels"], skeleton["annotations"]) == ({"a": "b"}, {"c": "d"})
