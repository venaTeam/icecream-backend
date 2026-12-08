"""The weekly reads' query plans on a real SQL Server (`SQL_TEST_DATABASE`, default `alerts_bi_test`).

NF-1 and NF-3 hold because every read of the weekly screens (Overview, Action plan, Alerts and
History) seeks `run_icecream_alerts` on `run_id`. A plan that scans the table instead reads every
week of every team: fast with a few thousand rows, a failure at the full size. Each statement the
screens run is taken from `icecream.weekly` and asked for its plan with `SET SHOWPLAN_XML ON`, which
compiles it and runs nothing. A Table Scan, Clustered Index Scan or Index Scan of the table, or a
seek of it with no seek predicate on `run_id`, fails the case.

The plan depends on how much data there is, so the module writes its own: one team with 27 weeks,
the newest of 50,000 alerts, the others of 2,000, under `icecream-it-plan-` (deleted before and
after, and nothing else is). Run with `pytest -m plan_check -rs tests/integration/test_query_plans.py`.
"""

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import Database, WebDatabasePool, connect

from icecream.audit import DELETED_UIDS_SQL
from icecream.progress import PACE_WEEKS
from icecream.registry.store import MIGRATIONS_FOR_SQL, ORIGINALS_OF_TEAM_SQL
from icecream.weekly import (
    ALERTS_SQL,
    APPLICATIONS_SQL,
    FIND_WEEK_SQL,
    FLAPPING_SQL,
    HISTORY_MIGRATED_SQL,
    HISTORY_V1_SQL,
    HISTORY_V2_SQL,
    HISTORY_WEEKS_SQL,
    LETTERS_SQL,
    LOUDEST_SQL,
    PHASE_SQL,
    RULE_GROUPS_SQL,
    RULE_LABELS_SQL,
    RULE_UIDS_SQL,
    TO_FIX_COUNT_SQL,
    VERDICTS_SQL,
    WEEK_ALERTS_SQL,
)
from tests.integration.test_rules_route import PREFIX, WEEK_2, make_team, publish

pytestmark = [pytest.mark.integration, pytest.mark.plan_check]

PLAN = f"{PREFIX}plan-"
FOLDER = f"{PLAN}f"
WEEKS, BIG_WEEK, SMALL_WEEK, RULES = 27, 50_000, 2_000, 50
SHOWPLAN = "{http://schemas.microsoft.com/sqlserver/2004/07/showplan}"
TABLE = "[run_icecream_alerts]"

