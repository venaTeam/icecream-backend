"""The published weeks and their History numbers, on a real SQL Server (`icecream_it`, or
`SQL_TEST_DATABASE`), through `WeeklyReader.history` and `GET /api/teams/{id}/weeks`.

Rows are written with the helpers of test_rules_route.py. Every id here starts `icecream-it-hist-`
and only those rows are deleted, before and after each test, so a test run of another lane that
shares the database keeps its own. `test_checkout_history_equals_mock` reads the local stack's
database (`icecream_local`, built by `local/stack.py up`) and writes nothing; it runs with
`ICECREAM_STACK=1`. Run with `pytest -m integration -rs tests/integration/test_history.py`.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.contract.models import HistoryRow, Weeks
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from icecream.states import Bit
from icecream.weekly import WeeklyReader
from tests.integration.test_rules_route import (
    PREFIX,
    WEEK_1,
    WEEK_2,
    alert,
    client,  # noqa: F401 (a fixture: an org Admin)
    clock,  # noqa: F401 (a fixture)
    make_team,
    sign_in,  # noqa: F401 (a fixture)
    sql_settings,  # noqa: F401 (a fixture)
)
from tests.integration.test_rules_route import (
    publish as publish_run,
)
from tests.integration.test_teams_sql import CHILD_TABLES

pytestmark = pytest.mark.integration

HIST = f"{PREFIX}hist-"
NEW = datetime(2026, 11, 30)  # the end of the newest week of a five-week team
UTC_MINUS_2 = timezone(timedelta(hours=-2))
TODAY = datetime(2026, 12, 3, 9, tzinfo=UTC)  # after the newest published week


def clean(pool: WebDatabasePool) -> None:
    """Delete this file's rows only; test_rules_route.py's `pool` would take every `icecream-it-`."""
    with pool.connect() as db, db.transaction():
        like = {"p": f"{HIST}%"}
        db.execute("DELETE FROM review_publications WHERE run_id LIKE :p", like)
        db.execute("DELETE FROM runs WHERE run_id LIKE :p", like)  # and its alerts
        for table in (*CHILD_TABLES, "teams"):
            db.execute(f"DELETE FROM {table} WHERE team_id LIKE :p", like)
        db.execute(
            """DELETE FROM rule_migrations
               WHERE original_uid LIKE :p OR created_uid LIKE :p OR folder_uid LIKE :p""",
            like,
        )


@pytest.fixture
def pool(sql_settings: Settings) -> Iterator[WebDatabasePool]:  # noqa: F811
    pool = open_pool(sql_settings)
    clean(pool)  # what a crashed run left
    try:
        yield pool
    finally:
        clean(pool)
        pool.dispose()


@pytest.fixture
def reader(pool: WebDatabasePool) -> WeeklyReader:
    return WeeklyReader(pool)


def team(pool: WebDatabasePool, name: str, *folders: str) -> str:
    return make_team(pool, f"Icecream IT Hist {name}", *(f"{PREFIX}{uid}" for uid in folders))


def publish(
    pool: WebDatabasePool, team_id: str, run: str, end: datetime, *rest: Any, **kw: Any
) -> None:
    publish_run(pool, team_id, f"hist-{run}", end, *rest, **kw)


def set_phase(pool: WebDatabasePool, run: str, phase: str) -> None:
    with pool.connect() as db, db.transaction():
        db.execute(
            "UPDATE runs SET phase_derived = :phase WHERE run_id = :run",
            {"phase": phase, "run": f"{HIST}{run}"},
        )


def migrate(
    pool: WebDatabasePool,
    when: datetime,
    original: str | None,
    team_id: str | None,
    via: str = "clone",
    folder: str | None = None,
) -> None:
    """A registry row made at `when` (a timezone-aware time, as the clock of a request is)."""
    SqlRegistry(pool, lambda: when.timestamp()).record_migration(
        original_uid=None if original is None else f"{PREFIX}{original}",
        original_title="Original",
        created_uid=f"{PREFIX}{original or 'hist-none'}-v2",
        created_title="Copy",
        folder_uid=None if folder is None else f"{PREFIX}{folder}",
        deleted_original=via == "clone-and-delete",
        created_via=via,
        migrated_by="alice",
        team_id=team_id,
    )


def migrated_of(rows: list[HistoryRow]) -> list[int]:
    return [row.rules_migrated for row in rows]


def test_five_weeks_newest_first(pool: WebDatabasePool, reader: WeeklyReader) -> None:
    team_id, other = team(pool, "Five"), team(pool, "Other")
    ends = [NEW - timedelta(days=7 * i) for i in range(5)]  # newest first
    for i, end in enumerate(reversed(ends)):  # published in the other order
        publish(
            pool,
            team_id,
            f"five-{i}",
            end,
            [
                *alert("hist-a", Bit.GENERIC_MESSAGE, n=2, cycles=3),
                *alert("hist-b", 0, cycles=4),
                *alert("hist-b", 0, cycles=None if i == 0 else 4, app="other"),
                *alert("hist-c", 0, schema="v2", checked=True),
                *alert("hist-d", Bit.HEARTBEAT, schema="v2"),
                *alert("hist-e", Bit.GENERIC_MESSAGE | Bit.CRITICAL_NO_RUNBOOK, schema="v2"),
                *alert("hist-f", Bit.FLAPPING | Bit.CRITICAL_NO_RUNBOOK, schema="v2"),
                *alert("hist-g", 0, schema="v2", checked=False),
                *alert(None, 0, cycles=1),
            ],
        )
    set_phase(pool, "five-0", "phase_0")
    set_phase(pool, "five-1", "phase_0")
    set_phase(pool, "five-2", "phase_1")
    set_phase(pool, "five-3", "phase_1")
    set_phase(pool, "five-4", "phase_2")
    publish(pool, other, "five-other", NEW, alert("hist-a", 0, n=9))

    rows = reader.history(team_id)

    utc_ends = [end.replace(tzinfo=UTC) for end in ends]  # the API says the naive UTC is UTC
    assert [row.week.window_end for row in rows] == utc_ends
    assert [row.week.key for row in rows] == [end.date() for end in ends]
    assert [row.week.window_start for row in rows] == [end - timedelta(days=7) for end in utc_ends]
    assert [row.week.latest for row in rows] == [True, False, False, False, False]
    assert [row.phase for row in rows] == ["phase_2", "phase_1", "phase_1", "phase_0", "phase_0"]
    # v1: a (2 alerts, 3 cycles each), b (two alerts, 4 each) and one with no rule (1 cycle):
    # 5 alerts and 15 cycles of two rules. The oldest week ("five-0") has one v1 alert with no
    # cycles, so that week has none (WK-3). v2: 5 alerts, and c and f meet the standard (a
    # critical alert with no runbook and a flapping one change nothing, WK-7); d is to delete, e
    # needs a better message, g was not checked.
    assert [
        (r.v1_alerts, r.v1_cycles, r.v1_rules_fired, r.v2_alerts, r.v2_meeting) for r in rows
    ] == [(5, 15, 2, 5, 2)] * 4 + [(5, None, 2, 5, 2)]
    assert migrated_of(rows) == [0] * 5


def test_withdrawn_week_absent(pool: WebDatabasePool, reader: WeeklyReader) -> None:
    team_id = team(pool, "Withdrawn")
    publish(pool, team_id, "wd-old", WEEK_1, alert("hist-a", 0))
    publish(pool, team_id, "wd-new", WEEK_2, alert("hist-a", 0, n=3))
    publish(
        pool, team_id, "wd-gone", datetime(2026, 12, 7), alert("hist-a", 0, n=9), withdrawn=True
    )

    rows = reader.history(team_id)

    assert [row.week.window_end for row in rows] == [
        w.replace(tzinfo=UTC) for w in (WEEK_2, WEEK_1)
    ]
    assert [row.v1_alerts for row in rows] == [3, 1]
    assert [row.week.latest for row in rows] == [True, False]


def test_week_without_cycles(pool: WebDatabasePool, reader: WeeklyReader) -> None:
    team_id = team(pool, "No Cycles")
    publish(pool, team_id, "nc-old", WEEK_1, alert("hist-a", 0, n=2, cycles=None))
    publish(
        pool, team_id, "nc-new", WEEK_2, [*alert("hist-a", 0), *alert("hist-b", 0, cycles=None)]
    )

    rows = reader.history(team_id)

    assert [row.v1_cycles for row in rows] == [None, None]
    assert [row.v1_alerts for row in rows] == [2, 2]  # the events are there; only cycles are not


def test_week_with_no_v1_alert_has_zero_numbers(
    pool: WebDatabasePool, reader: WeeklyReader
) -> None:
    team_id = team(pool, "Quiet")
    publish(pool, team_id, "qt-empty", WEEK_1, [])
    publish(pool, team_id, "qt-v2", WEEK_2, alert("hist-a", 0, schema="v2", cycles=None))

    rows = reader.history(team_id)

    assert [(r.v1_alerts, r.v1_cycles, r.v1_rules_fired) for r in rows] == [(0, 0, 0)] * 2
    assert [(r.v2_alerts, r.v2_meeting) for r in rows] == [(1, 1), (0, 0)]


def test_rules_migrated_in_utc_week(pool: WebDatabasePool, reader: WeeklyReader) -> None:
    team_id = team(pool, "Utc")
    publish(pool, team_id, "utc-a", datetime(2026, 11, 16), [])  # [Nov 9, Nov 16)
    publish(pool, team_id, "utc-b", datetime(2026, 11, 23), [])  # [Nov 16, Nov 23)
    publish(pool, team_id, "utc-c", datetime(2026, 11, 30), [])  # [Nov 23, Nov 30)

    # 2026-11-15T23:30-02:00 is 2026-11-16T01:30Z, in the second week, not the first.
    migrate(pool, datetime(2026, 11, 15, 23, 30, tzinfo=UTC_MINUS_2), "hist-late", team_id)
    # Midnight UTC that starts a week is in it, and the instant before is in the week before.
    migrate(pool, datetime(2026, 11, 23, tzinfo=UTC), "hist-edge", team_id)
    migrate(pool, datetime(2026, 11, 22, 23, 59, 59, tzinfo=UTC), "hist-before", team_id)
    migrate(pool, datetime(2026, 11, 8, 12, tzinfo=UTC), "hist-early", team_id)  # no week has it

    rows = reader.history(team_id)

    assert [row.week.key.isoformat() for row in rows] == ["2026-11-30", "2026-11-23", "2026-11-16"]
    assert migrated_of(rows) == [1, 2, 0]


def test_migrated_weeks_are_the_weeks_and_migrations_of_history(
    pool: WebDatabasePool, reader: WeeklyReader
) -> None:
    """V2-5: the pace reads these, and no alert: the Overview cannot read every week's alerts."""
    team_id = team(pool, "Paced")
    publish(pool, team_id, "pc-a", datetime(2026, 11, 23), alert("hist-fired", 0))
    publish(pool, team_id, "pc-b", datetime(2026, 11, 30), alert("hist-fired", 0))
    migrate(pool, datetime(2026, 11, 25, 12, tzinfo=UTC), "hist-pc-1", team_id)
    migrate(pool, datetime(2026, 11, 26, 12, tzinfo=UTC), "hist-pc-2", team_id)
    migrate(pool, datetime(2026, 11, 20, 12, tzinfo=UTC), "hist-pc-3", team_id)

    paced = reader.migrated_weeks(team_id)

    assert [(w.week, w.rules_migrated) for w in paced] == [
        (row.week, row.rules_migrated) for row in reader.history(team_id)
    ]
    assert [w.rules_migrated for w in paced] == [2, 1]
    assert reader.migrated_weeks(team(pool, "Never Published")) == []


