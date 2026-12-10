"""Shared test parts: the evidence schemas, preview results, a card schema and a fake backend."""

from __future__ import annotations

from typing import Any

from icecream.assistant.backend import ToolError
from icecream.assistant.evidence.extract import Evidence, LabelStats, QueryEvidence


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


# The evidence fields plus what a migration card needs: Send-Alert and the operator. Its
# message is required, so a card that loses the V1 message is refused (A3).
CARD_SCHEMA: dict[str, Any] = {
    "version": "test",
    "fields": [
        {
            "name": "Send-Alert",
            "location": "label",
            "required": True,
            "explanation": "",
            "constraints": {"exact_value": "true"},
            "default_value": "true",
        },
        {
            "name": "Appchi-$operator",
            "location": "label",
            "required": True,
            "explanation": "",
            "constraints": {"starts_with": "Appchi - "},
            "default_value": None,
        },
        *({**f, "required": True} if f["name"] == "message" else dict(f) for f in SCHEMA["fields"]),
    ],
}

TARGET: dict[str, Any] = {
    "rule_uid": "o1",
    "rule_title": "Broker down",
    "folder_uid": "f1",
    "rule_url": "http://grafana.test/alerting/grafana/o1/view",
    "updated": "2026-01-01T00:00:00Z",
    "migrated": False,
    "is_v2": False,
    "original_annotations": {},
    "existing_v2": None,
}

DRY_RUN: dict[str, Any] = {
    "window": {"from": "2026-11-24T00:00:00Z", "to": "2026-12-01T00:00:00Z"},
    "interval_seconds": 60,
    "verdict": "missed",
    "matched": 1,
    "missed": 1,
    "extra": 0,
    "ignored_short": 0,
    "v1": {
        "incidents": 2,
        "timeline": [
            {"start": "2026-11-25T00:00:00Z", "end": "2026-11-25T00:05:00Z", "matched": True},
            {"start": "2026-11-26T00:00:00Z", "end": "2026-11-26T00:05:00Z", "matched": False},
        ],
    },
    "v2": {
        "incidents": 1,
        "timeline": [
            {"start": "2026-11-25T00:01:00Z", "end": "2026-11-25T00:04:00Z", "matched": True}
        ],
    },
}


class FakeBackend:
    """An `AssistantBackend` that records its calls. `labels` are the V1 rule's own labels (its
    evidence), `annotations` its annotations (what migrate keeps). `operators()` holds another
    team's operator, which no tool may ever show."""

    def __init__(
        self,
        result: dict[str, Any] | None = None,
        error: ToolError | None = None,
        *,
        labels: dict[str, str] | None = None,
        annotations: dict[str, str] | None = None,
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self.result = result if result is not None else {"ok": True}
        self.error = error
        self.target = {**TARGET, "original_annotations": dict(annotations or {})}
        self.v1_labels = {k: (k, v) for k, v in (labels or {"component": "cpu"}).items()}
        self.dry_run_error: ToolError | None = None
        self.team_ops: dict[str, list[str]] = {"t1": ["Appchi - ops"]}
        # The operator migrate gives the copy of the rule, when not the team's own (a linked
        # team's); and the rule it was asked for.
        self.copy_operator: str | None = None
        self.copy_rule_url: str | None = None

    async def check_rule(self, rule_url: str) -> dict[str, Any]:
        return self._answer("check_rule", rule_url)

    async def rule_definition(self, rule_url: str, team: str | None) -> dict[str, Any]:
        """The weekly review names the team it was read for (None: no team, no review)."""
        answer = self._answer("rule_definition", rule_url)
        return {**answer, "weekly_review": {"team": team} if team else None}

    async def team_progress(self, team_id: str) -> dict[str, Any]:
        self.calls.append(("team_progress", team_id))
        return {
            "migrated_this_week": 4,
            "done_by": "2026-12-21",
            "v1_left": 12,
            "recent_weeks": [{"week_end": "2026-11-30", "rules_migrated": 4}],
            "steps": [{"kind": "delete_lane", "count": 1}],
        }

    async def team_rules(self, team_id: str, state: str | None) -> dict[str, Any]:
        self.calls.append(("team_rules", team_id, state))
        return {"counts": {"delete_first": 1}, "rules": [], "not_listed": 0, "hidden": 0}

    async def rule_alerts(self, rule_url: str, team_id: str) -> dict[str, Any]:
        self.calls.append(("rule_alerts", rule_url, team_id))
        return {"week_end": "2026-11-30", "alerts": 0, "events": 0, "shown": []}

    async def folder_scan(self, folder_url: str) -> dict[str, Any]:
        return self._answer("folder_scan", folder_url)

    async def team_operators(self, team_id: str, rule_url: str | None = None) -> list[str]:
        """Team t1 has the admins' mapping to "Appchi - ops"; any other team has none. With a
        rule: only the operator of its copy."""
        self.calls.append(("team_operators", team_id))
        operators = list(self.team_ops.get(team_id, []))
        if rule_url is None:
            return operators
        self.copy_rule_url = rule_url
        return [self.copy_operator] if self.copy_operator else operators[:1]

    async def known_values(self, team_id: str) -> dict[str, list[dict[str, Any]]]:
        self.calls.append(("known_values", team_id))
        return {"site": [{"value": "kafka-eu", "count": 3}]}

    async def evidence(self, rule_url: str) -> Evidence:
        self.calls.append(("evidence", rule_url))
        return Evidence(
            rule_uid="o1",
            v1_labels=dict(self.v1_labels),
            query=QueryEvidence(
                series_count=2,
                labels={"dc": LabelStats(present_on=2, values=["kafka-eu", "kafka-us"])},
                query_only={},
            ),
            query_unavailable=None,
            texts={"title": "[EU] Broker down"},
            label_refs=[],
        )

    async def dry_run(
        self, rule_url: str, *, threshold: float | None, for_: str | None
    ) -> dict[str, Any]:
        self.calls.append(("dry_run", f"{rule_url}|{threshold}|{for_}"))
        if self.dry_run_error is not None:
            raise self.dry_run_error
        change = None
        if threshold is not None or for_ is not None:
            change = {
                "threshold": None
                if threshold is None
                else {"from": 80.0, "to": threshold, "comparison": "gt"},
                "for": None if for_ is None else {"from": "5m", "to": for_},
            }
        return {"condition": change, "dry_run": dict(DRY_RUN)}

    async def migration_target(self, rule_url: str) -> dict[str, Any]:
        self.calls.append(("migration_target", rule_url))
        if self.error is not None:
            raise self.error
        return dict(self.target)

    def _answer(self, name: str, rule_url: str) -> dict[str, Any]:
        self.calls.append((name, rule_url))
        if self.error is not None:
            raise self.error
        return self.result