# The week's alerts: `i` runs from 0 to :alerts, a cross join of digits in one set-based INSERT.
WEEK_SQL = """WITH d AS (SELECT n FROM (VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9))
                   AS d (n)),
     s AS (SELECT TOP (:alerts)
                  a.n + 10 * b.n + 100 * c.n + 1000 * e.n + 10000 * g.n AS i
           FROM d AS a CROSS JOIN d AS b CROSS JOIN d AS c CROSS JOIN d AS e CROSS JOIN d AS g
           ORDER BY i)
INSERT INTO run_icecream_alerts (run_id, alert_id, alert_schema, application, key_field, component,
                                 message, rule_uid, problem_mask, checked, cycles, events,
                                 first_seen, last_seen)
SELECT :run_id, HASHBYTES('SHA2_256', CONCAT(:run_id, N'/', i)),
       CASE WHEN i % 5 = 0 THEN N'v2' ELSE N'v1' END, CONCAT(N'app-', i % 7), CONCAT(N'k', i),
       N'node', CONCAT(N'alert ', i),
       CASE WHEN i % 23 = 0 THEN NULL ELSE CONCAT(:rule, i % :rules) END,
       i % 64, i % 3, i % 9, i % 101 + 1, :now, :now
FROM s"""
# V2-3: a rule of 20 flapping alerts in the newest week, as a rule of admin's benchmark seed has
# (50,000 alerts, 2,500 rules). Its rows copy 20 of the week's, with their own ids.
# The old tool's migrations of the whole organisation, with no team, spread over the team's windows:
# a few thousand, none of a rule of the team (the most `EXISTS` has to look for). Each is in a folder
# of its own, half of them clone-and-delete, as the old tool's rows are: a statistic with no
# clone-and-delete row, or with one folder holding every row, makes a scan of 3,000 rows the cheaper
# plan for any statement that reads them by folder.
OLD_TOOL_ROWS = 3_000
OLD_TOOL_SQL = """WITH d AS (SELECT n FROM (VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9))
                   AS d (n)),
     s AS (SELECT TOP (:rows) a.n + 10 * b.n + 100 * c.n + 1000 * e.n AS i
           FROM d AS a CROSS JOIN d AS b CROSS JOIN d AS c CROSS JOIN d AS e ORDER BY i)
INSERT INTO rule_migrations (original_uid, original_title, created_uid, created_title, folder_uid,
                             deleted_original, created_via, migrated_by, migrated_at, team_id,
                             source, source_id)
SELECT CONCAT(:plan, N'other', i), N'Rule', CONCAT(:plan, N'oc', i), N'Rule v2',
       CONCAT(:plan, N'elsewhere', i), 0,
       CASE WHEN i % 2 = 0 THEN N'clone-and-delete' ELSE N'clone' END, N'alice',
       DATEADD(hour, -(i * 7 % (:weeks * 168)) - 1, :newest), NULL, N'old tool',
       CONCAT(:plan, N'o', i)
FROM s"""
FEW = f"{PLAN}few"
FEW_SQL = """INSERT INTO run_icecream_alerts (run_id, alert_id, alert_schema, application, key_field,
                                 component, message, rule_uid, problem_mask, checked, cycles,
                                 events, active_seconds, first_seen, last_seen)
SELECT TOP (20) run_id, HASHBYTES('SHA2_256', CONCAT(N'few/', key_field)), alert_schema,
       application, CONCAT(N'few-', key_field), component, message, :rule, 16, checked, 2, events,
       120, first_seen, last_seen
FROM run_icecream_alerts WHERE run_id = :run_id ORDER BY alert_id"""


@dataclass(frozen=True)
class World:
    team_id: str
    run_id: str  # the newest week, of 50,000 alerts
    older_run_id: str
    rule_uids: list[str]


def _clean(pool: WebDatabasePool) -> None:
    with pool.connect() as db, db.transaction():
        like = {"p": f"{PLAN}%"}
        db.execute("DELETE FROM review_publications WHERE run_id LIKE :p", like)
        db.execute("DELETE FROM runs WHERE run_id LIKE :p", like)  # and its alerts
        for table in ("team_operators", "team_folders", "team_changes", "teams"):
            # The team's id is its name's slug, `icecream-it-plan`: no dash after, unlike the runs.
            db.execute(f"DELETE FROM {table} WHERE team_id = :team", {"team": PLAN.rstrip("-")})
        db.execute(
            "DELETE FROM rule_migrations WHERE original_uid LIKE :p OR source_id LIKE :p", like
        )