def test_migrated_weeks_bounded_leave_out_the_older_weeks_and_their_migrations(
    pool: WebDatabasePool, reader: WeeklyReader
) -> None:
    """R-12: the pace needs the newest weeks only, so the weeks past the bound and the migrations in
    their windows (an old-tool row of the team's rule too) are not read."""
    team_id = team(pool, "Bounded")
    ends = [NEW - timedelta(days=7 * i) for i in range(5)]  # newest first
    for i, end in enumerate(reversed(ends)):
        publish(pool, team_id, f"bd-{i}", end, alert("hist-fired", 0))
    for i, end in enumerate(ends):
        made = (end - timedelta(days=1)).replace(tzinfo=UTC)
        migrate(pool, made, f"hist-bd-{i}", team_id)  # a clone of the team's
        migrate(pool, made, "hist-fired", None)  # an old tool's, found through the alerts

    every = reader.migrated_weeks(team_id)
    bounded = reader.migrated_weeks(team_id, 2)

    assert [w.rules_migrated for w in every] == [2, 2, 2, 2, 2]
    assert bounded == every[:2]
    assert reader.migrated_weeks(team_id, 99) == every
    assert [w.rules_migrated for w in reader.migrated_weeks(team_id, 1)] == [2]


def test_rules_migrated_counts_clones_of_the_team(
    pool: WebDatabasePool, reader: WeeklyReader
) -> None:
    team_id, other = team(pool, "Counts"), team(pool, "Counts Other")
    publish(pool, team_id, "ct-a", WEEK_2, alert("hist-fired", 0))
    publish(pool, other, "ct-o", WEEK_2, [])
    in_week = datetime(2026, 11, 25, 12, tzinfo=UTC)

    migrate(pool, in_week, "hist-own", team_id)  # a clone
    migrate(pool, in_week, "hist-own-d", team_id, via="clone-and-delete")
    migrate(pool, in_week, "hist-own-seed", team_id, via="seed")  # found later, not migrated then
    migrate(pool, in_week, "hist-own-new", team_id, via="create")  # made from scratch
    migrate(pool, in_week, None, team_id)  # no original
    migrate(pool, in_week, "hist-theirs", other)  # another team's

    assert migrated_of(reader.history(team_id)) == [2]
    assert migrated_of(reader.history(other)) == [1]


