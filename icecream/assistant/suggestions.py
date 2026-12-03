"""Structured change suggestions, limited to the standard's labels and annotations.

The page shows each as a card the user can copy (and, once embedded, apply to the form).
Advice on queries, thresholds or the pending period stays in the answer text.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from icecream.standard import StandardSchema

ARTICLES = {"label": "a label", "annotation": "an annotation"}


@dataclass(frozen=True)
class Suggestion:
    field: str
    location: Literal["label", "annotation"]
    current: str | None
    proposed: str
    reason: str
    # Where the value came from, as checked by icecream.assistant.evidence.checks; None for other fields.
    evidence: dict[str, Any] | None = None


def validate_suggestions(
    items: Any, schema: StandardSchema
) -> tuple[list[Suggestion], list[dict[str, Any]]]:
    """Accepted suggestions, and a reason for each rejected item by its index."""
    if not isinstance(items, list):
        return [], [{"index": -1, "reason": "items must be a list"}]
    locations = {
        str(field.get("name")): str(field.get("location")) for field in schema.get("fields", [])
    }
    accepted: list[Suggestion] = []
    rejected: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        reason = _problem(item, locations)
        if reason is not None:
            rejected.append({"index": index, "reason": reason})
            continue
        current = item.get("current")
        accepted.append(
            Suggestion(
                field=item["field"],
                location=item["location"],
                current=current if isinstance(current, str) else None,
                proposed=item["proposed"].strip(),
                reason=item["reason"].strip(),
            )
        )
    return accepted, rejected


def _problem(item: Any, locations: dict[str, str]) -> str | None:
    if not isinstance(item, dict) or not all(
        isinstance(item.get(key), str) and item[key].strip() for key in ("proposed", "reason")
    ):
        return "proposed and reason are required"
    field, given = item.get("field"), item.get("location")
    if not isinstance(field, str) or not isinstance(given, str):
        return "field and location must be strings"
    if field not in locations:
        return f"Unknown field: {field}"
    expected = locations[field]
    if given != expected:
        return (
            f"{field} is {ARTICLES.get(expected, expected)}, not {ARTICLES.get(str(given), given)}"
        )
    return None
