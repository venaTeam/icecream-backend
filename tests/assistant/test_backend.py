"""The assistant's reads, as the signed-in person: Icecream's rule cache and folder View filter."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.assistant.backend import (
    FOLDER_NOT_FOUND_MESSAGE,
    NOT_A_FOLDER_URL,
    RULE_NOT_FOUND_MESSAGE,
    IcecreamBackend,
    ToolError,
)
from icecream.assistant.evidence.cache import PreviewCache
from icecream.assistant.runtime import AssistantRuntime
from icecream.assistant.tools import Toolbox
from icecream.deps import Caller, Services
from icecream.errors import DatabaseUnavailableError
from icecream.grafana.access import ViewCache
from icecream.links import LinkedTeam
from icecream.progress import PACE_WEEKS
from icecream.session.middleware import COOKIE_NAME, read_session_id
from icecream.session.store import SessionStore
from icecream.teams import TEAM_NOT_FOUND, TeamRecord
from icecream.weekly import MigratedWeek, Week
from tests.conftest import (
    ADMIN_TOKEN,
    COMPLIANCE,
    COMPLIANT_LABELS,
    GRAFANA,
    RULES,
    SCHEMA,
    USERNAME,
    FakeClock,
    grafana_rule,
    mock_permissions,
    mock_ruler,
    mock_schema,
)
from tests.fixtures.mock_checkout import RULES as CHECKOUT_RULES
from tests.test_permissions import grant
from tests.test_team_rules import (
    FOLDER_OF,
    FOLDER_TITLES,
    TEAM_FOLDERS,
    FakeTeams,
    FakeWeekly,
    alert_record,
    groups,
    team,
)

pytestmark = pytest.mark.anyio

# The logged-in person is in team 7 (`mock_login`).
VIEW = [grant("View", teamId=7, team="ops")]
HIDDEN = [grant("Edit", teamId=99, team="other")]
PERMISSIONS = f"{GRAFANA}/api/access-control/folders"
EVALUATE = f"{COMPLIANCE}/api/v1/evaluate"
BACKTEST = f"{GRAFANA}/api/v1/rule/backtest"
EVAL = f"{GRAFANA}/api/v1/eval"
EVALUATION = {
    "rule_uid": "o1",
    "rule_title": "Kafka lag",
    "folder_uid": "f1",
    "standard_version": "0.1.0",
    "overall_status": "NON_COMPLIANT",
    "migrated": True,  # the service's flag: never the answer (LM-1)
    "fields": [
        {
            "name": "site",
            "location": "label",
            "status": "NON_COMPLIANT",
            "observed_value": None,
            "expected_value": None,
            "default_value": None,
            "reason_code": "MISSING_REQUIRED_FIELD",
            "message": "site is required",
        }
    ],
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def services(app: FastAPI) -> Services:
    return app.state.services  # type: ignore[no-any-return]


@pytest.fixture
def caller(logged_in: TestClient, store: SessionStore, services: Services) -> Caller:
    """The Caller of the logged-in session, as `require_session` builds it."""
    cookie = f"{COOKIE_NAME}={logged_in.cookies[COOKIE_NAME]}"
    sid = read_session_id(cookie, services.settings.session_secret)
    assert sid is not None
    data = store.get(sid)
    assert data is not None and data.login == USERNAME
    return Caller(session=None, data=data)  # type: ignore[arg-type]


@pytest.fixture
def backend(app: FastAPI, services: Services, caller: Caller) -> IcecreamBackend:
    runtime: AssistantRuntime = app.state.assistant
    return IcecreamBackend(services, caller, runtime.grafana)


def fresh(app: FastAPI, caller: Caller) -> IcecreamBackend:
    """The next turn's backend."""
    return IcecreamBackend(app.state.services, caller, app.state.assistant.grafana)


async def failure_of(call: Any) -> ToolError:
    with pytest.raises(ToolError) as excinfo:
        await call
    return excinfo.value


def labelled_rule(uid: str, folder: str, **labels: str) -> dict[str, Any]:
    return {**grafana_rule(uid, uid, folder=folder), "labels": labels}


def mock_list(
    mock: respx.MockRouter, rules: list[dict[str, Any]], *folders: str
) -> tuple[respx.Route, respx.Route | None]:
    """Each folder's rules and title, as a folder read sees them. No full list is mocked: a read
    of it fails the test."""
    return mock_ruler(mock, rules, {f: f for f in folders})


def team_folders(services: Services, *folders: str) -> None:
    """Team t1's folders."""
    services.teams.folders = list(folders)  # type: ignore[attr-defined]


def record(services: Services, original: str, copy: str, folder: str = "f1") -> None:
    services.registry.record_migration(
        original_uid=original,
        original_title=original,
        created_uid=copy,
        created_title=f"{copy}-v2",
        folder_uid=folder,
        deleted_original=False,
        created_via="clone",
        migrated_by=USERNAME,
    )


# One rule or folder: the View check first, and one answer for hidden and missing.


