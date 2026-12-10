"""The published weeks and their alerts, read from admin's views (migration 024).

`icecream_weeks` and `icecream_alerts` hold only published weeks that were not withdrawn (WK-1).
History also reads `portal_reviews` (the only place with a week's phase) and `rule_migrations`.
Nothing here writes. Every failure of the database is `DatabaseUnavailableError` (503), and its
log line has the exception's class only: SQL Server's own text can quote a value.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any, Literal

from alerts_bi_shared.db.connection import Database, WebDatabasePool
from alerts_bi_shared.logging_setup import log

from icecream.contract.models import (
    AlertRef,
    HistoryRow,
    Loudest,
    Phase,
    Problem,
    SchemaVersion,
    State,
    Totals,
    WeekRef,
)
from icecream.errors import ApiError, DatabaseUnavailableError
from icecream.fixes import FOR_STEPS
from icecream.lane_sql import BUCKET_SQL, FACTS_JOIN, TO_FIX_SQL
from icecream.states import PROBLEM_OF, V2_STATE_OF, v2_category

WEEK_NOT_FOUND = "Week not found."


class WeekNotFound(ApiError):  # noqa: N818 (the name the plan and its callers use)
    """The team has no published week with this key."""

    def __init__(self) -> None:
        super().__init__(404, "week_not_found", WEEK_NOT_FOUND)


@dataclass(frozen=True)
class Week:
    run_id: str
    window_start: datetime
    window_end: datetime
    key: date  # `window_end.date()`, the portal's URL key, so old links map one to one
    # True for a week read as the newest (no key asked). False says nothing: a week asked for by
    # its key may be the newest too, unless `latest_and_chosen_groups` (which knows) returned it.
    latest: bool = field(default=False, compare=False)

    def ref(self, latest: bool) -> WeekRef:
        """The week as a screen shows it; `latest` is what the route knows of it."""
        return WeekRef(
            key=self.key, window_start=self.window_start, window_end=self.window_end, latest=latest
        )


@dataclass(frozen=True)
class WeekRule:
    """A rule that fired in a team's newest week, with the facts SQL holds of it."""

    uid: str
    schema: Literal["v1", "v2"]
    migrated: bool
    deleted: bool
    alerts: list[tuple[int, bool]] = field(default_factory=list)  # (problem mask, checked)


@dataclass(frozen=True)
class MigratedWeek:
    """A published week and the rules migrated in it: what the pace needs of `HistoryRow`."""

    week: WeekRef
    rules_migrated: int


@dataclass(frozen=True)
class RuleGroup:
    """The alerts of one rule (None: no rule, WK-11) that share a schema, a mask and a check."""

    rule_uid: str | None
    schema: Literal["v1", "v2"]
    mask: int
    checked: bool
    alerts: int
    cycles: int | None  # None when any alert of the group has none (WK-3)
    events: int


@dataclass(frozen=True)
class AlertRecord:
    """One alert of a published week: every column of `icecream_alerts` but the team's id.

    The message and the key can quote what a rule fired on, so they stay out of `repr`."""

    window_start: datetime
    window_end: datetime
    run_id: str
    alert_id: str  # hex
    alert_schema: Literal["v1", "v2"]
    application: str
    key_field: str = field(repr=False)
    component: str | None
    node_name: str | None
    message: str | None = field(repr=False)
    severity: str | None
    rule_uid: str | None
    rule_url: str | None
    problem_mask: int
    checked: bool
    cycles: int | None
    events: int
    active_seconds: int | None
    first_seen: datetime
    last_seen: datetime


PAGE_ALERTS = 25  # AL-1


@dataclass(frozen=True)
class AlertFilters:
    """The Alerts route's parameters (AL-2). `icecream.alerts.alerts_page` trims `q`."""

    app: str | None = None
    fix: bool = True
    schema: SchemaVersion | None = None
    bucket: State | None = None
    problem: Problem | None = None
    rule: str | None = None
    q: str | None = None
    page: int = 1
    # Only the alerts of these rules (the linked-alerts route); None: every alert, and an empty
    # list none. An alert with no rule is in no list.
    rule_uids: tuple[str, ...] | None = None


@dataclass(frozen=True)
class RuleLabel:
    """What the week's newest alert of a rule says of it: how a rule outside the team's folders is
    named, with no read of Grafana. The message can quote what the rule fired on (not in `repr`)."""

    rule_uid: str
    application: str
    component: str
    message: str = field(repr=False)
    alert_schema: str


def label_of(label: RuleLabel) -> str:
    """A rule's name from its alert: the message, else its uid."""
    return label.message.strip() or label.rule_uid


@dataclass(frozen=True)
class FiredRule:
    """A rule's alerts in the whole week and its loudest alert's events: AL-4's letters."""

    uid: str
    alerts: int
    loudest: int