@pytest.fixture(scope="module")
def world() -> Iterator[World]:
    """Seeded once for the module. The conftest's skip is a function fixture, so it is made here."""
    config = load_sql_config()
    try:
        with connect(config, "master") as db:
            db.query("SELECT 1 AS one")
    except Exception as exc:
        reason = f"SQL Server is not reachable: {type(exc).__name__}"
        if os.environ.get("ICECREAM_STACK") == "1":  # the CI job: a check that did not run fails
            pytest.fail(reason)
        pytest.skip(reason)
    pool = WebDatabasePool(config, config.test_database)
    _clean(pool)  # what a crashed run left
    try:
        team_id = make_team(pool, "Icecream IT Plan", FOLDER)
        runs = [f"{PLAN}w{n}" for n in range(WEEKS)]
        for n, run_id in enumerate(runs):
            end = WEEK_2 - timedelta(days=7 * n)
            publish(pool, team_id, f"plan-w{n}", end, [])
            with pool.connect() as db, db.transaction():
                db.execute(
                    WEEK_SQL,
                    {
                        "run_id": run_id,
                        "alerts": BIG_WEEK if n == 0 else SMALL_WEEK,
                        "rule": f"{PLAN}r",
                        "rules": RULES,
                        "now": end - timedelta(days=1),
                    },
                )
        rule_uids = [f"{PLAN}r{k}" for k in range(RULES)]
        with pool.connect() as db, db.transaction():
            # The old tool's rows have no team: History finds theirs through the alerts and folders.
            for k in range(60):
                db.execute(
                    """INSERT INTO rule_migrations (original_uid, original_title, created_uid,
                                                    created_title, folder_uid, deleted_original,
                                                    created_via, migrated_by, migrated_at, team_id,
                                                    source, source_id)
                       VALUES (:original, N'Rule', :created, N'Rule v2', :folder, :deleted,
                               N'clone', N'alice', :at, NULL, N'old tool', :source_id)""",
                    {
                        "original": rule_uids[k % RULES],
                        "created": f"{PLAN}c{k}",
                        "folder": FOLDER,
                        "deleted": k % 2,
                        "at": WEEK_2 - timedelta(days=3 * k),
                        "source_id": f"{PLAN}m{k}",
                    },
                )
            db.execute(
                OLD_TOOL_SQL,
                {"rows": OLD_TOOL_ROWS, "plan": PLAN, "weeks": WEEKS, "newest": WEEK_2},
            )
            # The statistics a plan is made from, the same on any server.
            db.execute(FEW_SQL, {"run_id": runs[0], "rule": FEW})
            db.execute("UPDATE STATISTICS run_icecream_alerts WITH FULLSCAN")
            db.execute("UPDATE STATISTICS rule_migrations WITH FULLSCAN")
        yield World(team_id, runs[0], runs[1], rule_uids)
    finally:
        _clean(pool)
        pool.dispose()


def plan_of(db: Database, sql: str, params: dict[str, Any]) -> str:
    """The estimated plan as XML: SQL Server compiles the statement and runs none of it."""
    db.execute("SET SHOWPLAN_XML ON")
    try:
        rows = db.query(sql, params)
    finally:
        db.execute("SET SHOWPLAN_XML OFF")
    assert len(rows) == 1, "a statement under SHOWPLAN_XML answers with its plan only"
    return str(next(iter(rows[0].values())))


def unbounded_reads(plan: str, table: str = TABLE, column: str = "run_id") -> list[str]:
    """Each read of `run_icecream_alerts` in the plan with no seek predicate on `run_id`, as
    `<operator> of <index>`: a scan, or a seek on some other column. The XML is SQL Server's own
    plan of a statement of this repository. `table` and `column` are for another table's read. A
    key lookup is left out: it reads the rows another read of the plan found, by their key."""
    found = []
    for op in ET.fromstring(plan).iter(f"{SHOWPLAN}RelOp"):
        for access in (*op.findall(f"{SHOWPLAN}IndexScan"), *op.findall(f"{SHOWPLAN}TableScan")):
            target = access.find(f"{SHOWPLAN}Object")
            if target is None or target.get("Table") != table:
                continue
            if access.get("Lookup") in ("1", "true"):
                continue
            seeks = access.find(f"{SHOWPLAN}SeekPredicates")
            on_run = seeks is not None and any(
                ref.get("Column") == column for ref in seeks.iter(f"{SHOWPLAN}ColumnReference")
            )
            if not on_run:
                found.append(f"{op.get('PhysicalOp')} of {target.get('Index') or 'the heap'}")
    return found


def residuals(plan: str, table: str = TABLE) -> list[str]:
    """Each read of `table` that tests its rows after reading them (a residual `Predicate`, not
    part of the seek), as the columns it tests. Under a join, that is every row the seek found
    read again for each outer row: a rule's uid tested this way reads the whole week per uid."""
    found = []
    for access in ET.fromstring(plan).iter(f"{SHOWPLAN}IndexScan"):
        target = access.find(f"{SHOWPLAN}Object")
        residual = access.find(f"{SHOWPLAN}Predicate")
        if target is None or target.get("Table") != table or residual is None:
            continue
        found.append(
            ",".join(
                sorted(
                    {
                        ref.get("Column", "")
                        for ref in residual.iter(f"{SHOWPLAN}ColumnReference")
                        if ref.get("Table") == table
                    }
                )
            )
        )
    return found


