"""The team window's rules, team ids, folder URLs and the policies route: no database."""

from __future__ import annotations

import logging
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.contract.models import Team, TeamIn
from icecream.errors import ApiError
from icecream.teams import (
    NAME_REQUIRED,
    NO_FOLDER_ACCESS,
    NOT_A_FOLDER_URL,
    OPERATOR_EMPTY,
    VERSION_CHANGED,
    VERSION_REQUIRED,
    CleanTeam,
    changes_department_or_group,
    new_team_id,
    too_long,
    validate_team,
)
from icecream.urls import folder_url, parse_folder_url
from tests.conftest import COMPLIANCE, GRAFANA

POLICIES = f"{COMPLIANCE}/api/v1/notification-policies"
G = GRAFANA  # a folder URL is of the Grafana the service is set to


def team(**fields: Any) -> TeamIn:
    return TeamIn(
        **{"name": "Checkout", "v1_operators": [], "v2_operators": [], "folders": [], **fields}
    )


def validated(body: TeamIn, *, saving: bool = False) -> CleanTeam:
    return validate_team(body, GRAFANA, saving=saving)


def refused(body: TeamIn, *, saving: bool = False) -> dict[str, str]:
    with pytest.raises(ApiError) as caught:
        validate_team(body, GRAFANA, saving=saving)
    assert (caught.value.status, caught.value.error) == (422, "invalid_request")
    assert caught.value.fields is not None
    return caught.value.fields


@pytest.mark.parametrize(
    ("value", "uid"),
    [
        (f"{G}/dashboards/f/ckt-api/checkout-api", "ckt-api"),
        (f"{G}/folders/ckt-db", "ckt-db"),
        (f"{G}/dashboards/f/ckt-api?orgId=1", "ckt-api"),  # a query
        (f"{G}/dashboards/f/ckt-api/", "ckt-api"),
        ("ckt-api", None),  # a bare UID is no URL (TM-3)
        (f"{G}/d/x", None),
        (f"{G}/dashboards/f/", None),
        (f"{G}/dashboards/f/{'x' * 41}", None),  # not a Grafana UID
        ("dashboards/f/ckt-api", None),  # not absolute
        ("javascript:/dashboards/f/ckt-api", None),  # it will be shown as a link
        ("", None),
    ],
)
def test_parse_folder_url(value: str, uid: str | None) -> None:
    assert parse_folder_url(value, GRAFANA) == uid


@pytest.mark.parametrize(
    ("value", "grafana_url", "uid"),
    [
        # Another host: a link a person would click, stored and shown by the team window.
        ("https://evil.example/dashboards/f/ckt-api/x", "https://grafana.example", None),
        ("https://grafana.example.evil.example/folders/a", "https://grafana.example", None),
        ("https://grafana.example@evil.example/folders/a", "https://grafana.example", None),
        (
            "https://evil.example/folders/a?next=https://grafana.example",
            "https://grafana.example",
            None,
        ),
        # The same host on another port, or with the other scheme.
        ("https://grafana.example:8443/folders/a", "https://grafana.example", None),
        ("http://grafana.example:3000/folders/a", "http://grafana.example", None),
        ("http://grafana.example/folders/a", "https://grafana.example", None),
        ("https://grafana.example/folders/a", "http://grafana.example", None),
        ("https://grafana.example:abc/folders/a", "https://grafana.example", None),
        # The same origin: case, a default port written out, a port that is the root's own.
        ("HTTPS://Grafana.Example/folders/a", "https://grafana.example", "a"),
        ("https://grafana.example:443/folders/a", "https://grafana.example", "a"),
        ("https://grafana.example/folders/a", "https://grafana.example:443", "a"),
        ("http://grafana.example:3000/folders/a", "http://grafana.example:3000/", "a"),
        # A GRAFANA_URL with a sub-path: the URL must be below it, at a segment boundary.
        ("https://g.example/grafana/dashboards/f/a/x", "https://g.example/grafana", "a"),
        ("https://g.example/grafana/folders/a", "https://g.example/grafana/", "a"),
        ("https://g.example/dashboards/f/a/x", "https://g.example/grafana", None),
        ("https://g.example/grafana-other/folders/a", "https://g.example/grafana", None),
        ("https://g.example/other/grafana/folders/a", "https://g.example/grafana", None),
        ("https://g.example/grafana", "https://g.example/grafana", None),
    ],
)
def test_parse_folder_url_is_of_the_grafana_in_use(
    value: str, grafana_url: str, uid: str | None
) -> None:
    assert parse_folder_url(value, grafana_url) == uid