# BUCKET_SQL's value for each State: a v1 lane is itself, a v2 state its category.
_BUCKET_OF: dict[str, str] = {state: category for category, state in V2_STATE_OF.items()}
_BIT_OF: dict[Problem, int] = {problem: int(bit) for bit, problem in PROBLEM_OF.items()}
# Search ignores case (AL-2): both sides lowered, then compared binary, which is also the fastest
# LIKE over tens of thousands of rows. `application` is binary itself (migration 024).
_LOWER_LIKE = "COLLATE Latin1_General_100_BIN2 LIKE LOWER(:pattern) ESCAPE '\\'"

# One statement (NF-3): the keys of the week's alerts within every filter but search (`week`),
# then the bucket (`filtered`), the totals, and the page, whose columns are read for its 25 rows
# only. A list has no View filter: every alert of the week is shown. The LEFT JOIN keeps the
# totals on a page beyond the end. The OPENJSON join is HASH (see FACTS_JOIN); `:title_uids` lists
# each rule once (a repeat would repeat its alerts).
# Measured on a week of 50,000 alerts and 2,500 rules, only as far as the table of
# docs/performance/icecream-reads.md goes (no search, and searches that 0, 20, 600 and 2,500 titles
# have; page 1,000 and past the end for some): no run over 0.4 s. The titles as `rule_uid IN
# (SELECT ... FROM OPENJSON)` were parsed again for each alert: 1.8 s for 600 matching titles, 5 s
# for 2,500 (9 s on page 1,000).
# `:rule_uids` (NULL: every alert) is a JSON list of uids, each once (a repeat would repeat its
# alerts), compared in the column's binary collation. HASH, as the titles: on the week of 50,000,
# the `IN (SELECT ... FROM OPENJSON)` form was a merge join, 0.57 s (median) for 2,500 uids and 0.75 s
# on page 1,000; the join 0.16 s for 300 or 2,500 uids, either page. It costs the Alerts page
# (NULL) about 20 ms.
ALERTS_SQL = f"""WITH week AS (
    SELECT a.alert_id, a.cycles, a.events,
           {BUCKET_SQL} AS bucket,
           CASE WHEN :pattern IS NULL
                  OR LOWER(a.message) {_LOWER_LIKE}
                  OR LOWER(a.application) {_LOWER_LIKE}
                  OR LOWER(a.component) {_LOWER_LIKE}
                  OR tm.uid IS NOT NULL
                  OR (a.problem_mask & ~ISNULL(f.fixed_mask, 0) & :problem_bits) <> 0
                THEN 1 ELSE 0 END AS hit
    FROM icecream_alerts AS a
    {FACTS_JOIN}
    LEFT HASH JOIN OPENJSON(:title_uids)
        WITH (uid NVARCHAR(256) COLLATE Latin1_General_100_BIN2 '$') AS tm ON tm.uid = a.rule_uid
    LEFT HASH JOIN OPENJSON(:rule_uids)
        WITH (uid NVARCHAR(256) COLLATE Latin1_General_100_BIN2 '$') AS ru ON ru.uid = a.rule_uid
    WHERE a.run_id = :run_id
      AND (:rule_uids IS NULL OR ru.uid IS NOT NULL)
      AND (:app IS NULL OR a.application = :app)
      AND (:schema IS NULL OR a.alert_schema = :schema)
      AND (:fix = 0 OR {TO_FIX_SQL} = 1)
      AND (:problem = 0 OR (a.problem_mask & ~ISNULL(f.fixed_mask, 0) & :problem) <> 0)
      AND (:rule IS NULL OR a.rule_uid = :rule)
),
filtered AS (SELECT * FROM week WHERE :bucket IS NULL OR bucket = :bucket),
totals AS (
    SELECT COUNT(*) AS found_alerts,
           CASE WHEN COUNT(cycles) = COUNT(*) THEN ISNULL(SUM(CAST(cycles AS BIGINT)), 0) END
               AS found_cycles,
           ISNULL(SUM(CAST(events AS BIGINT)), 0) AS found_events
    FROM filtered WHERE hit = 1
),
page AS (
    SELECT alert_id, bucket FROM filtered WHERE hit = 1
    ORDER BY ISNULL(cycles, -1) DESC, events DESC, alert_id
    OFFSET :offset ROWS FETCH NEXT {PAGE_ALERTS} ROWS ONLY
)
SELECT t.*, p.bucket, a.window_start, a.window_end, a.run_id, a.alert_id, a.alert_schema,
       a.application, a.key_field, a.component, a.node_name, a.message, a.severity, a.rule_uid,
       a.rule_url, a.problem_mask, a.checked, a.cycles, a.events, a.active_seconds, a.first_seen,
       a.last_seen
FROM totals AS t
LEFT JOIN (page AS p JOIN icecream_alerts AS a ON a.run_id = :run_id AND a.alert_id = p.alert_id)
    ON 1 = 1
ORDER BY ISNULL(a.cycles, -1) DESC, a.events DESC, a.alert_id"""