def openjson_joins(plan: str) -> list[str]:
    """The physical join each OPENJSON list is joined by (its nearest join above it)."""
    parent = {
        child: op
        for op in ET.fromstring(plan).iter(f"{SHOWPLAN}RelOp")
        for child in op.findall(f"./*/{SHOWPLAN}RelOp")
    }
    found = []
    for op in parent:
        target = op.find(f".//{SHOWPLAN}Object")
        if op.get("LogicalOp") != "Table-valued function" or target is None:
            continue
        if "OPENJSON" not in (target.get("Table") or ""):
            continue
        above = parent.get(op)
        while above is not None and "Join" not in (above.get("LogicalOp") or ""):
            above = parent.get(above)
        found.append(above.get("PhysicalOp", "") if above is not None else "none")
    return found


@pytest.fixture
def db(world: World) -> Iterator[Database]:
    config = load_sql_config()
    with connect(config, config.test_database) as database:
        yield database


def _facts(world: World) -> str:
    """Some rules Migrated, Deleted or Ready, as `facts_json` gives them: the JOIN has rows."""
    rows = [
        {"uid": uid, "migrated": k % 5 == 0, "deleted": k % 7 == 0, "ready": k % 3 == 0}
        | {"fixed_mask": 2 if k % 4 == 0 else 0}
        for k, uid in enumerate(world.rule_uids)
    ]
    return json.dumps(rows, separators=(",", ":"))


def _alerts(world: World) -> dict[str, Any]:
    """What `WeeklyReader.alerts_page` binds, for the defaults of the Alerts route (To fix)."""
    return {
        "run_id": world.run_id,
        "facts": _facts(world),
        "title_uids": "[]",
        "problem_bits": 0,
        "pattern": None,
        "app": None,
        "schema": None,
        "fix": 1,
        "problem": 0,
        "rule": None,
        "bucket": None,
        "offset": 0,
        "rule_uids": None,
    }


def _linked(world: World) -> dict[str, Any]:
    """The linked-alerts route: every alert of an LVL3 team's rules, 300 uids (25 of the week)."""
    uids = [*world.rule_uids[:25], *(f"{PLAN}elsewhere-r{k}" for k in range(275))]
    return _alerts(world) | {"fix": 0, "rule_uids": json.dumps(sorted(uids))}


def _team(world: World) -> dict[str, Any]:
    return {"team_id": world.team_id}


def _every_week(world: World) -> dict[str, Any]:
    """History: every week the team has (no bound)."""
    return {"team_id": world.team_id, "weeks": None}


def _pace(world: World) -> dict[str, Any]:
    """The Overview's pace: the newest weeks only."""
    return {"team_id": world.team_id, "weeks": PACE_WEEKS}


def _week(world: World) -> dict[str, Any]:
    return {"team_id": world.team_id, "key": None}  # the latest week, as every screen first asks


def _groups(world: World) -> dict[str, Any]:
    return {"run_id": world.run_id, "app": None}


def _run(world: World) -> dict[str, Any]:
    return {"run_id": world.run_id}


def _labels(world: World) -> dict[str, Any]:
    """Every rule of the week, as if the team's folders held none of them: the most it asks."""
    return {"run_id": world.run_id, "uids": json.dumps(list(world.rule_uids))}


def _phase(world: World) -> dict[str, Any]:
    return {"team_id": world.team_id, "run_id": world.run_id}


def _loudest(world: World) -> dict[str, Any]:
    return {"run_id": world.run_id, "app": None}


def _week_alerts(world: World) -> dict[str, Any]:
    return {"run_id": world.run_id, "app": None}


def _to_fix(world: World) -> dict[str, Any]:
    return {"run_id": world.run_id, "facts": _facts(world)}


