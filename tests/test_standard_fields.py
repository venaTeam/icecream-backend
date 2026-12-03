"""The V2 standard: its fields, v1 or v2 by routing, field states, and the schema cache."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from icecream.compliance.client import ComplianceClient
from icecream.contract.models import StandardField
from icecream.errors import COMPLIANCE_FAILED, ApiError
from icecream.standard import (
    FieldState,
    StandardSchemaCache,
    field_state,
    invalid_values,
    sends_to_v2,
    standard_fields,
    v2_operator,
)
from tests.conftest import COMPLIANCE, GRAFANA, FakeClock

CASES = Path(__file__).resolve().parent.parent / "contract" / "field-cases.json"
SCHEMA_URL = f"{COMPLIANCE}/api/v1/standard/schema"


def _field(
    name: str,
    location: str,
    required: bool,
    explanation: str,
    constraints: dict[str, Any],
    default_value: str | None = None,
) -> dict[str, Any]:
    field: dict[str, Any] = {
        "name": name,
        "location": location,
        "required": required,
        "explanation": explanation,
        "constraints": constraints,
    }
    if default_value is not None:
        field["default_value"] = default_value
    return field


# The twelve fields of migration-compliance's src/standard/schema.json, in its order.
REAL_SCHEMA: dict[str, Any] = {
    "version": "0.1.0",
    "fields": [
        _field(
            "Send-Alert", "label", True,
            "Enables sending alerts from this alert rule. Without it, alerts will not be sent.",
            {"exact_value": "true"}, "true",
        ),
        _field(
            "Appchi-$operator", "label", True,
            "The team's personal notification policy connected to its contact point. The "
            "operator name is selected from Grafana notification policies that start with "
            "'Appchi - '.",
            {"starts_with": "Appchi - "},
        ),
        _field(
            "component", "label", True, "The component this alert monitors.",
            {"min_length": 2, "max_length": 200},
        ),
        _field(
            "application", "label", True,
            "The application name. If omitted, the field will not appear in the alert.",
            {"min_length": 2, "max_length": 50},
        ),
        _field(
            "node_name", "label", False, "Optional node or instance name.",
            {"min_length": 2, "max_length": 200},
        ),
        _field(
            "severity", "label", False, "Alert severity. Defaults to 'high' if not provided.",
            {"allowed_values": ["critical", "high", "warning"]}, "high",
        ),
        _field(
            "network", "label", False,
            "Network identifier. Defaults to 'nesharim' if not provided.",
            {"min_length": 2, "max_length": 200}, "nesharim",
        ),
        _field(
            "site", "label", True,
            "The site this alert belongs to. Free-form text field, no predefined list of values.",
            {"min_length": 2, "max_length": 200},
        ),
        _field(
            "environment", "label", False,
            "Deployment environment. Defaults to 'production' if not provided.",
            {"allowed_values": ["production", "integration", "load", "development", "test"]},
            "production",
        ),
        _field(
            "message", "annotation", True, "The alert message shown in notifications.",
            {"min_length": 2, "max_length": 800},
        ),
        _field(
            "impact", "annotation", False, "Description of the business or operational impact.",
            {"min_length": 2, "max_length": 200},
        ),
        _field(
            "Runbook_url", "annotation", False,
            "Link to the alert runbook or makhteg (מקט'ג).",
            {"min_length": 2, "max_length": 200},
        ),
    ],
}  # fmt: skip
FIELDS = {f.name: f for f in standard_fields(REAL_SCHEMA)}


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        ({"Appchi - checkout": "true"}, True),
        ({"Appchi - checkout": "TRUE "}, True),
        ({"Appchi - checkout": f"{chr(0xA0)}True\n"}, True),  # JS trim takes a no-break space
        ({"Appchi - checkout": "false"}, False),
        ({"Appchi - checkout": ""}, False),
        ({"site": "x"}, False),
        ({"appchi - checkout": "true"}, False),  # the prefix is exact
        ({"Appchi-checkout": "true"}, False),
        ({"Send-Alert": "true", "component": "api"}, False),
        # No `site` label, and the standard's other fields are missing too: still v2 (ST-1).
        ({"Appchi - payments": "true", "team": "ops"}, True),
        ({"Appchi - a": "false", "Appchi - b": "true"}, True),
        ({}, False),
    ],
)
def test_sends_to_v2(labels: dict[str, str], expected: bool) -> None:
    assert sends_to_v2(labels) is expected


def test_v2_operator_is_the_label_that_sends_to_v2() -> None:
    assert v2_operator({"Appchi - a": "false", "Appchi - b": " True "}) == "Appchi - b"
    assert v2_operator({"Appchi - a": "false", "operator": "ops"}) is None


def test_standard_fields_follow_the_schema() -> None:
    fields = standard_fields(REAL_SCHEMA)
    assert [f.name for f in fields] == [f["name"] for f in REAL_SCHEMA["fields"]]
    assert len(fields) == 12
    by_name = {f.name: f for f in fields}
    assert by_name["Send-Alert"] == StandardField(
        name="Send-Alert",
        kind="label",
        required=True,
        allowed=None,
        max_length=None,
        min_length=None,
        default="true",
        exact="true",
        starts_with=None,
        description=REAL_SCHEMA["fields"][0]["explanation"],
    )
    assert by_name["Appchi-$operator"].starts_with == "Appchi - "
    assert by_name["Appchi-$operator"].default is None
    assert by_name["severity"].allowed == ["critical", "high", "warning"]
    assert (by_name["application"].min_length, by_name["application"].max_length) == (2, 50)
    assert (by_name["message"].kind, by_name["Runbook_url"].kind) == ("annotation", "annotation")
    assert not by_name["impact"].required


def test_standard_fields_without_constraints() -> None:
    (field,) = standard_fields({"fields": [{"name": "x", "location": "label"}]})
    assert field == StandardField(
        name="x",
        kind="label",
        required=False,
        allowed=None,
        max_length=None,
        min_length=None,
        default=None,
        exact=None,
        starts_with=None,
        description="",
    )


def _cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads(CASES.read_text(encoding="utf-8"))
    return cases


def test_field_cases_cover_every_kind_and_reason() -> None:
    cases = _cases()
    assert {c["kind"] for c in cases} == {"carried", "default", "needs", "empty", "optional"}
    assert {c["field"] for c in cases} == set(FIELDS)
    assert {c["reason"] for c in cases if c["reason"]} == {
        "Shorter than 2 characters",
        "Longer than 50 characters",
        "Longer than 200 characters",
        "Longer than 800 characters",
        "Value does not meet the standard",
    }
    assert all(set(c) == {"field", "value", "kind", "reason", "invalid"} for c in cases)
    assert all((c["kind"] == "needs") == (c["reason"] is not None) for c in cases)
    # A `needs` value is refused with its own reason; the other kinds only when the value is
    # not empty and wrong (a default does not excuse it).
    assert all(c["invalid"] == c["reason"] for c in cases if c["kind"] == "needs")
    assert all(c["invalid"] is None for c in cases if c["kind"] in ("carried", "empty", "optional"))
    wrong_with_default = {
        c["field"]: c["invalid"] for c in cases if c["kind"] == "default" and c["invalid"]
    }
    assert wrong_with_default["severity"] == "\u201cwarn\u201d is not an allowed value"
    # Lengths are code points: a case where UTF-16 units would give another answer (the frontend
    # runs it too).
    assert any(
        len(c["value"] or "") != len((c["value"] or "").encode("utf-16-le")) // 2 for c in cases
    )


@pytest.mark.parametrize("case", _cases(), ids=lambda c: f"{c['field']}={str(c['value'])[:12]!r}")
def test_field_cases(case: dict[str, Any]) -> None:
    field, value = FIELDS[case["field"]], case["value"]
    assert field_state(field, value) == FieldState(case["kind"], case["reason"])
    expected = {field.name: case["invalid"]} if case["invalid"] else {}
    assert invalid_values(REAL_SCHEMA, {field.name: value or ""}) == expected


def test_field_cases_by_the_briefs_examples() -> None:
    assert field_state(FIELDS["application"], "a") == FieldState(
        "needs", "Shorter than 2 characters"
    )
    assert field_state(FIELDS["component"], "c" * 201) == FieldState(
        "needs", "Longer than 200 characters"
    )
    assert field_state(FIELDS["message"], "{{ $labels.instance }} is down") == FieldState("carried")
    # Quotes and markup are only characters here; the page shows them as text.
    assert field_state(FIELDS["message"], 'say "hi" <b>x</b>') == FieldState("carried")


def test_a_wrong_allowed_value_names_the_value_when_there_is_no_default() -> None:
    # Every allowed-values field of the real standard has a default, so its wrong values are
    # `default`; a field without one asks for input, with the mock's text and curly quotes.
    field = FIELDS["severity"].model_copy(update={"default": None})
    assert field_state(field, "warn") == FieldState("needs", "“warn” is not an allowed value")
    assert field_state(FIELDS["severity"], "warn") == FieldState("default")
    # The reason is the first failing constraint: allowed, then min, then max, then the rest.
    both = field.model_copy(update={"min_length": 10})
    assert field_state(both, "warn").reason == "“warn” is not an allowed value"
    assert field_state(both.model_copy(update={"allowed": None}), "warn").reason == (
        "Shorter than 10 characters"
    )
    exact = FIELDS["Send-Alert"].model_copy(update={"default": None})
    assert field_state(exact, "no") == FieldState("needs", "Value does not meet the standard")


def test_invalid_values() -> None:
    values = {
        "application": "a",
        "component": "api",
        "severity": "warn",  # a default does not excuse a wrong value: a write never replaces it
        "environment": "production",
        "message": "m" * 801,
        "site": "",  # empty is for the required check, not for this one
        "unknown": "anything",
    }
    assert invalid_values(REAL_SCHEMA, values) == {
        "application": "Shorter than 2 characters",
        "severity": "“warn” is not an allowed value",
        "message": "Longer than 800 characters",
    }
    assert invalid_values(REAL_SCHEMA, {}) == {}


class SchemaSource:
    """A compliance route whose answers the test chooses."""

    def __init__(self, mock: respx.MockRouter) -> None:
        self.route = mock.get(SCHEMA_URL)

    def answer(self, schema: dict[str, Any]) -> None:
        self.route.respond(json=schema)

    def fail(self, status: int = 500) -> None:
        self.route.respond(status)


@pytest.fixture
def source(mock: respx.MockRouter) -> SchemaSource:
    return SchemaSource(mock)


Scenario = Callable[[StandardSchemaCache], Awaitable[None]]


@pytest.fixture
def run_with_cache(clock: FakeClock) -> Callable[[Scenario], None]:
    """Runs a scenario against a cache that reads the clock, on its own event loop."""

    def run(scenario: Scenario) -> None:
        async def main() -> None:
            async with httpx.AsyncClient() as http:
                compliance = ComplianceClient(http, COMPLIANCE, grafana_url=GRAFANA, token="t")
                await scenario(StandardSchemaCache(compliance, clock=clock))

        asyncio.run(main())

    return run


def test_schema_is_kept_for_10_minutes(
    run_with_cache: Callable[[Scenario], None], source: SchemaSource, clock: FakeClock
) -> None:
    async def scenario(cache: StandardSchemaCache) -> None:
        source.answer({"version": "1"})
        assert (await cache.get())["version"] == "1"
        source.answer({"version": "2"})
        clock.advance(599)
        assert (await cache.get())["version"] == "1"
        assert source.route.call_count == 1

    run_with_cache(scenario)


def test_schema_refreshes_after_10_minutes(
    run_with_cache: Callable[[Scenario], None], source: SchemaSource, clock: FakeClock
) -> None:
    async def scenario(cache: StandardSchemaCache) -> None:
        source.answer({"version": "1"})
        await cache.get()
        source.answer({"version": "2"})
        clock.advance(600)
        assert (await cache.get())["version"] == "2"
        assert source.route.call_count == 2
        clock.advance(599)  # the ten minutes count from the refresh
        assert (await cache.get())["version"] == "2"
        assert source.route.call_count == 2

    run_with_cache(scenario)


@pytest.mark.parametrize("failure", ["status", "network"])
def test_schema_kept_when_refresh_fails(
    run_with_cache: Callable[[Scenario], None],
    source: SchemaSource,
    clock: FakeClock,
    failure: str,
) -> None:
    async def scenario(cache: StandardSchemaCache) -> None:
        source.answer({"version": "1"})
        await cache.get()
        clock.advance(601)
        if failure == "status":
            source.fail(503)
        else:
            source.route.mock(side_effect=httpx.ConnectError("down"))
        assert (await cache.get())["version"] == "1"
        # It tries again at the next call, and takes the new copy once compliance is back.
        source.answer({"version": "2"})
        assert (await cache.get())["version"] == "2"

    run_with_cache(scenario)


def test_first_load_failing_is_an_error(
    run_with_cache: Callable[[Scenario], None], source: SchemaSource
) -> None:
    async def scenario(cache: StandardSchemaCache) -> None:
        source.fail(500)
        with pytest.raises(ApiError) as caught:
            await cache.get()
        assert (caught.value.status, caught.value.error) == (502, "compliance_error")

    run_with_cache(scenario)


def test_get_standard_route(logged_in: TestClient, source: SchemaSource) -> None:
    source.answer(REAL_SCHEMA)
    response = logged_in.get("/api/standard")
    assert response.status_code == 200
    body = response.json()
    assert [f["name"] for f in body] == [f["name"] for f in REAL_SCHEMA["fields"]]
    assert body == [f.model_dump() for f in standard_fields(REAL_SCHEMA)]
    severity = next(f for f in body if f["name"] == "severity")
    assert severity["allowed"] == ["critical", "high", "warning"]
    assert severity["default"] == "high"


def test_get_standard_route_when_compliance_fails(
    logged_in: TestClient, source: SchemaSource, caplog: pytest.LogCaptureFixture
) -> None:
    source.fail(500)
    with caplog.at_level(logging.DEBUG):
        response = logged_in.get("/api/standard")
    assert response.status_code == 502
    assert set(response.json()) == {"error", "message"}
    assert response.json() == {"error": "compliance_error", "message": COMPLIANCE_FAILED}
    assert "HTTP 500" in caplog.text  # the log names the status only


def test_get_standard_route_needs_a_session(client: TestClient) -> None:
    response = client.get("/api/standard")
    assert (response.status_code, response.json()["error"]) == (401, "unauthorized")