# The alerts of the week under the application filter only: the Alerts screen tells a week with
# none from filters that match none.
WEEK_ALERTS_SQL = """SELECT COUNT(*) AS alerts FROM icecream_alerts
WHERE run_id = :run_id AND (:app IS NULL OR application = :app)"""

# AL-4: each rule's alerts in the whole week, whatever the filters, and its loudest alert.
LETTERS_SQL = """SELECT rule_uid, COUNT(*) AS alerts, MAX(events) AS loudest FROM icecream_alerts
WHERE run_id = :run_id AND rule_uid IS NOT NULL GROUP BY rule_uid"""

# PG-1: one alert of the week with its bucket (the Alerts row's lane or category). `a.alert_id` is
# the key, so a week's other alerts, or another team's, never match.
ALERT_SQL = f"""SELECT a.window_start, a.window_end, a.run_id, a.alert_id, a.alert_schema,
       a.application, a.key_field, a.component, a.node_name, a.message, a.severity, a.rule_uid,
       a.rule_url, a.problem_mask, a.checked, a.cycles, a.events, a.active_seconds, a.first_seen,
       a.last_seen, {BUCKET_SQL} AS bucket
FROM icecream_alerts AS a
{FACTS_JOIN}
WHERE a.run_id = :run_id AND a.alert_id = :alert_id"""

# PG-2: the week's other alerts of one rule, most events first, as `rule_alerts` orders them.
SIBLINGS_SQL = """SELECT alert_id, message FROM icecream_alerts
WHERE run_id = :run_id AND rule_uid = :rule_uid AND alert_id <> :alert_id
ORDER BY events DESC, first_seen, alert_id"""

# The To fix tab (FR-5): every alert of the week, every application, by the same CASE as Alerts.
TO_FIX_COUNT_SQL = f"""SELECT ISNULL(SUM({TO_FIX_SQL}), 0) AS to_fix FROM icecream_alerts AS a
{FACTS_JOIN}
WHERE a.run_id = :run_id"""

# The reads of the screens, as constants so tests/integration/test_query_plans.py can run each one
# under SET SHOWPLAN_XML. Every one of them reads one run (`run_id`), or, for History, the runs
# of one team through the views.
WEEKS_SQL = """SELECT run_id, window_start, window_end FROM icecream_weeks
WHERE team_id = :team_id ORDER BY window_end DESC, window_start DESC"""

# The week of a key, or the latest for a NULL key.
FIND_WEEK_SQL = """SELECT TOP 1 run_id, window_start, window_end FROM icecream_weeks
WHERE team_id = :team_id
  AND (:key IS NULL OR CAST(window_end AS date) = CAST(:key AS date))
ORDER BY window_end DESC, window_start DESC"""

# The Teams list (v3): every team's newest published week, its phase and its fired rules' groups,
# with what the registry says of each rule. One read for all teams, grouped in SQL (NF-3); the
# registry is asked once per rule group, by its `original_uid` index. No Grafana.
TEAMS_PROGRESS_SQL = """WITH latest AS (
  SELECT team_id, run_id, ROW_NUMBER() OVER (PARTITION BY team_id
                                             ORDER BY window_end DESC, window_start DESC) AS newest
  FROM icecream_weeks),
g AS (
  SELECT l.team_id, r.phase_derived AS phase, a.rule_uid, a.alert_schema, a.problem_mask, a.checked
  FROM latest AS l
  JOIN portal_reviews AS r ON r.team_id = l.team_id AND r.run_id = l.run_id
  LEFT JOIN icecream_alerts AS a ON a.run_id = l.run_id AND a.rule_uid IS NOT NULL
  WHERE l.newest = 1
  GROUP BY l.team_id, r.phase_derived, a.rule_uid, a.alert_schema, a.problem_mask, a.checked)
SELECT g.*,
  CASE WHEN EXISTS (SELECT 1 FROM rule_migrations AS m WHERE m.original_uid = g.rule_uid)
       THEN 1 ELSE 0 END AS migrated,
  CASE WHEN EXISTS (SELECT 1 FROM rule_migrations AS m
                    WHERE m.original_uid = g.rule_uid AND m.deleted_original = 1)
       THEN 1 ELSE 0 END AS deleted
FROM g"""

# HI-1: the team's weeks with their phase, then the v1 numbers, the v2 groups and the migrations.
# `:weeks` keeps the newest that many weeks (R-12: the Overview's pace reads PACE_WEEKS), NULL all.
HISTORY_WEEKS_SQL = """SELECT TOP (COALESCE(:weeks, 2147483647))
       w.run_id, w.window_start, w.window_end, r.phase_derived AS phase
FROM icecream_weeks AS w JOIN portal_reviews AS r
  ON r.team_id = w.team_id AND r.run_id = w.run_id
WHERE w.team_id = :team_id ORDER BY w.window_end DESC, w.window_start DESC"""

