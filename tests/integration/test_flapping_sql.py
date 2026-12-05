"""V2-3 on a real SQL Server: the flapping read of one rule (`FLAPPING_SQL`, R-9) and the fixes of
the rule page (`RulePage.fixes`). Grafana is faked over HTTP; rows, prefix and clean-up are those of
test_rules_route.py.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

from typing import Any

import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.errors import DatabaseUnavailableError
from icecream.weekly import WeeklyReader
from tests.conftest import GRAFANA
from tests.integration.test_rule_page import get, paths
from tests.integration.test_rules_route import (
    API,
    PREFIX,
    WEEK_2,
    Grafana,
    alert,
    client,  # noqa: F401 (a fixture: an org Admin)
    clock,  # noqa: F401 (a fixture)
    grafana,  # noqa: F401 (a fixture)
    make_team,
    pool,  # noqa: F401 (a fixture)
    publish,
    sign_in,  # noqa: F401 (a fixture)
    sql_settings,  # noqa: F401 (a fixture)
    v1,
)

pytestmark = pytest.mark.integration

FLAPPING, STUCK = 16, 8
UPDATED = "2026-11-30T10:00:00Z"


def flapping(rule: str, cycles: int | None, active_seconds: int | None, mask: int = FLAPPING):
    """One alert of `rule` with its episodes (cycles) and the seconds it was active in all."""
    [row] = alert(rule, mask, cycles=cycles)
    return [{**row, "active_seconds": active_seconds}]


# Mean episodes 30, 60, 100 and 400 s.
FLAP_ROWS = [
    *flapping("flap", 2, 60),
    *flapping("flap", 1, 60),
    *flapping("flap", 2, 200),
    *flapping("flap", 1, 400),
]


def run_id(run: str) -> str:
    return f"{PREFIX}{run}"


def test_flapping_sql_ignores_other_rules_and_non_flapping_rows(pool: WebDatabasePool) -> None:
    team_id = make_team(pool, "Icecream IT Flapping SQL", API)
    publish(
        pool,
        team_id,
        "flap",
        WEEK_2,
        [
            *FLAP_ROWS,
            *flapping("flap", 1, 5, mask=STUCK),  # not flapping
            *flapping("flap", 0, 5),  # no episode
            *flapping("flap", None, None),  # a past run's row: no cycles, no seconds
            *flapping("other", 1, 5),  # another rule
        ],
    )
    reader = WeeklyReader(pool)

    alerts, p80, le = reader.flapping(run_id("flap"), f"{PREFIX}flap")  # type: ignore[misc]

    # PERCENTILE_CONT(0.8) of 30, 60, 100, 400: 100 + 0.4 x 300.
    assert (alerts, round(p80, 6)) == (4, 220.0)
    assert le == {60: 2, 120: 3, 300: 3, 600: 4, 900: 4}
    assert reader.flapping(run_id("flap"), f"{PREFIX}none") is None


# The brief's statement, PERCENTILE_CONT ... OVER (): FLAPPING_SQL must answer as it does.
PERCENTILE_CONT_SQL = """WITH m AS (SELECT CAST(active_seconds AS FLOAT) / cycles AS mean_s
           FROM icecream_alerts
           WHERE run_id = :run_id AND rule_uid = :rule_uid AND (problem_mask & 16) <> 0
             AND cycles > 0 AND active_seconds IS NOT NULL)
SELECT TOP 1 COUNT(*) OVER () AS alerts,
       PERCENTILE_CONT(0.8) WITHIN GROUP (ORDER BY mean_s) OVER () AS p80,
       SUM(CASE WHEN mean_s <= 60 THEN 1 ELSE 0 END) OVER () AS le_60,
       SUM(CASE WHEN mean_s <= 120 THEN 1 ELSE 0 END) OVER () AS le_120,
       SUM(CASE WHEN mean_s <= 300 THEN 1 ELSE 0 END) OVER () AS le_300,
       SUM(CASE WHEN mean_s <= 600 THEN 1 ELSE 0 END) OVER () AS le_600,
       SUM(CASE WHEN mean_s <= 900 THEN 1 ELSE 0 END) OVER () AS le_900