async def test_a_rule_in_a_hidden_folder_reads_as_not_found(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/r1").respond(json=grafana_rule("r1", "Kafka lag", folder="secret"))
    mock_permissions(mock, [], folder="secret")  # no View
    hidden = await failure_of(backend.rule_definition(f"{GRAFANA}/alerting/grafana/r1/view", None))
    mock.get(f"{RULES}/r2").respond(404)
    missing = await failure_of(backend.rule_definition(f"{GRAFANA}/alerting/grafana/r2/view", None))
    assert (hidden.message, hidden.code) == (missing.message, missing.code)
    assert (hidden.message, hidden.code) == (RULE_NOT_FOUND_MESSAGE, "RULE_NOT_FOUND")


async def test_another_teams_grant_is_no_view(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock_permissions(mock, HIDDEN)
    assert (await failure_of(backend.check_rule("o1"))).code == "RULE_NOT_FOUND"


async def test_a_check_that_cannot_be_made_is_upstream_not_not_found(
    backend: IcecreamBackend, mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock_permissions(mock, VIEW).respond(500, text="secret body")
    mock.get(f"{GRAFANA}/api/folders/f1").respond(json={"uid": "f1", "title": "Kafka"})
    with caplog.at_level(logging.WARNING):
        error = await failure_of(backend.rule_definition("o1", None))
    assert error.code == "UPSTREAM_ERROR"
    lookup = [r for r in caplog.records if "[assistant] lookup failed" in r.getMessage()]
    assert lookup and all(r.exc_info is None for r in lookup)
    assert "secret body" not in caplog.text


async def test_a_rule_with_no_folder_is_not_found_without_a_check(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/o1").respond(json={**grafana_rule("o1", "Kafka lag"), "folderUID": ""})
    checks = mock.get(url__startswith=PERMISSIONS).respond(json=VIEW)
    assert (await failure_of(backend.rule_definition("o1", None))).code == "RULE_NOT_FOUND"
    assert checks.call_count == 0


async def test_check_rule_asks_the_compliance_service_only_after_the_view_check(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock_permissions(mock, HIDDEN)
    evaluate_route = mock.post(EVALUATE).respond(json=EVALUATION)
    assert (await failure_of(backend.check_rule("o1"))).code == "RULE_NOT_FOUND"
    assert evaluate_route.call_count == 0


async def test_check_rule_returns_fields_and_icecreams_migrated(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock_permissions(mock, VIEW)
    mock.post(EVALUATE).respond(json=EVALUATION)
    result = await backend.check_rule(f"{GRAFANA}/alerting/grafana/o1/view")
    assert result["overall_status"] == "NON_COMPLIANT"
    assert result["fields"][0]["reason_code"] == "MISSING_REQUIRED_FIELD"
    assert "default_value" not in result["fields"][0]
    assert result["migrated"] is False  # no live copy, whatever the service says
    assert result["v2_rule_url"] is None
    record(services, "o1", "copy")
    mock.get(f"{RULES}/copy").respond(json=grafana_rule("copy", "Kafka lag-v2", compliant=True))
    migrated = await backend.check_rule("o1")
    # The copy's link, so the answer can name it (eval A3).
    assert (migrated["migrated"], migrated["v2_rule_url"]) == (
        True,
        f"{GRAFANA}/alerting/grafana/copy/view",
    )


async def test_check_rule_gives_no_link_to_a_copy_in_a_hidden_folder(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock_permissions(mock, VIEW)
    mock_permissions(mock, HIDDEN, folder="secret")
    mock.post(EVALUATE).respond(json=EVALUATION)
    record(services, "o1", "copy", folder="secret")
    mock.get(f"{RULES}/copy").respond(json=grafana_rule("copy", "Kafka lag-v2", compliant=True))
    result = await backend.check_rule("o1")
    assert (result["migrated"], result["v2_rule_url"]) == (True, None)


async def test_check_rule_invalid_url(backend: IcecreamBackend) -> None:
    assert (await failure_of(backend.check_rule("hello world"))).code == "INVALID_URL"


async def test_dashboard_link_is_not_found_with_guidance(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/dashboard").respond(404, json={"message": "not found"})
    error = await failure_of(backend.check_rule(f"{GRAFANA}/d/abc/dashboard"))
    assert error.code == "RULE_NOT_FOUND"
    assert "/alerting/grafana/" in error.message


async def test_compliance_failure_is_a_tool_error_without_its_text(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock_permissions(mock, VIEW)
    mock.post(EVALUATE).respond(500, json={"message": "engine down: grafana said xyz"})
    error = await failure_of(backend.check_rule("o1"))
    assert error.code == "COMPLIANCE_ERROR"
    assert "xyz" not in error.message


async def test_rule_definition_maps_fields(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    rule = {
        **grafana_rule("o1", "Kafka lag"),
        "for": "5m",
        "data": [{"refId": "A", "datasourceUid": "prom", "model": {"expr": "up"}}],
    }
    mock.get(f"{RULES}/o1").respond(json=rule)
    mock_permissions(mock, VIEW)
    result = await backend.rule_definition("o1", None)
    assert result["for"] == "5m"
    assert result["title"] == "Kafka lag"
    assert result["folder_uid"] == "f1"
    assert result["queries"] == [{"ref_id": "A", "datasource_uid": "prom", "model": {"expr": "up"}}]


class Verdicts:
    """The weekly reader's two reads the weekly review makes: the team's newest week, then the
    rule's verdicts in it."""

    def __init__(self, week: Week | None, error: Exception | None = None) -> None:
        self.newest, self.error = week, error
        self.asked: list[tuple[str, str]] = []

    def week(self, team_id: str, key: date | None) -> Week | None:
        self.asked.append(("week", team_id))
        if self.error is not None:
            raise self.error
        return self.newest

    def verdicts(self, run_id: str, rule_uid: str) -> dict[str, Any]:
        self.asked.append((run_id, rule_uid))
        return {"alerts": 9, "checked": 7, "problems": {"generic_message": 5, "flapping": 3}}


NEWEST = Week(
    "run-9",
    datetime(2026, 11, 23, tzinfo=UTC),
    datetime(2026, 11, 30, tzinfo=UTC),
    date(2026, 11, 30),
)


async def definition_with(
    backend: IcecreamBackend,
    mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    weekly: Verdicts,
    team: str | None,
) -> dict[str, Any]:
    monkeypatch.setattr(backend._services, "weekly", weekly)
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Orders consumer lag"))
    mock_permissions(mock, VIEW)
    return await backend.rule_definition("o1", team)


async def test_rule_definition_carries_the_weekly_review(
    backend: IcecreamBackend, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V2-9: the verdicts on the rule's alerts in the open team's newest week."""
    weekly = Verdicts(NEWEST)
    result = await definition_with(backend, mock, monkeypatch, weekly, "t1")

    assert result["weekly_review"] == {
        "week_end": "2026-11-30",
        "alerts": 9,
        "checked": 7,
        "problems": {"generic_message": 5, "flapping": 3},
    }
    assert weekly.asked == [("week", "t1"), ("run-9", "o1")]


async def test_a_large_rule_keeps_its_weekly_review_when_the_tool_cuts_the_result(
    backend: IcecreamBackend, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TX-49 tells the model the review is there: the tool keeps the first 12,000 characters of a
    large definition, so the review comes before the keys that can be large (the queries)."""
    monkeypatch.setattr(backend._services, "weekly", Verdicts(NEWEST))
    large = {"refId": "A", "datasourceUid": "prom", "model": {"expr": "up" * 15_000}}
    mock.get(f"{RULES}/o1").respond(
        json={**grafana_rule("o1", "Orders consumer lag"), "data": [large]}
    )
    mock_permissions(mock, VIEW)

    outcome = await Toolbox(backend, SCHEMA, team="t1").run(
        "get_rule_definition", '{"rule_url": "o1"}'
    )

    assert outcome.content["truncated"] is True  # the rule is over the limit
    assert '"weekly_review": {"week_end": "2026-11-30"' in outcome.content["partial"]


async def test_weekly_review_is_none_without_a_team(
    backend: IcecreamBackend, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    weekly = Verdicts(NEWEST)
    result = await definition_with(backend, mock, monkeypatch, weekly, None)

    assert result["weekly_review"] is None and result["title"] == "Orders consumer lag"
    assert weekly.asked == []


async def test_weekly_review_is_none_without_a_week_or_when_the_read_fails(
    backend: IcecreamBackend, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A team with no published week has no review; a failed read leaves the definition whole."""
    assert (await definition_with(backend, mock, monkeypatch, Verdicts(None), "t1"))[
        "weekly_review"
    ] is None
    failed = Verdicts(NEWEST, error=DatabaseUnavailableError())
    result = await definition_with(backend, mock, monkeypatch, failed, "t1")
    assert result["weekly_review"] is None and result["title"] == "Orders consumer lag"


async def test_evidence_for_a_hidden_rule_never_reaches_the_preview(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock_permissions(mock, HIDDEN)
    group = mock.get(f"{GRAFANA}/api/v1/provisioning/folder/f1/rule-groups/g").respond(
        json={"rules": []}
    )
    preview = mock.post(EVAL).respond(json={"results": {}})
    error = await failure_of(backend.evidence("o1"))
    assert error.code == "RULE_NOT_FOUND"
    assert not group.called and not preview.called


async def test_evidence_previews_with_the_service_account(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock_schema(mock)
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock_permissions(mock, VIEW)
    mock.get(f"{GRAFANA}/api/v1/provisioning/folder/f1/rule-groups/g").respond(json={"rules": []})
    preview = mock.post(EVAL).respond(json={"results": {}})
    evidence = await backend.evidence("o1")
    assert evidence.rule_uid == "o1" and evidence.query_unavailable == "no_series"
    assert preview.calls.last.request.headers["Authorization"] == f"Bearer {ADMIN_TOKEN}"


# A folder


async def test_folder_scan_caps_and_notes(backend: IcecreamBackend, mock: respx.MockRouter) -> None:
    mock_schema(mock)
    mock_permissions(mock, VIEW)
    rules = [grafana_rule(f"r{i}", f"Rule {i}") for i in range(60)]
    rules.append(grafana_rule("v2", "Good rule", compliant=True))
    mock_list(mock, rules, "f1")
    result = await backend.folder_scan(f"{GRAFANA}/dashboards/f/f1/")
    assert result["v1_total"] == 60
    assert len(result["v1"]) == 50
    assert result["counts"] == {"v1": 60, "v2": 1}
    assert set(result["v1"][0]) == {"title", "rule_url", "missing_fields", "migrated"}
    # Yarin approved this text on 2026-12-03 (final-review.md, "Texts for Yarin", item 8).
    assert result["note"] == (
        "Quick scan by Icecream, not the compliance engine. "
        "Run check_rule for an exact verdict on a rule."
    )
    assert "migration tool" not in result["note"]


async def test_review_folder_reads_one_folder(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    """One read of the folder's rules: no full list, nor the team's other folders."""
    team_folders(services, "kafka-ops", "orders")
    mock_schema(mock)
    mock_permissions(mock, VIEW, folder="kafka-ops")
    ruler, titles = mock_list(
        mock,
        [
            grafana_rule("kafka-broker-down", "Broker down", folder="kafka-ops"),
            grafana_rule("orders-consumer-lag", "Consumer lag", folder="orders"),
        ],
        "kafka-ops",
        "orders",
    )
    result = await backend.folder_scan("kafka-ops")
    assert [rule["title"] for rule in result["v1"]] == ["Broker down"]
    assert [call.request.url.path.rsplit("/", 1)[1] for call in ruler.calls] == ["kafka-ops"]
    assert titles is not None and not titles.called


async def test_folder_scan_splits_as_the_screens_do(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    """V2 is the operator label (ST-1), not "every field passes"."""
    mock_schema(mock)
    mock_permissions(mock, VIEW)
    routed = {**grafana_rule("routed", "Routed"), "labels": {"Appchi - ops": "true"}}
    mock_list(mock, [routed, grafana_rule("plain", "Plain")], "f1")
    result = await backend.folder_scan("f1")
    assert result["counts"] == {"v1": 1, "v2": 1}
    assert result["v1"][0]["title"] == "Plain"
    assert result["v1"][0]["missing_fields"] == [
        "Send-Alert",
        "Appchi-$operator",
        "component",
        "message",
    ]


async def test_folder_scan_marks_migrated_from_live_copies(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    mock_schema(mock)
    mock_permissions(mock, VIEW)
    copy = grafana_rule("copy", "Moved-v2", compliant=True)
    rules = [grafana_rule("moved", "Moved"), grafana_rule("gone", "Gone"), copy]
    mock_list(mock, rules, "f1")
    record(services, "moved", "copy")
    record(services, "gone", "deleted-copy")  # its copy is not live: not migrated
    result = await backend.folder_scan("f1")
    assert [(r["title"], r["migrated"]) for r in result["v1"]] == [("Gone", False), ("Moved", True)]
    statuses = {item["title"]: item["status"] for item in result["checklist"]["items"]}
    assert statuses == {"Gone": "needs_fields", "Moved": "migrated", "Moved-v2": "v2"}


async def test_folder_scan_a_copy_in_another_folder_counts_unless_icecream_deleted_it(
    backend: IcecreamBackend,
    services: Services,
    mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The folder read doesn't hold a copy made elsewhere: it lives, unless Icecream deleted it
    (as the team screens decide)."""
    mock_schema(mock)
    mock_permissions(mock, VIEW)
    mock_list(mock, [grafana_rule("moved", "Moved"), grafana_rule("dropped", "Dropped")], "f1")
    record(services, "moved", "copy", folder="elsewhere")
    record(services, "dropped", "dropped-copy", folder="elsewhere")
    monkeypatch.setattr(
        services.rule_changes, "deleted_uids", lambda uids: {"dropped-copy"} & set(uids)
    )
    result = await backend.folder_scan("f1")
    assert {r["title"]: r["migrated"] for r in result["v1"]} == {"Moved": True, "Dropped": False}


async def test_folder_scan_reads_the_registry_off_the_event_loop(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    mock_schema(mock)
    mock_permissions(mock, VIEW)
    mock_list(mock, [grafana_rule("o1", "Kafka lag")], "f1")
    loop_thread: list[bool] = []
    original = services.registry.migrations_for

    def spy(uids: Any) -> Any:
        try:
            asyncio.get_running_loop()
            loop_thread.append(True)
        except RuntimeError:
            loop_thread.append(False)
        return original(uids)

    services.registry.migrations_for = spy  # type: ignore[method-assign]
    await backend.folder_scan("f1")
    assert loop_thread == [False]


async def test_checklist_caps_and_orders(backend: IcecreamBackend, mock: respx.MockRouter) -> None:
    mock_schema(mock)
    mock_permissions(mock, VIEW)
    rules = [grafana_rule(f"r{i:03d}", f"Rule {i}") for i in range(110)]
    rules.insert(0, grafana_rule("good", "Good rule", compliant=True))
    mock_list(mock, rules, "f1")
    result = await backend.folder_scan(f"{GRAFANA}/dashboards/f/f1/")
    checklist = result["checklist"]
    assert checklist["folder_uid"] == "f1"
    assert checklist["total"] == 111
    assert len(checklist["items"]) == 100
    first = checklist["items"][0]
    assert first["status"] == "needs_fields"
    assert first["missing"]
    assert set(first) == {"title", "rule_url", "status", "missing"}


async def test_folder_scan_hidden_and_missing_read_the_same(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock_permissions(mock, HIDDEN)
    mock.get(f"{PERMISSIONS}/nope").respond(404)
    hidden = await failure_of(backend.folder_scan(f"{GRAFANA}/dashboards/f/f1/"))
    missing = await failure_of(backend.folder_scan(f"{GRAFANA}/dashboards/f/nope/"))
    assert (hidden.message, hidden.code) == (missing.message, missing.code)
    assert (hidden.message, hidden.code) == (FOLDER_NOT_FOUND_MESSAGE, "FOLDER_NOT_FOUND")
    assert "/dashboards/f/" in hidden.message


async def test_folder_scan_bad_url(backend: IcecreamBackend) -> None:
    assert (await failure_of(backend.folder_scan("hello world"))).code == "INVALID_URL"
    # Another Grafana's folder link is not this one's folder. Yarin approved the text on
    # 2026-12-03 (final-review.md, "Texts for Yarin", item 9).
    other = "https://elsewhere.test/dashboards/f/f1/"
    refused = await failure_of(backend.folder_scan(other))
    assert refused.code == "INVALID_URL"
    assert refused.message == (
        f"That folder link is not on this Grafana. Send a link from {GRAFANA} or the folder's UID."
    )
    assert "Could not parse folder UID" not in refused.message
    # Text that is no link at all, and a bad path on this Grafana, keep the parse message.
    for text in ("hello world", f"{GRAFANA}/nope"):
        assert (await failure_of(backend.folder_scan(text))).message == NOT_A_FOLDER_URL


# The team's rules: its folders only, and of them those the person may View.


async def test_known_values_read_only_the_teams_folders(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    folders = ("kafka-ops", "orders")
    team_folders(services, *folders)
    ruler, titles = mock_list(
        mock,
        [
            labelled_rule("kafka-broker-down", "kafka-ops", site="kafka-eu"),
            labelled_rule("orders-consumer-lag", "orders", site="kafka-eu"),
            labelled_rule("elsewhere", "payments", site="not-the-teams"),
        ],
        *folders,
        "payments",
    )
    for folder in folders:
        mock_permissions(mock, VIEW, folder=folder)
    values = await backend.known_values("t1")
    assert values["site"] == [{"value": "kafka-eu", "count": 2}]
    # One rules read and one title read a folder, each of the team's folders only.
    assert titles is not None
    assert ruler.call_count == titles.call_count == len(folders)
    read = {call.request.url.path.rsplit("/", 1)[1] for call in [*ruler.calls, *titles.calls]}
    assert read == set(folders)


async def test_known_values_of_an_unknown_team_are_empty(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    assert (await backend.known_values("t2"))["site"] == []


async def test_known_values_come_only_from_viewable_rules(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    team_folders(services, "f1", "secret")
    mock_list(
        mock,
        [
            labelled_rule("a", "f1", **{"Appchi - ops": "true", "site": "kafka-eu"}),
            labelled_rule("b", "f1", site="kafka-eu", application="checkout-api"),
            labelled_rule("c", "secret", **{"Appchi - other-vendor": "true", "site": "hidden"}),
        ],
        "f1",
        "secret",
    )
    mock_permissions(mock, VIEW, folder="f1")
    mock_permissions(mock, HIDDEN, folder="secret")
    assert [rule.uid for rule in await backend.viewable_rules("t1")] == ["a", "b"]
    values = await backend.known_values("t1")
    assert values["site"] == [{"value": "kafka-eu", "count": 2}]
    assert values["application"] == [{"value": "checkout-api", "count": 1}]
    assert values["component"] == []
    assert [rule.uid for rule in await backend.viewable_rules("t1")] == ["a", "b"]


async def test_a_failed_view_check_hides_the_folder(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    team_folders(services, "f1", "f2")
    mock_list(
        mock,
        [labelled_rule("a", "f1", site="kafka-eu"), labelled_rule("b", "f2", site="hidden-site")],
        "f1",
        "f2",
    )
    mock_permissions(mock, VIEW, folder="f1")
    mock_permissions(mock, VIEW, folder="f2").respond(500)
    values = await backend.known_values("t1")
    assert [v["value"] for v in values["site"]] == ["kafka-eu"]


async def test_caps_and_sorts_values(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    team_folders(services, "f1")
    rules = [labelled_rule(f"r{i}", "f1", site=f"site-{i:02d}") for i in range(40)]
    rules += [labelled_rule("x1", "f1", site="site-39"), labelled_rule("x2", "f1", site="site-39")]
    mock_list(mock, rules, "f1")
    mock_permissions(mock, VIEW, folder="f1")
    sites = (await backend.known_values("t1"))["site"]
    assert len(sites) == 30
    assert sites[0] == {"value": "site-39", "count": 3}
    assert sites[1] == {"value": "site-00", "count": 1}


async def test_many_folders_are_checked_once_each(
    app: FastAPI,
    backend: IcecreamBackend,
    services: Services,
    caller: Caller,
    mock: respx.MockRouter,
) -> None:
    folders = [f"f{n:03d}" for n in range(300)]
    team_folders(services, *folders)
    mock_list(mock, [labelled_rule(f"r{f}", f, site="kafka-eu") for f in folders], *folders)
    calls = {"in_flight": 0, "peak": 0, "total": 0}

    async def answer(request: httpx.Request) -> httpx.Response:
        calls["in_flight"] += 1
        calls["total"] += 1
        calls["peak"] = max(calls["peak"], calls["in_flight"])
        await asyncio.sleep(0.001)
        calls["in_flight"] -= 1
        return httpx.Response(200, json=VIEW)

    mock.get(url__startswith=PERMISSIONS).mock(side_effect=answer)
    assert (await backend.known_values("t1"))["site"] == [{"value": "kafka-eu", "count": 300}]
    # The next turn, inside the View cache's 30 s.
    assert len(await fresh(app, caller).viewable_rules("t1")) == 300
    assert calls["peak"] <= 8 and calls["total"] == 300


async def test_the_viewable_rules_are_read_once_per_backend(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter, clock: FakeClock
) -> None:
    team_folders(services, "f1")
    mock_list(mock, [labelled_rule("a", "f1", site="kafka-eu")], "f1")
    checks = mock_permissions(mock, VIEW, folder="f1")
    await backend.known_values("t1")
    clock.advance(60)  # past the View cache: the backend still holds its answer
    await backend.viewable_rules("t1")
    assert checks.call_count == 1


async def test_team_operators_are_the_admins_mapping(
    app: FastAPI, backend: IcecreamBackend
) -> None:
    """The open team's v2 operators from `team_operators`, in order; none for another team."""
    assert await backend.team_operators("t1") == ["Appchi - ops"]
    assert await backend.team_operators("t2") == []


async def test_with_a_rule_only_the_operator_of_its_copy(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    """The operator migrate gives the copy (`copy_operator`): a linked LVL2 team's when the rule
    carries its V1 operator, the team's own otherwise, none when migrate would refuse. A V2 rule
    has no copy: the team's mapping, as with no rule."""
    for uid, operator in (("cloud", "CLOUD-OPS"), ("kafka", "KAFKA")):
        mock.get(f"{RULES}/{uid}").respond(json=labelled_rule(uid, "f1", operator=operator))
    mock.get(f"{RULES}/v2").respond(json=labelled_rule("v2", "f1", **{"Appchi - x": "true"}))
    mock_permissions(mock, VIEW)
    teams: Any = services.teams
    ops = TeamRecord(
        team_id="ops",
        name="Cloud Ops",
        v1_operators=["CLOUD-OPS"],
        v2_operators=["Appchi - cloud-ops"],
        folders=[],
        version=1,
        level="L2",
        links=[],
        folder_uids=[],
    )
    teams.l2 = [LinkedTeam(ops, ())]
    assert await backend.team_operators("t1", "cloud") == ["Appchi - cloud-ops"]
    assert await backend.team_operators("t1", "kafka") == ["Appchi - ops"]
    assert await backend.team_operators("t1", "v2") == ["Appchi - ops"]
    teams.l2 = [LinkedTeam(ops.model_copy(update={"v2_operators": []}), ())]
    assert await backend.team_operators("t1", "cloud") == []


@pytest.fixture
def checkout(
    services: Services, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> tuple[FakeWeekly, FakeTeams, tuple[respx.Route, respx.Route | None]]:
    """The Checkout team of tests/test_team_rules.py, its weekly reader and its store faked, and
    Grafana as a team read sees it: each folder's rules and title, no full list, no View check."""
    weekly, teams = FakeWeekly(groups()), FakeTeams(team(*TEAM_FOLDERS))
    monkeypatch.setattr(services, "weekly", weekly)
    monkeypatch.setattr(services, "teams", teams)
    rules = [
        grafana_rule(m.uid, m.title, folder=FOLDER_OF.get(k.removesuffix("-v2"), "ckt-api"))
        | ({"labels": {"Appchi - x": "true"}} if m.facts.schema == "v2" else {})
        for k, m in CHECKOUT_RULES.items()
    ]
    return weekly, teams, mock_ruler(mock, rules, FOLDER_TITLES)


async def test_team_progress_reads_the_team_as_the_screens_do(
    backend: IcecreamBackend,
    checkout: tuple[FakeWeekly, FakeTeams, tuple[respx.Route, respx.Route | None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V2-5 glue: the team's rules and its weeks' migrations, read as the Overview reads them; the
    numbers are progress.py's (tests/test_progress.py)."""
    weekly, _, _ = checkout
    asked: list[tuple[str, int | None]] = []

    def migrated_weeks(team_id: str, newest: int | None = None) -> list[MigratedWeek]:
        asked.append((team_id, newest))
        return [MigratedWeek(NEWEST.ref(True), 4)]

    monkeypatch.setattr(weekly, "migrated_weeks", migrated_weeks, raising=False)

    found = await backend.team_progress("checkout")

    assert found["migrated_this_week"] == 4 and found["v1_left"] > 0
    assert found["recent_weeks"] == [{"week_end": "2026-11-30", "rules_migrated": 4}]
    assert found["steps"] == [{"kind": "delete_lane", "count": 1}]
    assert asked == [("checkout", PACE_WEEKS)]  # the pace's weeks only


async def test_team_progress_reads_only_the_teams_folders(
    backend: IcecreamBackend,
    checkout: tuple[FakeWeekly, FakeTeams, tuple[respx.Route, respx.Route | None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The thin-MVP rule: the team's own folders, a rules read and a title read each, and nothing
    else (an unmocked call, a full list or a View check, fails the test)."""
    weekly, _, (ruler, titles) = checkout
    monkeypatch.setattr(weekly, "migrated_weeks", lambda *_: [], raising=False)

    await backend.team_progress("checkout")

    assert titles is not None
    assert ruler.call_count + titles.call_count <= 2 * len(TEAM_FOLDERS)
    read = {call.request.url.path.rsplit("/", 1)[1] for call in [*ruler.calls, *titles.calls]}
    assert read == set(TEAM_FOLDERS)


async def test_team_progress_of_a_team_that_is_gone(
    backend: IcecreamBackend,
    checkout: tuple[FakeWeekly, FakeTeams, tuple[respx.Route, respx.Route | None]],
) -> None:
    checkout[1].current = None
    error = await failure_of(backend.team_progress("checkout"))
    assert (error.code, error.message) == ("NO_TEAM", TEAM_NOT_FOUND)


# The migration target


async def test_migration_target(backend: IcecreamBackend, mock: respx.MockRouter) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock.get(f"{RULES}/v2").respond(json=grafana_rule("v2", "Good", compliant=True))
    mock_list(mock, [grafana_rule("o1", "Kafka lag")], "f1")
    mock_permissions(mock, VIEW)
    target = await backend.migration_target(f"{GRAFANA}/alerting/grafana/o1/view")
    assert target == {
        "rule_uid": "o1",
        "rule_title": "Kafka lag",
        "folder_uid": "f1",
        "rule_url": f"{GRAFANA}/alerting/grafana/o1/view",
        "updated": "2026-01-01T00:00:00Z",
        "migrated": False,
        "is_v2": False,
        "original_annotations": {},
        "existing_v2": None,
    }
    assert (await backend.migration_target("v2"))["is_v2"] is True


async def test_migration_target_is_v2_by_the_operator_label(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    """A rule that already sends to V2 but misses fields is V2: migrate refuses it (A4)."""
    routed = {**grafana_rule("o1", "Kafka lag"), "labels": {"Appchi - ops": "true"}}
    mock.get(f"{RULES}/o1").respond(json=routed)
    mock_list(mock, [routed], "f1")
    mock_permissions(mock, VIEW)
    assert (await backend.migration_target("o1"))["is_v2"] is True


async def test_migration_target_reports_updated_migrated_and_a_taken_title(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    original = {**grafana_rule("o1", "Kafka lag"), "annotations": {"summary": "Lag is high"}}
    mock.get(f"{RULES}/o1").respond(json=original)
    mock_list(mock, [original, grafana_rule("hand", "Kafka lag-v2")], "f1")
    mock.get(f"{RULES}/copy").respond(json=grafana_rule("copy", "Kafka lag-v2", compliant=True))
    mock_permissions(mock, VIEW)
    record(services, "o1", "copy", folder="elsewhere")
    target = await backend.migration_target("o1")
    assert target["updated"] == "2026-01-01T00:00:00Z"
    assert target["migrated"] is True
    assert target["existing_v2"] == {
        "title": "Kafka lag-v2",
        "rule_url": f"{GRAFANA}/alerting/grafana/hand/view",
    }
    assert target["original_annotations"] == {"summary": "Lag is high"}


async def test_existing_v2_reads_one_folder(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    """The title check reads the rule's own folder, once: never the full list (GR-3)."""
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag", folder="kafka-ops"))
    mock_permissions(mock, VIEW, folder="kafka-ops")
    ruler, _ = mock_list(
        mock,
        [
            grafana_rule("o1", "Kafka lag", folder="kafka-ops"),
            grafana_rule("hand", "Kafka lag-v2", folder="kafka-ops"),
            grafana_rule("other", "Kafka lag-v2", folder="orders"),
        ],
        "kafka-ops",
        "orders",
    )
    target = await backend.migration_target("o1")
    assert target["existing_v2"] == {
        "title": "Kafka lag-v2",
        "rule_url": f"{GRAFANA}/alerting/grafana/hand/view",
    }
    assert [call.request.url.path.rsplit("/", 1)[1] for call in ruler.calls] == ["kafka-ops"]


async def test_migration_target_a_copy_check_that_fails_is_upstream(
    backend: IcecreamBackend, services: Services, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock.get(f"{RULES}/copy").respond(500)
    mock_permissions(mock, VIEW)
    record(services, "o1", "copy")
    assert (await failure_of(backend.migration_target("o1"))).code == "UPSTREAM_ERROR"


DATASOURCE_PERMISSIONS = f"{GRAFANA}/api/access-control/datasources"
FRONTEND_SETTINGS = f"{GRAFANA}/api/frontend/settings"


def mock_edition(mock: respx.MockRouter, edition: str = "Open Source") -> respx.Route:
    """Grafana's edition, as `/api/frontend/settings` gives it (12.3.0 OSS: "Open Source")."""
    return mock.get(FRONTEND_SETTINGS).respond(
        json={"buildInfo": {"edition": edition, "version": "13.2.4"}}
    )


# The dry run (behind ASSISTANT_DRY_RUN_ENABLED; with the service account, Yarin 2026-12-03)

THRESHOLD_RULE = {
    **grafana_rule("t1", "Kafka lag"),
    "condition": "C",
    "for": "5m",
    "data": [
        {"refId": "A", "datasourceUid": "prom", "model": {"expr": "lag"}},
        {
            "refId": "C",
            "datasourceUid": "__expr__",
            "model": {
                "type": "threshold",
                "expression": "A",
                "conditions": [{"evaluator": {"params": [80], "type": "gt"}}],
            },
        },
    ],
}


def backtest_frame(states: list[str]) -> dict[str, Any]:
    return {
        "schema": {
            "fields": [
                {"name": "Time", "type": "time"},
                {"type": "string", "labels": {"instance": "a", "team": "ops"}},
            ]
        },
        "data": {"values": [[1_764_000_000_000 + i * 60_000 for i in range(len(states))], states]},
    }


def mock_dry_run_rule(mock: respx.MockRouter) -> None:
    mock.get(f"{RULES}/t1").respond(json=THRESHOLD_RULE)
    mock_permissions(mock, VIEW)
    mock.get(f"{DATASOURCE_PERMISSIONS}/prom").respond(404)  # Grafana OSS
    mock_edition(mock)
    mock.get(f"{GRAFANA}/api/v1/provisioning/folder/f1/rule-groups/g").respond(
        json={"interval": 60}
    )


async def test_dry_run_compares_v1_and_v2(backend: IcecreamBackend, mock: respx.MockRouter) -> None:
    mock_dry_run_rule(mock)
    bodies: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        threshold = body["data"][1]["model"]["conditions"][0]["evaluator"]["params"][0]
        # V1 (80) fires twice; V2 (90) only once.
        # Incidents 10 intervals apart, well outside the 2-interval tolerance.
        states = ["Alerting"] + ["Normal"] * 9 + ["Alerting", "Normal"]
        if threshold == 90:
            states = ["Alerting"] + ["Normal"] * 11
        return httpx.Response(200, json=backtest_frame(states))

    mock.post(BACKTEST).mock(side_effect=answer)
    # A shorter wait, so no V1 incident is left out as "shorter than the new wait".
    result = await backend.dry_run("t1", threshold=90, for_="2m")
    assert result["condition"] == {
        "threshold": {"from": 80.0, "to": 90.0, "comparison": "gt"},
        "for": {"from": "5m", "to": "2m"},
    }
    dry_run = result["dry_run"]
    assert (dry_run["verdict"], dry_run["matched"]) == ("missed", 1)
    assert (dry_run["v1"]["incidents"], dry_run["v2"]["incidents"]) == (2, 1)
    assert dry_run["interval_seconds"] == 60
    assert (dry_run["missed"], dry_run["extra"], dry_run["ignored_short"]) == (1, 0, 0)
    assert sorted(b["for"] for b in bodies) == ["2m", "5m"]
    assert all(b["interval"] == "60s" for b in bodies)


async def test_dry_run_without_changes_has_no_condition(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock_dry_run_rule(mock)
    mock.post(BACKTEST).respond(json=backtest_frame(["Normal"] * 3))
    result = await backend.dry_run("t1", threshold=None, for_=None)
    assert result["condition"] is None
    assert result["dry_run"]["verdict"] == "nothing"


async def test_backtest_switched_off(backend: IcecreamBackend, mock: respx.MockRouter) -> None:
    mock_dry_run_rule(mock)
    mock.post(BACKTEST).respond(404, json={"message": "Backtesting API is not enabled"})
    error = await failure_of(backend.dry_run("t1", threshold=None, for_=None))
    assert error.code == "BACKTEST_DISABLED"


async def test_an_unreadable_rule_group_falls_back_to_60_s_and_says_so(
    backend: IcecreamBackend, mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    mock.get(f"{RULES}/t1").respond(json=THRESHOLD_RULE)
    mock_permissions(mock, VIEW)
    mock.get(f"{DATASOURCE_PERMISSIONS}/prom").respond(404)
    mock_edition(mock)
    mock.get(f"{GRAFANA}/api/v1/provisioning/folder/f1/rule-groups/g").respond(
        500, text="sk-BODY-canary"
    )
    route = mock.post(BACKTEST).respond(json=backtest_frame(["Alerting", "Normal"]))
    await backend.dry_run("t1", threshold=None, for_=None)
    assert json.loads(route.calls.last.request.content)["interval"] == "60s"
    [line] = [r.getMessage() for r in caplog.records if "rule group interval" in r.getMessage()]
    assert line.startswith("[assistant] rule group interval unavailable, using 60 s: ")
    assert "sk-BODY-canary" not in caplog.text


async def test_dry_run_refuses_an_unsafe_threshold(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Kafka lag"))
    mock_permissions(mock, VIEW)
    mock.get(f"{GRAFANA}/api/v1/provisioning/folder/f1/rule-groups/g").respond(
        json={"interval": 60}
    )
    error = await failure_of(backend.dry_run("o1", threshold=90, for_=None))
    assert error.code == "CONDITION_NOT_EDITABLE"


async def test_plain_dry_run_runs_one_backtest(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock_dry_run_rule(mock)
    route = mock.post(BACKTEST).respond(json=backtest_frame(["Alerting", "Normal"]))
    result = await backend.dry_run("t1", threshold=None, for_=None)
    assert route.call_count == 1
    assert result["dry_run"]["verdict"] == "passed"


async def test_backtest_has_its_own_timeout_and_the_service_account(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock_dry_run_rule(mock)
    route = mock.post(BACKTEST).respond(json=backtest_frame(["Normal"]))
    await backend.dry_run("t1", threshold=None, for_=None)
    request = route.calls.last.request
    assert request.extensions["timeout"]["read"] == 60.0
    assert request.headers["Authorization"] == f"Bearer {ADMIN_TOKEN}"


async def test_a_backtest_the_service_account_may_not_run_is_upstream(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock_dry_run_rule(mock)
    mock.post(BACKTEST).respond(403, json={"message": "forbidden"})
    error = await failure_of(backend.dry_run("t1", threshold=None, for_=None))
    assert error.code == "UPSTREAM_ERROR"


async def test_unreadable_frame_is_an_upstream_error(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock_dry_run_rule(mock)
    mock.post(BACKTEST).respond(
        json={"schema": {"fields": [{"name": "Time"}, "x"]}, "data": {"values": [[None], [1]]}}
    )
    error = await failure_of(backend.dry_run("t1", threshold=None, for_=None))
    assert error.code == "UPSTREAM_ERROR"


async def test_raising_the_wait_ignores_short_v1_incidents(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock_dry_run_rule(mock)
    # V1 fires twice for one step (1m, shorter than the new 10m wait); V2 never fires.
    mock.post(BACKTEST).mock(
        side_effect=lambda request: httpx.Response(
            200,
            json=backtest_frame(
                ["Alerting"] + ["Normal"] * 9 + ["Alerting", "Normal"]
                if json.loads(request.content)["for"] == "5m"
                else ["Normal"] * 12
            ),
        )
    )
    result = await backend.dry_run("t1", threshold=None, for_="10m")
    # 1m incidents are shorter than the extra 5m, so both are left out.
    assert (result["dry_run"]["verdict"], result["dry_run"]["ignored_short"]) == ("nothing", 2)


async def test_longer_wait_ignores_by_the_extra_wait(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock_dry_run_rule(mock)

    def answer(request: httpx.Request) -> httpx.Response:
        wait = json.loads(request.content)["for"]
        # V1 (5m) fires for 7 steps; V2 (10m) fires for the last 2 of them.
        states = ["Normal"] + ["Alerting"] * 7 + ["Normal"]
        if wait == "10m":
            states = ["Normal"] * 6 + ["Alerting"] * 2 + ["Normal"]
        return httpx.Response(200, json=backtest_frame(states))

    mock.post(BACKTEST).mock(side_effect=answer)
    result = await backend.dry_run("t1", threshold=None, for_="10m")
    assert (result["dry_run"]["verdict"], result["dry_run"]["ignored_short"]) == ("passed", 0)


async def test_a_hidden_rule_is_never_backtested(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    mock.get(f"{RULES}/t1").respond(json=THRESHOLD_RULE)
    mock_permissions(mock, HIDDEN)
    route = mock.post(BACKTEST).respond(json=backtest_frame(["Normal"]))
    error = await failure_of(backend.dry_run("t1", threshold=None, for_=None))
    assert error.code == "RULE_NOT_FOUND" and not route.called


# The data-source check before a preview or a backtest (EA-4 I4)


def mock_evidence_rule(mock: respx.MockRouter) -> respx.Route:
    """Rule t1 (data source prom, plus an expression) in a folder the person may View; the
    preview's route."""
    mock_schema(mock)
    mock.get(f"{RULES}/t1").respond(json=THRESHOLD_RULE)
    mock_permissions(mock, VIEW)
    mock.get(f"{GRAFANA}/api/v1/provisioning/folder/f1/rule-groups/g").respond(json={"rules": []})
    return mock.post(EVAL).respond(json={"results": {}})


async def test_on_grafana_oss_the_folder_view_check_is_enough(
    app: FastAPI,
    caller: Caller,
    backend: IcecreamBackend,
    mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    preview = mock_evidence_rule(mock)
    checks = mock.get(url__startswith=DATASOURCE_PERMISSIONS).respond(404)  # OSS: no such API
    edition = mock_edition(mock)
    evidence = await backend.evidence("t1")
    await fresh(app, caller).evidence("t1")  # the next turn: asks the API again, not the edition
    assert edition.call_count == 1
    assert preview.called and evidence.query_unavailable == "no_series"
    # Grafana's version is logged with that one read.
    assert capsys.readouterr().err.count("Grafana 13.2.4 (Open Source)") == 1
    # Only the real data source is asked about: never the expression engine.
    assert {c.request.url.path for c in checks.calls} == {"/api/access-control/datasources/prom"}


async def test_a_data_source_the_person_may_not_query_is_never_previewed_or_backtested(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    preview = mock_evidence_rule(mock)
    mock.get(f"{DATASOURCE_PERMISSIONS}/prom").respond(json=[grant("Query", teamId=99)])
    backtest = mock.post(BACKTEST).respond(json=backtest_frame(["Normal"]))
    evidence = await backend.evidence("t1")
    assert (evidence.query, evidence.query_unavailable) == (None, "forbidden")
    error = await failure_of(backend.dry_run("t1", threshold=90, for_=None))
    assert error.code == "FORBIDDEN"
    assert not preview.called and not backtest.called


async def test_a_query_grant_to_the_persons_team_lets_the_preview_run(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    preview = mock_evidence_rule(mock)
    mock.get(f"{DATASOURCE_PERMISSIONS}/prom").respond(json=[grant("Query", teamId=7)])
    assert (await backend.evidence("t1")).query_unavailable == "no_series"
    assert preview.called


async def test_a_data_source_check_that_fails_is_forbidden_and_not_kept(
    backend: IcecreamBackend, mock: respx.MockRouter
) -> None:
    preview = mock_evidence_rule(mock)
    check = mock.get(f"{DATASOURCE_PERMISSIONS}/prom").respond(500, text="sk-BODY-canary")
    assert (await backend.evidence("t1")).query_unavailable == "forbidden"
    assert (await failure_of(backend.dry_run("t1", threshold=90, for_=None))).code == "FORBIDDEN"
    assert not preview.called and check.call_count == 2


async def test_the_data_source_answer_is_kept_per_login(
    app: FastAPI, caller: Caller, mock: respx.MockRouter
) -> None:
    mock_evidence_rule(mock)
    check = mock.get(f"{DATASOURCE_PERMISSIONS}/prom").respond(json=[grant("Query", teamId=7)])
    kept = app.state.assistant.query_access
    for _ in range(2):  # two turns
        backend = IcecreamBackend(app.state.services, caller, app.state.assistant.grafana, kept)
        await backend.evidence("t1")
    assert check.call_count == 1


async def test_a_kept_preview_is_served_only_after_the_view_and_query_checks(
    app: FastAPI, caller: Caller, clock: FakeClock, mock: respx.MockRouter
) -> None:
    """The preview runs once per rule version; the person's checks run on every use (30 s kept)."""
    preview = mock_evidence_rule(mock)
    query = mock.get(f"{DATASOURCE_PERMISSIONS}/prom").respond(json=[grant("Query", teamId=7)])
    cache, access = PreviewCache(), ViewCache(clock)

    def turn() -> IcecreamBackend:
        grafana = app.state.assistant.grafana
        return IcecreamBackend(app.state.services, caller, grafana, access, cache)

    first = await turn().evidence("t1")
    again = await turn().evidence("t1")  # the next turn
    assert (again.query, again.query_unavailable) == (first.query, first.query_unavailable)
    assert preview.call_count == 1

    clock.advance(31)
    query.respond(json=[grant("Query", teamId=99)])  # the query grant is gone
    refused = await turn().evidence("t1")
    assert (refused.query, refused.query_unavailable) == (None, "forbidden")

    query.respond(json=[grant("Query", teamId=7)])
    mock_permissions(mock, HIDDEN)  # and now the folder is not theirs to View
    clock.advance(31)
    assert (await failure_of(turn().evidence("t1"))).code == "RULE_NOT_FOUND"
    assert preview.call_count == 1


async def test_an_edited_rule_is_previewed_afresh_once(
    app: FastAPI, caller: Caller, clock: FakeClock, mock: respx.MockRouter
) -> None:
    """Kept until the rule is edited, however long after; an edit costs one more preview."""
    preview = mock_evidence_rule(mock)
    mock.get(f"{DATASOURCE_PERMISSIONS}/prom").respond(json=[grant("Query", teamId=7)])
    cache = PreviewCache()
    grafana, services = app.state.assistant.grafana, app.state.services

    async def turn() -> None:
        await IcecreamBackend(services, caller, grafana, None, cache).evidence("t1")

    await turn()
    clock.advance(7 * 86400)  # a week later, the rule not edited
    await turn()
    assert preview.call_count == 1
    mock.get(f"{RULES}/t1").respond(json={**THRESHOLD_RULE, "updated": "2026-02-01T00:00:00Z"})
    await turn()
    await turn()
    assert preview.call_count == 2


async def test_the_group_is_read_afresh_while_the_preview_is_kept(
    app: FastAPI, caller: Caller, mock: respx.MockRouter
) -> None:
    """A V2 rule migrated into the group after the first gather shows as a sibling at once."""
    preview = mock_evidence_rule(mock)
    mock.get(f"{DATASOURCE_PERMISSIONS}/prom").respond(json=[grant("Query", teamId=7)])
    group = mock.get(f"{GRAFANA}/api/v1/provisioning/folder/f1/rule-groups/g")
    cache = PreviewCache()
    grafana, services = app.state.assistant.grafana, app.state.services

    async def turn() -> Any:
        return await IcecreamBackend(services, caller, grafana, None, cache).evidence("t1")

    assert (await turn()).siblings == {}
    sibling = {
        **grafana_rule("s1", "Sibling", compliant=True),
        "labels": {**COMPLIANT_LABELS, "site": "kafka-eu"},
    }
    group.respond(json={"rules": [sibling]})
    assert (await turn()).siblings["site"].value == "kafka-eu"
    assert preview.call_count == 1 and group.call_count == 2


async def test_two_gathers_at_once_run_one_preview(
    app: FastAPI, caller: Caller, mock: respx.MockRouter
) -> None:
    preview = mock_evidence_rule(mock)
    mock.get(f"{DATASOURCE_PERMISSIONS}/prom").respond(json=[grant("Query", teamId=7)])

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.05)  # both gathers are at the preview by now
        return httpx.Response(200, json={"results": {}})

    preview.mock(side_effect=slow)
    cache = PreviewCache()
    grafana, services = app.state.assistant.grafana, app.state.services
    found = await asyncio.gather(
        *(IcecreamBackend(services, caller, grafana, None, cache).evidence("t1") for _ in range(2))
    )
    assert preview.call_count == 1
    assert [e.query_unavailable for e in found] == ["no_series", "no_series"]


@pytest.mark.parametrize(
    "edition",
    [
        pytest.param(lambda mock: mock_edition(mock, "Enterprise"), id="enterprise"),
        pytest.param(lambda mock: mock.get(FRONTEND_SETTINGS).respond(500), id="unreadable"),
        pytest.param(lambda mock: mock.get(FRONTEND_SETTINGS).respond(json={}), id="unnamed"),
    ],
)
async def test_a_404_that_is_not_grafana_oss_is_forbidden(
    backend: IcecreamBackend, mock: respx.MockRouter, edition: Any
) -> None:
    """N1 (the review's probe): a proxy's HTML 404 on the permissions API, on a Grafana that
    isn't confirmed OSS, never lets the preview or a backtest run."""
    preview = mock_evidence_rule(mock)
    mock.get(url__startswith=DATASOURCE_PERMISSIONS).respond(
        404,
        text="<html><body><h1>404 Not Found</h1>nginx</body></html>",
        headers={"content-type": "text/html"},
    )
    edition(mock)
    backtest = mock.post(BACKTEST).respond(json=backtest_frame(["Normal"]))
    evidence = await backend.evidence("t1")
    assert (evidence.query, evidence.query_unavailable) == (None, "forbidden")
    assert (await failure_of(backend.dry_run("t1", threshold=90, for_=None))).code == "FORBIDDEN"
    assert not preview.called and not backtest.called


class Alerts:
    """The weekly reader's two reads `rule_alerts` makes: the team's newest week, then the rule's
    alerts in it."""

    def __init__(self, week: Week | None, count: int = 1) -> None:
        self.newest, self.count = week, count
        self.asked: list[tuple[str, str]] = []

    def week(self, team_id: str, key: date | None) -> Week | None:
        self.asked.append(("week", team_id))
        return self.newest

    def rule_alerts(self, run_id: str, rule_uid: str) -> list[Any]:
        self.asked.append((run_id, rule_uid))
        return [
            alert_record(
                run_id=run_id,
                rule_uid=rule_uid,
                message="x" * 400,
                node_name=f"host-{i}",
                events=self.count - i,
                active_seconds=600,
                problem_mask=0,
            )
            for i in range(self.count)
        ]


async def test_rule_alerts_reads_the_newest_week_after_the_view_check(
    backend: IcecreamBackend, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    weekly = Alerts(NEWEST, count=25)
    monkeypatch.setattr(backend._services, "weekly", weekly)
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Orders consumer lag"))
    checks = mock_permissions(mock, VIEW)

    found = await backend.rule_alerts("o1", "t1")

    assert checks.call_count == 1
    assert weekly.asked == [("week", "t1"), ("run-9", "o1")]
    assert (found["week_end"], found["alerts"]) == ("2026-11-30", 25)
    assert found["events"] == sum(range(1, 26))
    assert len(found["shown"]) == 20  # bounded for the prompt; the totals are all of them
    first = found["shown"][0]
    assert (first["node_name"], first["active_minutes"], len(first["message"])) == (
        "host-0",
        10,
        300,
    )


async def test_rule_alerts_of_a_folder_the_person_cannot_view(
    backend: IcecreamBackend, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    weekly = Alerts(NEWEST)
    monkeypatch.setattr(backend._services, "weekly", weekly)
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Orders consumer lag"))
    mock_permissions(mock, HIDDEN)

    await failure_of(backend.rule_alerts("o1", "t1"))
    assert weekly.asked == []  # nothing of the rule's alerts is read


async def test_rule_alerts_of_a_team_with_no_week(
    backend: IcecreamBackend, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backend._services, "weekly", Alerts(None))
    mock.get(f"{RULES}/o1").respond(json=grafana_rule("o1", "Orders consumer lag"))
    mock_permissions(mock, VIEW)
    assert await backend.rule_alerts("o1", "t1") == {
        "week_end": None,
        "alerts": 0,
        "events": 0,
        "shown": [],
    }


async def test_team_rules_lists_the_team_as_the_rules_screen_does(
    backend: IcecreamBackend,
    checkout: tuple[FakeWeekly, FakeTeams, tuple[respx.Route, respx.Route | None]],
    mock: respx.MockRouter,
) -> None:
    for folder in {*TEAM_FOLDERS, *FOLDER_OF.values()}:  # a rule may live in another team's folder
        mock_permissions(mock, VIEW, folder=folder)

    found = await backend.team_rules("checkout", None)

    assert found["counts"]["delete_first"] == 1
    # The rule in no folder has no View check to pass: counted, never named (fail closed).
    assert found["hidden"] == 1 and found["rules"]
    alerts = [rule["alerts"] for rule in found["rules"]]
    assert alerts == sorted(alerts, reverse=True)
    # The model reads it as JSON: `schema` is the rule's, not pydantic's method of that name.
    assert {rule["schema"] for rule in found["rules"]} <= {"v1", "v2"}
    json.dumps(found)
    only = await backend.team_rules("checkout", "delete_first")
    assert [rule["state"] for rule in only["rules"]] == ["delete_first"]


async def test_team_rules_names_no_rule_in_a_folder_the_person_cannot_view(
    backend: IcecreamBackend,
    checkout: tuple[FakeWeekly, FakeTeams, tuple[respx.Route, respx.Route | None]],
    mock: respx.MockRouter,
) -> None:
    for folder in {*TEAM_FOLDERS, *FOLDER_OF.values()}:
        mock_permissions(mock, HIDDEN, folder=folder)

    found = await backend.team_rules("checkout", None)

    # Only rules with no known folder could be listed; none of the team's folders is named.
    titles = {m.title for m in CHECKOUT_RULES.values()}
    assert not any(r["title"] in titles for r in found["rules"] if r["uid"] != r["title"])
    assert found["hidden"] > 0
