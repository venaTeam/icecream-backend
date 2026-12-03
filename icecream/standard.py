"""The alert standard: schema cache, folder classification and clone validation.

Classification mirrors the compliance engine's evaluate_rule and resolve_field_value
(migration-compliance/src/evaluator/engine.py, src/adapter/mapper.py), so the folder
view agrees with the per-rule verdicts of /api/rules/load.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from icecream.compliance.client import ComplianceClient
from icecream.contract.models import StandardField
from icecream.errors import COMPLIANCE_FAILED, ApiError

log = logging.getLogger(__name__)

OPERATOR_FIELD = "Appchi-$operator"
OPERATOR_LABEL_PREFIX = "Appchi - "

# The standard schema as the compliance service returns it.
StandardSchema = Mapping[str, Any]

# What String.prototype.trim() removes.
_JS_WHITESPACE = "\t\n\v\f\r " + "".join(
    map(
        chr,
        (0x00A0, 0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF),
    )
)


def _js_trim(value: str) -> str:
    return value.strip(_JS_WHITESPACE)


class StandardSchemaCache:
    """The standard schema, kept `ttl_seconds`; a refresh that fails keeps the old copy."""

    def __init__(
        self,
        compliance: ComplianceClient,
        *,
        clock: Callable[[], float] = time.time,
        ttl_seconds: float = 600,
    ) -> None:
        self._compliance = compliance
        self._clock = clock
        self._ttl = ttl_seconds
        self._schema: StandardSchema | None = None
        self._fetched_at = 0.0

    async def get(self) -> StandardSchema:
        if self._schema is not None and self._clock() - self._fetched_at < self._ttl:
            return self._schema
        try:
            response = await self._compliance.request("GET", "/standard/schema")
            if not response.is_success:
                log.warning("[standard] schema load failed: HTTP %s", response.status_code)
                raise ApiError(502, "compliance_error", COMPLIANCE_FAILED)
            schema: StandardSchema = response.json()
        except Exception:
            # shortcut: a stale copy is retried on every call while compliance is down,
            # upgrade to a back-off if that load ever matters.
            if self._schema is None:
                raise
            return self._schema
        self._schema, self._fetched_at = schema, self._clock()
        return schema


def _operator_label(labels: Mapping[str, str]) -> str | None:
    return next((key for key in labels if key.startswith(OPERATOR_LABEL_PREFIX)), None)


def _get_case_insensitive(mapping: Mapping[str, str], key: str) -> str | None:
    if key in mapping:
        return mapping[key]
    key_lower = key.lower()
    return next((value for name, value in mapping.items() if name.lower() == key_lower), None)


def resolve_field_value(
    field: Mapping[str, Any], labels: Mapping[str, str], annotations: Mapping[str, str]
) -> str | None:
    name = field["name"]
    if field.get("location") == "label":
        if name == OPERATOR_FIELD:
            return _operator_label(labels)
        if name == "Send-Alert":
            return labels.get("Send-Alert")
        if name == "component":
            # The engine's `get("component") or get("object")`.
            return labels.get("component") or labels.get("object")
        return _get_case_insensitive(labels, name)
    if field.get("location") == "annotation":
        return annotations.get(name)
    return None


def classify_rule_against_schema(
    schema: StandardSchema, labels: Mapping[str, str], annotations: Mapping[str, str]
) -> list[str]:
    """Names of the fields a rule fails; empty means the rule is v2.

    Skips only the notification-policy membership check, which runs in /api/rules/load.
    """
    failed: list[str] = []
    for field in schema["fields"]:
        name = field["name"]
        observed = resolve_field_value(field, labels, annotations)
        # The engine treats only "" and None as missing, without trimming.
        if observed is None or observed == "":
            if field.get("required"):
                failed.append(name)
            continue

        constraints = field.get("constraints") or {}

        exact_value = constraints.get("exact_value")
        if exact_value is not None:
            # Case-insensitive on purpose (the engine is exact): Grafana has returned
            # this label as "TRUE"/"True", and the seeder must still recognise those.
            if observed.lower() != str(exact_value).lower():
                failed.append(name)
            continue

        if name == OPERATOR_FIELD:
            prefix = constraints.get("starts_with")
            # As the engine: the right prefix, and the label itself set to exactly "true".
            if (
                not observed.startswith(OPERATOR_LABEL_PREFIX if prefix is None else prefix)
                or labels.get(observed) != "true"
            ):
                failed.append(name)
            continue

        min_length = constraints.get("min_length")
        if min_length is not None and len(observed) < min_length:
            failed.append(name)
            continue
        max_length = constraints.get("max_length")
        if max_length is not None and len(observed) > max_length:
            failed.append(name)
            continue

        allowed_values = constraints.get("allowed_values")
        if allowed_values is not None and observed not in allowed_values:
            failed.append(name)
    return failed


def validate_clone_payload(
    schema: StandardSchema, labels: Mapping[str, str], annotations: Mapping[str, str]
) -> list[str]:
    """Required fields missing from a clone or create payload, as messages."""
    missing: list[str] = []
    for field in schema["fields"]:
        if not field.get("required"):
            continue
        name = field["name"]
        if name == OPERATOR_FIELD:
            operator_key = _operator_label(labels)
            if operator_key is None:
                missing.append(name)
            elif _js_trim(labels[operator_key]) != "true":
                missing.append(f"{name} (label '{operator_key}' must have the value 'true')")
            continue
        raw = labels.get(name) if field.get("location") == "label" else annotations.get(name)
        if raw is None or _js_trim(raw) == "":
            missing.append(name)
    return missing


# shortcut: routing read from the operator label, ICE-2 must confirm how live Grafana shows V2 routing
def v2_operator(labels: Mapping[str, str]) -> str | None:
    """The `Appchi - ` label that sends the rule to Appchi V2 (ST-1): its value is `true`,
    whatever its case and surrounding whitespace. It does not need the rest of the standard."""
    return next(
        (
            key
            for key, value in labels.items()
            if key.startswith(OPERATOR_LABEL_PREFIX) and _js_trim(value).lower() == "true"
        ),
        None,
    )


def sends_to_v2(labels: Mapping[str, str]) -> bool:
    """Whether the rule sends to Appchi V2 (ST-1)."""
    return v2_operator(labels) is not None


def standard_fields(schema: StandardSchema) -> list[StandardField]:
    """Every field of the schema, in its order, as the contract's `StandardField`."""
    return [_standard_field(field) for field in schema["fields"]]


