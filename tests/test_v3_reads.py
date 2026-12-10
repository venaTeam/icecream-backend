"""The v3 reads: a rule's alerts for the rule page (`GET /api/rules/{uid}/alerts`) and each team's
progress on the Teams list (`GET /api/teams`, SQL only).

The team store and the weekly reader are faked; Grafana is faked over HTTP.
"""

from __future__ import annotations

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.contract.models import TeamSummary
from icecream.progress import fired_progress
from icecream.states import Bit
from icecream.weekly import WeekRule
from tests.assistant.test_backend import NEWEST, Alerts
from tests.conftest import RULES, grafana_rule, mock_permissions
from tests.test_linked_alerts import FakeTeams
from tests.test_linked_rules import team
from tests.test_permissions import grant

VIEW = [grant("View", teamId=7, team="ops")]


@pytest.fixture
def alerts(app: FastAPI, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> Alerts:
    weekly = Alerts(NEWEST, count=3)
    monkeypatch.setattr(app.state.services, "teams", FakeTeams(team("t1", "Kafka", None, "f1")))
    monkeypatch.setattr(app.state.services, "weekly", weekly)
    mock.get(f"{RULES}/r1").respond(json=grafana_rule("r1", "Kafka consumer lag"))
    return weekly


def test_a_rules_alerts_are_the_newest_weeks(
    logged_in: TestClient, alerts: Alerts, mock: respx.MockRouter
) -> None:
    mock_permissions(mock, VIEW)
    response = logged_in.get("/api/rules/r1/alerts", params={"team_id": "t1"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["week_end"], body["alerts"], body["events"]) == ("2026-11-30", 3, 6)
    assert [a["events"] for a in body["shown"]] == [3, 2, 1]
    assert len(body["shown"][0]["message"]) == 300  # cut, as the assistant's
    assert alerts.asked == [("week", "t1"), ("run-9", "r1")]


def test_a_rules_alerts_need_view_and_a_team(
    logged_in: TestClient, alerts: Alerts, mock: respx.MockRouter
) -> None:
    mock_permissions(mock, [grant("Edit", teamId=99, team="other")])
    hidden = logged_in.get("/api/rules/r1/alerts", params={"team_id": "t1"})
    assert (hidden.status_code, hidden.json()["error"]) == (403, "folder_access")
    assert logged_in.get("/api/rules/r1/alerts", params={"team_id": "nope"}).status_code == 404
    assert alerts.asked == []  # nothing of the week is read


# --- the Teams list's progress -----------------------------------------------------------------


def rule(uid: str, schema: str = "v1", *masks: int, migrated: bool = False) -> WeekRule:
    found = WeekRule(uid, schema, migrated, False)  # type: ignore[arg-type]
    found.alerts.extend((mask, False) for mask in masks or (0,))
    return found


def test_progress_counts_the_weeks_fired_rules_in_the_phases_order() -> None:
    fired = [
        rule("a", "v1", int(Bit.HEARTBEAT)),  # delete_first
        rule("b", "v1", int(Bit.FLAPPING)),  # fix_noise_first
        rule("c", "v1", int(Bit.FLAPPING)),
        rule("d", "v1"),  # ready_to_migrate
        rule("e", "v1", migrated=True),  # migrated: not left
        rule("f", "v2"),  # v2_not_checked
    ]
    zero = fired_progress("phase_0", fired)
    assert (zero.v1_left, zero.on_v2) == (4, 1)
    assert (zero.next_state, zero.next_count) == ("delete_first", 1)
    one = fired_progress("phase_1", fired)
    assert (one.next_state, one.next_count) == ("ready_to_migrate", 1)
    # Done, or a week with nothing to do in its phase: no next step.
    assert fired_progress("done", fired).next_state is None
    empty = fired_progress("phase_2", [])
    assert (empty.v1_left, empty.on_v2, empty.next_state, empty.next_count) == (0, 0, None, 0)


class Teams:
    def list(self) -> list[TeamSummary]:
        return [TeamSummary(team_id=t, name=t, level=None, links=[]) for t in ("kafka", "redis")]


class Weeks:
    """The one read for every team: no team is read alone, and Grafana not at all."""

    def __init__(self) -> None:
        self.reads = 0

    def week_rules(self) -> dict[str, tuple[str, list[WeekRule]]]:
        self.reads += 1
        return {"kafka": ("phase_1", [rule("a"), rule("b", "v2")])}


def test_teams_carry_their_progress_from_sql_alone(
    app: FastAPI, logged_in: TestClient, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    weeks = Weeks()
    monkeypatch.setattr(app.state.services, "teams", Teams())
    monkeypatch.setattr(app.state.services, "weekly", weeks)
    calls = len(mock.calls)
    response = logged_in.get("/api/teams")
    assert response.status_code == 200, response.text
    kafka, redis = response.json()
    assert kafka["progress"] == {
        "phase": "phase_1",
        "v1_left": 1,
        "on_v2": 1,
        "next_state": "ready_to_migrate",
        "next_count": 1,
    }
    assert redis["progress"] is None  # no published week
    assert weeks.reads == 1 and len(mock.calls) == calls  # no Grafana call