@pytest.mark.parametrize(
    "value",
    [
        # A backslash is a slash to a browser: it opens evil.example, urlsplit reads grafana.test.
        "http://evil.example\\@grafana.test/folders/x",
        "http://evil.example\\.grafana.test/folders/x",
        "http://grafana.test\\@evil.example/folders/x",
        "http://grafana.test/folders\\x",
        "http:\\\\grafana.test/folders/x",
        # User info
        "http://u@grafana.test/folders/x",
        "http://u:p@grafana.test/folders/x",
        "http://@grafana.test/folders/x",
        "http://grafana.test:80@grafana.test/folders/x",
        "http://grafana.test@grafana.test/folders/x",
        # Spaces and controls, inside or around: a browser drops some of them, urlsplit others
        " http://grafana.test/folders/x",
        "http://grafana.test/folders/x ",
        "http://grafana.test/folders/x y",
        "http://grafana.test/fol\tders/x",
        "http://graf\nana.test/folders/x",
        "http://grafana.test/folders/x\r\n",
        "http://grafana.test/folders/x\x00",
        "http://grafana.test/folders/x\x7f",
        "http://grafana.test/folders/x\u00a0",
        "http://grafana.test/folders/x\u2028",
        "http://grafana.test/folders/x?a=\x01",
        # Dot segments, plain, percent-encoded, twice encoded
        "http://grafana.test/folders/x/..",
        "http://grafana.test/folders/../folders/x",
        "http://grafana.test/./folders/x",
        "http://grafana.test/%2e%2e/folders/x",
        "http://grafana.test/%2E%2E/folders/x",
        "http://grafana.test/%2e/folders/x",
        "http://grafana.test/.%2e/folders/x",
        "http://grafana.test/%252e%252e/folders/x",
        "http://grafana.test/dashboards/f/x/./slug",
        "http://grafana.test/dashboards/f/x/%2e%2e/slug",
        # Not the folder's own page, or not a Grafana UID
        "http://grafana.test/other/folders/x",
        "http://grafana.test/d/abc/dashboards/f/x",
        "http://grafana.test/folders/x.y",
        "http://grafana.test/folders/x;y",
        "http://grafana.test/folders/x%20y",
        "http://grafana.test/folders/x%2fy",
        "http://grafana.test/folders//x",
    ],
)
def test_parse_folder_url_refuses_what_parsers_read_differently(value: str) -> None:
    assert parse_folder_url(value, "http://grafana.test") is None


@pytest.mark.parametrize(
    "value",
    [
        "http://grafana.test/folders/x?next=../..",  # a query is not a path
        "http://grafana.test/folders/x#a/../b",
        "http://grafana.test/dashboards/f/x/slug-with.dots/?orgId=1&x=%2e%2e",
        "http://grafana.test/folders/x/...",  # three dots are a name
        "http://grafana.test:80/folders/x",
    ],
)
def test_parse_folder_url_reads_only_the_path_for_dot_segments(value: str) -> None:
    assert parse_folder_url(value, "http://grafana.test") == "x"


def test_the_stored_url_is_built_from_grafana_url_and_the_uid() -> None:
    clean = validate_team(
        team(folders=["https://g.example/grafana/folders/a?orgId=1#top"]),
        "https://g.example/grafana/",
    )

    assert clean.folders == [("a", "https://g.example/grafana/dashboards/f/a/")]
    assert folder_url("http://grafana.test", "a") == "http://grafana.test/dashboards/f/a/"
    assert folder_url("http://grafana.test///", "a") == "http://grafana.test/dashboards/f/a/"


def test_a_url_with_a_space_around_it_is_refused_not_trimmed() -> None:
    assert refused(team(folders=[f" {G}/folders/a"])) == {"folders": NOT_A_FOLDER_URL}


