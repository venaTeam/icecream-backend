"""What an action sends to Grafana, and the checks on the values it takes (MG-6).

`build_cloned_rule` and `build_skeleton_rule` moved here from the legacy routes, unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from icecream.errors import ApiError
from icecream.standard import (
    OPERATOR_FIELD,
    StandardSchema,
    invalid_values,
    js_trim,
    standard_fields,
)

SEND_ALERT = "Send-Alert"
INVALID_VALUES = "Some values do not meet the standard."


def build_cloned_rule(
    original: dict[str, Any],
    labels: dict[str, str],
    annotations: dict[str, str],
    folder_uid: str | None,
) -> dict[str, Any]:
    new_title = f"{original.get('title') or 'Alert rule'}-v2"
    # Labels come only from the form (the standard fields); annotations are merged
    # so an existing message or summary is kept unless overridden.
    merged_annotations = {**(original.get("annotations") or {}), **annotations}
    # Without its identifiers Grafana treats the rule as new.
    rule = {
        key: value
        for key, value in original.items()
        if key not in ("uid", "id", "updated", "updatedBy", "provenance")
    }
    if folder_uid:
        rule["folderUID"] = folder_uid
    return {**rule, "title": new_title, "labels": labels, "annotations": merged_annotations}


def build_skeleton_rule(
    folder_uid: str, title: str, labels: dict[str, str], annotations: dict[str, str]
) -> dict[str, Any]:
    return {
        "title": title,
        "folderUID": folder_uid,
        "ruleGroup": "default",
        "condition": "A",
        "data": [
            {
                "refId": "A",
                "queryType": "",
                "relativeTimeRange": {"from": 300, "to": 0},
                "datasourceUid": "__expr__",
                "model": {"type": "math", "expression": "vector(0) == 1", "refId": "A"},
            }
        ],
        "noDataState": "NoData",
        "execErrState": "Alerting",
        "for": "0",
        "labels": labels,
        "annotations": annotations,
    }


def build_labels(
    schema: StandardSchema, values: Mapping[str, str], policy: str
) -> tuple[dict[str, str], dict[str, str]]:
    """The labels and annotations of a rule from the form's values and its notification policy.

    A port of the frontend's `buildRulePayload` (src/utils/ruleHelpers.ts): only the standard's
    fields are carried, label fields to labels and the others to annotations; an empty value is
    dropped; the policy becomes a label of value "true", where the frontend reads it from the
    operator field; and `Send-Alert` is always "true".
    """
    labels: dict[str, str] = {}
    annotations: dict[str, str] = {}
    for field in schema["fields"]:
        name = field["name"]
        value = values.get(name)
        if not value or name == OPERATOR_FIELD:
            continue
        (labels if field["location"] == "label" else annotations)[name] = value
    if policy.strip():
        labels[policy] = "true"
    labels[SEND_ALERT] = "true"
    return labels, annotations


def _lengths_only(schema: StandardSchema) -> StandardSchema:
    """The standard with only its length limits: what a v1 rule can be held to."""
    keep = ("min_length", "max_length")
    return {
        **schema,
        "fields": [
            {
                **field,
                "constraints": {
                    key: limit
                    for key, limit in (field.get("constraints") or {}).items()
                    if key in keep
                },
            }
            for field in schema["fields"]
        ],
    }


def check_values(schema: StandardSchema, values: Mapping[str, str], *, v2: bool = True) -> None:
    """Refuse values the standard refuses: 400 `missing_fields`, then 400 `invalid_values`.

    A v2 form must fill every required field and keep every constraint. A v1 edit (`v2=False`)
    is held to the length limits only: a v1 rule need not meet the standard, and its own
    severity or environment may not be in the standard's lists (ED-3). The caller checks a v1
    rule's message.
    """
    if v2:
        # `Send-Alert` is set by `build_labels` and the operator is the policy: the form has neither.
        missing = [
            field
            for field in standard_fields(schema)
            if field.required
            and field.name not in (SEND_ALERT, OPERATOR_FIELD)
            and not js_trim(values.get(field.name) or "")
        ]
        if missing:
            # The form's order: `site`, then the fields with a default, then the rest.
            missing.sort(key=lambda field: (field.name != "site", field.default is None))
            names = ", ".join(field.name for field in missing)
            raise ApiError(400, "missing_fields", f"Fill in the required fields: {names}.")
    invalid = invalid_values(schema if v2 else _lengths_only(schema), values)
    if invalid:
        raise ApiError(400, "invalid_values", INVALID_VALUES, invalid)