@pytest.mark.parametrize("via", ["assistant", "request"])
def test_rules_migrated_counts_named_surface_clones(
    pool: WebDatabasePool, reader: WeeklyReader, via: str
) -> None:
    team_id, other = team(pool, f"Named {via}"), team(pool, f"Named {via} Other")
    publish(pool, team_id, f"{via}-a", WEEK_2, [])
    publish(pool, other, f"{via}-o", WEEK_2, [])
    in_week = datetime(2026, 11, 25, 12, tzinfo=UTC)

    migrate(pool, in_week, f"hist-{via}", team_id, via=via)
    migrate(pool, in_week, f"hist-{via}-theirs", other, via=via)  # another team's

    assert migrated_of(reader.history(team_id)) == [1]
    assert migrated_of(reader.history(other)) == [1]


def test_old_tool_rows_count_when_the_rule_fired_for_the_team(
    pool: WebDatabasePool, reader: WeeklyReader
) -> None:
    team_id, other = (
        team(pool, "Old Tool", "hist-mine"),
        team(pool, "Old Tool Other", "hist-theirs"),
    )
    publish(pool, team_id, "ot-a", WEEK_1, alert("hist-fired", 0))  # fired in an older week
    publish(pool, team_id, "ot-b", WEEK_2, [])
    publish(pool, other, "ot-o", WEEK_2, alert("hist-fired-other", 0))
    in_week = datetime(2026, 11, 25, 12, tzinfo=UTC)

    migrate(pool, in_week, "hist-fired", None)  # fired for the team in any published week
    migrate(pool, in_week, "hist-fired-other", None)  # fired for another team
    migrate(pool, in_week, "hist-never", None, via="clone-and-delete", folder="hist-mine")  # W21
    migrate(pool, in_week, "hist-never-b", None, via="clone-and-delete", folder="hist-theirs")
    migrate(
        pool, in_week, "hist-never-c", None, via="clone", folder="hist-mine"
    )  # not the original's
    migrate(pool, in_week, "hist-never-d", None, via="seed", folder="hist-mine")
    migrate(pool, in_week, "hist-fired", None, via="seed")

    assert migrated_of(reader.history(team_id)) == [2, 0]
    assert migrated_of(reader.history(other)) == [2]