def test_a_folder_url_of_another_host_is_refused_with_the_folder_text() -> None:
    fields = refused(team(folders=[f"{G}/folders/ok", "https://evil.example/folders/ok"]))

    assert fields == {"folders": NOT_A_FOLDER_URL}


def test_the_texts_of_the_conflicts_and_refusals() -> None:
    assert VERSION_CHANGED == "Someone else changed this team. Reload it to see their changes."
    assert NO_FOLDER_ACCESS == "You don't have access to that folder in Grafana."


def test_new_team_id() -> None:
    assert new_team_id("Identity & Access", []) == "identity-access"
    assert new_team_id("Identity & Access", ["identity-access"]) == "identity-access-2"
    assert (
        new_team_id("Identity & Access", ["identity-access", "identity-access-2"])
        == "identity-access-3"
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("  --Kafka   Team!! ", "kafka-team"),
        ("Team 9", "team-9"),
        ("צוות", "team"),  # nothing left of it
        ("&&&", "team"),
        ("x" * 150, "x" * 100),
        ("a" * 99 + "&b", "a" * 99),  # cut inside a run: no trailing `-`
    ],
)
def test_new_team_id_forms(name: str, expected: str) -> None:
    assert new_team_id(name, []) == expected


def test_new_team_id_clashes_by_exact_text() -> None:
    # The column is binary: another case is another id.
    assert new_team_id("Kafka", ["Kafka", "kafka"]) == "kafka-2"
    assert new_team_id("Kafka", ["KAFKA"]) == "kafka"


def test_a_valid_team_is_kept_as_sent_with_canonical_folder_urls() -> None:
    clean = validated(
        team(
            name="  Checkout Platform ",
            v1_operators=["Kafka-A", "kafka-a", "Kafka-A", " spaced "],
            v2_operators=["Appchi - kafka", "Appchi - kafka"],
            folders=[f"{G}/dashboards/f/a/x", f"{G}/folders/b?orgId=1"],
        )
    )

    assert clean.name == "Checkout Platform"
    assert clean.key == "checkout platform"
    assert clean.v1_operators == ["Kafka-A", "kafka-a", "Kafka-A", " spaced "]
    assert clean.v2_operators == ["Appchi - kafka", "Appchi - kafka"]
    # Never what the person typed: the UID is read, and the URL built from GRAFANA_URL.
    assert clean.folders == [("a", f"{G}/dashboards/f/a/"), ("b", f"{G}/dashboards/f/b/")]


def test_only_the_name_is_required() -> None:
    clean = validated(team())

    assert (clean.v1_operators, clean.v2_operators, clean.folders) == ([], [], [])


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_empty_name(name: str) -> None:
    assert refused(team(name=name)) == {"name": NAME_REQUIRED}


def test_bad_folder_url() -> None:
    fields = refused(team(folders=[f"{G}/dashboards/f/ok", "ckt-api", f"{G}/d/x"]))

    assert fields == {"folders": NOT_A_FOLDER_URL}


def test_second_url_of_a_folder_is_dropped_the_canonical_url_kept() -> None:
    clean = validated(
        team(folders=[f"{G}/folders/ckt-api", f"{G}/dashboards/f/ckt-api/checkout-api"])
    )

    assert clean.folders == [("ckt-api", f"{G}/dashboards/f/ckt-api/")]


def test_folder_uids_are_compared_exactly() -> None:
    clean = validated(team(folders=[f"{G}/folders/Abc", f"{G}/folders/abc"]))

    assert [uid for uid, _ in clean.folders] == ["Abc", "abc"]


@pytest.mark.parametrize("operator", ["", " ", "\t", "  \n "])
@pytest.mark.parametrize("field", ["v1_operators", "v2_operators"])
def test_empty_operator_is_refused_under_its_field(field: str, operator: str) -> None:
    # The table's CHECK would answer 500; a blank one is no operator either.
    assert refused(team(**{field: ["Kafka-A", operator]})) == {field: OPERATOR_EMPTY}