Case = tuple[str, Callable[[World], dict[str, Any]]]
# The statements of each screen, in the order the route runs them, with the parameters it binds.
SCREENS: dict[str, list[Case]] = {
    "overview": [
        (FIND_WEEK_SQL, _week),
        (RULE_GROUPS_SQL, _groups),
        (RULE_LABELS_SQL, _labels),
        (APPLICATIONS_SQL, _run),
        (PHASE_SQL, _phase),
        (LOUDEST_SQL, _loudest),
        # The side column's pace (`migrated_weeks`): the History statements of weeks and
        # migrations, no alert row read.
        (HISTORY_WEEKS_SQL, _pace),
        (HISTORY_MIGRATED_SQL, _pace),
    ],
    "plan": [
        (FIND_WEEK_SQL, _week),
        (RULE_GROUPS_SQL, _groups),
        (RULE_LABELS_SQL, _labels),
        (APPLICATIONS_SQL, _run),
    ],
    "alerts": [
        (FIND_WEEK_SQL, _week),
        (APPLICATIONS_SQL, _run),
        (ALERTS_SQL, _alerts),
        (LETTERS_SQL, _run),
        (WEEK_ALERTS_SQL, _week_alerts),
        (TO_FIX_COUNT_SQL, _to_fix),
    ],
    "linked-alerts": [
        (FIND_WEEK_SQL, _week),
        (ALERTS_SQL, _linked),
        (LETTERS_SQL, _run),
        (WEEK_ALERTS_SQL, _week_alerts),
    ],
    # The assistant's context search: the week's fired rules the team's folders don't hold.
    "search": [
        (FIND_WEEK_SQL, _week),
        (RULE_UIDS_SQL, _run),
        (RULE_LABELS_SQL, _labels),
    ],
    "history": [
        (HISTORY_WEEKS_SQL, _every_week),
        (HISTORY_V1_SQL, _team),
        (HISTORY_V2_SQL, _team),
        (HISTORY_MIGRATED_SQL, _every_week),
    ],
}
NAMES = {
    FIND_WEEK_SQL: "week",
    RULE_GROUPS_SQL: "groups",
    RULE_LABELS_SQL: "labels",
    RULE_UIDS_SQL: "rule_uids",
    APPLICATIONS_SQL: "applications",
    PHASE_SQL: "phase",
    LOUDEST_SQL: "loudest",
    ALERTS_SQL: "page",
    LETTERS_SQL: "letters",
    WEEK_ALERTS_SQL: "week_alerts",
    TO_FIX_COUNT_SQL: "to_fix",
    HISTORY_WEEKS_SQL: "weeks",
    HISTORY_V1_SQL: "v1",
    HISTORY_V2_SQL: "v2",
    HISTORY_MIGRATED_SQL: "migrated",
}
# A case admin's indexes do not yet let seek: `screen:name` -> why. Strict, so the day an index
# makes the plan seek, the case fails until this is dropped (docs/performance/icecream-reads.md).
KNOWN_SCANS: dict[str, str] = {}
CASES = [
    pytest.param(
        screen,
        sql,
        params,
        id=f"{screen}:{NAMES[sql]}",
        marks=[pytest.mark.xfail(strict=True, reason=KNOWN_SCANS[f"{screen}:{NAMES[sql]}"])]
        if f"{screen}:{NAMES[sql]}" in KNOWN_SCANS
        else [],
    )
    for screen, cases in SCREENS.items()
    for sql, params in cases
]


@pytest.mark.parametrize(("screen", "sql", "params"), CASES)
def test_every_read_seeks_on_run_id(
    world: World, db: Database, screen: str, sql: str, params: Callable[[World], dict[str, Any]]
) -> None:
    plan = plan_of(db, sql, params(world))

    assert unbounded_reads(plan) == [], f"{screen}:{NAMES[sql]} reads run_icecream_alerts whole"


