"""What an action refuses, and how it says so: 400 `missing_fields` and `invalid_values` (MG-6).

An action raises `ApiError`; the one handler of `register_error_handlers` turns it into the
error body `{"error", "message", "fields"?}`.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.actions.edit import _edit_v1
from icecream.actions.payloads import check_values
from icecream.contract.models import EditIn
from icecream.errors import ApiError, register_error_handlers
from tests.test_standard_fields import REAL_SCHEMA


def _field(name: str, **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "location": "label",
        "required": False,
        "explanation": "",
        "constraints": {},
        "default_value": None,
        **extra,
    }


# Two required fields that have no default, and the two the form never asks for.
TWO_REQUIRED: dict[str, Any] = {
    "version": "1",
    "fields": [
        _field("Send-Alert", required=True, constraints={"exact_value": "true"}),
        _field("Appchi-$operator", required=True, constraints={"starts_with": "Appchi - "}),
        _field("component", required=True, constraints={"min_length": 2}),
        _field("severity", required=True, constraints={"allowed_values": ["high", "warning"]}),
    ],
}


def refusal(schema: dict[str, Any], values: dict[str, str], **options: bool) -> ApiError:
    with pytest.raises(ApiError) as caught:
        check_values(schema, values, **options)
    return caught.value


def test_missing_fields_message() -> None:
    error = refusal(TWO_REQUIRED, {})
    assert (error.status, error.error, error.fields) == (400, "missing_fields", None)
    assert error.message == "Fill in the required fields: component, severity."


def test_missing_fields_are_listed_in_the_forms_order() -> None:
    # The form shows `site` first, then the fields with a default, then the rest (MG-6).
    error = refusal(REAL_SCHEMA, {})
    assert error.message == "Fill in the required fields: site, component, application, message."


def test_a_blank_value_is_missing_and_the_forced_fields_never_are() -> None:
    error = refusal(TWO_REQUIRED, {"component": " \t ", "severity": "high"})
    assert error.message == "Fill in the required fields: component."
    # Send-Alert and the operator come from the code and the policy, not from the values.
    assert "Send-Alert" not in refusal(TWO_REQUIRED, {}).message
    assert "Appchi" not in refusal(TWO_REQUIRED, {}).message


def test_invalid_values_name_each_field() -> None:
    error = refusal(TWO_REQUIRED, {"component": "c", "severity": "bogus"})
    assert (error.status, error.error) == (400, "invalid_values")
    assert error.fields == {
        "component": "Shorter than 2 characters",
        "severity": "“bogus” is not an allowed value",
    }


def test_missing_comes_before_invalid() -> None:
    assert refusal(TWO_REQUIRED, {"severity": "bogus"}).error == "missing_fields"


def test_valid_values_pass() -> None:
    check_values(TWO_REQUIRED, {"component": "api", "severity": "high"})
    # Fields the standard does not name are not this function's business.
    check_values(TWO_REQUIRED, {"component": "api", "severity": "high", "x": "y"})


def test_a_v1_edit_skips_required_fields_and_allowed_values() -> None:
    # A v1 rule is not on the standard: its missing fields and its own severity are fine (ED-3).
    check_values(TWO_REQUIRED, {}, v2=False)
    check_values(TWO_REQUIRED, {"severity": "error"}, v2=False)
    # The same values fail a v2 form.
    assert refusal(TWO_REQUIRED, {"component": "api", "severity": "error"}).fields == {
        "severity": "“error” is not an allowed value"
    }


def test_a_v1_edit_still_checks_lengths() -> None:
    error = refusal(TWO_REQUIRED, {"component": "c", "severity": "error"}, v2=False)
    assert (error.error, error.fields) == (
        "invalid_values",
        {"component": "Shorter than 2 characters"},
    )
    too_long = refusal(REAL_SCHEMA, {"message": "m" * 801}, v2=False)
    assert too_long.fields == {"message": "Longer than 800 characters"}


def test_error_body() -> None:
    app = FastAPI()
    register_error_handlers(app)

    @app.post("/check")
    def check(values: dict[str, str]) -> None:
        check_values(TWO_REQUIRED, values)

    client = TestClient(app)
    missing = client.post("/check", json={})
    assert (missing.status_code, missing.json()) == (
        400,
        {"error": "missing_fields", "message": "Fill in the required fields: component, severity."},
    )
    invalid = client.post("/check", json={"component": "c", "severity": "high"})
    assert (invalid.status_code, invalid.json()) == (
        400,
        {
            "error": "invalid_values",
            "message": "Some values do not meet the standard.",
            "fields": {"component": "Shorter than 2 characters"},
        },
    )


def test_a_v1_edit_that_would_send_to_v2_is_refused() -> None:
    """Defensive: the six fields can't make a v1 rule v2, but the result is what is checked, not
    the policy the form sent (which a v1 edit ignores)."""
    body = EditIn(team="t", values={}, policy="ops", updated="u")
    old = ({}, {"message": "m"})

    # Nothing about the rule or the policy sent: a v1 edit with a policy, and a plain v1 rule.
    assert _edit_v1(REAL_SCHEMA, body, old, {}, {"message": "m"}) == {}
    with pytest.raises(ApiError) as caught:
        _edit_v1(REAL_SCHEMA, body, old, {"Appchi - ops": "true"}, {"message": "m"})
    assert (caught.value.status, caught.value.error) == (400, "would_be_v2")
