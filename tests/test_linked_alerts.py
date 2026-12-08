"""An LVL3 team reads the alerts it sends on a linked LVL2 team's operator
(`GET /api/teams/{id}/linked-alerts/{id}`): the LVL2 team's week of the same key, only the
alerts of the LVL3 team's own rules. The team store and the weekly reader are faked (the reader filters in
Python as the SQL does; tests/integration/test_linked_alerts_sql.py runs the SQL); Grafana is faked
over HTTP."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.contract.models import Totals
from icecream.links import LinkedTeam
from icecream.registry.store import RegistryStore
from icecream.teams import TeamRecord
from icecream.weekly import (
    PAGE_ALERTS,
    AlertFilters,
    AlertRecord,
    FiredRule,
    RuleGroup,
    RuleLabel,
    Week,
    WeekNotFound,
)
from tests.conftest import grafana_rule, mock_ruler
from tests.test_linked_rules import link, team
from tests.test_team_rules import alert_record

LINKED = "/api/teams/{}/linked-alerts/{}"
KEY = date(2026, 11, 30)
OLDER = date(2026, 11, 23)


def week(run_id: str, key: date) -> Week:
    end = datetime(key.year, key.month, key.day, tzinfo=UTC)
    return Week(run_id, end - timedelta(days=7), end, key)


class FakeTeams:
    def __init__(self, *teams: TeamRecord) -> None:
        self.by_id = {t.team_id: t for t in teams}

    def get(self, team_id: str) -> TeamRecord | None:
        return self.by_id.get(team_id)

    def linked_l2(self, team_id: str) -> list[LinkedTeam]:
        return [
            LinkedTeam(self.by_id[held.team_id], tuple(held.applications))
            for held in self.by_id[team_id].links
            if held.level == "L2"
        ]


class FakeWeekly:
    """Each team's weeks (newest first) and each run's alerts. `alerts_page` keeps what the SQL
    keeps: the alerts of the listed rules (none with no rule); no list, every one."""

    def __init__(self) -> None:
        self.weeks: dict[str, list[Week]] = {}
        self.alerts: dict[str, list[AlertRecord]] = {}
        self.pages: list[tuple[str, AlertFilters]] = []
        self.groups: dict[str, list[RuleGroup]] = {}  # each team's own week's fired rules

    def week(self, team_id: str, key: date | None) -> Week | None:
        weeks = self.weeks.get(team_id, [])
        if key is None:
            return replace(weeks[0], latest=True) if weeks else None
        found = next((w for w in weeks if w.key == key), None)
        if found is None:
            raise WeekNotFound
        return found

    def latest_and_chosen_groups(
        self, team_id: str, key: date | None, app: str | None = None
    ) -> tuple[list[RuleGroup], list[RuleGroup], Week | None]:
        if key is None and not self.weeks.get(team_id):
            return [], [], None
        groups = self.groups.get(team_id, [])
        return groups, groups, self.week(team_id, key)

    def rule_labels(self, run_id: str, uids: Collection[str]) -> dict[str, RuleLabel]:
        return {}

    def rule_uids(self, run_id: str) -> list[str]:
        return []

    def applications(self, run_id: str) -> list[str]:
        return sorted({a.application for a in self.alerts.get(run_id, [])})

    def alerts_page(
        self, run_id: str, filters: AlertFilters, facts: str, title_uids: str, problem_bits: int
    ) -> tuple[list[tuple[AlertRecord, str]], int, Totals, list[FiredRule], int]:
        self.pages.append((run_id, filters))
        whole = self.alerts.get(run_id, [])
        uids = None if filters.rule_uids is None else set(filters.rule_uids)
        kept = [a for a in whole if uids is None or a.rule_uid in uids]
        kept.sort(key=lambda a: (-(a.cycles if a.cycles is not None else -1), -a.events))
        start = (filters.page - 1) * PAGE_ALERTS
        page = [(a, "review_first") for a in kept[start : start + PAGE_ALERTS]]
        totals = Totals(
            alerts=len(kept),
            cycles=sum(a.cycles or 0 for a in kept),
            events=sum(a.events for a in kept),
        )
        return page, len(kept), totals, [], len(whole)


def alerts(
    run_id: str, rule_uid: str | None, n: int, *, application: str = "s3"
) -> list[AlertRecord]:
    return [
        alert_record(
            run_id=run_id,
            alert_id=f"{run_id}/{rule_uid}/{i}".encode().hex()[:64].ljust(64, "0"),
            application=application,
            rule_uid=rule_uid,
            events=100 - i,
            cycles=1,
        )
        for i in range(n)
    ]


@dataclass
class World:
    teams: FakeTeams
    weekly: FakeWeekly
    served: list[dict[str, Any]]  # the rules Grafana has

    def get(self, client: TestClient, team_id: str, l2: str = "cops", **query: Any) -> Any:
        return client.get(LINKED.format(team_id, l2), params=query)


@pytest.fixture
def world(app: FastAPI, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> World:
    """Cloud OPs (LVL2) serves Object Storage (for kafka: the list filters nothing), Compute (no
    list) and Streaming (no list, no folder, no rule); Data OPs (LVL2) serves nobody here. Cloud
    OPs' week of KEY holds, all on application s3, 3 alerts of Object Storage's rule, 2 of
    Compute's, 1 with no rule, and 2 of a rule of no team (kafka). Object Storage's own week has 1
    alert."""
    teams = FakeTeams(
        team("cops", "Cloud OPs", "L2"),
        team("dops", "Data OPs", "L2"),
        team(
            "objs",
            "Object Storage",
            "L3",
            "objs-f",
            links=[link("cops", "Cloud OPs", "L2", "kafka")],
        ),
        team("comp", "Compute", "L3", "comp-f", links=[link("cops", "Cloud OPs", "L2")]),
        team("strm", "Streaming", "L3", links=[link("cops", "Cloud OPs", "L2")]),
        team("none", "No level", None),
    )
    weekly = FakeWeekly()
    weekly.weeks = {
        "cops": [week("cops-new", KEY), week("cops-old", OLDER)],
        "objs": [week("objs-new", KEY), week("objs-old", OLDER)],
        "comp": [week("comp-new", KEY)],
    }
    weekly.alerts = {
        "cops-new": [
            *alerts("cops-new", "objs-put", 3),
            *alerts("cops-new", "comp-put", 2),
            *alerts("cops-new", None, 1),
            *alerts("cops-new", "else-put", 2, application="kafka"),
        ],
        "cops-old": alerts("cops-old", "objs-put", 1),
        "objs-new": alerts("objs-new", "objs-put", 1),
    }
    monkeypatch.setattr(app.state.services, "teams", teams)
    monkeypatch.setattr(app.state.services, "weekly", weekly)
    served = [
        grafana_rule("objs-put", "S3 put errors", folder="objs-f"),
        grafana_rule("comp-put", "S3 put from compute", folder="comp-f"),
        grafana_rule("else-put", "Kafka lag", folder="else-f"),
    ]
    mock_ruler(mock, served, {"objs-f": "Object Storage", "comp-f": "Compute", "else-f": "Else"})
    return World(teams, weekly, served)


def body_of(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def test_two_lvl3_teams_on_one_application_each_see_their_own_rules_alerts(
    logged_in: TestClient, world: World
) -> None:
    objs = body_of(world.get(logged_in, "objs"))
    comp = body_of(world.get(logged_in, "comp"))

    assert {r["rule"]["uid"] for r in objs["rows"]} == {"objs-put"}
    assert (objs["visible"], objs["found"]["alerts"], objs["hidden"]) == (3, 3, 5)
    assert {r["rule"]["uid"] for r in comp["rows"]} == {"comp-put"}
    assert (comp["visible"], comp["hidden"]) == (2, 6)  # the alert with no rule: hidden for both
    assert {r["application"] for r in [*objs["rows"], *comp["rows"]]} == {"s3"}
    assert (objs["team"]["team_id"], objs["team"]["name"]) == ("cops", "Cloud OPs")


def test_the_link_applications_are_answered_but_filter_nothing(
    logged_in: TestClient, world: World
) -> None:
    objs = body_of(world.get(logged_in, "objs"))
    comp = body_of(world.get(logged_in, "comp"))

    assert (objs["applications"], objs["visible"]) == (["kafka"], 3)  # its alerts are on s3
    assert (comp["applications"], comp["visible"]) == ([], 2)  # an empty list is no exception


def test_the_filter_is_the_teams_rules(logged_in: TestClient, world: World) -> None:
    body_of(world.get(logged_in, "objs"))

    filters = world.weekly.pages[-1][1]
    assert filters.rule_uids is not None and "objs-put" in filters.rule_uids
    assert not {"comp-put", "else-put"} & set(filters.rule_uids)


def test_the_rows_name_the_lvl3_teams_rules_and_show_every_state(
    logged_in: TestClient, world: World
) -> None:
    body = body_of(world.get(logged_in, "objs"))

    assert body["rows"][0]["rule"] == {"uid": "objs-put", "title": "S3 put errors"}
    assert [r["events"] for r in body["rows"]] == [100, 99, 98]  # loudest first
    assert world.weekly.pages[-1][1].fix is False  # every alert, not only To fix


def test_a_team_with_no_rules_sees_none(logged_in: TestClient, world: World) -> None:
    body = body_of(world.get(logged_in, "strm"))

    assert (body["rows"], body["visible"], body["hidden"]) == ([], 0, 8)
    assert world.weekly.pages[-1][1].rule_uids == ()  # an empty list, not None (every alert)


def test_the_lvl2_week_is_the_one_with_the_pages_key(logged_in: TestClient, world: World) -> None:
    latest = body_of(world.get(logged_in, "objs"))
    older = body_of(world.get(logged_in, "objs", week=OLDER.isoformat()))

    assert latest["week"]["key"] == KEY.isoformat()
    assert older["week"]["key"] == OLDER.isoformat()
    assert older["visible"] == 1 and older["hidden"] == 0
    assert [run for run, _ in world.weekly.pages] == ["cops-new", "cops-old"]


def test_lvl3_team_with_no_week_reads_the_lvl2_teams_latest(
    logged_in: TestClient, world: World
) -> None:
    del world.weekly.weeks["objs"]

    body = body_of(world.get(logged_in, "objs"))

    assert body["week"]["key"] == KEY.isoformat() and body["visible"] == 3


def test_no_lvl2_week_with_the_key_is_no_week_and_no_rows(
    logged_in: TestClient, world: World
) -> None:
    world.weekly.weeks["cops"] = [week("cops-old", OLDER)]

    body = body_of(world.get(logged_in, "objs"))

    assert body["week"] is None
    assert (body["rows"], body["visible"], body["hidden"]) == ([], 0, 0)
    assert body["applications"] == ["kafka"]
    assert world.weekly.pages == []


def test_page_two(logged_in: TestClient, world: World) -> None:
    world.weekly.alerts["cops-new"] = alerts("cops-new", "objs-put", PAGE_ALERTS + 5)

    first = body_of(world.get(logged_in, "objs"))
    second = body_of(world.get(logged_in, "objs", page=2))

    assert (len(first["rows"]), len(second["rows"])) == (PAGE_ALERTS, 5)
    assert second["page"] == 2 and second["visible"] == PAGE_ALERTS + 5
    assert not {r["alert_id"] for r in first["rows"]} & {r["alert_id"] for r in second["rows"]}


@pytest.mark.parametrize(
    ("team_id", "l2"),
    [
        ("nobody", "cops"),  # an unknown team
        ("cops", "dops"),  # an LVL2 team
        ("none", "cops"),  # a team with no level
        ("objs", "dops"),  # an LVL2 team the LVL3 team has no link to
        ("objs", "nobody"),  # no such LVL2 team
    ],
)
def test_404_when_not_an_lvl3_team_linked_to_that_lvl2_team(
    logged_in: TestClient, world: World, team_id: str, l2: str
) -> None:
    response = world.get(logged_in, team_id, l2)

    assert (response.status_code, response.json()["error"]) == (404, "not_found")
    assert response.json()["message"] == "Team not found."
    assert world.weekly.pages == []


def test_the_alerts_page_still_reads_the_teams_own_week_only(
    logged_in: TestClient, world: World
) -> None:
    response = logged_in.get("/api/teams/objs/alerts", params={"fix": False})

    assert response.status_code == 200
    assert response.json()["visible"] == 1
    assert world.weekly.pages == [("objs-new", AlertFilters(fix=False))]


def test_a_rule_of_another_teams_folder_that_fired_in_the_teams_week_is_not_listed(
    logged_in: TestClient, world: World
) -> None:
    """Compute's rule fired in Object Storage's own week, so it is one of Object Storage's rules
    on its own screens; in the linked block it is Compute's only, and stays in `hidden`."""
    world.weekly.groups["objs"] = [RuleGroup("comp-put", "v1", 0, True, 1, 1, 1)]

    body = body_of(world.get(logged_in, "objs"))

    assert {r["rule"]["uid"] for r in body["rows"]} == {"objs-put"}
    assert (body["visible"], body["hidden"]) == (3, 5)
    assert "comp-put" not in (world.weekly.pages[-1][1].rule_uids or ())


