"""The published weeks and their alerts, read from admin's views (migration 024).

`icecream_weeks` and `icecream_alerts` hold only published weeks that were not withdrawn (WK-1).
History also reads `portal_reviews` (the only place with a week's phase) and `rule_migrations`.
Nothing here writes. Every failure of the database is `DatabaseUnavailableError` (503), and its
log line has the exception's class only: SQL Server's own text can quote a value.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any, Literal

from alerts_bi_shared.db.connection import Database, WebDatabasePool
from alerts_bi_shared.logging_setup import log

from icecream.contract.models import HistoryRow, Loudest, Phase, WeekRef
from icecream.errors import ApiError, DatabaseUnavailableError
from icecream.states import v2_category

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


def _week(row: dict[str, Any]) -> Week:
    return Week(row["run_id"], row["window_start"], row["window_end"], row["window_end"].date())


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
            rows = db.query(
                """SELECT run_id, window_start, window_end FROM icecream_weeks
                   WHERE team_id = :team_id ORDER BY window_end DESC, window_start DESC""",
                {"team_id": team_id},
            )
        return [_week(row) for row in rows]

    def _find(self, team_id: str, key: date | None) -> Week | None:
        with self._db() as db:
            row = db.query_one(
                """SELECT TOP 1 run_id, window_start, window_end FROM icecream_weeks
                   WHERE team_id = :team_id
                     AND (:key IS NULL OR CAST(window_end AS date) = CAST(:key AS date))
                   ORDER BY window_end DESC, window_start DESC""",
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
            weeks = db.query(
                """SELECT w.run_id, w.window_start, w.window_end, r.phase_derived AS phase
                   FROM icecream_weeks AS w JOIN portal_reviews AS r
                     ON r.team_id = w.team_id AND r.run_id = w.run_id
                   WHERE w.team_id = :team_id ORDER BY w.window_end DESC, w.window_start DESC""",
                {"team_id": team_id},
            )
            v1 = {
                row["run_id"]: row
                for row in db.query(
                    """SELECT run_id, COUNT(*) AS alerts, COUNT(cycles) AS counted,
                              SUM(CAST(cycles AS BIGINT)) AS cycles,
                              COUNT(DISTINCT rule_uid) AS rules
                       FROM icecream_alerts WHERE team_id = :team_id AND alert_schema = N'v1'
                       GROUP BY run_id""",
                    {"team_id": team_id},
                )
            }
            v2 = db.query(
                """SELECT run_id, problem_mask, checked, COUNT(*) AS alerts FROM icecream_alerts
                   WHERE team_id = :team_id AND alert_schema = N'v2'
                   GROUP BY run_id, problem_mask, checked""",
                {"team_id": team_id},
            )
            migrated = {
                row["run_id"]: row["migrated"]
                for row in db.query(
                    # A migration counts in the UTC week holding its `migrated_at`. A row of the
                    # old tool has no team: it is the team's when its original fired for it, or
                    # (a clone-and-delete row keeps the original's folder) sits in its folder.
                    """SELECT w.run_id, COUNT(*) AS migrated
                       FROM icecream_weeks AS w JOIN rule_migrations AS m
                         ON m.migrated_at >= w.window_start AND m.migrated_at < w.window_end
                       WHERE w.team_id = :team_id AND m.original_uid IS NOT NULL
                         AND m.created_via IN (N'clone', N'clone-and-delete')
                         AND (m.team_id = :team_id OR (m.team_id IS NULL AND (
                              EXISTS (SELECT 1 FROM icecream_alerts AS a
                                      WHERE a.team_id = :team_id AND a.rule_uid = m.original_uid)
                              OR (m.created_via = N'clone-and-delete' AND m.folder_uid IN
                                  (SELECT folder_uid FROM team_folders WHERE team_id = :team_id)))))
                       GROUP BY w.run_id""",
                    {"team_id": team_id},
                )
            }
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
                    week=WeekRef(
                        key=week["window_end"].date(),
                        window_start=week["window_start"],
                        window_end=week["window_end"],
                        latest=i == 0,
                    ),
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

    def rule_groups(self, run_id: str, app: str | None = None) -> list[RuleGroup]:
        """One read, grouped in SQL (NF-3): never a row for each alert."""
        with self._db() as db:
            rows = db.query(
                """SELECT rule_uid, alert_schema, problem_mask, checked,
                          COUNT(*) AS alerts,
                          CASE WHEN COUNT(cycles) = COUNT(*) THEN SUM(CAST(cycles AS BIGINT)) END
                              AS cycles,
                          SUM(CAST(events AS BIGINT)) AS events
                   FROM icecream_alerts
                   WHERE run_id = :run_id AND (:app IS NULL OR application = :app)
                   GROUP BY rule_uid, alert_schema, problem_mask, checked""",
                {"run_id": run_id, "app": app},
            )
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
            rows = db.query(
                "SELECT DISTINCT rule_uid FROM icecream_alerts"
                " WHERE run_id = :run_id AND rule_uid IS NOT NULL",
                {"run_id": run_id},
            )
        return [row["rule_uid"] for row in rows]

    def applications(self, run_id: str) -> list[str]:
        """The week's distinct applications, sorted: the filter's choices."""
        with self._db() as db:
            rows = db.query(
                "SELECT DISTINCT application FROM icecream_alerts WHERE run_id = :run_id"
                " ORDER BY application",
                {"run_id": run_id},
            )
        return [row["application"] for row in rows]

    def phase(self, team_id: str, run_id: str) -> Phase:
        """The review phase of the week (admin's `phase_derived`); `no_data` when it has none."""
        with self._db() as db:
            row = db.query_one(
                "SELECT phase_derived AS phase FROM portal_reviews"
                " WHERE team_id = :team_id AND run_id = :run_id",
                {"team_id": team_id, "run_id": run_id},
            )
        return "no_data" if row is None else row["phase"]

    def loudest(self, run_id: str, app: str | None, visible: Collection[str]) -> Loudest | None:
        """The alert with the most events (OV-5), among those with no rule and those of the
        rules in `visible`: an allow-list, so a rule the caller may not View never answers (GR-2).
        Ties go to the earliest seen, then the lowest id."""
        with self._db() as db:
            row = db.query_one(
                """SELECT TOP 1 alert_id, application, component, events FROM icecream_alerts
                   WHERE run_id = :run_id AND (:app IS NULL OR application = :app)
                     AND (rule_uid IS NULL OR rule_uid IN
                          (SELECT uid COLLATE Latin1_General_100_BIN2
                           FROM OPENJSON(:visible) WITH (uid NVARCHAR(256) '$')))
                   ORDER BY events DESC, first_seen, alert_id""",
                {"run_id": run_id, "app": app, "visible": json.dumps(list(visible))},
            )
        if row is None:
            return None
        return Loudest(
            alert_id=bytes(row["alert_id"]).hex(),
            application=row["application"],
            component=row["component"] or "",
            events=int(row["events"]),
        )

    def rule_alerts(self, run_id: str, rule_uid: str) -> list[AlertRecord]:
        """The alerts of one rule in one week, most events first (RP-2)."""
        # shortcut: every alert of the rule that week; cap or page when the weekly plan sets the
        # alert-list limit.
        with self._db() as db:
            rows = db.query(
                """SELECT window_start, window_end, run_id, alert_id, alert_schema, application,
                          key_field, component, node_name, message, severity, rule_uid, rule_url,
                          problem_mask, checked, cycles, events, active_seconds, first_seen,
                          last_seen
                   FROM icecream_alerts WHERE run_id = :run_id AND rule_uid = :rule_uid
                   ORDER BY events DESC, first_seen, alert_id""",
                {"run_id": run_id, "rule_uid": rule_uid},
            )
        return [
            AlertRecord(
                **{**row, "alert_id": bytes(row["alert_id"]).hex(), "checked": bool(row["checked"])}
            )
            for row in rows
        ]
