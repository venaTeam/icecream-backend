"""Replay (`POST /api/rules/{uid}/replay`, v3): Grafana's backtest with the rule's own pending
period and with each one asked, kept per (rule version, day, period), and the limits.

`incidents` reads Grafana's frames; `counts` compares the periods' Alerting runs. Grafana is faked
over HTTP; the team store is faked.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.replay import TEAM_LIMIT, counts, incidents
from tests.conftest import GRAFANA, RULES, USERNAME, grafana_rule, mock_permissions
from tests.test_linked_alerts import FakeTeams
from tests.test_linked_rules import team
from tests.test_permissions import grant

MIN = 60_000
T0 = 1_796_000_000_000
BACKTEST = f"{GRAFANA}/api/v1/rule/backtest"
SERIES = (("instance", "kafka-1"),)


def frame(*series: list[Any], labels: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """Grafana 12's backtest answer: a time column, then one state column per series."""
    steps = len(series[0])
    names = labels or [dict(SERIES)] * len(series)
    return {
        "schema": {"fields": [{"name": "Time"}, *({"name": "State", "labels": n} for n in names)]},
        "data": {"values": [[T0 + i * MIN for i in range(steps)], *series]},
    }


# --- incidents: Grafana's states as runs -------------------------------------------------------


def test_a_run_at_the_window_start_starts_at_the_first_step() -> None:
    runs = incidents(frame(["Alerting", "Alerting", "Normal"]), set())
    assert runs == {SERIES: [(T0, T0 + 2 * MIN)]}


def test_a_run_at_the_window_end_ends_one_step_after_the_last() -> None:
    runs = incidents(frame(["Normal", "Alerting", "Alerting"]), set())
    assert runs == {SERIES: [(T0 + MIN, T0 + 3 * MIN)]}


def test_no_data_and_error_reasons_follow_the_state_they_carry() -> None:
    # Grafana 12 names a reason: an alerting NoData or Error notifies; a normal one, a missing
    # series (None) and a bare Error do not, so they end a run.
    states = [
        "Alerting (NoData)",
        "Alerting (Error)",
        "Normal (NoData)",
        "Alerting",
        None,
        "Pending",
        "Error",
        "Recovering",
        "Normal (MissingSeries)",
    ]
    runs = incidents(frame(states), set())
    assert runs == {
        SERIES: [(T0, T0 + 2 * MIN), (T0 + 3 * MIN, T0 + 4 * MIN), (T0 + 7 * MIN, T0 + 8 * MIN)]
    }


def test_grafana_13_steps_and_rule_labels() -> None:
    labelled = frame(
        [{"current": "Alerting"}, {"current": "Normal"}],
        labels=[{"instance": "kafka-1", "severity": "high"}],
    )
    assert incidents(labelled, {"severity"}) == {SERIES: [(T0, T0 + MIN)]}
    assert incidents({"schema": {}, "data": {"values": []}}, set()) == {}


# --- counts: the periods compared -------------------------------------------------------------


def test_a_longer_period_keeps_the_runs_it_overlaps_and_drops_the_rest() -> None:
    current = {SERIES: [(T0, T0 + 3 * MIN), (T0 + 10 * MIN, T0 + 30 * MIN)]}
    longer = {SERIES: [(T0 + 20 * MIN, T0 + 30 * MIN)]}
    now, (result,) = counts(current, [("15m", longer)])
    assert now == 2
    assert (result.for_, result.incidents, result.dropped) == ("15m", 1, 1)
    assert result.longest_dropped_minutes == 3  # how long it alerted with the current period


def test_a_run_that_only_touches_another_is_dropped() -> None:
    # [start, end): a run that ends where the other begins never overlaps it.
    current = {SERIES: [(T0, T0 + 2 * MIN)]}
    later = {SERIES: [(T0 + 2 * MIN, T0 + 5 * MIN)]}
    _, (result,) = counts(current, [("10m", later)])
    assert (result.incidents, result.dropped, result.longest_dropped_minutes) == (1, 1, 2)


def test_a_shorter_period_drops_nothing_and_none_has_no_longest() -> None:
    current = {SERIES: [(T0 + 5 * MIN, T0 + 9 * MIN)]}
    shorter = {SERIES: [(T0, T0 + MIN), (T0 + 2 * MIN, T0 + 9 * MIN)]}
    other = {(("instance", "kafka-2"),): [(T0 + 5 * MIN, T0 + 9 * MIN)]}
    now, (kept, elsewhere) = counts(current, [("1m", shorter), ("2m", other)])
    assert now == 1
    assert (kept.incidents, kept.dropped, kept.longest_dropped_minutes) == (2, 0, None)
    # Only the same series counts: another series' run never keeps one.
    assert (elsewhere.incidents, elsewhere.dropped) == (1, 1)


def test_nothing_fired() -> None:
    assert counts({}, [("10m", {})])[0] == 0


# --- the route ---------------------------------------------------------------------------------