def clone(registry: RegistryStore, original: str, copy: str, folder: str, team_id: str) -> None:
    """A clone's record, as Icecream writes it: the folder is the copy's."""
    registry.record_migration(
        original_uid=original,
        original_title=original,
        created_uid=copy,
        created_title=copy,
        folder_uid=folder,
        deleted_original=False,
        created_via="clone",
        migrated_by="alice",
        team_id=team_id,
    )


def test_only_rules_in_the_folders_today_are_listed(
    logged_in: TestClient, world: World, registry: RegistryStore
) -> None:
    """objs-put is a copy of objs-v1 (gone from Grafana) and was copied again to objs-put-v2,
    which lives in another folder: only objs-put lives in the team's folder, so only its alerts
    are listed; the others are in `hidden`."""
    clone(registry, "objs-v1", "objs-put", "objs-f", "objs")
    clone(registry, "objs-put", "objs-put-v2", "else-f", "objs")
    world.served.append(grafana_rule("objs-put-v2", "S3 put errors v2", folder="else-f"))
    world.weekly.alerts["cops-new"] += [
        *alerts("cops-new", "objs-v1", 1),
        *alerts("cops-new", "objs-put-v2", 1),
    ]

    body = body_of(world.get(logged_in, "objs"))

    assert {r["rule"]["uid"] for r in body["rows"]} == {"objs-put"}
    assert (body["visible"], body["hidden"]) == (3, 7)
    assert set(world.weekly.pages[-1][1].rule_uids or ()) == {"objs-put"}