def row_limits(plan: str) -> list[int]:
    """The row limit of each Top and Top N Sort of the plan."""
    root = ET.fromstring(plan)
    return [
        *(int(sort.get("Rows", 0)) for sort in root.iter(f"{SHOWPLAN}TopSort")),
        *(
            int(value.get("ScalarString", "0").strip("()"))
            for top in root.iter(f"{SHOWPLAN}TopExpression")
            for value in top.iter(f"{SHOWPLAN}ScalarOperator")
        ),
    ]


@pytest.mark.parametrize(
    "sql", [HISTORY_WEEKS_SQL, HISTORY_MIGRATED_SQL], ids=["weeks", "migrated"]
)
def test_the_pace_reads_the_newest_weeks_only(world: World, db: Database, sql: str) -> None:
    """R-12: the Overview's pace keeps the newest PACE_WEEKS weeks (a Top of the weeks, which the
    migrations' windows come from) and History, with no bound, every week it has."""
    bounded = plan_of(db, sql, _pace(world))

    assert row_limits(bounded) == [PACE_WEEKS]
    assert unbounded_reads(bounded) == []
    assert min(row_limits(plan_of(db, sql, _every_week(world)))) > WEEKS


def test_the_migrations_are_read_by_the_windows_of_the_weeks_kept(
    world: World, db: Database
) -> None:
    """The `EXISTS` for the old tool's rows runs on what the scan of `rule_migrations` passes: the
    window of each week kept is in the scan's own predicate, not joined after the `EXISTS` has run
    for every migration of the organisation (the plan before the APPLY). The world has 3,000 such
    rows, none of a rule of the team, in 27 weeks."""
    plan = plan_of(db, HISTORY_MIGRATED_SQL, _pace(world))

    [scan] = [
        scan
        for scan in ET.fromstring(plan).iter(f"{SHOWPLAN}IndexScan")
        if (target := scan.find(f"{SHOWPLAN}Object")) is not None
        and target.get("Table") == "[rule_migrations]"
    ]
    predicate = scan.find(f"{SHOWPLAN}Predicate")
    assert predicate is not None
    assert "migrated_at" in ET.tostring(predicate, encoding="unicode")
    assert unbounded_reads(plan) == []  # and the alerts of the `EXISTS` are seeks on `run_id`


def assert_lists_run_once_and_table_is_seeked(plan: str, indexes: set[str]) -> None:
    """Each OPENJSON list of the plan runs once (no rebind or rewind), and `rule_migrations` is read
    by seeks only, with each of `indexes` among them."""
    root = ET.fromstring(plan)
    lists = [
        op
        for op in root.iter(f"{SHOWPLAN}RelOp")
        if op.get("PhysicalOp") == "Table-valued function"
    ]
    assert lists
    again = [
        float(op.get("EstimateRebinds", 0)) + float(op.get("EstimateRewinds", 0)) for op in lists
    ]
    assert again == [0.0] * len(lists), "the list runs again for each row of the table"
    reads = {
        scan.find(f"{SHOWPLAN}Object").get("Index"): scan  # type: ignore[union-attr]
        for scan in root.iter(f"{SHOWPLAN}IndexScan")
        if (target := scan.find(f"{SHOWPLAN}Object")) is not None
        and target.get("Table") == "[rule_migrations]"
    }
    assert {f"[{index}]" for index in indexes} <= reads.keys()
    scans = [
        index for index, scan in reads.items() if scan.find(f"{SHOWPLAN}SeekPredicates") is None
    ]
    assert scans == [], f"rule_migrations is scanned: {scans}"


def test_migrations_for_reads_the_list_once_and_seeks_the_table(world: World, db: Database) -> None:
    """Every team screen asks the registry for the migrations of its rules (2,500 for the heavy
    team). The old `original_uid IN (...) OR created_uid IN (...)` scanned `rule_migrations` and ran
    the uid list again for each of its rows (8.9 s with 3,000 rows, which the world holds): the
    list must run once for each time the statement names it, and the table be read by seeks on the
    uid indexes (`ix_rule_migrations_original`, `ix_rule_migrations_created`) and the key."""
    uids = json.dumps([f"{PLAN}u{k}" for k in range(2_500)])

    assert_lists_run_once_and_table_is_seeked(
        plan_of(db, MIGRATIONS_FOR_SQL, {"uids": uids}),
        {"ix_rule_migrations_original", "ix_rule_migrations_created"},
    )


