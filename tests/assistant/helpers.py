"""Shared fixtures for the evidence tests: the V2 fields that matter, and preview results."""

from __future__ import annotations

from typing import Any


def _field(name: str, *, allowed: list[str] | None = None, location: str = "label") -> dict:
    constraints: dict[str, Any] = {"min_length": 2, "max_length": 200}
    if allowed is not None:
        constraints = {"allowed_values": allowed}
    return {
        "name": name,
        "location": location,
        "required": name in {"site", "application", "component"},
        "explanation": "",
        "constraints": constraints,
        "default_value": None,
    }


SCHEMA: dict[str, Any] = {
    "version": "test",
    "fields": [
        _field("component"),
        _field("application"),
        _field("site"),
        _field("network"),
        _field(
            "environment",
            allowed=["production", "integration", "load", "development", "test"],
        ),
        _field("severity", allowed=["critical", "high", "medium", "low"]),
        _field("message", location="annotation"),
    ],
}


# With the Addendum 7 fields too (copies: SCHEMA itself is left as it is).
SCHEMA_A7: dict[str, Any] = {
    "version": "test",
    "fields": [
        *(dict(f) for f in SCHEMA["fields"] if f["name"] not in {"severity", "message"}),
        _field("severity", allowed=["critical", "high", "warning"]),
        {
            **_field("message", location="annotation"),
            "constraints": {"min_length": 2, "max_length": 800},
        },
        {**_field("node_name"), "required": False},
        _field("Runbook_url", location="annotation"),
    ],
}


def _frame(labels: dict[str, str] | None) -> dict[str, Any]:
    value: dict[str, Any] = {"name": "Value", "type": "number"}
    if labels is not None:
        value["labels"] = labels
    return {
        "schema": {"fields": [{"name": "Time", "type": "time"}, value]},
        "data": {"values": [[1, 2], [0.5, 0.7]]},
    }


def eval_result(
    *,
    condition: str,
    series: list[dict[str, str] | None],
    other: dict[str, list[dict[str, str] | None]] | None = None,
) -> dict[str, Any]:
    """A POST /api/v1/eval response: one frame per series, per refId."""
    results: dict[str, Any] = {condition: {"frames": [_frame(s) for s in series]}}
    for ref, frames in (other or {}).items():
        results[ref] = {"frames": [_frame(s) for s in frames]}
    return {"results": results}
