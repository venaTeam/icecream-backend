"""The API contract: the committed OpenAPI file, every planned route, and the stubs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.contract.models import Fix, RulePage, RuleRow, RuleSettings

CONTRACT = Path(__file__).resolve().parent.parent / "contract" / "openapi.json"
NOT_BUILT = {"error": "not_implemented", "message": "Not built yet."}
COMMON_ERRORS = {"401", "403", "422", "502", "503"}

# The technical plan's "Backend API" table, without /api/team-names and with
# /api/teams/{team_id}/tabs (MVP plans index, open question 3).
PLANNED = [
    ("post", "/api/auth/login"),
    ("post", "/api/auth/logout"),
    ("get", "/api/auth/me"),
    ("get", "/api/teams"),
    ("get", "/api/teams/{team_id}"),
    ("post", "/api/teams"),
    ("put", "/api/teams/{team_id}"),
    ("get", "/api/policies"),
    ("get", "/api/standard"),
    ("get", "/api/teams/{team_id}/weeks"),
    ("get", "/api/teams/{team_id}/overview"),
    ("get", "/api/teams/{team_id}/plan"),
    ("get", "/api/teams/{team_id}/alerts"),
    ("get", "/api/teams/{team_id}/alerts/{alert_id}"),
    ("get", "/api/teams/{team_id}/tabs"),
    ("get", "/api/teams/{team_id}/rules"),
    ("get", "/api/teams/{team_id}/linked-rules/{l3_team_id}"),
    ("get", "/api/teams/{team_id}/linked-alerts/{l2_team_id}"),
    ("post", "/api/teams/{team_id}/requests"),
    ("get", "/api/teams/{team_id}/requests"),
    ("get", "/api/requests/{request_id}"),
    ("post", "/api/requests/{request_id}/approve"),
    ("post", "/api/requests/{request_id}/decline"),
    ("post", "/api/requests/{request_id}/withdraw"),
    ("get", "/api/rules/{uid}"),
    ("post", "/api/rules/resolve"),
    ("get", "/api/folders/{uid}/rules"),
    ("get", "/api/rules/{uid}/form"),
    ("post", "/api/rules/{uid}/migrate"),
    ("post", "/api/rules"),
    ("put", "/api/rules/{uid}"),
    ("delete", "/api/rules/{uid}"),
    ("post", "/api/rules/{uid}/fixed-checks"),
    ("get", "/api/rules/{uid}/fixed-checks/{check_id}"),
    ("post", "/api/teams/{team_id}/folders/{uid}/fixed-checks"),
    ("get", "/healthz"),
    # Icecream v3: the rule page's alerts and replay, and the new rule's query test.
    ("get", "/api/rules/{uid}/alerts"),
    ("post", "/api/rules/{uid}/replay"),
    ("post", "/api/rules/preview"),
]
# Routes that answer without a session.
OPEN = {("post", "/api/auth/login"), ("post", "/api/auth/logout"), ("get", "/healthz")}


@pytest.fixture
def schema(app: FastAPI) -> dict[str, Any]:
    return app.openapi()


def operations(schema: dict[str, Any]) -> set[tuple[str, str]]:
    return {(method, path) for path, item in schema["paths"].items() for method in item}


def test_openapi_is_committed(schema: dict[str, Any]) -> None:
    # Regenerate with: python -m icecream.contract > contract/openapi.json
    assert schema == json.loads(CONTRACT.read_text())


def test_every_planned_route_exists(schema: dict[str, Any]) -> None:
    assert len(PLANNED) == len(set(PLANNED)) == 39
    assert set(PLANNED) <= operations(schema)


def test_only_planned_routes_are_published(schema: dict[str, Any]) -> None:
    assert operations(schema) == set(PLANNED)


def test_old_routes_hidden(schema: dict[str, Any]) -> None:
    for path in (
        "/api/standard/schema",
        "/api/notification-policies",
        "/api/backtest",
        "/api/team-names",
    ):
        assert path not in schema["paths"]


def test_every_route_declares_its_errors(schema: dict[str, Any]) -> None:
    error_ref = {"$ref": "#/components/schemas/ErrorBody"}
    for method, path in PLANNED:
        responses = schema["paths"][path][method]["responses"]
        errors = {code for code in responses if code[0] in "45"}
        expected = {"503"} if path == "/healthz" else COMMON_ERRORS
        assert expected <= errors, (method, path)
        for code in errors:
            assert responses[code]["content"]["application/json"]["schema"] == error_ref


def test_error_body_lists_the_codes(schema: dict[str, Any]) -> None:
    description = schema["components"]["schemas"]["ErrorBody"]["description"]
    for code in ("bad_request", "unauthorized", "forbidden", "not_found", "invalid_request"):
        assert f"`{code}`" in description


def test_login_takes_login_in_and_answers_me(schema: dict[str, Any]) -> None:
    login = schema["paths"]["/api/auth/login"]["post"]
    body = login["requestBody"]["content"]["application/json"]["schema"]
    answer = login["responses"]["200"]["content"]["application/json"]["schema"]
    assert (body, answer) == (
        {"$ref": "#/components/schemas/LoginIn"},
        {"$ref": "#/components/schemas/Me"},
    )


STAGE2_PROPERTIES = {
    "RuleRef": {"uid", "title"},
    "StandardField": {
        "name",
        "kind",
        "required",
        "allowed",
        "max_length",
        "min_length",
        "default",
        "exact",
        "starts_with",
        "description",
    },
    "RuleRow": {
        "uid",
        "title",
        "schema",
        "state",
        "problems",
        "alerts",
        "url",
        "migrated",
        "folder",
        "copy_of",
        "new",
        "elsewhere",
        "checked",
        "application",
        "component",
        "owner",
    },
    "FolderSection": {"folder", "v1_left", "migrated", "v2", "rules"},
    "RulesPage": {"as_of", "stale", "counts", "sections", "rule_count", "deleted"},
    "RuleAlert": {
        "alert_id",
        "message",
        "application",
        "component",
        "lane",
        "category",
        "cycles",
        "events",
    },
    "NameValue": {"name", "value"},
    "MigrationInfo": {"migrated", "original", "new"},
    "RulePage": {
        "rule",
        "labels",
        "alerts",
        "what_to_fix",
        "migration",
        "as_of",
        "stale",
        "fixes",
    },
}
# Fields with a default: an answer that lacks them stays valid, so they are properties but not
# required.
DEFAULTED = {
    "RuleRow": {"application", "component", "owner"},
    "RulePage": {"fixes"},
    "Side": {"migrated_this_week", "done_by"},
    "EditIn": {"settings"},
    "Fix": {"share"},
    "RuleSettings": {"for", "no_data_state", "exec_err_state"},
}


def test_stage2_models(schema: dict[str, Any]) -> None:
    schemas = schema["components"]["schemas"]
    for name, properties in STAGE2_PROPERTIES.items():
        assert set(schemas[name]["properties"]) == properties, name
        # Every field is required but the defaulted ones; a nullable one is `T | null`.
        assert set(schemas[name]["required"]) == properties - DEFAULTED.get(name, set()), name
    assert schemas["Category"]["enum"] == [
        "meets_standard",
        "better_message",
        "should_delete",
        "not_checked",
    ]
    assert "/api/team-names" not in schema["paths"]


STAGE3_PROPERTIES = {
    "WeekRef": {"key", "window_start", "window_end", "latest"},
    "Totals": {"alerts", "cycles", "events"},
    "HistoryRow": {
        "week",
        "phase",
        "v1_alerts",
        "v1_cycles",
        "v1_rules_fired",
        "v2_alerts",
        "v2_meeting",
        "rules_migrated",
    },
    "Weeks": {"weeks", "phase"},
    "Box": {"key", "alerts", "rules_now"},
    "Panel": {"schema", "rules", "totals", "meeting", "boxes"},
    "ProblemRow": {"problem", "alerts", "rules"},
    "Loudest": {"alert_id", "application", "component", "events", "message"},
    "Side": {
        "phase",
        "v1_left",
        "migrated_all_time",
        "v1_operators",
        "v2_operators",
        "loudest",
        "migrated_this_week",
        "done_by",
    },
    "Overview": {"week", "applications", "alerts", "panels", "problems", "side", "has_rules"},
    "PlanRow": {"rule", "todo", "cycles", "events"},
    "LaneColumn": {"lane", "total", "rules"},
    "Plan": {
        "week",
        "applications",
        "alerts",
        "start",
        "lanes",
        "v2",
        "v2_alerts",
        "v2_meeting",
        "lane_rules",
        "lane_alerts",
    },
    "AlertRow": {
        "alert_id",
        "message",
        "application",
        "node_name",
        "component",
        "schema",
        "lane",
        "category",
        "problems",
        "checked",
        "cycles",
        "events",
        "rule",
        "no_rule",
        "rule_migrated",
        "rule_deleted",
        "letter",
        "migratable",
        "rule_alerts",
    },
    "RuleChoice": {"uid", "title", "schema"},
    "AlertsPage": {
        "week",
        "applications",
        "rows",
        "page",
        "visible",
        "found",
        "rules",
        "week_alerts",
    },
    "FieldValue": {"name", "value"},
    "AlertRef": {"alert_id", "message"},
    "AlertPage": {
        "week",
        "alert",
        "active_seconds",
        "first_seen",
        "last_seen",
        "node_name",
        "severity",
        "key",
        "rule",
        "siblings",
        "fields",
        "what_to_fix",
    },
    "TabCounts": {"to_fix", "rules", "requests"},
}
# The query parameters of each weekly route, and the schema each answers.
WEEKLY_ROUTES = {
    "weeks": (set(), "Weeks"),
    "overview": ({"week", "app"}, "Overview"),
    "plan": ({"week", "app"}, "Plan"),
    "alerts": (
        {"week", "app", "fix", "schema", "bucket", "problem", "rule", "q", "page"},
        "AlertsPage",
    ),
    "alerts/{alert_id}": ({"week"}, "AlertPage"),
    "tabs": ({"week"}, "TabCounts"),
}


def test_stage3_models(schema: dict[str, Any]) -> None:
    schemas = schema["components"]["schemas"]
    for name, properties in STAGE3_PROPERTIES.items():
        assert set(schemas[name]["properties"]) == properties, name
        assert set(schemas[name]["required"]) == properties - DEFAULTED.get(name, set()), name
    assert schemas["Phase"]["enum"] == ["no_data", "phase_0", "phase_1", "phase_2", "done"]
    assert schemas["Box"]["properties"]["key"] == {"$ref": "#/components/schemas/State"}
    # W12, W14: None is the empty form; the deleted box has no rules now.
    for name in ("Overview", "Plan", "AlertsPage"):
        assert {"type": "null"} in schemas[name]["properties"]["week"]["anyOf"], name
    assert {"type": "null"} in schemas["Box"]["properties"]["rules_now"]["anyOf"]
    # The Rule filter's choices say their schema (`<title> (v1)`); a row's rule_alerts may be None.
    assert schemas["AlertsPage"]["properties"]["rules"]["items"] == {
        "$ref": "#/components/schemas/RuleChoice"
    }
    assert schemas["RuleChoice"]["properties"]["schema"] == {
        "$ref": "#/components/schemas/SchemaVersion"
    }
    assert {"type": "null"} in schemas["AlertRow"]["properties"]["rule_alerts"]["anyOf"]


def test_weekly_route_parameters(schema: dict[str, Any]) -> None:
    for path, (query, answer) in WEEKLY_ROUTES.items():
        operation = schema["paths"][f"/api/teams/{{team_id}}/{path}"]["get"]
        parameters = {p["name"]: p for p in operation["parameters"] if p["in"] == "query"}
        assert set(parameters) == query, path
        ok = operation["responses"]["200"]["content"]["application/json"]["schema"]
        assert ok == {"$ref": f"#/components/schemas/{answer}"}, path
    parameters = {
        p["name"]: p for p in schema["paths"]["/api/teams/{team_id}/alerts"]["get"]["parameters"]
    }
    assert parameters["fix"]["schema"]["default"] is True
    assert parameters["q"]["schema"]["anyOf"][0]["maxLength"] == 200
    assert parameters["page"]["schema"]["minimum"] == 1
    # One vocabulary (W2): the bucket is a State.
    assert {"$ref": "#/components/schemas/State"} in parameters["bucket"]["schema"]["anyOf"]


# Stage 4: what the rule actions take and answer. An input's optional fields have a default.
STAGE4_PROPERTIES = {
    "RuleForm": {
        "rule",
        "folder",
        "values",
        "carried",
        "updated",
        "alerts",
        "policy",
        "owner",
        "v1_operator",
    },
    "MigrateIn": {"team", "values", "folder_url", "delete_original", "updated"},
    "Migrated": {"copy", "copy_url", "folder", "original_deleted", "warning"},
    "CreateIn": {"team", "folder_url", "title", "values", "query"},
    "Created": {"rule", "url", "folder"},
    "EditIn": {"team", "values", "updated", "settings"},
    "Saved": {"rule", "state", "previous", "updated"},
    "Deleted": {"deleted", "folder", "alerts", "reopened_original"},
}
STAGE4_OPTIONAL = {
    "MigrateIn": {"folder_url", "delete_original"},
    "CreateIn": {"folder_url", "title", "query"},
    "EditIn": {"settings"},
    "RuleForm": {"owner", "v1_operator"},
}
# Each action's route: the body it takes, and the schema it answers.
STAGE4_ROUTES = {
    ("get", "/api/rules/{uid}/form"): (None, "RuleForm"),
    ("post", "/api/rules/{uid}/migrate"): ("MigrateIn", "Migrated"),
    ("post", "/api/rules"): ("CreateIn", "Created"),
    ("put", "/api/rules/{uid}"): ("EditIn", "Saved"),
    ("delete", "/api/rules/{uid}"): (None, "Deleted"),
}


def test_stage4_models(schema: dict[str, Any]) -> None:
    schemas = schema["components"]["schemas"]
    for name, properties in STAGE4_PROPERTIES.items():
        assert set(schemas[name]["properties"]) == properties, name
        optional = STAGE4_OPTIONAL.get(name, set())
        assert set(schemas[name]["required"]) == properties - optional, name
    # A nullable answer is `T | null`, never missing.
    for name, field in (
        ("RuleForm", "policy"),
        ("Migrated", "warning"),
        ("Saved", "updated"),
        ("Deleted", "reopened_original"),
    ):
        assert {"type": "null"} in schemas[name]["properties"][field]["anyOf"], (name, field)
    assert schemas["RuleForm"]["properties"]["alerts"]["items"] == {
        "$ref": "#/components/schemas/AlertRef"
    }


# The codes the frontend tells apart (GR-6), named in the description of the status they come with.
STAGE4_CODES = {
    ("post", "/api/rules/{uid}/migrate"): {
        "409": ["changed", "already_migrated", "unavailable", "title_exists", "migration_running"],
        "400": ["missing_fields", "no_operator", "invalid_values", "folder_url"],
        "502": ["create_failed", "create_and_undo_failed"],
        "503": ["record_failed", "record_and_undo_failed"],
    },
    ("post", "/api/rules"): {
        "409": ["title_exists"],
        "400": ["folder_url", "title", "no_operator", "invalid_values", "for", "datasource"],
        "403": ["query_access"],
        "503": ["record_failed", "record_and_undo_failed"],
    },
    ("put", "/api/rules/{uid}"): {
        "409": ["changed"],
        "400": ["unknown_field", "would_be_v2", "message", "for"],
        "404": ["rule_deleted"],
        "502": ["save_failed"],
        "503": ["saved_not_shown"],
    },
    ("delete", "/api/rules/{uid}"): {
        "409": ["migration_running"],
        "404": ["rule_deleted"],
        "502": ["delete_failed"],
        "503": ["backup_failed"],
    },
    ("post", "/api/rules/{uid}/replay"): {
        "400": ["pending"],
        "403": ["query_access", "not_team_rule"],
        "409": ["replay_unavailable"],
        "429": ["busy", "replay_limit"],
    },
    ("post", "/api/rules/preview"): {
        "400": ["datasource", "query_failed"],
        "403": ["query_access"],
        "429": ["busy"],
    },
}


@pytest.mark.parametrize(("route", "codes"), STAGE4_CODES.items(), ids=str)
def test_stage4_routes_list_their_error_codes(
    schema: dict[str, Any], route: tuple[str, str], codes: dict[str, list[str]]
) -> None:
    method, path = route
    for status, names in codes.items():
        description = schema["paths"][path][method]["responses"][status]["description"]
        for name in names:
            assert f"`{name}`" in description, (route, status, name)


# The thin MVP: the operator is the server's (G-2), the lists have no access note, the rule page
# carries the fixes a rule's settings need.
def test_no_body_carries_an_operator(schema: dict[str, Any]) -> None:
    for name in ("MigrateIn", "CreateIn", "EditIn"):
        assert "policy" not in schema["components"]["schemas"][name]["properties"]


def test_lists_have_no_omitted_folders(schema: dict[str, Any]) -> None:
    for name in ("RulesPage", "AlertsPage"):
        assert "omitted_folders" not in schema["components"]["schemas"][name]["properties"]


def test_no_route_documents_a_policy_error(schema: dict[str, Any]) -> None:
    """G-2: the server sets the operator, so no answer can say a policy was wrong."""
    for path, methods in schema["paths"].items():
        for method, operation in methods.items():
            for status, response in operation["responses"].items():
                assert "`policy`" not in response.get("description", ""), (method, path, status)


def test_fix_and_rule_settings_models(schema: dict[str, Any]) -> None:
    schemas = schema["components"]["schemas"]
    assert set(schemas["Fix"]["properties"]) == {"problem", "settings", "share", "updated"}
    assert set(schemas["Fix"]["required"]) == {"problem", "settings", "updated"}
    assert set(schemas["RuleSettings"]["properties"]) == {"for", "no_data_state", "exec_err_state"}
    assert "required" not in schemas["RuleSettings"]  # all three are optional


def test_new_fields_default_and_fix_requires_updated() -> None:
    assert RuleRow.model_fields["application"].default is None
    assert RuleRow.model_fields["component"].default is None
    assert RulePage.model_fields["fixes"].default == []
    assert Fix.model_fields["updated"].is_required()
    assert RuleSettings.model_validate({"for": "5m"}).for_ == "5m"


@pytest.mark.parametrize(("route", "models"), STAGE4_ROUTES.items(), ids=str)
def test_stage4_routes_name_their_models(
    schema: dict[str, Any], route: tuple[str, str], models: tuple[str | None, str]
) -> None:
    method, path = route
    body, answer = models
    operation = schema["paths"][path][method]
    ok = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert ok == {"$ref": f"#/components/schemas/{answer}"}
    if body is not None:
        sent = operation["requestBody"]["content"]["application/json"]["schema"]
        assert sent == {"$ref": f"#/components/schemas/{body}"}


@pytest.mark.parametrize(
    ("method", "path"), [route for route in PLANNED if route not in OPEN], ids=str
)
def test_contract_routes_need_a_session(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path.replace("{", "").replace("}", ""), json={})
    assert (response.status_code, response.json()["error"]) == (401, "unauthorized")


def test_stub_answers_501(logged_in: TestClient) -> None:
    response = logged_in.get("/api/rules/x/fixed-checks/y", params={"team": "t1"})
    assert (response.status_code, response.json()) == (501, NOT_BUILT)


@pytest.mark.parametrize(
    "path", ["/api/rules/{uid}", "/api/folders/{uid}/rules", "/api/rules/{uid}/form"]
)
def test_rules_read_names_team(schema: dict[str, Any], logged_in: TestClient, path: str) -> None:
    # The answers are tested in tests/integration/test_rule_page.py and test_action_reads.py.
    parameters = schema["paths"][path]["get"]["parameters"]
    team = next(p for p in parameters if p["name"] == "team")
    assert (team["in"], team["required"]) == ("query", True)

    response = logged_in.get(path.replace("{uid}", "r1"))
    assert (response.status_code, response.json()["fields"]) == (
        422,
        {"query.team": "Field required"},
    )


def test_folder_rules_counts_the_lanes(schema: dict[str, Any]) -> None:
    folder_rules = schema["components"]["schemas"]["FolderRules"]
    assert set(folder_rules["properties"]) == set(folder_rules["required"])
    assert set(folder_rules["properties"]) == {
        "folder",
        "v1",
        "v2",
        "as_of",
        "v1_left",
        "v1_migrated",
    }


@pytest.mark.parametrize(
    ("query", "status"),
    [
        ("problem=stuck&schema=v1&page=1&bucket=v2_delete&fix=false", None),
        ("problem=bogus", 422),
        ("schema=v3", 422),
        ("page=0", 422),
        ("page=100001", 422),
        ("q=" + "x" * 201, 422),
        ("week=not-a-date", 422),
    ],
)
def test_alerts_parameters_are_checked(
    logged_in: TestClient, query: str, status: int | None
) -> None:
    """None: valid parameters, past the check (this app has no database to answer from)."""
    answered = logged_in.get(f"/api/teams/t1/alerts?{query}").status_code
    assert answered != 422 if status is None else answered == status


def test_rules_state_is_checked(logged_in: TestClient) -> None:
    assert logged_in.get("/api/teams/t1/rules?state=bogus").status_code == 422
    assert logged_in.get("/api/teams/t1/rules?week=not-a-date").status_code == 422


def test_openapi_served_without_a_session(client: TestClient, schema: dict[str, Any]) -> None:
    assert client.get("/api/openapi.json").json() == schema