FROM m"""
# (cycles, active_seconds) of each alert of a rule: sizes 1 to 12, ties, equal values, long ones.
SETS = {
    "one": [(1, 45)],
    "two": [(1, 10), (1, 100)],
    "ties": [(1, 60), (2, 120), (1, 60), (3, 180), (1, 61)],
    "same": [(2, 50)] * 6,
    "spread": [(1 + i % 3, 7 + 97 * i) for i in range(12)],
    "eight": [(1, 5 + 41 * i) for i in range(8)],  # 0.8 x 7 = 5.6: three fifths between
    "long": [(1, 950), (1, 30), (2, 2000), (1, 299), (1, 300), (4, 1201), (1, 601)],
}


def test_flapping_sql_answers_as_percentile_cont(pool: WebDatabasePool) -> None:
    team_id = make_team(pool, "Icecream IT Flapping Percentile", API)
    rows = [
        row
        for name, alerts in SETS.items()
        for cycles, seconds in alerts
        for row in flapping(name, cycles, seconds)
    ]
    publish(pool, team_id, "pct", WEEK_2, rows)
    reader = WeeklyReader(pool)

    for name in SETS:
        params = {"run_id": run_id("pct"), "rule_uid": f"{PREFIX}{name}"}
        with pool.connect() as db:
            expected = db.query_one(PERCENTILE_CONT_SQL, params)
        assert expected is not None
        alerts, p80, le = reader.flapping(run_id("pct"), f"{PREFIX}{name}")  # type: ignore[misc]
        assert alerts == expected["alerts"], name
        assert abs(p80 - expected["p80"]) < 1e-9, name
        assert le == {step: expected[f"le_{step}"] for step in le}, name


# The rule page.


def rule_in_grafana(**extra: Any) -> dict[str, Any]:
    return {
        **v1("flap", "Orders consumer lag", API),
        "for": "0s",
        "noDataState": "NoData",
        "execErrState": "Error",
        "updated": UPDATED,
        **extra,
    }


def serve(mock: respx.MockRouter, grafana: Grafana, rule: dict[str, Any]) -> respx.Route:
    """The rule (its folder's ruler answer and its own read) and its group's interval (60 s).
    Returns the group's route."""
    grafana.serve([rule])
    return mock.get(f"{GRAFANA}/api/v1/provisioning/folder/{API}/rule-groups/g").respond(
        json={"interval": 60, "rules": []}
    )


def fixes(http: TestClient, team_id: str) -> list[dict[str, Any]]:
    page = get(http, team_id, "flap")
    assert page.status_code == 200, page.text
    return list(page.json()["fixes"])


def test_the_page_proposes_a_pending_period_and_resolve_states(
    client: TestClient, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream IT Flapping Page", API)
    stuck = flapping("flap", 1, 50_000, mask=STUCK)
    publish(pool, team_id, "flap", WEEK_2, [*FLAP_ROWS, *stuck])
    serve(mock, grafana, rule_in_grafana(execErrState="KeepLast"))

    # p80 220 s + 60 s: 5m, which 3 of the 4 flapping alerts ended within.
    assert fixes(client, team_id) == [
        {
            "problem": "stuck",
            "settings": {"for": None, "no_data_state": None, "exec_err_state": "Error"},
            "share": None,
            "updated": UPDATED,
        },
        {
            "problem": "flapping",
            "settings": {"for": "5m", "no_data_state": None, "exec_err_state": None},
            "share": 75,
            "updated": UPDATED,
        },
    ]


def test_no_card_where_nothing_fits(
    client: TestClient, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """A current `for` of 15 minutes leaves no step above it; a stuck rule already resolving."""
    team_id = make_team(pool, "Icecream IT Flapping None", API)
    publish(pool, team_id, "flap", WEEK_2, [*FLAP_ROWS, *flapping("flap", 1, 9, mask=STUCK)])
    serve(mock, grafana, rule_in_grafana(**{"for": "15m"}))

    assert fixes(client, team_id) == []


@pytest.mark.parametrize("current", ["1d", "25h"])
def test_a_for_that_cannot_be_read_leaves_the_stuck_fix(
    client: TestClient,
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
    current: str,
) -> None:
    """No flapping card when the rule's `for` can't be read (no step is known to be above it)."""
    team_id = make_team(pool, f"Icecream IT Flapping For {current}", API)
    publish(pool, team_id, "flap", WEEK_2, [*FLAP_ROWS, *flapping("flap", 1, 9, mask=STUCK)])
    serve(mock, grafana, rule_in_grafana(noDataState="Alerting", **{"for": current}))

    assert [fix["problem"] for fix in fixes(client, team_id)] == ["stuck"]


def test_no_group_read_without_a_flapping_or_stuck_problem(
    client: TestClient, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    team_id = make_team(pool, "Icecream IT Flapping Quiet", API)
    publish(pool, team_id, "flap", WEEK_2, alert("flap", 1))  # heartbeat only
    group = serve(mock, grafana, rule_in_grafana())

    assert fixes(client, team_id) == []
    assert not group.called


def test_rule_page_reads_the_rule_once_with_fixes(
    client: TestClient, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """The fixes use the rule the page read: one alert-rules GET, and one rule-group GET for the
    interval; never a second read of the rule, a list, or a folder beyond the team's."""
    team_id = make_team(pool, "Icecream IT Flapping Once", API)
    publish(pool, team_id, "flap", WEEK_2, [*FLAP_ROWS, *flapping("flap", 1, 9, mask=STUCK)])
    serve(mock, grafana, rule_in_grafana(noDataState="Alerting"))
    start = len(mock.calls)

    assert [fix["problem"] for fix in fixes(client, team_id)] == ["stuck", "flapping"]

    called = paths(mock, start)
    assert called.count(f"/api/v1/provisioning/alert-rules/{PREFIX}flap") == 1
    assert called.count(f"/api/v1/provisioning/folder/{API}/rule-groups/g") == 1
    assert "/api/v1/provisioning/alert-rules" not in called
    assert not any(path.startswith("/api/search") for path in called)


def test_fix_carries_the_rules_updated(
    client: TestClient, mock: respx.MockRouter, pool: WebDatabasePool, grafana: Grafana
) -> None:
    """Each fix is of the rule as the page read it: its `updated` is the one Edit's 409 `changed`
    check compares."""
    team_id = make_team(pool, "Icecream IT Flapping Updated", API)
    publish(pool, team_id, "flap", WEEK_2, [*FLAP_ROWS, *flapping("flap", 1, 9, mask=STUCK)])
    raw = rule_in_grafana(noDataState="Alerting", updated="2026-12-01T08:09:10Z")
    serve(mock, grafana, raw)

    body = fixes(client, team_id)

    assert [fix["updated"] for fix in body] == [raw["updated"]] * 2


def test_a_failed_read_leaves_the_page_without_fixes(
    client: TestClient,
    mock: respx.MockRouter,
    pool: WebDatabasePool,
    grafana: Grafana,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team_id = make_team(pool, "Icecream IT Flapping Broken", API)
    publish(pool, team_id, "flap", WEEK_2, FLAP_ROWS)
    serve(mock, grafana, rule_in_grafana())

    def broken(*_: Any) -> None:
        raise DatabaseUnavailableError

    monkeypatch.setattr(WeeklyReader, "flapping", broken)
    assert fixes(client, team_id) == []