def test_past_week_unchanged_by_later_migration(
    pool: WebDatabasePool, reader: WeeklyReader
) -> None:
    team_id = team(pool, "Later")
    publish(pool, team_id, "lt-old", WEEK_1, alert("hist-r", 0, n=2))
    publish(pool, team_id, "lt-new", WEEK_2, alert("hist-r", 0, n=3))
    migrate(pool, datetime(2026, 11, 25, tzinfo=UTC), "hist-r", team_id)
    before = reader.history(team_id)

    migrate(pool, TODAY, "hist-r-again", team_id)  # after every week
    migrate(pool, TODAY, "hist-r", None, via="clone-and-delete")

    after = reader.history(team_id)
    assert after == before
    assert migrated_of(after) == [1, 0]
    assert [row.v1_alerts for row in after] == [3, 2]  # the rule's alerts stay where it fired


def test_no_week(pool: WebDatabasePool, reader: WeeklyReader, client: TestClient) -> None:  # noqa: F811
    team_id = team(pool, "Empty")
    assert reader.history(team_id) == []
    assert reader.history(f"{HIST}nobody") == []

    response = client.get(f"/api/teams/{team_id}/weeks")

    assert response.status_code == 200
    assert response.json() == {"weeks": [], "phase": "no_data"}


def test_weeks_route(pool: WebDatabasePool, client: TestClient) -> None:  # noqa: F811
    team_id = team(pool, "Route")
    publish(pool, team_id, "rt-old", WEEK_1, alert("hist-a", 0))
    publish(pool, team_id, "rt-new", WEEK_2, alert("hist-a", 0, n=2))
    set_phase(pool, "rt-old", "phase_0")
    set_phase(pool, "rt-new", "done")

    response = client.get(f"/api/teams/{team_id}/weeks")

    assert response.status_code == 200
    body = Weeks.model_validate(response.json())
    assert body.phase == "done"  # the newest week's
    assert [(r.week.key.isoformat(), r.phase, r.v1_alerts) for r in body.weeks] == [
        ("2026-11-30", "done", 2),
        ("2026-11-23", "phase_0", 1),
    ]
    assert response.json()["weeks"][0]["week"] == {
        "key": "2026-11-30",
        "window_start": "2026-11-23T00:00:00Z",  # UTC, said: a browser reads no offset as local
        "window_end": "2026-11-30T00:00:00Z",
        "latest": True,
    }