def test_originals_of_team_reads_the_list_once_and_seeks_the_table(
    world: World, db: Database
) -> None:
    """Every team screen asks the registry for the team's originals: its own rows, and the old
    tool's clone-and-delete rows of its folders. The old `team_id = ... OR folder_uid IN (...)` had
    the shape that took 10.5 s for `migrations_for`: it scanned `rule_migrations` (the whole
    organisation's rows, 3,000 in the world) and ran the folder list again for each row (1,499
    times). It must be two seeks, `ix_rule_migrations_team` and `ix_rule_migrations_folder`, the
    list run once, and the rows read by their key."""
    folders = json.dumps([FOLDER, *(f"{PLAN}f{k}" for k in range(1, 40))])

    assert_lists_run_once_and_table_is_seeked(
        plan_of(db, ORIGINALS_OF_TEAM_SQL, {"team_id": world.team_id, "folders": folders}),
        {"ix_rule_migrations_team", "ix_rule_migrations_folder"},
    )


def test_flapping_seeks_run_id(world: World, db: Database) -> None:
    """V2-3, R-18: a rule's rows of one week by a seek on `ix_run_icecream_alerts_rule` on both
    its keys (`run_id`, `rule_uid`), then a key lookup of the primary key for `active_seconds`,
    which the index does not include; never the table. (For a rule with a large share of the
    week's alerts, as the world's 50 rules have, SQL Server may read the week by the primary key's
    `run_id` instead: one week either way, which the check holds it to.)"""
    plan = plan_of(db, FLAPPING_SQL, {"run_id": world.run_id, "rule_uid": FEW})

    assert unbounded_reads(plan) == []
    reads = {
        target.get("Index"): access
        for access in ET.fromstring(plan).iter(f"{SHOWPLAN}IndexScan")
        if (target := access.find(f"{SHOWPLAN}Object")) is not None and target.get("Table") == TABLE
    }
    assert set(reads) == {"[ix_run_icecream_alerts_rule]", "[pk_run_icecream_alerts]"}
    seek = reads["[ix_run_icecream_alerts_rule]"].find(f"{SHOWPLAN}SeekPredicates")
    assert seek is not None
    keys = {column.get("Column") for column in seek.iter(f"{SHOWPLAN}ColumnReference")}
    assert {"run_id", "rule_uid"} <= keys
    assert reads["[pk_run_icecream_alerts]"].get("Lookup") == "1"  # the key lookup
    big = {"run_id": world.run_id, "rule_uid": world.rule_uids[0]}
    assert unbounded_reads(plan_of(db, FLAPPING_SQL, big)) == []


def test_verdicts_seeks_run_id(world: World, db: Database) -> None:
    """V2-9: one rule's verdicts of one week by a seek on `ix_run_icecream_alerts_rule` on both
    its keys, which includes `problem_mask` and `checked`: no key lookup, no other read of the
    table, for a rule of the world's size and for one with a large share of the week."""
    for rule in (FEW, world.rule_uids[0]):
        plan = plan_of(db, VERDICTS_SQL, {"run_id": world.run_id, "rule_uid": rule})

        assert unbounded_reads(plan) == []
        reads = {
            target.get("Index"): access
            for access in ET.fromstring(plan).iter(f"{SHOWPLAN}IndexScan")
            if (target := access.find(f"{SHOWPLAN}Object")) is not None
            and target.get("Table") == TABLE
        }
        assert set(reads) == {"[ix_run_icecream_alerts_rule]"}
        seek = reads["[ix_run_icecream_alerts_rule]"].find(f"{SHOWPLAN}SeekPredicates")
        assert seek is not None
        keys = {column.get("Column") for column in seek.iter(f"{SHOWPLAN}ColumnReference")}
        assert {"run_id", "rule_uid"} <= keys