def test_all_problems_in_one_answer() -> None:
    fields = refused(
        team(name=" ", v1_operators=[""], v2_operators=[" "], folders=["nope"]), saving=True
    )

    assert fields == {
        "name": NAME_REQUIRED,
        "folders": NOT_A_FOLDER_URL,
        "v1_operators": OPERATOR_EMPTY,
        "v2_operators": OPERATOR_EMPTY,
        "version": VERSION_REQUIRED,
    }


def test_an_edit_needs_the_version_a_create_does_not() -> None:
    assert refused(team(), saving=True) == {"version": VERSION_REQUIRED}
    validated(team())
    validated(team(version=3), saving=True)


@pytest.mark.parametrize(
    ("fields", "name", "limit"),
    [
        ({"name": "n" * 201}, "name", 200),
        ({"v1_operators": ["o" * 257]}, "v1_operators", 256),
        ({"v2_operators": ["ok", "o" * 257]}, "v2_operators", 256),
    ],
)
def test_a_value_wider_than_its_column_is_refused(
    fields: dict[str, Any], name: str, limit: int
) -> None:
    assert refused(team(**fields)) == {name: too_long(limit)}


def test_width_counts_utf16_units_as_sql_server_does() -> None:
    # 100 emoji are 200 units and fit; 101 do not.
    assert validated(team(name="\U0001f600" * 100)).name == "\U0001f600" * 100
    assert refused(team(name="\U0001f600" * 101)) == {"name": too_long(200)}
    assert refused(team(v1_operators=["\U0001f600" * 129])) == {"v1_operators": too_long(256)}


def test_the_widest_values_pass() -> None:
    clean = validated(team(name="n" * 200, v1_operators=["o" * 256]))

    assert (len(clean.name), len(clean.v1_operators[0])) == (200, 256)


def test_department_and_group_are_trimmed_and_blank_is_not_set() -> None:
    clean = validated(team(department="  Data Platforms ", group="   "))

    assert (clean.department, clean.group) == ("Data Platforms", None)
    assert (validated(team()).department, validated(team(group="Streaming")).group) == (
        None,
        "Streaming",  # a group needs no department
    )


def test_a_department_or_group_wider_than_its_column_is_refused() -> None:
    assert refused(team(department="d" * 129, group="\U0001f600" * 65)) == {
        "department": too_long(128),
        "group": too_long(128),
    }
    clean = validated(team(department=" " + "d" * 128 + " ", group="\U0001f600" * 64))
    assert (len(clean.department or ""), len(clean.group or "")) == (128, 64)  # trimmed first


def test_only_another_department_or_group_is_a_change() -> None:
    stored = Team(
        team_id="strm",
        name="Streaming",
        v1_operators=[],
        v2_operators=[],
        folders=[],
        version=1,
        level=None,
        links=[],
        department="Data Platforms",
    )

    assert not changes_department_or_group(team(), stored)  # keys left out
    assert not changes_department_or_group(team(department=" Data Platforms ", group=" "), stored)
    assert changes_department_or_group(team(department=None), stored)
    assert changes_department_or_group(team(group="Streaming"), stored)
    assert not changes_department_or_group(team(department="", group=None), None)
    assert changes_department_or_group(team(department="Data Platforms"), None)


def test_an_application_wider_than_its_column_is_refused_under_links() -> None:
    def links(*applications: str) -> list[dict[str, Any]]:
        return [{"team_id": "ops", "applications": list(applications)}]

    assert refused(team(links=links("k" * 200, "a" * 201))) == {"links": too_long(200)}
    # In UTF-16 units, and the lower-cased key too ("\u0130" lower-cases to two characters).
    assert refused(team(links=links("\U0001f600" * 101))) == {"links": too_long(200)}
    assert refused(team(links=links("\u0130" * 101))) == {"links": too_long(200)}
    validated(team(links=links(" " + "k" * 200 + " ", "\U0001f600" * 100)))  # trimmed first


# The routes: what is answered before a database is asked.


