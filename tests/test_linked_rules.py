"""An LVL2 team reads the rules of one linked LVL3 team (`GET /api/teams/{id}/linked-rules/{id}`),
and its own Rules page names the owner of a row in a folder an LVL3 team shares. The team store
is faked; Grafana is faked over HTTP."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.contract.models import FolderRef, Level, TeamLink, TeamSummary
from icecream.links import LinkedTeam
from icecream.registry.store import RegistryStore
from icecream.requests import Draft, RequestStore
from icecream.teams import TeamRecord
from tests.conftest import GRAFANA, grafana_rule, login, mock_login, mock_permissions, mock_ruler
from tests.test_permissions import grant
from tests.test_team_rules import FakeWeekly

VIEWABLE = [grant("View", builtInRole="Viewer")]
HIDDEN = [grant("Edit", teamId=99, team="other")]
TITLES = {
    "ops-own": "Cloud OPs",
    "strm-kafka": "Streaming Kafka",
    "strm-secret": "Streaming Private",
    "stor-s3": "Storage S3",
}
LINKED = "/api/teams/{}/linked-rules/{}"


def team(
    team_id: str, name: str, level: Level | None, *folders: str, links: list[TeamLink] | None = None
) -> TeamRecord:
    return TeamRecord(
        team_id=team_id,
        name=name,
        v1_operators=[],
        v2_operators=[],
        folders=[FolderRef(uid=f, title=f, url=f"{GRAFANA}/dashboards/f/{f}/") for f in folders],
        version=1,
        level=level,
        links=links or [],
        folder_uids=list(folders),
    )


def link(team_id: str, name: str, level: Level, *applications: str) -> TeamLink:
    return TeamLink(team_id=team_id, name=name, level=level, applications=list(applications))


class FakeTeams:
    """What the routes ask of the store. An LVL2 team's LVL3 teams are the links it holds."""

    def __init__(self, *teams: TeamRecord) -> None:
        self.by_id = {t.team_id: t for t in teams}

    def get(self, team_id: str) -> TeamRecord | None:
        return self.by_id.get(team_id)

    def linked_l3(self, team_id: str) -> list[LinkedTeam]:
        held = self.by_id[team_id].links
        return [
            LinkedTeam(self.by_id[held_link.team_id], tuple(held_link.applications))
            for held_link in held
            if held_link.level == "L3"
        ]

    # Last: after this method, `list[...]` would read as the method.
    def list(self) -> list[TeamSummary]:
        return [t.summary() for t in self.by_id.values()]


def rule(
    uid: str,
    title: str,
    application: str | None = None,
    *,
    folder: str = "strm-kafka",
    v2: bool = False,
) -> dict[str, Any]:
    labels = {"Appchi - streaming": "true"} if v2 else {"operator": "CLOUD-OPS"}
    if application is not None:
        labels["application"] = application
    return {**grafana_rule(uid, title, folder=folder), "labels": labels}


@dataclass
class World:
    teams: FakeTeams
    served: list[dict[str, Any]]  # the rules Grafana has
    ruler: respx.Route
    permissions: dict[str, respx.Route]

    def get(self, client: TestClient, team_id: str = "ops", l3: str = "strm") -> Any:
        return client.get(LINKED.format(team_id, l3))

    def uids(self, response: Any) -> list[str]:
        return [row["uid"] for row in response.json()["rules"]]