def test_weeks_route_unknown_team(client: TestClient, pool: WebDatabasePool) -> None:  # noqa: F811
    response = client.get(f"/api/teams/{HIST}nobody/weeks")

    assert response.status_code == 404
    assert response.json() == {"error": "not_found", "message": "Team not found."}


# The mock's History rows for Checkout Platform (alerts-bi-design, branch backup/icecream-spec,
# docs/mockups/icecream/app.js, `seedTeams()` and `weekRows()`): this week from its 13 alerts (12
# v1 with 93 cycles of 7 rules, one v2 that meets the standard), then its `history`. Rules migrated
# is left out: the sample's registry rows decide it.
MOCK_CHECKOUT = [
    # (key, phase, v1 alerts, v1 cycles, v1 rules fired, v2 alerts, v2 meeting)
    ("2026-11-23", "phase_1", 12, 93, 7, 1, 1),
    ("2026-11-16", "phase_1", 13, 104, 6, 1, 1),
    ("2026-11-09", "phase_1", 13, 112, 6, 0, 0),
    ("2026-11-02", "phase_0", 14, 121, 6, 0, 0),
    ("2026-10-26", "phase_0", 15, 130, 7, 0, 0),
    ("2026-10-19", "phase_0", 16, 141, 7, 0, 0),
]


def test_checkout_history_equals_mock() -> None:
    if os.environ.get("ICECREAM_STACK") != "1":
        pytest.skip("ICECREAM_STACK=1 is not set: the local stack's database is not read")
    local = WebDatabasePool(load_sql_config(), "icecream_local")
    try:
        try:
            with local.connect() as db:
                weeks = db.query_one(
                    "SELECT COUNT(*) AS n FROM icecream_weeks WHERE team_id = 'checkout'"
                )
        except Exception as exc:
            pytest.skip(f"icecream_local can't be read: {type(exc).__name__}")
        if weeks is None or weeks["n"] != len(MOCK_CHECKOUT):
            pytest.skip("icecream_local has no sample for Checkout: run `local/stack.py up`")

        rows: list[HistoryRow] = WeeklyReader(local).history("checkout")
    finally:
        local.dispose()

    assert [
        (
            r.week.key.isoformat(),
            r.phase,
            r.v1_alerts,
            r.v1_cycles,
            r.v1_rules_fired,
            r.v2_alerts,
            r.v2_meeting,
        )
        for r in rows
    ] == MOCK_CHECKOUT
    assert [r.week.latest for r in rows] == [True] + [False] * 5
    assert all(r.week.window_end - r.week.window_start == timedelta(days=7) for r in rows)