HISTORY_V1_SQL = """SELECT run_id, COUNT(*) AS alerts, COUNT(cycles) AS counted,
          SUM(CAST(cycles AS BIGINT)) AS cycles,
          COUNT(DISTINCT rule_uid) AS rules
FROM icecream_alerts WHERE team_id = :team_id AND alert_schema = N'v1'
GROUP BY run_id"""

HISTORY_V2_SQL = """SELECT run_id, problem_mask, checked, COUNT(*) AS alerts FROM icecream_alerts
WHERE team_id = :team_id AND alert_schema = N'v2'
GROUP BY run_id, problem_mask, checked"""

# A migration (a clone, a clone-and-delete, an assistant clone or an approved request) counts in
# the UTC week holding its `migrated_at`. A row of the old tool has no team: it is the team's when its original fired for
# it, or (a clone-and-delete row keeps the original's folder) sits in its folder. The windows are
# HISTORY_WEEKS_SQL's own (`:weeks` bounds them), and each is counted by an APPLY that reads
# `rule_migrations` by that window, so the `EXISTS` below runs only for the migrations in the weeks
# kept (a join made the optimizer run it first, for every migration of the organisation). It seeks
# (`run_id`, `rule_uid`) in each of the team's published weeks, `icecream_weeks` joined to the table
# rather than through `icecream_alerts`, which repeats that view's two joins for each probe: 4 times
# the time (run 9b).
HISTORY_MIGRATED_SQL = f"""WITH w AS ({HISTORY_WEEKS_SQL})
SELECT w.run_id, c.migrated
FROM w CROSS APPLY (
  SELECT COUNT(*) AS migrated FROM rule_migrations AS m
  WHERE m.migrated_at >= w.window_start AND m.migrated_at < w.window_end
    AND m.original_uid IS NOT NULL
    AND m.created_via IN (N'clone', N'clone-and-delete', N'assistant', N'request')
    AND (m.team_id = :team_id OR (m.team_id IS NULL AND (
         EXISTS (SELECT 1 FROM icecream_weeks AS k JOIN run_icecream_alerts AS a
                   ON a.run_id = k.run_id
                 WHERE k.team_id = :team_id AND a.rule_uid = m.original_uid)
         OR (m.created_via = N'clone-and-delete' AND m.folder_uid IN
             (SELECT folder_uid FROM team_folders WHERE team_id = :team_id)))))
) AS c"""

# One read, grouped in SQL (NF-3): never a row for each alert.
RULE_GROUPS_SQL = """SELECT rule_uid, alert_schema, problem_mask, checked,
       COUNT(*) AS alerts,
       CASE WHEN COUNT(cycles) = COUNT(*) THEN SUM(CAST(cycles AS BIGINT)) END AS cycles,
       SUM(CAST(events AS BIGINT)) AS events
FROM icecream_alerts
WHERE run_id = :run_id AND (:app IS NULL OR application = :app)
GROUP BY rule_uid, alert_schema, problem_mask, checked"""

RULE_UIDS_SQL = """SELECT DISTINCT rule_uid FROM icecream_alerts
WHERE run_id = :run_id AND rule_uid IS NOT NULL"""

# The newest alert of the week of each of `:uids`: how a rule outside the team's folders is
# named. The week is read once (a seek on `run_id`) and HASH joined to the uids (the list builds),
# in the column's own binary collation, then each rule's newest is kept. A TOP 1 per uid read the
# whole week for each uid (the rule index lacks `last_seen` and the message): 43 s for 2,500 uids,
# now 0.1 s (run 7).
# `DATALENGTH`: `=` ignores trailing spaces, even binary, so "uid " is another rule. The width is
# the registry's, more than the column's, so a longer uid matches nothing rather than its prefix.
RULE_LABELS_SQL = """SELECT rule_uid, application, component, message, alert_schema
FROM (SELECT a.rule_uid, a.application, a.component, a.message, a.alert_schema,
             ROW_NUMBER() OVER (PARTITION BY a.rule_uid
                                ORDER BY a.last_seen DESC, a.alert_id DESC) AS newest
      FROM OPENJSON(:uids) WITH (uid NVARCHAR(256) COLLATE Latin1_General_100_BIN2 '$') AS w
      INNER HASH JOIN icecream_alerts AS a
          ON w.uid = a.rule_uid AND DATALENGTH(w.uid) = DATALENGTH(a.rule_uid)
      WHERE a.run_id = :run_id) AS ranked
WHERE newest = 1"""

APPLICATIONS_SQL = """SELECT DISTINCT application FROM icecream_alerts WHERE run_id = :run_id
ORDER BY application"""

PHASE_SQL = """SELECT phase_derived AS phase FROM portal_reviews
WHERE team_id = :team_id AND run_id = :run_id"""