@pytest.fixture
def world(app: FastAPI, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> World:
    """ops (LVL2) serves strm for kafka and stor for every application; dops (LVL2) serves strm
    for flink. strm lists two folders, the second one the caller may not View."""
    kafka, flink = (
        link("strm", "Streaming", "L3", "kafka"),
        link("strm", "Streaming", "L3", "flink"),
    )
    stor = link("stor", "Storage", "L3")
    teams = FakeTeams(
        team("ops", "Cloud OPs", "L2", "ops-own", links=[kafka, stor]),
        team("dops", "Data OPs", "L2", links=[flink]),
        team("strm", "Streaming", "L3", "strm-kafka", "strm-secret"),
        team("stor", "Storage", "L3", "stor-s3"),
        team("none", "No level", None),
    )
    monkeypatch.setattr(app.state.services, "teams", teams)
    monkeypatch.setattr(app.state.services, "weekly", FakeWeekly([]))
    served = [
        rule("kafka-down", "Kafka broker down", "kafka"),
        rule("flink-lag", "Flink job lag", "flink"),
        rule("no-app", "Disk almost full"),
        rule("kafka-v2", "Kafka under-replicated", "kafka", v2=True),
        rule("secret-kafka", "Private Kafka", "kafka", folder="strm-secret"),
        rule("s3-errors", "S3 errors", "s3", folder="stor-s3"),
        rule("s3-plain", "S3 plain", folder="stor-s3"),
    ]
    ruler, _ = mock_ruler(mock, served, TITLES)
    permissions = {
        folder: mock_permissions(mock, items, folder)
        for folder, items in {
            "strm-kafka": VIEWABLE,
            "strm-secret": HIDDEN,
            "stor-s3": VIEWABLE,
            "ops-own": VIEWABLE,
        }.items()
    }
    return World(teams, served, ruler, permissions)


@pytest.mark.parametrize(
    ("team_id", "l3"),
    [
        ("dops", "stor"),  # an LVL2 team that serves another LVL3 team
        ("ops", "nobody"),  # no such LVL3 team
        ("nobody", "strm"),  # no such acting team
        ("strm", "stor"),  # an LVL3 team is not served
        ("none", "strm"),  # a team with no level
        ("ops", "ops"),  # not an LVL3 team of its own
    ],
)
def test_404_when_the_two_teams_are_not_linked(
    logged_in: TestClient, world: World, team_id: str, l3: str
) -> None:
    response = world.get(logged_in, team_id, l3)

    assert (response.status_code, response.json()["error"]) == (404, "not_found")
    assert world.ruler.call_count == 0  # nothing of Grafana was read for a team it may not see


def test_lists_only_rules_the_link_covers(logged_in: TestClient, world: World) -> None:
    response = world.get(logged_in)

    assert response.status_code == 200
    body = response.json()
    # kafka yes, flink no, a rule with no application no; the V1 rule first, then the V2 one.
    assert world.uids(response) == ["kafka-down", "kafka-v2"]
    assert body["applications"] == ["kafka"]
    assert (body["team"]["team_id"], body["team"]["name"], body["team"]["level"]) == (
        "strm",
        "Streaming",
        "L3",
    )
    assert body["stale"] is False and body["as_of"].endswith("Z")


def test_a_row_says_what_it_is(logged_in: TestClient, world: World) -> None:
    rows = {row["uid"]: row for row in world.get(logged_in).json()["rules"]}

    assert rows["kafka-down"] == {
        "uid": "kafka-down",
        "title": "Kafka broker down",
        "application": "kafka",
        "operator": "CLOUD-OPS",
        "schema": "v1",
        "migrated": None,
        "request": None,
        "url": f"{GRAFANA}/alerting/grafana/kafka-down/view",
    }
    # A V2 rule's operator is its `Appchi - ` label.
    assert (rows["kafka-v2"]["schema"], rows["kafka-v2"]["operator"]) == (
        "v2",
        "Appchi - streaming",
    )


def test_the_application_is_compared_ignoring_case_and_spaces(
    logged_in: TestClient, world: World
) -> None:
    world.served.append(rule("kafka-odd", "Kafka odd", " Kafka "))

    assert "kafka-odd" in world.uids(world.get(logged_in))


def test_unfiltered_link_lists_every_rule(logged_in: TestClient, world: World) -> None:
    response = world.get(logged_in, "ops", "stor")

    assert world.uids(response) == ["s3-errors", "s3-plain"]
    assert response.json()["applications"] == []


def test_the_other_lvl2_team_gets_its_own_applications(logged_in: TestClient, world: World) -> None:
    assert world.uids(world.get(logged_in, "dops", "strm")) == ["flink-lag"]


def test_v1_not_migrated_first_then_by_title(logged_in: TestClient, world: World) -> None:
    world.served[:] = [
        rule("b-v2", "b second", "kafka", v2=True),
        rule("z-v1", "Z last v1", "kafka"),
        rule("a-v2", "A first v2", "kafka", v2=True),
        rule("a-v1", "a first v1", "kafka"),
    ]

    assert world.uids(world.get(logged_in)) == ["a-v1", "z-v1", "a-v2", "b-v2"]


def test_row_carries_its_open_request(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    sent = requests.send(
        rule_uid="kafka-down",
        rule_title="Kafka broker down",
        folder_uid="strm-kafka",
        from_team_id="ops",
        to_team_id="strm",
        asked=Draft({}, {}),
        note=None,
        by="alice",
    )
    done = requests.send(
        rule_uid="kafka-v2",
        rule_title="Kafka under-replicated",
        folder_uid="strm-kafka",
        from_team_id="ops",
        to_team_id="strm",
        asked=Draft({}, {}),
        note=None,
        by="alice",
    )
    requests.close(done.id, "declined", by="bob", reason="no")

    rows = {row["uid"]: row for row in world.get(logged_in).json()["rules"]}

    request = rows["kafka-down"]["request"]
    assert (request["id"], request["state"]) == (sent.id, "requested")
    assert (request["from_team"]["team_id"], request["from_team"]["name"]) == ("ops", "Cloud OPs")
    assert request["requested_at"].endswith("Z")
    assert rows["kafka-v2"]["request"] is None  # a closed request is not carried


def test_a_request_of_a_team_nobody_lists_any_more_is_still_shown(
    logged_in: TestClient, world: World, requests: RequestStore
) -> None:
    requests.send(
        rule_uid="kafka-down",
        rule_title="Kafka broker down",
        folder_uid="strm-kafka",
        from_team_id="gone",
        to_team_id="strm",
        asked=Draft({}, {}),
        note=None,
        by="alice",
    )

    row = world.get(logged_in).json()["rules"][0]

    assert (row["request"]["from_team"]["team_id"], row["request"]["state"]) == (
        "gone",
        "requested",
    )


def test_migrated_rule_is_listed_as_migrated_without_a_button_state(
    logged_in: TestClient, world: World, registry: RegistryStore
) -> None:
    world.served.append(rule("kafka-copy", "Kafka down, the copy", "kafka", v2=True))
    registry.record_migration(
        original_uid="kafka-down",
        original_title="Kafka broker down",
        created_uid="kafka-copy",
        created_title="Kafka broker down (v2)",
        folder_uid="strm-kafka",
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id="strm",
    )

    rows = {row["uid"]: row for row in world.get(logged_in).json()["rules"]}

    migrated = rows["kafka-down"]["migrated"]
    # The live copy's title, not the one the registry recorded.
    assert (migrated["copy_uid"], migrated["copy_title"]) == ("kafka-copy", "Kafka down, the copy")
    assert migrated["migrated_at"].endswith("Z")
    assert rows["kafka-down"]["request"] is None
    assert rows["kafka-copy"]["migrated"] is None  # the copy itself is a V2 rule, listed as one


def test_a_copy_that_is_gone_leaves_the_original_not_migrated(
    logged_in: TestClient, world: World, registry: RegistryStore
) -> None:
    registry.record_migration(
        original_uid="kafka-down",
        original_title="Kafka broker down",
        created_uid="kafka-copy-gone",
        created_title="Kafka broker down (v2)",
        folder_uid="strm-kafka",
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id="strm",
    )

    rows = {row["uid"]: row for row in world.get(logged_in).json()["rules"]}

    assert rows["kafka-down"]["migrated"] is None


def test_the_title_of_a_copy_in_another_folder_is_its_uid(
    logged_in: TestClient, world: World, registry: RegistryStore
) -> None:
    """The copy is in no folder the team lists: Grafana is not asked about it, so its title is not
    shown (GR-2), and the original still counts as migrated."""
    registry.record_migration(
        original_uid="kafka-down",
        original_title="Kafka broker down",
        created_uid="copy-elsewhere",
        created_title="Secret title",
        folder_uid="elsewhere",
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id="strm",
    )

    response = world.get(logged_in)

    assert response.json()["rules"][0]["migrated"]["copy_title"] == "copy-elsewhere"
    assert "Secret title" not in response.text


def test_folder_without_view_is_left_out(logged_in: TestClient, world: World) -> None:
    response = world.get(logged_in)

    assert "secret-kafka" not in world.uids(response)
    assert "Private Kafka" not in response.text
    assert world.permissions["strm-secret"].call_count == 1


def test_every_folder_refused_is_403(logged_in: TestClient, world: World) -> None:
    world.permissions["strm-kafka"].respond(json=HIDDEN)

    response = world.get(logged_in)

    assert (response.status_code, response.json()["error"]) == (403, "folder_access")
    assert "Kafka" not in response.text


def test_a_view_check_that_cannot_be_made_is_502_not_a_refusal(
    logged_in: TestClient, world: World
) -> None:
    world.permissions["strm-kafka"].respond(500)

    response = world.get(logged_in)

    assert (response.status_code, response.json()["error"]) == (502, "grafana_unavailable")


def test_an_org_admin_may_view_every_folder(
    client: TestClient, world: World, mock: respx.MockRouter
) -> None:
    mock_login(mock, role="Admin")
    assert login(client).status_code == 200

    assert world.uids(world.get(client)) == ["kafka-down", "secret-kafka", "kafka-v2"]


def test_the_registry_and_the_requests_are_read_once_for_all_the_rules(
    app: FastAPI, logged_in: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Set-based: one read of each for the page, not one a rule."""
    seen: dict[str, list[Any]] = {"migrations_for": [], "open_for": []}
    services = app.state.services
    for store, name in ((services.registry, "migrations_for"), (services.requests, "open_for")):
        real = getattr(store, name)

        def spy(uids: Any, real: Any = real, name: str = name) -> Any:
            seen[name].append(sorted(uids))
            return real(uids)

        monkeypatch.setattr(store, name, spy)

    assert world.get(logged_in, "ops", "stor").status_code == 200

    assert seen == {
        "migrations_for": [["s3-errors", "s3-plain"]],
        "open_for": [["s3-errors", "s3-plain"]],
    }


def test_reads_only_the_one_team_asked_for(logged_in: TestClient, world: World) -> None:
    """ops serves two LVL3 teams; asking for one reads that team's folders and no other's."""
    assert world.get(logged_in, "ops", "stor").status_code == 200

    asked = {call.request.url.path.rsplit("/", 1)[-1] for call in world.ruler.calls}
    assert asked == {"stor-s3"}


def test_rules_page_marks_a_row_in_a_shared_folder_with_its_owner(
    logged_in: TestClient, world: World, mock: respx.MockRouter
) -> None:
    """ops lists `strm-kafka` too, which its LVL3 team strm lists: strm owns those rules."""
    world.teams.by_id["ops"] = team(
        "ops",
        "Cloud OPs",
        "L2",
        "ops-own",
        "strm-kafka",
        links=world.teams.by_id["ops"].links,
    )
    world.served.append(rule("own-1", "Own rule", "kafka", folder="ops-own"))

    page = logged_in.get("/api/teams/ops/rules").json()

    owners = {row["uid"]: row["owner"] for section in page["sections"] for row in section["rules"]}
    assert owners["kafka-down"]["team_id"] == "strm"
    assert owners["kafka-down"]["name"] == "Streaming"
    assert owners["own-1"] is None


def test_rules_page_names_the_owner_only_when_the_link_covers_the_rule(
    logged_in: TestClient, world: World
) -> None:
    """ops serves strm for kafka only: a flink rule in strm's folder is not ops's to ask for."""
    world.teams.by_id["ops"] = team(
        "ops", "Cloud OPs", "L2", "strm-kafka", links=world.teams.by_id["ops"].links
    )

    page = logged_in.get("/api/teams/ops/rules").json()

    owners = {row["uid"]: row["owner"] for section in page["sections"] for row in section["rules"]}
    assert owners["kafka-down"]["team_id"] == "strm"
    assert owners["flink-lag"] is None
    assert owners["no-app"] is None  # no application matches no list


def test_a_folder_two_linked_lvl3_teams_list_is_the_first_by_names(
    logged_in: TestClient, world: World
) -> None:
    """stor (Storage) lists strm-kafka too, and sorts before strm (Streaming): it owns the folder."""
    world.teams.by_id["stor"] = team("stor", "Storage", "L3", "stor-s3", "strm-kafka")

    strm, stor = (
        world.uids(world.get(logged_in, "ops", "strm")),
        world.uids(world.get(logged_in, "ops", "stor")),
    )

    assert "kafka-down" not in strm
    assert {"kafka-down", "flink-lag", "no-app"} <= set(stor)


def test_rules_page_has_no_owner_without_a_link(logged_in: TestClient, world: World) -> None:
    world.teams.by_id["dops"] = team("dops", "Data OPs", "L2", "strm-kafka")

    page = logged_in.get("/api/teams/dops/rules").json()

    assert [row["owner"] for s in page["sections"] for row in s["rules"]] != []
    assert all(row["owner"] is None for s in page["sections"] for row in s["rules"])