def test_post_answers_422_with_the_fields(logged_in: TestClient) -> None:
    response = logged_in.post(
        "/api/teams",
        json={"name": " ", "v1_operators": [""], "v2_operators": [], "folders": ["ckt-api"]},
    )

    assert response.status_code == 422
    assert response.json() == {
        "error": "invalid_request",
        "message": "Some fields are not valid.",
        "fields": {
            "name": NAME_REQUIRED,
            "folders": NOT_A_FOLDER_URL,
            "v1_operators": OPERATOR_EMPTY,
        },
    }


def test_put_without_a_version_is_422(logged_in: TestClient) -> None:
    response = logged_in.put(
        "/api/teams/checkout",
        json={"name": "Checkout", "v1_operators": [], "v2_operators": [], "folders": []},
    )

    assert (response.status_code, response.json()["fields"]) == (
        422,
        {"version": VERSION_REQUIRED},
    )


def test_a_missing_field_is_named_by_its_path(logged_in: TestClient) -> None:
    response = logged_in.post("/api/teams", json={"name": "Checkout", "v1_operators": []})

    assert response.status_code == 422
    assert set(response.json()["fields"]) == {"v2_operators", "folders"}


# GET /api/policies: compliance's names, with the teams that use them.


@pytest.fixture
def used_by(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    users: dict[str, list[str]] = {"Appchi - kafka": ["Checkout", "Data"]}
    monkeypatch.setattr(app.state.services.teams, "v2_users", lambda: users)
    return users


def test_policies_with_used_by(
    logged_in: TestClient, mock: respx.MockRouter, used_by: dict[str, list[str]]
) -> None:
    route = mock.get(POLICIES).respond(
        json={"policies": ["Appchi - kafka", "Appchi - redis"], "total": 2}
    )

    response = logged_in.get("/api/policies")

    assert response.status_code == 200
    assert response.json() == [
        {"name": "Appchi - kafka", "used_by": ["Checkout", "Data"]},
        {"name": "Appchi - redis", "used_by": []},
    ]
    # The prefix the frontend sends today, by the same route as the old call.
    assert route.calls.last.request.url.params["prefix"] == "Appchi - "
    assert route.calls.last.request.headers["X-Grafana-Token"]


@pytest.mark.parametrize("answer", [{}, {"policies": None}, {"policies": []}])
def test_policies_none(
    logged_in: TestClient, mock: respx.MockRouter, used_by: dict[str, list[str]], answer: Any
) -> None:
    mock.get(POLICIES).respond(json=answer)

    assert logged_in.get("/api/policies").json() == []


SECRET = "sk-SECRET compliance body"


@pytest.mark.parametrize("status", [400, 404, 500, 502])
def test_policies_failure_is_a_fixed_text(
    logged_in: TestClient,
    mock: respx.MockRouter,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    caplog.set_level(logging.DEBUG)
    mock.get(POLICIES).respond(status, json={"message": SECRET, "detail": SECRET})

    response = logged_in.get("/api/policies")

    assert (response.status_code, response.json()) == (
        502,
        {"error": "compliance_error", "message": "The compliance service failed."},
    )
    assert SECRET not in response.text + caplog.text


@pytest.mark.parametrize(
    "answer", [[], "text", {"policies": "kafka"}, {"policies": [1]}, {"policies": [None]}]
)
def test_policies_in_another_shape_are_a_fixed_text(
    logged_in: TestClient, mock: respx.MockRouter, answer: Any
) -> None:
    mock.get(POLICIES).respond(json=answer)

    response = logged_in.get("/api/policies")

    assert (response.status_code, response.json()["error"]) == (502, "compliance_error")


def test_policies_when_compliance_is_down(logged_in: TestClient, mock: respx.MockRouter) -> None:
    mock.get(POLICIES).respond(401, json={"message": SECRET})

    response = logged_in.get("/api/policies")

    assert response.status_code == 502
    assert SECRET not in response.text


def test_policies_without_the_prefix_are_dropped(
    logged_in: TestClient, mock: respx.MockRouter, used_by: dict[str, list[str]]
) -> None:
    # Compliance filters by the prefix, but the route does not rely on it.
    mock.get(POLICIES).respond(
        json={"policies": ["Other - x", "Appchi - kafka", "appchi - lower", "Appchi -no-space"]}
    )

    assert [p["name"] for p in logged_in.get("/api/policies").json()] == ["Appchi - kafka"]