@pytest.fixture
def grafana(
    app: FastAPI, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> dict[str, list[str]]:
    """The rule (`for: 5m`, one Prometheus query) in a folder the caller may View, on Grafana
    OSS; the backtest fires a 10-minute run, alerting as Grafana would with each `for`. Returns
    the pending periods each backtest asked, in order."""
    teams = FakeTeams(team("t1", "Kafka", None, "f1"), team("t2", "Redis", None, "f2"))
    monkeypatch.setattr(app.state.services, "teams", teams)
    rule = {
        **grafana_rule("r1", "Kafka lag"),
        "for": "5m",
        "data": [{"refId": "A", "datasourceUid": "prom", "model": {"expr": "up"}}],
    }
    mock.get(f"{RULES}/r1").respond(json=rule)
    mock_permissions(mock, [grant("View", teamId=7, team="ops")])
    mock.get(f"{GRAFANA}/api/frontend/settings").respond(
        json={"buildInfo": {"edition": "Open Source", "version": "12.3.0"}}
    )
    mock.get(f"{GRAFANA}/api/access-control/datasources/prom").respond(404)
    mock.get(f"{GRAFANA}/api/v1/provisioning/folder/f1/rule-groups/g").respond(
        json={"interval": 60}
    )
    asked: dict[str, list[str]] = {"for": []}

    def backtest(request: httpx.Request) -> httpx.Response:
        wait = {"5m": 5, "10m": 10, "1m": 1, "30m": 30}[json.loads(request.content)["for"]]
        asked["for"].append(json.loads(request.content)["for"])
        # A 10-minute run of firing steps: Alerting from the step `wait` minutes in.
        states = ["Alerting" if i >= wait else "Pending" for i in range(11)] + ["Normal"]
        return httpx.Response(200, json=frame(states))

    mock.post(BACKTEST).mock(side_effect=backtest)
    return asked


def replay(client: TestClient, *pending: str, uid: str = "r1", team_id: str = "t1") -> Any:
    return client.post(f"/api/rules/{uid}/replay", json={"team_id": team_id, "pending": pending})


def test_replay_backtests_each_period_once_a_day(
    logged_in: TestClient, grafana: dict[str, list[str]]
) -> None:
    first = replay(logged_in, "10m", "30m")
    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["current_for"], body["current"]) == ("5m", {"incidents": 1})
    assert body["results"] == [
        # The run is exactly 10m long: Grafana alerts on its last step, so it counts.
        {"for": "10m", "incidents": 1, "dropped": 0, "longest_dropped_minutes": None},
        # The 10-minute run never waits 30m: left out, after alerting 6 minutes with 5m.
        {"for": "30m", "incidents": 0, "dropped": 1, "longest_dropped_minutes": 6},
    ]
    assert body["to"].endswith("T00:00:00Z")  # the 7 days before today, the same all day
    assert grafana["for"] == ["5m", "10m", "30m"]

    # Kept: only a period not run yet today is asked of Grafana.
    again = replay(logged_in, "10m", "1m")
    assert again.status_code == 200
    assert grafana["for"] == ["5m", "10m", "30m", "1m"]
    assert again.json()["results"][1]["incidents"] == 1


def test_replay_refuses_a_period_grafana_does_not_take(
    logged_in: TestClient, grafana: dict[str, list[str]]
) -> None:
    response = replay(logged_in, "soon")
    assert (response.status_code, response.json()["error"]) == (400, "pending")
    assert "pending" in response.json()["fields"]
    assert grafana["for"] == []


def test_replay_of_an_unknown_team_is_404_before_grafana(
    logged_in: TestClient, grafana: dict[str, list[str]], mock: respx.MockRouter
) -> None:
    assert replay(logged_in, "10m", team_id="nope").status_code == 404
    assert not any(call.request.url.path.endswith("/alert-rules/r1") for call in mock.calls)


def test_replay_needs_view_on_the_rule_folder(
    logged_in: TestClient, grafana: dict[str, list[str]], mock: respx.MockRouter
) -> None:
    mock_permissions(mock, [grant("Edit", teamId=99, team="other")])
    response = replay(logged_in, "10m")
    assert (response.status_code, response.json()["error"]) == (403, "folder_access")
    assert grafana["for"] == []


def test_replay_is_unavailable_when_grafana_has_no_backtest(
    logged_in: TestClient, grafana: dict[str, list[str]], mock: respx.MockRouter
) -> None:
    mock.post(BACKTEST).respond(404)
    response = replay(logged_in, "10m")
    assert (response.status_code, response.json()["error"]) == (409, "replay_unavailable")


def test_one_replay_per_person_and_a_team_limit(
    app: FastAPI, logged_in: TestClient, grafana: dict[str, list[str]]
) -> None:
    replays = app.state.services.replays
    replays.running.add(USERNAME)
    busy = replay(logged_in, "10m")
    assert (busy.status_code, busy.json()["error"]) == (429, "busy")
    replays.running.clear()

    replays.by_team[("team", "t1")] = [replays.clock()] * TEAM_LIMIT
    limited = replay(logged_in, "10m")
    assert (limited.status_code, limited.json()["error"]) == (429, "replay_limit")
    assert limited.json()["message"].startswith("This team")
    assert grafana["for"] == []


def test_a_rule_outside_the_teams_folders_is_refused(
    logged_in: TestClient, grafana: dict[str, list[str]]
) -> None:
    # r1 is in f1, t1's folder; t2 holds f2 only: its id spends, and dodges, no team's limit.
    response = replay(logged_in, "10m", team_id="t2")
    assert (response.status_code, response.json()["error"]) == (403, "not_team_rule")
    assert grafana["for"] == []


def test_the_hourly_limit_is_also_the_persons(
    app: FastAPI, logged_in: TestClient, grafana: dict[str, list[str]]
) -> None:
    replays = app.state.services.replays
    replays.by_team[("login", USERNAME)] = [replays.clock()] * TEAM_LIMIT
    limited = replay(logged_in, "10m")  # t1 itself has replayed nothing
    assert (limited.status_code, limited.json()["error"]) == (429, "replay_limit")
    assert limited.json()["message"].startswith("You replayed")
    assert grafana["for"] == [] and replays.by_team[("team", "t1")] == []


def test_each_replay_counts_for_the_team_and_the_person(
    app: FastAPI, logged_in: TestClient, grafana: dict[str, list[str]]
) -> None:
    assert replay(logged_in, "10m").status_code == 200
    replays = app.state.services.replays
    assert len(replays.by_team[("team", "t1")]) == len(replays.by_team[("login", USERNAME)]) == 1