# OV-5: the loudest alert of the week, every alert counted (a list has no View filter).
LOUDEST_SQL = """SELECT TOP 1 alert_id, application, component, events, message
FROM icecream_alerts
WHERE run_id = :run_id AND (:app IS NULL OR application = :app)
ORDER BY events DESC, first_seen, alert_id"""

# RP-2: the alerts of one rule in one week, most events first.
RULE_ALERTS_SQL = """SELECT window_start, window_end, run_id, alert_id, alert_schema, application,
       key_field, component, node_name, message, severity, rule_uid, rule_url,
       problem_mask, checked, cycles, events, active_seconds, first_seen, last_seen
FROM icecream_alerts WHERE run_id = :run_id AND rule_uid = :rule_uid
ORDER BY events DESC, first_seen, alert_id"""

# V2-3, R-9: one rule's flapping alerts of one week, by their mean episode (`active_seconds /
# cycles`): how many, the 80th percentile (as PERCENTILE_CONT(0.8)), and how many end within each
# proposed `for` (`fixes.FOR_STEPS`). A seek on `ix_run_icecream_alerts_rule` (run_id, rule_uid), and
# a key lookup for `active_seconds` per row of the rule (R-18: no new index); at most one rule's
# alerts, set-based (G-3). `rule_uid` is a BIN2 column, so its compare is binary. The percentile is
# two ROW_NUMBERs, not PERCENTILE_CONT ... OVER (), whose window spool doubled the time of 5,000
# alerts (docs/performance/icecream-reads.md): `k` is a row's rank from the shortest and `k + j`
# is alerts - 1 on every row (alert_id breaks ties), so the two ranks around 0.8 x (alerts - 1) are
# `4 (k + j) / 5` and the next, `fifths` the part between.
_LE = [f"le_{step}" for step in FOR_STEPS]
_WITHIN = ",\n".join(
    f"             SUM(CASE WHEN mean_s <= {step} THEN 1 ELSE 0 END) AS le_{step}"
    for step in FOR_STEPS
)
FLAPPING_SQL = f"""WITH m AS (SELECT alert_id, CAST(active_seconds AS FLOAT) / cycles AS mean_s
           FROM icecream_alerts
           WHERE run_id = :run_id AND rule_uid = :rule_uid AND (problem_mask & 16) <> 0
             AND cycles > 0 AND active_seconds IS NOT NULL),
r AS (SELECT mean_s, ROW_NUMBER() OVER (ORDER BY mean_s, alert_id) - 1 AS k,
             ROW_NUMBER() OVER (ORDER BY mean_s DESC, alert_id DESC) - 1 AS j
      FROM m),
s AS (SELECT COUNT(*) AS alerts,
             MAX(CASE WHEN k = 4 * (k + j) / 5 THEN mean_s END) AS below,
             MAX(CASE WHEN k = (4 * (k + j) + 4) / 5 THEN mean_s END) AS above,
             MAX(4 * (k + j) % 5) AS fifths,
{_WITHIN}
      FROM r)
SELECT alerts, below + (above - below) * fifths / 5.0 AS p80, {", ".join(_LE)}
FROM s WHERE alerts > 0"""

# V2-9: the weekly review's verdicts on one rule's alerts in one week, at most 64 masks x 2 rows.
# A seek on `ix_run_icecream_alerts_rule` (run_id, rule_uid), which includes both columns: no
# lookup. `rule_uid` is a BIN2 column, so its compare is binary, in the column's own collation.
VERDICTS_SQL = """SELECT problem_mask, checked, COUNT(*) AS alerts FROM icecream_alerts
WHERE run_id = :run_id AND rule_uid = :rule_uid GROUP BY problem_mask, checked"""

# An alert id is the hex of a SHA-256: 64 lowercase characters, or it is no alert's.
ALERT_ID = re.compile(r"[0-9a-f]{64}")


def _like(q: str) -> str:
    """`q` as a LIKE pattern that matches it literally anywhere (ESCAPE '\\': that one first)."""
    for char in ("\\", "%", "_", "["):
        q = q.replace(char, "\\" + char)
    return f"%{q}%"