def test_the_check_sees_a_scan(world: World, db: Database) -> None:
    """A control: no index starts with `application`, so this must scan, and be found."""
    plan = plan_of(
        db, "SELECT COUNT(*) AS n FROM run_icecream_alerts WHERE application = :app", {"app": "x"}
    )

    assert unbounded_reads(plan) != []


def test_a_seek_on_run_id_passes(world: World, db: Database) -> None:
    """The other control: the primary key's first column is `run_id`."""
    plan = plan_of(db, LETTERS_SQL, {"run_id": world.run_id})

    assert TABLE in plan and unbounded_reads(plan) == []


def test_a_seek_on_another_column_is_found(world: World, db: Database) -> None:
    """The third control: a seek that is not on `run_id` reads every week, as a scan does. No index
    of `run_icecream_alerts` starts with another column, so a temporary table has one on
    `application`, and its plan seeks it."""
    db.execute(
        """CREATE TABLE #probe (run_id NVARCHAR(64) NOT NULL, application NVARCHAR(64) NOT NULL,
                                INDEX ix_application (application) INCLUDE (run_id))"""
    )
    db.execute("INSERT INTO #probe VALUES (N'r', N'a')")
    plan = plan_of(
        db,
        "SELECT run_id FROM #probe WITH (INDEX (ix_application)) WHERE application = :a",
        {"a": "a"},
    )

    assert 'PhysicalOp="Index Seek"' in plan  # a seek, not a scan
    assert unbounded_reads(plan, "[#probe]") == ["Index Seek of [ix_application]"]


def test_deleted_uids_seeks_the_rule_index(world: World, db: Database) -> None:
    """`RuleChanges.deleted_uids` reads `rule_changes` by `ix_rule_changes_rule`, never whole."""
    uids = json.dumps([f"{PLAN}rule-{k}" for k in range(RULES)])
    plan = plan_of(db, DELETED_UIDS_SQL, {"uids": uids})

    assert "[rule_changes]" in plan
    assert unbounded_reads(plan, "[rule_changes]", "rule_uid") == []


def test_rule_labels_reads_the_week_once(world: World, db: Database) -> None:
    """`WeeklyReader.rule_labels`: the week's alerts read once by a seek on `run_id`, and hashed
    against the uids asked for. Never a loop over the uids with `rule_uid` tested after a read of
    the week: on the heavy team's 2,500 rules that read 50,000 alerts a uid, 43 s (run 7)."""
    plan = plan_of(db, RULE_LABELS_SQL, _labels(world))

    assert TABLE in plan and unbounded_reads(plan) == []
    assert residuals(plan) == []
    assert openjson_joins(plan) == ["Hash Match"]


def test_the_linked_alerts_rule_list_is_hash_joined(world: World, db: Database) -> None:
    """The linked-alerts route's rule uids (2,500, a large team) are joined by HASH, as the titles
    are, each list parsed once: the `IN (SELECT ... FROM OPENJSON)` form was a merge join, 0.57 s
    for 2,500 uids against 0.16 s."""
    uids = [*world.rule_uids[:25], *(f"{PLAN}elsewhere-r{k}" for k in range(2_475))]
    plan = plan_of(db, ALERTS_SQL, _linked(world) | {"rule_uids": json.dumps(sorted(uids))})

    joins = openjson_joins(plan)
    assert joins and set(joins) == {"Hash Match"}, joins
    assert unbounded_reads(plan) == []


def test_rule_uids_seeks_run_id_on_the_rule_index(world: World, db: Database) -> None:
    """`WeeklyReader.rule_uids`, which every context search runs: the week's distinct rules from
    `ix_run_icecream_alerts_rule`, by a seek on `run_id`, never the whole table."""
    plan = plan_of(db, RULE_UIDS_SQL, _run(world))

    assert TABLE in plan and "[ix_run_icecream_alerts_rule]" in plan
    # `rule_uid IS NOT NULL` is part of the seek, not tested after it.
    assert unbounded_reads(plan) == [] and residuals(plan) == []