def test_a_rule_cloned_into_the_other_teams_folder_is_that_teams(
    logged_in: TestClient, world: World, registry: RegistryStore
) -> None:
    """Object Storage's rule was cloned into Compute's folder, and Compute's into Object
    Storage's: each team lists the alerts of the rules living in its own folders, and every
    listed row has its rule."""
    clone(registry, "objs-put", "objs-put-copy", "comp-f", "comp")
    clone(registry, "comp-put", "comp-put-copy", "objs-f", "objs")
    world.served += [
        grafana_rule("objs-put-copy", "S3 put errors (copy)", folder="comp-f"),
        grafana_rule("comp-put-copy", "S3 put from compute (copy)", folder="objs-f"),
    ]
    world.weekly.alerts["cops-new"] += [
        *alerts("cops-new", "objs-put-copy", 1),
        *alerts("cops-new", "comp-put-copy", 1),
    ]

    objs = body_of(world.get(logged_in, "objs"))
    comp = body_of(world.get(logged_in, "comp"))

    assert all(row["rule"] is not None for row in [*objs["rows"], *comp["rows"]])
    assert {r["rule"]["uid"] for r in objs["rows"]} == {"objs-put", "comp-put-copy"}
    assert {r["rule"]["uid"] for r in comp["rows"]} == {"comp-put", "objs-put-copy"}
    assert (objs["visible"], objs["hidden"]) == (4, 6)
    assert (comp["visible"], comp["hidden"]) == (3, 7)


def test_the_lvl2_week_says_whether_it_is_the_lvl2_teams_newest(
    logged_in: TestClient, world: World
) -> None:
    assert body_of(world.get(logged_in, "objs", week=KEY.isoformat()))["week"]["latest"] is True
    assert body_of(world.get(logged_in, "objs", week=OLDER.isoformat()))["week"]["latest"] is False