def _weeks_migrated(
    db: Database, team_id: str, newest: int | None
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The team's newest `newest` published weeks (all, for None), newest first, and the rules
    migrated in each (by `run_id`)."""
    params = {"team_id": team_id, "weeks": newest}
    weeks = db.query(HISTORY_WEEKS_SQL, params)
    migrated = {row["run_id"]: row["migrated"] for row in db.query(HISTORY_MIGRATED_SQL, params)}
    return weeks, migrated


def _week(row: dict[str, Any]) -> Week:
    return Week(row["run_id"], row["window_start"], row["window_end"], row["window_end"].date())


def _record(row: dict[str, Any]) -> AlertRecord:
    """An alert from a row with its columns (any others, like a bucket, are left)."""
    return AlertRecord(
        **{
            name: row[name]
            for name in AlertRecord.__dataclass_fields__
            if name not in ("alert_id", "checked")
        },
        alert_id=bytes(row["alert_id"]).hex(),
        checked=bool(row["checked"]),
    )


def _fired(rows: list[dict[str, Any]]) -> list[FiredRule]:
    return [FiredRule(row["rule_uid"], row["alerts"], int(row["loudest"])) for row in rows]


class WeeklyReader:
    """Synchronous: a route calls it through the thread pool."""

    def __init__(self, pool: WebDatabasePool) -> None:
        self._pool = pool

    @contextmanager
    def _db(self) -> Iterator[Database]:
        try:
            with self._pool.connect() as db:
                yield db
        except ApiError:
            raise
        except Exception as exc:
            log.warn("weekly.sql", "A weekly query failed ({kind})", kind=type(exc).__name__)
            raise DatabaseUnavailableError from None

    def weeks(self, team_id: str) -> list[Week]:
        """The team's published weeks, newest first."""
        with self._db() as db:
            rows = db.query(WEEKS_SQL, {"team_id": team_id})
        return [_week(row) for row in rows]

    def _find(self, team_id: str, key: date | None) -> Week | None:
        with self._db() as db:
            row = db.query_one(
                FIND_WEEK_SQL,
                {"team_id": team_id, "key": None if key is None else key.isoformat()},
            )
        return None if row is None else replace(_week(row), latest=key is None)

    def _keyed(self, team_id: str, key: date) -> Week:
        found = self._find(team_id, key)
        if found is None:
            raise WeekNotFound
        return found

    def week(self, team_id: str, key: date | None) -> Week | None:
        """The week with this key, or the latest for None (None when the team has no week).
        A key no week has raises `WeekNotFound`."""
        return self._find(team_id, None) if key is None else self._keyed(team_id, key)

    def history(self, team_id: str) -> list[HistoryRow]:
        """One row for each published week, newest first (HI-1): a read of the weeks, one of the
        v1 alerts and one of the v2 alerts, each grouped by week for the whole team, and one of
        the registry. The numbers are the week's own, so a later edit or migration never moves
        them (HI-2)."""
        with self._db() as db:
            weeks, migrated = _weeks_migrated(db, team_id, None)
            v1 = {row["run_id"]: row for row in db.query(HISTORY_V1_SQL, {"team_id": team_id})}
            v2 = db.query(HISTORY_V2_SQL, {"team_id": team_id})
        v2_alerts: Counter[str] = Counter()
        v2_meeting: Counter[str] = Counter()
        for row in v2:
            v2_alerts[row["run_id"]] += row["alerts"]
            if v2_category(row["problem_mask"], bool(row["checked"])) == "meets_standard":
                v2_meeting[row["run_id"]] += row["alerts"]
        no_v1 = {"alerts": 0, "counted": 0, "cycles": 0, "rules": 0}
        rows = []
        for i, week in enumerate(weeks):
            run, one = week["run_id"], v1.get(week["run_id"], no_v1)
            rows.append(
                HistoryRow(
                    week=_week(week).ref(i == 0),
                    phase=week["phase"],
                    v1_alerts=one["alerts"],
                    # An alert with no cycles leaves the week none (WK-3).
                    v1_cycles=None if one["counted"] < one["alerts"] else int(one["cycles"] or 0),
                    v1_rules_fired=one["rules"],
                    v2_alerts=v2_alerts[run],
                    v2_meeting=v2_meeting[run],
                    rules_migrated=migrated.get(run, 0),
                )
            )
        return rows

    def week_rules(self) -> dict[str, tuple[Phase, list[WeekRule]]]:
        """Every team with a published week: its newest week's phase and fired rules (the Teams
        list's progress, v3). One read for all teams, no Grafana."""
        with self._db() as db:
            rows = db.query(TEAMS_PROGRESS_SQL)
        found: dict[str, tuple[Phase, dict[tuple[str, str], WeekRule]]] = {}
        for row in rows:
            _, rules = found.setdefault(row["team_id"], (row["phase"] or "no_data", {}))
            if row["rule_uid"] is None:  # a week with no alert
                continue
            key = (row["rule_uid"], row["alert_schema"])
            rule = rules.setdefault(
                key, WeekRule(*key, bool(row["migrated"]), bool(row["deleted"]))
            )
            rule.alerts.append((row["problem_mask"], bool(row["checked"])))
        return {team: (phase, list(rules.values())) for team, (phase, rules) in found.items()}

    def migrated_weeks(self, team_id: str, newest: int | None = None) -> list[MigratedWeek]:
        """`history`'s weeks and their migrations without its alerts, newest first: the pace (V2-5)
        needs no more. `newest` keeps that many weeks (the pace's PACE_WEEKS, R-12), and counts only
        the migrations in their windows; None is every week. No alert row is returned, but for each
        migration of the old tool with no team in those windows, the count asks whether its original
        fired for the team in any of its published weeks, as History does: an `EXISTS` that seeks
        (`run_id`, `rule_uid`) of `run_icecream_alerts` in each of them."""
        with self._db() as db:
            weeks, migrated = _weeks_migrated(db, team_id, newest)
        return [
            MigratedWeek(_week(week).ref(i == 0), migrated.get(week["run_id"], 0))
            for i, week in enumerate(weeks)
        ]

    def rule_groups(self, run_id: str, app: str | None = None) -> list[RuleGroup]:
        """One read, grouped in SQL (NF-3): never a row for each alert."""
        with self._db() as db:
            rows = db.query(RULE_GROUPS_SQL, {"run_id": run_id, "app": app})
        return [
            RuleGroup(
                row["rule_uid"],
                row["alert_schema"],
                row["problem_mask"],
                bool(row["checked"]),
                row["alerts"],
                None if row["cycles"] is None else int(row["cycles"]),
                int(row["events"]),
            )
            for row in rows
        ]

    def latest_and_chosen_groups(
        self, team_id: str, key: date | None, app: str | None = None
    ) -> tuple[list[RuleGroup], list[RuleGroup], Week | None]:
        """The groups of the latest week, which decide today's states (RS-6), and of the week
        chosen by `key`, whose numbers a screen shows, with that week itself. `app` filters the
        chosen week's groups only, never the latest's (the state doesn't depend on it). A team
        with no week has no groups and no week; a key no week has raises `WeekNotFound`."""
        latest = self._find(team_id, None)
        if latest is None:
            if key is not None:
                raise WeekNotFound
            return [], [], None
        latest_groups = self.rule_groups(latest.run_id)
        if key is None or key == latest.key:
            chosen = latest_groups if app is None else self.rule_groups(latest.run_id, app)
            return latest_groups, chosen, latest
        chosen_week = self._keyed(team_id, key)
        return latest_groups, self.rule_groups(chosen_week.run_id, app), chosen_week

    def rule_uids(self, run_id: str) -> list[str]:
        """The distinct rules the week's alerts name, whatever the application."""
        with self._db() as db:
            rows = db.query(RULE_UIDS_SQL, {"run_id": run_id})
        return [row["rule_uid"] for row in rows]

    def rule_labels(self, run_id: str, uids: Collection[str]) -> dict[str, RuleLabel]:
        """Each of `uids` that fired in the week, with its newest alert's application, component
        and message."""
        if not uids:
            return {}
        with self._db() as db:
            rows = db.query(RULE_LABELS_SQL, {"run_id": run_id, "uids": json.dumps(sorted(uids))})
        return {
            row["rule_uid"]: RuleLabel(
                row["rule_uid"],
                row["application"],
                row["component"] or "",
                row["message"] or "",
                row["alert_schema"],
            )
            for row in rows
        }

    def applications(self, run_id: str) -> list[str]:
        """The week's distinct applications, sorted: the filter's choices."""
        with self._db() as db:
            rows = db.query(APPLICATIONS_SQL, {"run_id": run_id})
        return [row["application"] for row in rows]

    def phase(self, team_id: str, run_id: str) -> Phase:
        """The review phase of the week (admin's `phase_derived`); `no_data` when it has none."""
        with self._db() as db:
            row = db.query_one(PHASE_SQL, {"team_id": team_id, "run_id": run_id})
        return "no_data" if row is None else row["phase"]

    def loudest(self, run_id: str, app: str | None) -> Loudest | None:
        """The alert with the most events (OV-5). Ties go to the earliest seen, then the lowest
        id."""
        with self._db() as db:
            row = db.query_one(LOUDEST_SQL, {"run_id": run_id, "app": app})
        if row is None:
            return None
        return Loudest(
            alert_id=bytes(row["alert_id"]).hex(),
            application=row["application"],
            component=row["component"] or "",
            events=int(row["events"]),
            message=row["message"] or "",
        )

    def alerts_page(
        self,
        run_id: str,
        filters: AlertFilters,
        facts: str,
        title_uids: str,
        problem_bits: int,
    ) -> tuple[list[tuple[AlertRecord, str]], int, Totals, list[FiredRule], int]:
        """One page of the week's alerts (AL-1, AL-2), each with its `BUCKET_SQL` value; how many
        alerts the filters find; their totals; every rule of the week with its count and loudest
        alert, for the letters (AL-4); and how many alerts the week has under the application
        filter alone.

        `facts` is `facts_json(rules)`, `title_uids` the JSON list of the rules whose shown title
        has `q`, and `problem_bits` the problems whose tag has it."""
        params = {
            "run_id": run_id,
            "facts": facts,
            "title_uids": title_uids,
            "problem_bits": problem_bits,
            "pattern": None if filters.q is None else _like(filters.q),
            "app": filters.app,
            "schema": filters.schema,
            "fix": int(filters.fix),
            "problem": _BIT_OF[filters.problem] if filters.problem else 0,
            "rule": filters.rule,
            "bucket": None
            if filters.bucket is None
            else _BUCKET_OF.get(filters.bucket, filters.bucket),
            "offset": (filters.page - 1) * PAGE_ALERTS,
            "rule_uids": None
            if filters.rule_uids is None
            else json.dumps(sorted(set(filters.rule_uids))),
        }
        with self._db() as db:
            rows = db.query(ALERTS_SQL, params)
            fired = db.query(LETTERS_SQL, {"run_id": run_id})
            whole = db.query_one(WEEK_ALERTS_SQL, {"run_id": run_id, "app": filters.app})
        first = rows[0]  # the totals come with every row, and alone on a page beyond the end
        found = Totals(
            alerts=first["found_alerts"],
            cycles=None if first["found_cycles"] is None else int(first["found_cycles"]),
            events=int(first["found_events"]),
        )
        page = [(_record(row), row["bucket"]) for row in rows if row["alert_id"] is not None]
        return page, found.alerts, found, _fired(fired), 0 if whole is None else whole["alerts"]

    def alert(self, run_id: str, alert_id: str, facts: str) -> tuple[AlertRecord, str] | None:
        """One alert of the week with its `BUCKET_SQL` value; None for one the week doesn't have,
        and for an id that is not 64 lowercase hex (it can be no alert's). `facts` is
        `facts_json(rules)`."""
        if not ALERT_ID.fullmatch(alert_id):
            return None
        with self._db() as db:
            row = db.query_one(
                ALERT_SQL,
                {"run_id": run_id, "alert_id": bytes.fromhex(alert_id), "facts": facts},
            )
        return None if row is None else (_record(row), row["bucket"])

    def siblings(self, run_id: str, alert_id: str, rule_uid: str) -> list[AlertRef]:
        """The week's other alerts of the rule, most events first (PG-2)."""
        # shortcut: every sibling, as `rule_alerts` reads every alert of the rule; cap or page when
        # the weekly plan sets the alert-list limit (a product call).
        with self._db() as db:
            rows = db.query(
                SIBLINGS_SQL,
                {"run_id": run_id, "rule_uid": rule_uid, "alert_id": bytes.fromhex(alert_id)},
            )
        return [
            AlertRef(alert_id=bytes(r["alert_id"]).hex(), message=r["message"] or "") for r in rows
        ]

    def fired(self, run_id: str) -> list[FiredRule]:
        """Every rule of the week with its count and loudest alert (AL-4)."""
        with self._db() as db:
            return _fired(db.query(LETTERS_SQL, {"run_id": run_id}))

    def to_fix_count(self, run_id: str, facts: str) -> int:
        """The week's alerts in To fix, every application: the tab's number."""
        with self._db() as db:
            row = db.query_one(TO_FIX_COUNT_SQL, {"run_id": run_id, "facts": facts})
        return 0 if row is None else int(row["to_fix"])

    def rule_alerts(self, run_id: str, rule_uid: str) -> list[AlertRecord]:
        """The alerts of one rule in one week, most events first (RP-2)."""
        # shortcut: every alert of the rule that week; cap or page when the weekly plan sets the
        # alert-list limit.
        with self._db() as db:
            rows = db.query(RULE_ALERTS_SQL, {"run_id": run_id, "rule_uid": rule_uid})
        return [_record(row) for row in rows]

    def verdicts(self, run_id: str, rule_uid: str) -> dict[str, Any]:
        """The rule's alerts that week, those the model checked, and the alerts with each
        problem the review found (V2-9; none: no key)."""
        with self._db() as db:
            rows = db.query(VERDICTS_SQL, {"run_id": run_id, "rule_uid": rule_uid})
        problems: Counter[Problem] = Counter()
        for row in rows:
            for bit, problem in PROBLEM_OF.items():
                if row["problem_mask"] & bit:
                    problems[problem] += row["alerts"]
        return {
            "alerts": sum(row["alerts"] for row in rows),
            "checked": sum(row["alerts"] for row in rows if row["checked"]),
            "problems": {
                problem: problems[problem] for problem in PROBLEM_OF.values() if problems[problem]
            },
        }

    def flapping(self, run_id: str, rule_uid: str) -> tuple[int, float, dict[int, int]] | None:
        """(alerts, p80, {step: alerts within it}) of the rule's flapping alerts that week (R-9),
        or None when it has none with a duration."""
        with self._db() as db:
            row = db.query_one(FLAPPING_SQL, {"run_id": run_id, "rule_uid": rule_uid})
        if row is None:
            return None
        within = {step: int(row[f"le_{step}"]) for step in FOR_STEPS}
        return int(row["alerts"]), float(row["p80"]), within
