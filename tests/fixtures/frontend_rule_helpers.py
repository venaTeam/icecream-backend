"""The cases of the frontend's `buildRulePayload`, so the backend port can be held to them.

Copied from `icecream-frontend/src/utils/ruleHelpers.test.ts` (describe "buildRulePayload") at
icecream-frontend commit 5b42079a4f068135aa381addd62a79199102f409; the file was last changed in
2f077cf ("Seed from migration-frontend dev 54fdb54"). Read only: nothing there was changed.

The TypeScript tests assert parts of what the function returns. `labels` and `annotations` here
are the whole objects `buildRulePayload` returned for the same inputs, found by running the
function (esbuild, then node). The last two cases are not in the TypeScript file; they were run the
same way, for the two edges of the function the file leaves out.
"""

from __future__ import annotations

from typing import Any


def _field(name: str, location: str, **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "location": location,
        "required": False,
        "explanation": "",
        "constraints": {},
        "default_value": None,
        **extra,
    }


# The test file's `schema`, in the compliance service's shape.
SCHEMA: dict[str, Any] = {
    "version": "1.0",
    "fields": [
        _field("site", "label", required=True, constraints={"min_length": 3}),
        _field("severity", "label", constraints={"allowed_values": ["warning", "critical"]}),
        _field("summary", "annotation", required=True),
        _field("Appchi-$operator", "label"),
        _field("Send-Alert", "label", default_value="true"),
    ],
}

# name, the `values` the frontend passed, and what it returned.
CASES: list[dict[str, Any]] = [
    {
        "name": "maps label and annotation fields to their buckets",
        "values": {"site": "il01", "severity": "critical", "summary": "down"},
        "labels": {"site": "il01", "severity": "critical", "Send-Alert": "true"},
        "annotations": {"summary": "down"},
    },
    {
        "name": "turns the operator selection into a boolean label key",
        "values": {"site": "il01", "summary": "s", "Appchi-$operator": "Appchi - Znif"},
        "labels": {"site": "il01", "Appchi - Znif": "true", "Send-Alert": "true"},
        "annotations": {"summary": "s"},
    },
    {
        "name": "always forces Send-Alert=true",
        "values": {"site": "il01", "summary": "s"},
        "labels": {"site": "il01", "Send-Alert": "true"},
        "annotations": {"summary": "s"},
    },
    {
        "name": "skips empty values",
        "values": {"site": "il01", "summary": "s", "severity": ""},
        "labels": {"site": "il01", "Send-Alert": "true"},
        "annotations": {"summary": "s"},
    },
    {
        "name": "forces Send-Alert=true over another value",
        "values": {"site": "il01", "summary": "s", "Send-Alert": "false"},
        "labels": {"site": "il01", "Send-Alert": "true"},
        "annotations": {"summary": "s"},
    },
    {
        "name": "leaves out a blank operator",
        "values": {"site": "il01", "summary": "s", "Appchi-$operator": "  "},
        "labels": {"site": "il01", "Send-Alert": "true"},
        "annotations": {"summary": "s"},
    },
]
