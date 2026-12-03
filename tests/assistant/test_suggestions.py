"""Structured change suggestions: only the standard's labels and annotations."""

from __future__ import annotations

from icecream.assistant.suggestions import Suggestion, validate_suggestions
from tests.conftest import SCHEMA


def test_accepts_valid_items() -> None:
    items = [
        {
            "field": "component",
            "location": "label",
            "current": None,
            "proposed": "checkout-api",
            "reason": "The component is required.",
        },
        {
            "field": "message",
            "location": "annotation",
            "current": "CPU is high",
            "proposed": "CPU above 90% for 10m on {{ $labels.instance }}",
            "reason": "Say what and where.",
        },
    ]
    accepted, rejected = validate_suggestions(items, SCHEMA)
    assert rejected == []
    assert accepted == [
        Suggestion("component", "label", None, "checkout-api", "The component is required."),
        Suggestion(
            "message",
            "annotation",
            "CPU is high",
            "CPU above 90% for 10m on {{ $labels.instance }}",
            "Say what and where.",
        ),
    ]


def test_rejects_unknown_wrong_location_and_missing() -> None:
    items = [
        {"field": "team", "location": "label", "proposed": "x", "reason": "r"},
        {"field": "message", "location": "label", "proposed": "x", "reason": "r"},
        {"field": "component", "location": "label", "proposed": "", "reason": "r"},
        "not an object",
    ]
    accepted, rejected = validate_suggestions(items, SCHEMA)
    assert accepted == []
    assert rejected == [
        {"index": 0, "reason": "Unknown field: team"},
        {"index": 1, "reason": "message is an annotation, not a label"},
        {"index": 2, "reason": "proposed and reason are required"},
        {"index": 3, "reason": "proposed and reason are required"},
    ]


def test_not_a_list() -> None:
    accepted, rejected = validate_suggestions({"field": "x"}, SCHEMA)
    assert accepted == []
    assert rejected == [{"index": -1, "reason": "items must be a list"}]


def test_rejects_non_string_field_and_location() -> None:
    items = [
        {"field": ["severity"], "location": "label", "proposed": "x", "reason": "r"},
        {"field": {"a": 1}, "location": "label", "proposed": "x", "reason": "r"},
        {"field": "component", "location": ["label"], "proposed": "x", "reason": "r"},
    ]
    accepted, rejected = validate_suggestions(items, SCHEMA)
    assert accepted == []
    assert [entry["index"] for entry in rejected] == [0, 1, 2]
