"""Migration requests over HTTP: send, list, read, approve, decline, withdraw. The stores are in
memory; Grafana and the compliance service are faked over HTTP, and approve runs Icecream's own
`migrate()` with its SQL lock replaced by nothing (the lock's own tests are elsewhere)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.actions import migrate as migrate_action
from icecream.contract.models import FolderRef, Level, TeamLink
from icecream.errors import ApiError
from icecream.links import LinkedTeam
from icecream.registry.store import RegistryStore
from icecream.requests import SYSTEM, RequestStore
from icecream.routes import requests as routes
from icecream.teams import TeamRecord
from tests.conftest import GRAFANA, RULES, FakeClock, mock_permissions, mock_ruler, mock_schema
from tests.test_linked_rules import FakeTeams
from tests.test_permissions import grant
from tests.test_team_rules import FakeWeekly

UPDATED = "2026-01-01T00:00:00Z"
VIEW = [grant("View", builtInRole="Viewer")]
EDIT = [grant("Edit", builtInRole="Viewer")]
HIDDEN = [grant("Edit", teamId=99, team="other")]
TITLES = {"strm-kafka": "Streaming Kafka", "ops-own": "Cloud OPs"}
VALUES = {"component": "kafka", "message": "Kafka broker down"}
SOURCES = {"component": "v1", "message": "assistant"}
MIGRATED_ELSEWHERE = "The rule was migrated outside this request."
GONE = "The rule no longer exists."
NOT_WAITING = "This request is no longer waiting."


def team(
    team_id: str,
    name: str,
    level: Level | None,
    *folders: str,
    v1: str,
    v2: str,
    links: list[TeamLink] | None = None,
) -> TeamRecord:
    return TeamRecord(
        team_id=team_id,
        name=name,
        v1_operators=[v1],
        v2_operators=[v2],
        folders=[FolderRef(uid=f, title=f, url=f"{GRAFANA}/dashboards/f/{f}/") for f in folders],
        version=1,
        level=level,
        links=links or [],
        folder_uids=list(folders),
    )


class Weekly(FakeWeekly):
    def to_fix_count(self, run_id: str, facts: str) -> int:
        return 0


class Teams(FakeTeams):
    """An LVL3 team's LVL2 teams are the links it holds, as its LVL3 teams are an LVL2 team's."""

    def linked_l2(self, team_id: str) -> list[LinkedTeam]:
        return [
            LinkedTeam(self.by_id[held.team_id], tuple(held.applications))
            for held in self.by_id[team_id].links
            if held.level == "L2"
        ]


def rule(uid: str, title: str, application: str, *, operator: str = "STREAMING") -> dict[str, Any]:
    return {
        "id": 1,
        "uid": uid,
        "title": title,
        "folderUID": "strm-kafka",
        "ruleGroup": "g",
        "condition": "A",
        "data": [],
        "labels": {"operator": operator, "application": application, "object": "broker"},
        "annotations": {"message": "Kafka broker is down"},
        "provenance": "",
        "updated": UPDATED,
    }


@dataclass
class World:
    teams: Teams
    served: list[dict[str, Any]]
    permissions: dict[str, respx.Route]
    posted: list[dict[str, Any]] = field(default_factory=list)
    migrate_calls: list[dict[str, Any]] = field(default_factory=list)

    def gone(self, uid: str) -> None:
        self.served[:] = [r for r in self.served if r["uid"] != uid]

    def may(self, folder: str, items: list[dict[str, Any]]) -> None:
        self.permissions[folder].respond(json=items)


@pytest.fixture
def world(app: FastAPI, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> World:
    """ops (LVL2) serves strm (LVL3) for kafka. The caller may View strm's folder, not Edit it."""
    teams = Teams(
        team(
            "ops",
            "Cloud OPs",
            "L2",
            "ops-own",
            v1="CLOUD-OPS",
            v2="Appchi - cloud-ops",
            links=[TeamLink(team_id="strm", name="Streaming", level="L3", applications=["kafka"])],
        ),
        team(
            "strm",
            "Streaming",
            "L3",
            "strm-kafka",
            v1="STREAMING",
            v2="Appchi - streaming",
            links=[TeamLink(team_id="ops", name="Cloud OPs", level="L2", applications=["kafka"])],
        ),
        team("none", "No level", None, v1="NONE", v2="Appchi - none"),
    )
    services = app.state.services
    monkeypatch.setattr(services, "teams", teams)
    monkeypatch.setattr(services, "weekly", Weekly([]))
    served = [
        rule("kafka-down", "Kafka broker down", "kafka"),
        rule("kafka-ops", "Kafka consumer lag", "kafka", operator="CLOUD-OPS"),
        rule("flink-lag", "Flink job lag", "flink"),
        {
            **rule("kafka-v2", "Kafka under-replicated", "kafka"),
            "labels": {"Appchi - x": "true", "application": "kafka"},
        },
    ]
    mock_ruler(mock, served, TITLES)
    mock_schema(mock)
    world = World(
        teams,
        served,
        {f: mock_permissions(mock, VIEW, f) for f in ("strm-kafka", "ops-own")},
    )

    def get_rule(_request: httpx.Request, uid: str) -> httpx.Response:
        found = next((r for r in served if r["uid"] == uid), None)
        return httpx.Response(200, json=found) if found else httpx.Response(404, json={})

    def create(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        world.posted.append(sent)
        served.append({**sent, "updated": UPDATED})
        return httpx.Response(201, json={**sent, "updated": UPDATED})

    mock.get(url__regex=rf"^{RULES}/(?P<uid>[^/?]+)$").mock(side_effect=get_rule)
    mock.post(RULES).mock(side_effect=create)

    @asynccontextmanager
    async def no_lock(_pool: Any, _uid: str) -> AsyncIterator[None]:
        yield

    monkeypatch.setattr(migrate_action, "migration_lock", no_lock)
    real = routes.migrate

    async def spy(*args: Any, **kwargs: Any) -> Any:
        world.migrate_calls.append({"body": args[3], **kwargs})
        return await real(*args, **kwargs)

    monkeypatch.setattr(routes, "migrate", spy)
    return world


def send(client: TestClient, uid: str = "kafka-down", team_id: str = "ops", **extra: Any) -> Any:
    body = {"rule_uid": uid, "values": VALUES, "sources": SOURCES, "note": "Ours too", **extra}
    return client.post(f"/api/teams/{team_id}/requests", json=body)


def approve(client: TestClient, request_id: int, **values: str) -> Any:
    return client.post(
        f"/api/requests/{request_id}/approve",
        json={"values": {**VALUES, **values}, "updated": UPDATED},
    )


def error(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


def sent_id(client: TestClient, uid: str = "kafka-down") -> int:
    response = send(client, uid)
    assert response.status_code == 200, response.text
    request_id: int = response.json()["request"]["id"]
    return request_id


# Sending


@pytest.mark.parametrize(
    ("team_id", "uid"),
    [
        ("ops", "flink-lag"),  # the link names kafka only
        ("strm", "kafka-down"),  # an LVL3 team sends nothing
        ("none", "kafka-down"),  # a team with no level
        ("nobody", "kafka-down"),  # no such team
    ],
)
def test_send_needs_a_link_that_covers_the_rule(
    logged_in: TestClient, world: World, requests: RequestStore, team_id: str, uid: str
) -> None:
    assert error(send(logged_in, uid, team_id)) == (404, "not_found")
    assert requests.received_by("strm") == []


def test_send_needs_view_on_the_rules_folder(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    world.may("strm-kafka", HIDDEN)

    response = send(logged_in)

    assert error(response) == (403, "folder_access")
    assert "Kafka" not in response.text
    assert requests.received_by("strm") == []


def test_send_refuses_a_v2_or_migrated_rule(
    logged_in: TestClient, world: World, registry: RegistryStore
) -> None:
    assert error(send(logged_in, "kafka-v2")) == (409, "unavailable")

    world.served.append({**rule("copy-1", "Kafka broker down v2", "kafka"), "labels": {}})
    registry.record_migration(
        original_uid="kafka-down",
        original_title="Kafka broker down",
        created_uid="copy-1",
        created_title="Kafka broker down v2",
        folder_uid="strm-kafka",
        deleted_original=False,
        created_via="clone",
        migrated_by="bob",
        team_id="strm",
    )
    assert error(send(logged_in)) == (409, "already_migrated")


def test_send_refuses_an_invalid_draft(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    """The standard's own refusal, as migrate answers it (`check_values`)."""
    response = send(logged_in, values={"component": "kafka"})

    assert error(response) == (400, "missing_fields")
    assert requests.received_by("strm") == []


def test_send_refuses_what_does_not_fit_before_the_store(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    assert error(send(logged_in, "k" * 65)) == (422, "invalid_request")
    assert error(send(logged_in, note="n" * 2001)) == (422, "invalid_request")
    # SQL Server counts UTF-16 units: 1001 emoji are 2002 of them.
    assert error(send(logged_in, note="\U0001f600" * 1001)) == (422, "invalid_request")
    assert requests.received_by("strm") == []


def test_send_stores_title_folder_owner_and_sources(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    # What the browser could send of its own is never read: the server finds each from the rule.
    response = send(
        logged_in,
        sources={**SOURCES, "stray": "ops"},
        team="dops",
        to_team_id="other",
        rule_title="Not the title",
    )

    assert response.status_code == 200, response.text
    page = response.json()
    (stored,) = requests.received_by("strm")
    assert (stored.rule_uid, stored.rule_title, stored.folder_uid) == (
        "kafka-down",
        "Kafka broker down",
        "strm-kafka",
    )
    assert (stored.from_team_id, stored.to_team_id, stored.requested_by) == ("ops", "strm", "alice")
    assert (stored.asked.values, stored.asked.sources) == (VALUES, SOURCES)
    assert stored.note == "Ours too"
    assert page["request"]["id"] == stored.id
    assert page["request"]["to_team"]["name"] == "Streaming"
    assert page["asked"] == {"values": VALUES, "sources": SOURCES}
    assert page["form"]["updated"] == UPDATED
    assert page["form"]["policy"] == "Appchi - streaming"
    assert page["may_decide"] is False  # View, not Edit


def test_a_failing_read_after_the_checks_stores_no_request(
    logged_in: TestClient,
    world: World,
    requests: RequestStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store is the last step that can refuse: a retry never meets `already_requested`."""

    async def unavailable(*_args: Any, **_kwargs: Any) -> Any:
        raise ApiError(503, "database_unavailable", "The database is unavailable.")

    monkeypatch.setattr(routes.reads, "rule_form", unavailable)

    assert error(send(logged_in)) == (503, "database_unavailable")
    assert requests.received_by("strm") == []


def test_a_second_send_for_the_rule_is_409(logged_in: TestClient, world: World) -> None:
    sent_id(logged_in)

    assert error(send(logged_in)) == (409, "already_requested")


def test_a_long_title_is_cut_to_the_column(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    world.served[0]["title"] = "K" * 600

    sent_id(logged_in)

    assert requests.received_by("strm")[0].rule_title == "K" * 512


# Listing


def test_lists_by_level_and_tabs_count(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    request_id = sent_id(logged_in)

    sent = logged_in.get("/api/teams/ops/requests").json()
    received = logged_in.get("/api/teams/strm/requests").json()
    neither = logged_in.get("/api/teams/none/requests").json()

    assert (sent["side"], [r["id"] for r in sent["requests"]]) == ("sent", [request_id])
    assert (received["side"], received["waiting"]) == ("received", 1)
    assert [r["id"] for r in received["requests"]] == [request_id]
    row = received["requests"][0]
    assert row["rule"] == {"uid": "kafka-down", "title": "Kafka broker down"}
    assert row["hidden"] is False
    assert (row["from_team"]["name"], row["to_team"]["name"], row["state"]) == (
        "Cloud OPs",
        "Streaming",
        "requested",
    )
    assert row["requested_at"].endswith("Z")
    assert neither == {"side": None, "waiting": 0, "requests": []}
    assert logged_in.get("/api/teams/strm/tabs").json()["requests"] == 1
    assert logged_in.get("/api/teams/ops/tabs").json()["requests"] == 0
    assert error(logged_in.get("/api/teams/nobody/requests")) == (404, "not_found")


def test_a_list_hides_the_title_of_a_rule_the_caller_may_not_view(
    logged_in: TestClient, world: World, clock: FakeClock
) -> None:
    sent_id(logged_in)
    clock.advance(31)  # past the View answers kept
    world.may("strm-kafka", HIDDEN)

    response = logged_in.get("/api/teams/strm/requests")

    row = response.json()["requests"][0]
    assert (row["rule"]["title"], row["note"], row["reason"]) == ("kafka-down", None, None)
    assert row["hidden"] is True
    assert "Kafka broker down" not in response.text
    assert "Ours too" not in response.text  # the note is about the rule


def test_a_list_hides_the_reason_of_a_rule_the_caller_may_not_view(
    logged_in: TestClient, world: World, clock: FakeClock
) -> None:
    request_id = sent_id(logged_in)
    world.may("strm-kafka", EDIT)
    path = f"/api/requests/{request_id}/decline"
    assert logged_in.post(path, json={"reason": "Kafka broker down is ours"}).status_code == 200
    clock.advance(31)
    world.may("strm-kafka", HIDDEN)

    response = logged_in.get("/api/teams/ops/requests")

    assert response.json()["requests"][0]["reason"] is None
    assert "Kafka broker down" not in response.text


def test_a_list_reads_no_rule_of_grafana(
    logged_in: TestClient, world: World, mock: respx.MockRouter
) -> None:
    sent_id(logged_in)
    sent_id(logged_in, "kafka-ops")
    before = len(mock.calls)

    assert logged_in.get("/api/teams/strm/requests").status_code == 200

    asked = [call.request.url.path for call in list(mock.calls)[before:]]
    assert not [path for path in asked if "alert-rules" in path or "ruler" in path]


# Approving


def test_approve_migrates_as_the_reviewer_into_the_rules_folder_and_keeps_v1(
    logged_in: TestClient,
    world: World,
    requests: RequestStore,
    registry: RegistryStore,
    mock: respx.MockRouter,
) -> None:
    request_id = sent_id(logged_in)
    world.may("strm-kafka", EDIT)
    assert logged_in.get(f"/api/requests/{request_id}").json()["may_decide"] is True

    response = approve(logged_in, request_id, message="Kafka broker is down")

    assert response.status_code == 200, response.text
    copy_uid = response.json()["copy"]["uid"]
    (call,) = world.migrate_calls
    body = call["body"]
    assert (body.team, body.folder_url, body.delete_original, body.updated) == (
        "strm",
        None,
        False,
        UPDATED,
    )
    assert call["created_via"] == "request"
    stored = requests.get(request_id)
    assert stored is not None
    assert (stored.state, stored.copy_uid, stored.decided_by) == ("approved", copy_uid, "alice")
    assert stored.final is not None
    assert stored.final.values == {**VALUES, "message": "Kafka broker is down"}
    assert stored.final.sources == {"component": "v1", "message": "owner"}
    (row,) = registry.migrations_for(["kafka-down"])
    assert (row.created_via, row.team_id, row.folder_uid) == ("request", "strm", "strm-kafka")
    assert not [c for c in mock.calls if c.request.method == "DELETE"]  # V1 stays
    page = logged_in.get(f"/api/requests/{request_id}").json()
    assert page["final"]["sources"]["message"] == "owner"
    assert (page["request"]["state"], page["may_decide"]) == ("approved", False)


def test_approve_gives_the_lvl2_operator_when_the_rule_carries_it(
    logged_in: TestClient, world: World
) -> None:
    request_id = sent_id(logged_in, "kafka-ops")
    world.may("strm-kafka", EDIT)

    assert approve(logged_in, request_id).status_code == 200

    (copy,) = world.posted
    assert copy["labels"].get("Appchi - cloud-ops") == "true"
    assert "Appchi - streaming" not in copy["labels"]


def test_approve_without_edit_is_403_and_request_still_waits(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    request_id = sent_id(logged_in)

    assert error(approve(logged_in, request_id)) == (403, "folder_access")
    stored = requests.get(request_id)
    assert stored is not None and stored.state == "requested"
    assert world.posted == []


def test_changed_rule_is_409_and_request_still_waits(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    request_id = sent_id(logged_in)
    world.may("strm-kafka", EDIT)
    world.served[0]["updated"] = "2026-02-02T00:00:00Z"

    assert error(approve(logged_in, request_id)) == (409, "changed")
    stored = requests.get(request_id)
    assert stored is not None and stored.state == "requested"


def test_approve_refuses_an_invalid_draft_and_request_still_waits(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    request_id = sent_id(logged_in)
    world.may("strm-kafka", EDIT)

    assert error(approve(logged_in, request_id, message="")) == (400, "missing_fields")
    stored = requests.get(request_id)
    assert stored is not None and stored.state == "requested"


def test_second_decision_is_409_not_waiting_and_one_copy(
    logged_in: TestClient, world: World
) -> None:
    request_id = sent_id(logged_in)
    world.may("strm-kafka", EDIT)
    assert approve(logged_in, request_id).status_code == 200

    response = approve(logged_in, request_id)

    assert error(response) == (409, "not_waiting")
    assert response.json()["message"] == NOT_WAITING
    assert len(world.posted) == 1

    withdrawn = sent_id(logged_in, "kafka-ops")
    assert logged_in.post(f"/api/requests/{withdrawn}/withdraw?team=ops").status_code == 200
    assert error(approve(logged_in, withdrawn)) == (409, "not_waiting")
    assert len(world.posted) == 1


@pytest.mark.parametrize(
    ("state", "by", "reason", "after_migrate"),
    [
        ("withdrawn", "carol", None, False),  # the sender withdrew
        ("declined", "dave", "Not ours.", False),  # another reviewer declined
        ("withdrawn", SYSTEM, MIGRATED_ELSEWHERE, True),  # a read saw the new copy
    ],
)
def test_a_close_that_lands_during_approve_ends_approved_with_the_copy(
    logged_in: TestClient,
    world: World,
    requests: RequestStore,
    monkeypatch: pytest.MonkeyPatch,
    state: Any,
    by: str,
    reason: str | None,
    after_migrate: bool,
) -> None:
    """Approve passed its state check, then the request was closed while migrate ran. The copy
    exists, made by this request's approval: the request says so, whatever closed it."""
    request_id = sent_id(logged_in)
    world.may("strm-kafka", EDIT)
    real = routes.migrate

    async def closed_meanwhile(*args: Any, **kwargs: Any) -> Any:
        if not after_migrate:
            assert requests.close(request_id, state, by=by, reason=reason)
        made = await real(*args, **kwargs)
        if after_migrate:
            assert requests.close(request_id, state, by=by, reason=reason)
        return made

    monkeypatch.setattr(routes, "migrate", closed_meanwhile)

    response = approve(logged_in, request_id, message="Kafka broker is down")

    assert response.status_code == 200
    stored = requests.get(request_id)
    assert stored is not None
    assert (stored.state, stored.copy_uid, stored.reason, stored.decided_by) == (
        "approved",
        response.json()["copy"]["uid"],
        None,
        "alice",
    )
    assert stored.final is not None and stored.final.sources["message"] == "owner"


def fail(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("SQL went away")


def test_a_close_that_fails_after_the_copy_ends_approved_with_it(
    logged_in: TestClient, world: World, requests: RequestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """migrate() made the copy, then the close raised: the one retry marks it approved."""
    request_id = sent_id(logged_in)
    world.may("strm-kafka", EDIT)
    monkeypatch.setattr(requests, "close", fail)

    response = approve(logged_in, request_id)

    assert response.status_code == 200
    stored = requests.get(request_id)
    assert stored is not None
    assert (stored.state, stored.copy_uid, stored.decided_by) == (
        "approved",
        response.json()["copy"]["uid"],
        "alice",
    )


def test_a_request_whose_copy_exists_is_never_left_waiting(
    logged_in: TestClient,
    world: World,
    requests: RequestStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The close and its retry both failed: the answer is still the copy, the error names the
    request and the copy, and the next read closes the request approved with that copy."""
    request_id = sent_id(logged_in)  # its note: "Ours too"
    world.may("strm-kafka", EDIT)
    with monkeypatch.context() as broken:
        broken.setattr(requests, "close", fail)
        broken.setattr(requests, "approve_after_copy", fail)
        response = approve(logged_in, request_id)
    assert response.status_code == 200
    copy_uid = response.json()["copy"]["uid"]
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert any(str(request_id) in m and copy_uid in m for m in errors), errors
    assert not any("Ours too" in m for m in errors)
    stored = requests.get(request_id)
    assert stored is not None and stored.state == "requested"

    page = logged_in.get(f"/api/requests/{request_id}").json()

    assert (page["request"]["state"], page["request"]["copy_uid"]) == ("approved", copy_uid)
    assert page["request"]["reason"] is None
    stored = requests.get(request_id)
    assert stored is not None and (stored.decided_by, stored.final) == (SYSTEM, None)


def test_the_read_time_approval_never_overrides_a_decision(
    logged_in: TestClient,
    world: World,
    requests: RequestStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The read found the request waiting and its own copy live, but a decline landed before the
    system's close: the decline stands."""
    request_id = sent_id(logged_in)
    world.may("strm-kafka", EDIT)
    with monkeypatch.context() as broken:
        broken.setattr(requests, "close", fail)
        broken.setattr(requests, "approve_after_copy", fail)
        assert approve(logged_in, request_id).status_code == 200
    real = routes.reads.live_copy

    async def declined_meanwhile(*args: Any, **kwargs: Any) -> Any:
        assert requests.close(request_id, "declined", by="dave", reason="Not ours.")
        return await real(*args, **kwargs)

    monkeypatch.setattr(routes.reads, "live_copy", declined_meanwhile)

    page = logged_in.get(f"/api/requests/{request_id}").json()

    assert (page["request"]["state"], page["request"]["reason"]) == ("declined", "Not ours.")
    stored = requests.get(request_id)
    assert stored is not None and (stored.decided_by, stored.copy_uid) == ("dave", None)


def test_a_caller_without_view_learns_nothing_of_a_requests_state(
    logged_in: TestClient, world: World, clock: FakeClock
) -> None:
    waiting = sent_id(logged_in)
    closed = sent_id(logged_in, "kafka-ops")
    world.may("strm-kafka", EDIT)
    decline = {"reason": "Not ours."}
    assert logged_in.post(f"/api/requests/{closed}/decline", json=decline).status_code == 200
    clock.advance(31)  # past the View answers kept
    world.may("strm-kafka", HIDDEN)

    for request_id in (waiting, closed):
        assert error(approve(logged_in, request_id)) == (403, "folder_access")
        response = logged_in.post(f"/api/requests/{request_id}/decline", json=decline)
        assert error(response) == (403, "folder_access")


# Declining and withdrawing


def test_decline_needs_a_reason_and_edit_on_the_folder(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    request_id = sent_id(logged_in)
    path = f"/api/requests/{request_id}/decline"

    for reason in ("", "   ", "r" * 2001):
        assert error(logged_in.post(path, json={"reason": reason})) == (422, "invalid_request")
    assert error(logged_in.post(path, json={"reason": "Not ours."})) == (403, "folder_access")

    world.may("strm-kafka", EDIT)
    assert logged_in.post(path, json={"reason": " Not ours. "}).status_code == 200
    stored = requests.get(request_id)
    assert stored is not None
    assert (stored.state, stored.reason, stored.decided_by) == ("declined", "Not ours.", "alice")
    assert error(logged_in.post(path, json={"reason": "Again."})) == (409, "not_waiting")


def test_withdraw_needs_view_on_the_rules_folder(
    logged_in: TestClient, world: World, requests: RequestStore, clock: FakeClock
) -> None:
    """As sending did: naming the team is not enough."""
    request_id = sent_id(logged_in)
    path = f"/api/requests/{request_id}/withdraw?team=ops"
    clock.advance(31)  # past the View answers kept
    world.may("strm-kafka", HIDDEN)

    assert error(logged_in.post(path)) == (403, "folder_access")
    stored = requests.get(request_id)
    assert stored is not None and stored.state == "requested"

    clock.advance(31)
    world.may("strm-kafka", VIEW)
    assert logged_in.post(path).status_code == 200


def test_withdraw_only_from_the_sending_side(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    request_id = sent_id(logged_in)
    path = f"/api/requests/{request_id}/withdraw"

    assert error(logged_in.post(f"{path}?team=strm")) == (404, "not_found")
    assert error(logged_in.post("/api/requests/999/withdraw?team=ops")) == (404, "not_found")
    assert logged_in.post(f"{path}?team=ops").status_code == 200
    stored = requests.get(request_id)
    assert stored is not None and (stored.state, stored.decided_by) == ("withdrawn", "alice")
    assert error(logged_in.post(f"{path}?team=ops")) == (409, "not_waiting")


# Reading one


def test_reading_withdraws_when_the_rule_was_migrated_elsewhere_or_is_gone(
    logged_in: TestClient, world: World, requests: RequestStore, registry: RegistryStore
) -> None:
    migrated = sent_id(logged_in)
    world.served.append({**rule("copy-1", "Kafka broker down v2", "kafka"), "labels": {}})
    registry.record_migration(
        original_uid="kafka-down",
        original_title="Kafka broker down",
        created_uid="copy-1",
        created_title="Kafka broker down v2",
        folder_uid="strm-kafka",
        deleted_original=False,
        created_via="clone",
        migrated_by="bob",
        team_id="strm",
    )
    gone = sent_id(logged_in, "kafka-ops")
    world.gone("kafka-ops")

    first = logged_in.get(f"/api/requests/{migrated}").json()
    second = logged_in.get(f"/api/requests/{gone}").json()

    assert (first["request"]["state"], first["request"]["reason"]) == (
        "withdrawn",
        MIGRATED_ELSEWHERE,
    )
    assert first["form"] is not None
    assert (second["request"]["state"], second["request"]["reason"]) == ("withdrawn", GONE)
    assert second["form"] is None
    for request_id in (migrated, gone):
        stored = requests.get(request_id)
        assert stored is not None and stored.decided_by == SYSTEM


def test_reading_needs_view_on_the_rules_folder(
    logged_in: TestClient, world: World, clock: FakeClock
) -> None:
    request_id = sent_id(logged_in)
    clock.advance(31)  # past the View answers kept
    world.may("strm-kafka", HIDDEN)

    response = logged_in.get(f"/api/requests/{request_id}")

    assert error(response) == (403, "folder_access")
    assert "Kafka" not in response.text
    assert error(logged_in.get("/api/requests/999")) == (404, "not_found")
    assert error(logged_in.get(f"/api/requests/{2**63}")) == (422, "invalid_request")


def test_lists_load_after_the_link_and_level_are_removed(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    request_id = sent_id(logged_in)
    ops, strm = world.teams.by_id["ops"], world.teams.by_id["strm"]
    world.teams.by_id["ops"] = ops.model_copy(update={"level": None, "links": []})
    world.teams.by_id["strm"] = strm.model_copy(update={"links": []})

    sent = logged_in.get("/api/teams/ops/requests")
    received = logged_in.get("/api/teams/strm/requests")

    assert sent.status_code == 200 and sent.json()["side"] == "sent"
    assert [r["id"] for r in sent.json()["requests"]] == [request_id]
    assert [r["id"] for r in received.json()["requests"]] == [request_id]
    assert logged_in.get(f"/api/requests/{request_id}").status_code == 200
    world.may("strm-kafka", EDIT)
    assert approve(logged_in, request_id).status_code == 200
    stored = requests.get(request_id)
    assert stored is not None and stored.state == "approved"
    # Nothing of it waits now: a team with no level lists nothing, as before.
    assert logged_in.get("/api/teams/ops/requests").json() == {
        "side": None,
        "waiting": 0,
        "requests": [],
    }


@pytest.mark.parametrize("level", [None, "L2"])
def test_the_owner_keeps_a_waiting_request_after_its_level_changes(
    logged_in: TestClient, world: World, requests: RequestStore, level: Level | None
) -> None:
    request_id = sent_id(logged_in)
    strm = world.teams.by_id["strm"]
    world.teams.by_id["strm"] = strm.model_copy(update={"level": level})

    received = logged_in.get("/api/teams/strm/requests").json()

    assert (received["side"], received["waiting"]) == ("received", 1)
    assert [r["id"] for r in received["requests"]] == [request_id]
    assert logged_in.get("/api/teams/strm/tabs").json()["requests"] == 1
    world.may("strm-kafka", EDIT)
    assert approve(logged_in, request_id).status_code == 200
    stored = requests.get(request_id)
    assert stored is not None and stored.state == "approved"


@pytest.mark.parametrize("level", [None, "L3"])
def test_the_sender_keeps_a_waiting_request_after_its_level_changes(
    logged_in: TestClient, world: World, requests: RequestStore, level: Level | None
) -> None:
    request_id = sent_id(logged_in)
    ops = world.teams.by_id["ops"]
    world.teams.by_id["ops"] = ops.model_copy(update={"level": level})

    sent = logged_in.get("/api/teams/ops/requests").json()

    assert (sent["side"], sent["waiting"]) == ("sent", 0)
    assert [(r["id"], r["state"]) for r in sent["requests"]] == [(request_id, "requested")]
    path = f"/api/requests/{request_id}/withdraw?team=ops"
    assert logged_in.post(path).status_code == 200
    stored = requests.get(request_id)
    assert stored is not None and stored.state == "withdrawn"


def test_a_team_with_no_level_and_no_requests_lists_nothing(
    logged_in: TestClient, world: World
) -> None:
    sent_id(logged_in)

    assert logged_in.get("/api/teams/none/requests").json() == {
        "side": None,
        "waiting": 0,
        "requests": [],
    }


# The form an LVL2 team's request page reads (`GET /api/rules/{uid}/form?team=`)


def form(client: TestClient, uid: str, team_id: str = "ops") -> Any:
    response = client.get(f"/api/rules/{uid}/form?team={team_id}")
    assert response.status_code == 200, response.text
    return response.json()


def without_v2_operator(world: World, team_id: str) -> None:
    world.teams.by_id[team_id] = world.teams.by_id[team_id].model_copy(update={"v2_operators": []})


@pytest.mark.parametrize(
    ("uid", "ops_has_v2", "policy"),
    [
        ("kafka-ops", True, "Appchi - cloud-ops"),  # (a) the rule carries the LVL2 team's
        ("kafka-down", True, "Appchi - streaming"),  # (b) the LVL3 team's own
        ("kafka-down", False, "Appchi - streaming"),  # (c) and the LVL2 team mapped none
    ],
)
def test_the_lvl2_form_shows_the_operator_the_approved_copy_gets(
    logged_in: TestClient, world: World, uid: str, ops_has_v2: bool, policy: str
) -> None:
    if not ops_has_v2:
        without_v2_operator(world, "ops")

    answer = form(logged_in, uid)

    assert answer["policy"] == policy
    assert (answer["owner"]["team_id"], answer["owner"]["name"]) == ("strm", "Streaming")
    assert answer["v1_operator"] == ("CLOUD-OPS" if uid == "kafka-ops" else "STREAMING")
    # (e) The same operator lands on the copy the approval makes.
    world.may("strm-kafka", EDIT)
    assert approve(logged_in, sent_id(logged_in, uid)).status_code == 200
    (copy,) = world.posted
    assert copy["labels"].get(policy) == "true"


def test_a_team_without_links_reads_the_form_as_before(logged_in: TestClient, world: World) -> None:
    answer = form(logged_in, "kafka-down", "none")

    assert (answer["policy"], answer["owner"]) == ("Appchi - none", None)
    assert answer["v1_operator"] == "STREAMING"


def test_the_owners_own_form_is_unchanged(logged_in: TestClient, world: World) -> None:
    """strm migrates for itself: a rule with its LVL2 team's operator gets that team's."""
    assert (
        form(logged_in, "kafka-ops", "strm")["policy"],
        form(logged_in, "kafka-ops", "strm")["owner"],
    ) == (
        "Appchi - cloud-ops",
        None,
    )
    assert form(logged_in, "kafka-down", "strm")["policy"] == "Appchi - streaming"


def test_an_lvl2_form_outside_its_linked_teams_is_unchanged(
    logged_in: TestClient, world: World
) -> None:
    """flink-lag is in strm's folder, but ops's link covers kafka only: no owner, ops's operator."""
    answer = form(logged_in, "flink-lag")

    assert (answer["policy"], answer["owner"]) == ("Appchi - cloud-ops", None)


# One rule for whose mapping decides a copy's operator (`operator_team`): the form and a direct
# migrate agree (the assistant's card: tests/assistant/test_copy_operator.py).


def migrate_now(client: TestClient, uid: str, team_id: str = "ops") -> Any:
    return client.post(
        f"/api/rules/{uid}/migrate", json={"team": team_id, "values": VALUES, "updated": UPDATED}
    )


# (uid, acting team, whether ops mapped a V2 operator, the copy's operator)
ONE_OPERATOR = [
    ("kafka-down", "ops", True, "Appchi - streaming"),  # (a) the LVL3 team's own operator
    ("kafka-ops", "ops", True, "Appchi - cloud-ops"),  # (b) the LVL2 team's
    ("kafka-down", "ops", False, "Appchi - streaming"),  # (c) and the LVL2 team mapped none
    ("kafka-down", "none", True, "Appchi - none"),  # (d) a team with no links: its own
]


@pytest.mark.parametrize(("uid", "team_id", "ops_has_v2", "operator"), ONE_OPERATOR)
def test_the_form_and_a_direct_migrate_give_one_operator(
    logged_in: TestClient, world: World, uid: str, team_id: str, ops_has_v2: bool, operator: str
) -> None:
    if not ops_has_v2:
        without_v2_operator(world, "ops")
    world.may("strm-kafka", EDIT)

    assert form(logged_in, uid, team_id)["policy"] == operator
    response = migrate_now(logged_in, uid, team_id)
    assert response.status_code == 200, response.text
    (copy,) = world.posted
    assert copy["labels"].get(operator) == "true"
    assert copy["folderUID"] == "strm-kafka"


def test_the_owners_refusal_is_the_lvl2_teams_refusal(logged_in: TestClient, world: World) -> None:
    """strm mapped no V2 operator: its rule's copy has none, whoever makes it (TX-3)."""
    without_v2_operator(world, "strm")
    world.may("strm-kafka", EDIT)

    assert form(logged_in, "kafka-down")["policy"] is None
    assert error(migrate_now(logged_in, "kafka-down")) == (400, "no_operator")
    assert world.posted == []
