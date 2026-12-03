"""What the local Grafana is seeded with: data only, no HTTP.

The folders, policies and rules come from `sample/mock_teams.json`, the Icecream mock's invented
teams. Every rule is a Grafana provisioning body ready to send. The two shape builders, `v1_rule`
and `v2_rule`, are the only place that decides what a rule looks like.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

DATA_SOURCE_UID = "local-prom"
DATA_SOURCE: dict[str, Any] = {
    "uid": DATA_SOURCE_UID,
    "name": DATA_SOURCE_UID,
    "type": "prometheus",
    "url": "http://prometheus:9090",
    "access": "proxy",
    "isDefault": True,
}
RULE_GROUP = "local"
OPERATOR_PREFIX = "Appchi - "
# Grafana's built-in contact point: the policy tree's root receiver.
ROOT_RECEIVER = "grafana-default-email"
# The rule fields that are annotations in the V2 standard; every other mock field is a label.
ANNOTATION_KEYS = ("message", "impact", "Runbook_url")

SAMPLE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "sample" / "mock_teams.json").read_text()
)
FOLDERS: dict[str, str] = SAMPLE["folders"]
# Each is a contact point and a policy route, and the label that sends an alert to it.
POLICIES: list[str] = SAMPLE["policies"]


def contact_point_uid(policy: str) -> str:
    return "appchi-" + policy.removeprefix(OPERATOR_PREFIX).lower().replace(" ", "-")


def prometheus_query(expr: str, threshold: float) -> list[dict[str, Any]]:
    """A PromQL query on the local data source, reduced to its last value and compared."""
    return [
        {
            "refId": "A",
            "datasourceUid": DATA_SOURCE_UID,
            "relativeTimeRange": {"from": 600, "to": 0},
            "model": {"refId": "A", "expr": expr, "instant": True},
        },
        {
            "refId": "B",
            "datasourceUid": "__expr__",
            "relativeTimeRange": {"from": 0, "to": 0},
            "model": {"refId": "B", "type": "reduce", "expression": "A", "reducer": "last"},
        },
        {
            "refId": "C",
            "datasourceUid": "__expr__",
            "relativeTimeRange": {"from": 0, "to": 0},
            "model": {
                "refId": "C",
                "type": "threshold",
                "expression": "B",
                "conditions": [{"evaluator": {"type": "gt", "params": [threshold]}}],
            },
        },
    ]


def _rule(
    rule: dict[str, Any], labels: dict[str, str], annotations: dict[str, str]
) -> dict[str, Any]:
    return {
        "uid": rule["uid"],
        "title": rule["title"],
        "folderUID": rule["folder"],
        "ruleGroup": RULE_GROUP,
        "condition": "C",
        # Always 0, so nothing fires locally.
        "data": prometheus_query("vector(0)", 1),
        # The seeded series do not exist, so a rule with no data stays Normal.
        "noDataState": "OK",
        "execErrState": "OK",
        "for": "5m",
        "labels": labels,
        "annotations": annotations,
    }


def _split(obs: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """The mock's fields of one rule as (labels, annotations)."""
    labels = {key: value for key, value in obs.items() if key not in ANNOTATION_KEYS}
    annotations = {key: obs[key] for key in ANNOTATION_KEYS if key in obs}
    return labels, annotations


def v1_rule(rule: dict[str, Any]) -> dict[str, Any]:
    """A v1 rule. PLACEHOLDER shape, not a confirmed v1 format.

    The mock's fields as they are (`object` stays `object`), guessed to fit the admin tool's
    V1_FIELDS; swap it for the real v1 example here, in this one function. It has no `Send-Alert`,
    so it never reaches Appchi v2.
    """
    # shortcut: the v1 shape is a guess, ICE-2 must give the real v1 rule format.
    return _rule(rule, *_split(rule["obs"]))


def v2_rule(rule: dict[str, Any]) -> dict[str, Any]:
    """A rule written to the V2 standard: `Send-Alert`, and its operator as a label set to true."""
    labels, annotations = _split(rule["obs"])
    # The mock keeps the operator as a field; Grafana routes on a label named after it.
    operator = labels.pop("operator")
    return _rule(rule, {"Send-Alert": "true", operator: "true", **labels}, annotations)


def all_rules() -> Iterator[dict[str, Any]]:
    """Every rule of every team once, in the mock's order; the first team to list a UID owns it."""
    seen: set[str] = set()
    for team in SAMPLE["teams"]:
        for rule in team["rules"].values():
            if rule["uid"] not in seen:
                seen.add(rule["uid"])
                # shortcut: V2 is the mock's `schema`, which is the `Appchi - ...` label it
                # carries; ICE-2 must confirm how live Grafana shows V2 routing.
                yield (v2_rule if rule["schema"] == "v2" else v1_rule)(rule)