def _standard_field(field: Mapping[str, Any]) -> StandardField:
    constraints = field.get("constraints") or {}
    return StandardField(
        name=field["name"],
        kind=field["location"],
        required=bool(field.get("required")),
        allowed=constraints.get("allowed_values"),
        max_length=constraints.get("max_length"),
        min_length=constraints.get("min_length"),
        default=_text(field.get("default_value")),
        exact=_text(constraints.get("exact_value")),
        starts_with=constraints.get("starts_with"),
        description=field.get("explanation") or "",
    )


def _text(value: object) -> str | None:
    return None if value is None else str(value)


@dataclass(frozen=True)
class FieldState:
    kind: Literal["carried", "default", "needs", "empty", "optional"]
    reason: str | None = None


def _valid(field: StandardField, value: str) -> bool:
    """The mock's `valid`: every constraint the field has."""
    return not (
        (field.exact is not None and value != field.exact)
        or (field.starts_with is not None and not value.startswith(field.starts_with))
        or (field.allowed is not None and value not in field.allowed)
        or (field.min_length is not None and len(value) < field.min_length)
        or (field.max_length is not None and len(value) > field.max_length)
    )


def _invalid_reason(field: StandardField, value: str) -> str:
    """The mock's `invalidReason`; the texts are shown to people, so they are the mock's."""
    if field.allowed is not None and value not in field.allowed:
        return f"“{value}” is not an allowed value"
    if field.min_length is not None and len(value) < field.min_length:
        return f"Shorter than {field.min_length} characters"
    if field.max_length is not None and len(value) > field.max_length:
        return f"Longer than {field.max_length} characters"
    return "Value does not meet the standard"


def field_state(field: StandardField, value: str | None) -> FieldState:
    """What a field's value is worth against the standard: the mock's `fieldState`.

    A wrong value of a field with a default is `default` (the default replaces it), not `needs`.
    """
    if value is not None and value != "":
        if _valid(field, value):
            return FieldState("carried")
        if field.default is not None:
            return FieldState("default")
        return FieldState("needs", _invalid_reason(field, value))
    if field.required:
        return FieldState("empty")
    return FieldState("default" if field.default is not None else "optional")


def invalid_values(schema: StandardSchema, values: Mapping[str, str]) -> dict[str, str]:
    """Field name to reason, for each non-empty value that breaks the standard (MG-6).

    This is write validation: a field's default does not excuse a wrong value, because a write
    must never store or replace a value the user sent. (`field_state` is for prefilling, where
    a default does replace it.)
    """
    return {
        field.name: _invalid_reason(field, value)
        for field in standard_fields(schema)
        if (value := values.get(field.name)) and not _valid(field, value)
    }
