"""Times the weekly screens at full size (NF-1): p50, p95 and max for Overview, Action plan, Alerts
and Rules, with the statement that took the longest.

It runs on the data alerts-bi-admin's scripts/benchmark_reads.py loads into alerts_bi_test (100
teams, 27 weeks, the heavy team's weeks of 50,000 alerts), and never writes it but for a `teams`
row (with its folder) for each seeded team that has none, and, with `--rule-page`, the rows named
below (deleted again). In the admin repository, with nothing else using alerts_bi_test:

    poetry run python scripts/benchmark_reads.py --seed --icecream --seed-only \\
        --heavy-teams 1 --heavy-identities 50000

Then here:

    poetry run python scripts/benchmark_reads.py --requests 400 --concurrency 8 \\
        --output out/icecream-reads.json

`--search` times the assistant's context search instead (G-3: the week, its fired rules, and the
newest alert of those the team's folders don't hold); its per-person rate limit is off for the run.
`--outside` puts every rule in a folder of no team, so each fired rule is named from its alerts
(`RULE_LABELS_SQL` for all of them): the most a team screen or the search reads.
`--rule-page` times the rule page with its fixes (V2-3): the heavy team's rule of 5,000 flapping
and stuck alerts in the newest week (rows added to that week, one set-based INSERT, and deleted
again by their rule uid when the run ends or fails) half of the time, and a rule of the seed the
rest, each with the stuck states in Grafana's answer. One alert-rules GET and one rule-group GET
of the mock answer each page, as in production.

`--verdicts` times the assistant's weekly review (V2-9, `WeeklyReader.verdicts`, what
`get_rule_definition` reads) on that same rule of 5,000 alerts: the heavy team alone, one call at a
time, VERDICT_CALLS after a warm-up. Budget: p95 under VERDICTS_BUDGET_MS. It reads no route, so no
app, Grafana mock or `teams` row; the rows are deleted again when it ends or fails.

`--old-tool-migrations N` adds N migrations of the old tool (no team, none of a rule of the heavy
team's, so each is looked up in all its weeks) spread over the heavy team's weeks, as an
organisation's old rows would be (R-12: the Overview's pace reads the migrations of its newest
weeks, and the History statements an `EXISTS` for each); they are deleted again when the run ends
or fails.

The app runs in this process behind httpx.ASGITransport, on a real session (login and the sessions
table). Grafana is a respx mock of 5,000 rules (generic titles) that answers each team folder's
ruler GET and title, and the clock stands still, so each team's folders are read once (the 60 s
team cache) and Grafana's own time stays out of the numbers, as NF-1 asks.
SQL_HOST, SQL_USER, SQL_PASSWORD and SQL_TEST_DATABASE name the server, as for the integration tests.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import random
import re
import subprocess
import sys
import time
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import Database, WebDatabasePool, connect

from icecream import weekly
from icecream.config import Settings
from icecream.main import create_app

GRAFANA = "http://grafana.bench"
RULE_TOTAL = 5_000
# NF-1: 95% of the answers within these.
TARGET_MS = {"overview": 500, "plan": 500, "alerts": 750, "rules": 750, "search": 750, "rule": 750}
PAGES = ("overview", "plan", "alerts", "rules")
SEARCH_TEXT = "kafka"  # matches a third of the titles
# Kafka, PostgreSQL and Redis titles, numbered: generic, and one per rule.
TITLES = (
    "Kafka consumer lag high",
    "Kafka under-replicated partitions",
    "PostgreSQL replication delay",
    "PostgreSQL connections near the limit",
    "Redis memory usage high",
    "Redis evicted keys rising",
)
SHARED_FOLDER = "bench-f-shared"
# `--rule-page`: one rule of the heavy team with 5,000 flapping (and stuck) alerts, mean episodes
# from 30 s to about 10 min, copied from the week's own rows with ids of their own.
FLAPPING_RULE, FLAPPING_ALERTS = "bench-fix-flapping", 5_000
# `--verdicts`: p95 of one `WeeklyReader.verdicts` read of that rule (V2-9: grouped to at most 128 rows).
VERDICT_CALLS, VERDICTS_BUDGET_MS = 50, 50
FLAP_SQL = """INSERT INTO run_icecream_alerts (run_id, alert_id, alert_schema, application, key_field,
                                 component, message, rule_uid, problem_mask, checked, cycles,
                                 events, active_seconds, first_seen, last_seen)
SELECT TOP (:alerts) run_id, HASHBYTES('SHA2_256', CONCAT(N'bench-fix/', key_field)), alert_schema,
       application, CONCAT(N'bench-fix-', key_field), component, message, :rule, 24, checked, 2,
       events, 2 * (30 + ABS(CHECKSUM(alert_id)) % 570), first_seen, last_seen
FROM run_icecream_alerts WHERE run_id = :run_id AND rule_uid <> :rule ORDER BY alert_id"""
UNFLAP_SQL = "DELETE FROM run_icecream_alerts WHERE rule_uid = :rule"
# `--old-tool-migrations`: rows of the old tool, with no team, over the heavy team's windows.
OLD_TOOL_PREFIX = "bench-old-"
OLD_TOOL_SQL = """WITH d AS (SELECT n FROM (VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9))
                   AS d (n)),
     s AS (SELECT TOP (:rows) a.n + 10 * b.n + 100 * c.n + 1000 * e.n + 10000 * g.n AS i
           FROM d AS a CROSS JOIN d AS b CROSS JOIN d AS c CROSS JOIN d AS e CROSS JOIN d AS g
           ORDER BY i)
INSERT INTO rule_migrations (original_uid, original_title, created_uid, created_title, folder_uid,
                             deleted_original, created_via, migrated_by, migrated_at, team_id,
                             source, source_id)
SELECT CONCAT(:prefix, N'o-', i), N'Rule', CONCAT(:prefix, N'c-', i), N'Rule v2',
       CONCAT(:prefix, N'folder'), 0, N'clone', N'benchmark',
       DATEADD(hour, -(i * 7 % (:weeks * 168)) - 1,
               (SELECT MAX(window_end) FROM icecream_weeks WHERE team_id = :team_id)),
       NULL, N'old tool', CONCAT(:prefix, i)
FROM s"""
UNOLD_TOOL_SQL = "DELETE FROM rule_migrations WHERE source = N'old tool' AND source_id LIKE :like"
# What Grafana answers for a rule's own read: the settings a fix is proposed for.
STUCK_STATES = {"for": "0s", "noDataState": "Alerting", "execErrState": "KeepLast"}
USER, PASSWORD = "bench", "bench-password"  # the mock Grafana's, not a real account
STATEMENTS: ContextVar[list[tuple[str, float]] | None] = ContextVar("statements", default=None)
# The statements of icecream/weekly.py by their names; any other is named by its first words.
NAMED = {
    value: name
    for name, value in vars(weekly).items()
    if name.endswith("_SQL") and isinstance(value, str)
}


@dataclass
class Team:
    team_id: str
    name: str
    weeks: list[date]  # newest first
    latest_run: str
    alerts: int = 0  # in the newest week
    rules: list[tuple[str, str]] = field(default_factory=list)  # (uid, schema) it fired


def percentile(values: list[float], share: float) -> float:
    """Nearest rank."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def summary(values: list[float]) -> dict[str, float]:
    return {
        "requests": len(values),
        "p50_ms": round(percentile(values, 0.5), 1),
        "p95_ms": round(percentile(values, 0.95), 1),
        "max_ms": round(max(values), 1),
    }


def load_teams(db: Database) -> list[Team]:
    """The seeded teams, from the views Icecream reads, each with its newest week's alerts and the
    rules they name."""
    teams: dict[str, Team] = {}
    for row in db.query(
        """SELECT w.team_id, w.run_id, w.window_end, r.team_display_name AS name
           FROM icecream_weeks AS w JOIN runs AS r ON r.run_id = w.run_id
           ORDER BY w.team_id, w.window_end DESC"""
    ):
        team = teams.setdefault(
            row["team_id"], Team(row["team_id"], row["name"], [], row["run_id"])
        )
        team.weeks.append(row["window_end"].date())
    if not teams:
        raise SystemExit(
            "No published week: load the data with alerts-bi-admin's --seed --icecream"
        )
    for team in teams.values():
        counted = db.query_one(
            "SELECT COUNT(*) AS n FROM run_icecream_alerts WHERE run_id = :run_id",
            {"run_id": team.latest_run},
        )
        team.alerts = int(counted["n"]) if counted else 0
        team.rules = [
            (r["rule_uid"], r["alert_schema"])
            for r in db.query(
                """SELECT rule_uid, MIN(alert_schema) AS alert_schema FROM run_icecream_alerts
                   WHERE run_id = :run_id AND rule_uid IS NOT NULL GROUP BY rule_uid""",
                {"run_id": team.latest_run},
            )
        ]
    return list(teams.values())


def add_missing_teams(db: Database, teams: list[Team]) -> dict[str, str]:
    """A `teams` row, with one folder, for each seeded team that has none; the folder of each."""
    have = {row["team_id"] for row in db.query("SELECT team_id FROM teams")}
    now = datetime.now(UTC).replace(tzinfo=None)
    added = 0
    for team in teams:
        if team.team_id in have:
            continue
        db.execute(
            """INSERT INTO teams (team_id, display_name, name_key, weekly_enabled, panels, version,
                                  created_at, updated_at, updated_by)
               VALUES (:team_id, :name, :key, 1, N'[]', 1, :now, :now, N'benchmark')""",
            {"team_id": team.team_id, "name": team.name, "key": team.name.lower(), "now": now},
        )
        uid = f"bench-f-{team.team_id}"
        db.execute(
            """INSERT INTO team_folders (team_id, position, folder_uid, url)
               VALUES (:team_id, 0, :uid, :url)""",
            {"team_id": team.team_id, "uid": uid, "url": f"{GRAFANA}/dashboards/f/{uid}/x"},
        )
        added += 1
    db.commit()
    print(f"teams rows added: {added}", flush=True)
    return {
        row["team_id"]: row["folder_uid"]
        for row in db.query("SELECT team_id, folder_uid FROM team_folders WHERE position = 0")
    }


def seed_flapping(db: Database, heavy: Team) -> None:
    """`--rule-page`: the heavy team's newest week gets FLAPPING_ALERTS more alerts, of one rule
    that `grafana_rules` then lists in the team's folder. `main` deletes them again by the rule."""
    with db.transaction():
        db.execute(UNFLAP_SQL, {"rule": FLAPPING_RULE})  # what a crashed run left
        db.execute(
            FLAP_SQL, {"run_id": heavy.latest_run, "rule": FLAPPING_RULE, "alerts": FLAPPING_ALERTS}
        )
    heavy.rules.append((FLAPPING_RULE, "v1"))
    heavy.alerts += FLAPPING_ALERTS


def seed_old_tool(db: Database, heavy: Team, rows: int) -> None:
    """`--old-tool-migrations`: `rows` rows of the old tool in the heavy team's weeks. `main` deletes
    them again by their `source_id`."""
    with db.transaction():
        db.execute(UNOLD_TOOL_SQL, {"like": f"{OLD_TOOL_PREFIX}%"})  # what a crashed run left
        db.execute(
            OLD_TOOL_SQL,
            {
                "rows": rows,
                "prefix": OLD_TOOL_PREFIX,
                "weeks": len(heavy.weeks),
                "team_id": heavy.team_id,
            },
        )
        db.execute("UPDATE STATISTICS rule_migrations WITH FULLSCAN")


def grafana_rule(uid: str, title: str, folder: str, schema: str) -> dict[str, Any]:
    return {
        "id": 1,
        "uid": uid,
        "title": title,
        "folderUID": folder,
        "ruleGroup": "g",
        "condition": "A",
        "data": [],
        "labels": {"Appchi - bench": "true"} if schema == "v2" else {"team": "bench"},
        "annotations": {},
        "provenance": "",
        "updated": "2026-01-01T00:00:00Z",
    }


def grafana_rules(teams: list[Team], folders: dict[str, str]) -> list[dict[str, Any]]:
    """The rules the seeded alerts name, in their team's folder, and rules of no team up to
    RULE_TOTAL."""
    rules = [
        grafana_rule(uid, f"{TITLES[k % len(TITLES)]} {k}", folders[team.team_id], schema)
        for team in teams
        for k, (uid, schema) in enumerate(team.rules)
    ]
    for k in range(max(0, RULE_TOTAL - len(rules))):
        rules.append(
            grafana_rule(
                f"bench-filler-{k:04d}", f"{TITLES[k % len(TITLES)]} x{k}", SHARED_FOLDER, "v1"
            )
        )
    return rules


def ruler_answer(rules: list[dict[str, Any]]) -> dict[str, Any]:
    """Grafana 12's ruler answer for one folder's rules, in one group."""
    return {
        "bench": [
            {
                "name": "g",
                "interval": "1m",
                "rules": [
                    {
                        "for": "5m",
                        "labels": rule["labels"],
                        "annotations": rule["annotations"],
                        "grafana_alert": {
                            "uid": rule["uid"],
                            "title": rule["title"],
                            "namespace_uid": rule["folderUID"],
                            "rule_group": "g",
                            "condition": rule["condition"],
                            "data": rule["data"],
                            "updated": rule["updated"],
                        },
                    }
                    for rule in rules
                ],
            }
        ]
    }


def mock_grafana(mock: respx.MockRouter, rules: list[dict[str, Any]], folders: list[str]) -> None:
    mock.get(f"{GRAFANA}/api/org").respond(json={"id": 1, "name": "Main"})
    mock.get(f"{GRAFANA}/api/user").respond(
        json={"id": 42, "login": USER, "orgId": 1, "email": "bench@example.com"}
    )
    mock.get(f"{GRAFANA}/api/user/teams").respond(json=[])
    mock.get(f"{GRAFANA}/api/user/orgs").respond(
        json=[{"orgId": 1, "name": "Main", "role": "Admin"}]  # an org Admin may View every folder
    )
    # A team screen reads each team folder: its rules (the ruler), then its title.
    answers: dict[str, dict[str, Any]] = {uid: ruler_answer([]) for uid in folders}
    for rule in rules:
        answers.setdefault(rule["folderUID"], ruler_answer([]))["bench"][0]["rules"].extend(
            ruler_answer([rule])["bench"][0]["rules"]
        )
    mock.get(
        url__regex=rf"^{re.escape(GRAFANA)}/api/ruler/grafana/api/v1/rules/(?P<uid>[^/?]+)$"
    ).mock(side_effect=lambda _request, uid: httpx.Response(202, json=answers.get(uid, {})))
    mock.get(url__regex=rf"^{re.escape(GRAFANA)}/api/folders/(?P<uid>[^/?]+)$").mock(
        side_effect=lambda _request, uid: httpx.Response(200, json={"uid": uid, "title": uid})
    )
    # The rule page: the rule's own read, and its group's interval.
    by_uid = {rule["uid"]: {**rule, **STUCK_STATES} for rule in rules}
    mock.get(
        url__regex=rf"^{re.escape(GRAFANA)}/api/v1/provisioning/alert-rules/(?P<uid>[^/?]+)$"
    ).mock(
        side_effect=lambda _request, uid: (
            httpx.Response(200, json=by_uid[uid]) if uid in by_uid else httpx.Response(404)
        )
    )
    mock.get(
        url__regex=rf"^{re.escape(GRAFANA)}/api/v1/provisioning/folder/[^/?]+/rule-groups/[^/?]+$"
    ).respond(json={"interval": 60, "rules": []})


def label(sql: str) -> str:
    return NAMED.get(sql) or "other: " + " ".join(sql.split())[:60]


def environment(db: Database, teams: list[Team]) -> dict[str, Any]:
    if sys.platform == "darwin":
        cpu = subprocess.run(
            ["sysctl", "-n", "machdep.cpu.brand_string"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    else:
        cpu = next(
            (
                line.split(":", 1)[1].strip()
                for line in Path("/proc/cpuinfo").read_text().splitlines()
                if line.startswith("model name")
            ),
            platform.processor(),
        )
    info = (
        db.query_one(
            """SELECT cpu_count, physical_memory_kb / 1024 AS memory_mib,
                  committed_target_kb / 1024 AS target_mib FROM sys.dm_os_sys_info"""
        )
        or {}
    )
    counts = {
        row["name"]: row["rows"]
        for row in db.query(
            """SELECT OBJECT_NAME(object_id) AS name, SUM(row_count) AS rows
               FROM sys.dm_db_partition_stats WHERE index_id IN (0, 1)
                 AND OBJECT_NAME(object_id) IN (N'runs', N'review_publications',
                     N'run_icecream_alerts', N'teams', N'rule_migrations')
               GROUP BY object_id"""
        )
    }
    heavy = max(teams, key=lambda team: team.alerts)
    return {
        "host": {
            "platform": platform.platform(),
            "cpu": cpu,
            "logical_cpus": os.cpu_count(),
            "memory_mib": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**20,
            "python": platform.python_version(),
        },
        "sql_server": {
            "version": (db.query_one("SELECT @@VERSION AS v") or {})["v"].splitlines()[0],
            "product_version": (
                db.query_one("SELECT CAST(SERVERPROPERTY('ProductVersion') AS NVARCHAR(64)) AS v")
                or {}
            )["v"],
            "sees_cpus": info.get("cpu_count"),
            "sees_memory_mib": info.get("memory_mib"),
            "memory_target_mib": info.get("target_mib"),
            "read_committed_snapshot": bool(
                (
                    db.query_one(
                        "SELECT is_read_committed_snapshot_on AS v FROM sys.databases WHERE name = DB_NAME()"
                    )
                    or {}
                )["v"]
            ),
        },
        "rows": counts,
        "teams": len(teams),
        "weeks_per_team": len(teams[0].weeks),
        "heavy_team": {"team_id": heavy.team_id, "alerts_in_newest_week": heavy.alerts},
        "alerts_in_newest_weeks": sum(team.alerts for team in teams),
        "grafana_rules": RULE_TOTAL,
    }


async def run(
    args: argparse.Namespace, teams: list[Team], rules: list[dict[str, Any]]
) -> dict[str, Any]:
    config = load_sql_config()
    settings = Settings(
        grafana_url=GRAFANA,
        compliance_service_url="http://compliance.bench",
        session_secret="bench-session-secret-0123456789",
        session_cookie_secure="auto",  # the client speaks http
        log_level="error",
        grafana_admin_token="glsa_bench",  # the mock's
        sql_database=config.test_database,
        assistant_enabled=args.search,
    )
    if args.search:  # the assistant needs a model configured; the search never calls it
        for name, value in (
            ("LLM_BASE_URL", "http://llm.bench/v1"),
            ("LLM_MODEL", "bench"),
            ("LLM_API_KEY", "bench"),
        ):
            os.environ.setdefault(name, value)
    frozen = time.time()
    app = create_app(settings, clock=lambda: frozen)
    routes = ("search",) if args.search else ("rule",) if args.rule_page else PAGES
    heavy = max(teams, key=lambda team: team.alerts)
    rng = random.Random(20261203)
    plan = []
    for i in range(args.requests):
        team = heavy if rng.random() < args.heavy_share else rng.choice(teams)
        route = routes[i % len(routes)]
        if route == "rule":
            # A rule the newest week fired: the big one half of the heavy team's. Drawn here only,
            # so the other routes draw the same sequence as before `--rule-page` (seed 20261203).
            uid = FLAPPING_RULE if team is heavy and i % 2 == 0 else rng.choice(team.rules)[0]
            plan.append((route, team, team.weeks[0], uid))
        else:
            plan.append((route, team, rng.choice(team.weeks), ""))

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://bench") as client:
            login = await client.post(
                "/api/auth/login", json={"username": USER, "password": PASSWORD}
            )
            if login.status_code != 200:
                raise SystemExit(f"Sign-in failed: {login.status_code}")

            async def get(route: str, team: Team, week: date, uid: str = "") -> dict[str, Any]:
                statements: list[tuple[str, float]] = []
                STATEMENTS.set(statements)
                start = perf_counter()
                if route == "search":
                    response = await client.post(
                        "/api/assistant/context-search",
                        json={"q": SEARCH_TEXT, "team": team.team_id},
                    )
                elif route == "rule":
                    response = await client.get(f"/api/rules/{uid}?team={team.team_id}&week={week}")
                else:
                    response = await client.get(f"/api/teams/{team.team_id}/{route}?week={week}")
                took = (perf_counter() - start) * 1000
                return {
                    "route": route,
                    "heavy": team is heavy,
                    "big": uid == FLAPPING_RULE and route == "rule",
                    "ms": took,
                    "status": response.status_code,
                    "bytes": len(response.content),
                    "statements": statements,
                    "fixes": [fix["problem"] for fix in response.json()["fixes"]]
                    if route == "rule" and response.status_code == 200
                    else [],
                }

            if args.search:
                # shortcut: 20 searches per 10 s per person would answer 429; off for the timing.
                app.state.assistant.may_search = lambda *_: True
            # The sign-in, the rule list and the connections, once, and a check that the data is
            # there: a page of an empty week would be fast for the wrong reason.
            for route in routes:
                warm = await get(route, heavy, heavy.weeks[0], FLAPPING_RULE)
                if warm["status"] != 200:
                    raise SystemExit(f"{route} answered {warm['status']} for the heavy team")
                if route == "rule" and warm["fixes"] != ["stuck", "flapping"]:
                    raise SystemExit(f"The big rule's page has fixes {warm['fixes']}: no fixes")
            sample = (await client.get(f"/api/teams/{heavy.team_id}/alerts")).json()
            if len(sample["rows"]) != weekly.PAGE_ALERTS or sample["found"]["alerts"] < 1000:
                raise SystemExit("The heavy team's newest week has too few alerts: reload the data")

            gate = asyncio.Semaphore(args.concurrency)

            async def timed(item: tuple[str, Team, date, str]) -> dict[str, Any]:
                async with gate:
                    return await get(*item)

            started = perf_counter()
            results = await asyncio.gather(*(timed(item) for item in plan))
            elapsed = perf_counter() - started
    return {"results": results, "elapsed_seconds": round(elapsed, 1)}


def report(results: list[dict[str, Any]]) -> dict[str, Any]:
    routes: dict[str, Any] = {}
    for route in dict.fromkeys(r["route"] for r in results):
        target = TARGET_MS[route]
        mine = [r for r in results if r["route"] == route]
        times = [r["ms"] for r in mine]
        heavy = [r["ms"] for r in mine if r["heavy"]]
        big = [r["ms"] for r in mine if r["big"]]
        stats = summary(times)
        by_statement: dict[str, list[float]] = defaultdict(list)
        for r in mine:
            for name, ms in r["statements"]:
                by_statement[name].append(ms)
        slowest = max(by_statement.items(), key=lambda kv: percentile(kv[1], 0.95), default=None)
        routes[route] = {
            **stats,
            "target_p95_ms": target,
            "met": stats["p95_ms"] <= target,
            "failures": sum(r["status"] != 200 for r in mine),
            "heavy_team": summary(heavy) if heavy else None,
            "big_rule": summary(big) if big else None,  # `--rule-page`: the 5,000-alert rule's page
            "slowest_statement": slowest and {"name": slowest[0], **summary(slowest[1])},
        }
    every: dict[str, list[float]] = defaultdict(list)
    for r in results:
        for name, ms in r["statements"]:
            every[name].append(ms)
    statements = {
        name: {"calls": len(ms), **{k: v for k, v in summary(ms).items() if k != "requests"}}
        for name, ms in sorted(every.items(), key=lambda kv: -percentile(kv[1], 0.95))
    }
    return {"routes": routes, "statements": statements}


def verdicts_read() -> None:
    """`--verdicts`: the heavy team's rule of FLAPPING_ALERTS alerts, read VERDICT_CALLS times."""
    config = load_sql_config()
    with connect(config, config.test_database) as db:
        teams = load_teams(db)
        heavy = max(teams, key=lambda team: team.alerts)
        env = environment(db, teams)
        seed_flapping(db, heavy)  # deleted below whatever happens
    pool = WebDatabasePool(config, config.test_database)
    try:
        reader = weekly.WeeklyReader(pool)
        found = reader.verdicts(heavy.latest_run, FLAPPING_RULE)  # the warm-up
        times = []
        for _ in range(VERDICT_CALLS):
            start = perf_counter()
            reader.verdicts(heavy.latest_run, FLAPPING_RULE)
            times.append((perf_counter() - start) * 1000)
    finally:
        pool.dispose()
        with connect(config, config.test_database) as db, db.transaction():
            db.execute(UNFLAP_SQL, {"rule": FLAPPING_RULE})
    timing = summary(times)
    print(json.dumps({"environment": env, "verdicts": {"found": found, **timing}}, default=str))
    if timing["p95_ms"] >= VERDICTS_BUDGET_MS:
        raise SystemExit(f"p95 {timing['p95_ms']} ms is not under {VERDICTS_BUDGET_MS} ms")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--requests", type=int, default=400)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument(
        "--heavy-share", type=float, default=0.2, help="the share of requests for the heaviest team"
    )
    parser.add_argument("--output", type=Path, default=Path("out/icecream-reads.json"))
    parser.add_argument(
        "--search", action="store_true", help="time the assistant's context search instead"
    )
    parser.add_argument(
        "--outside", action="store_true", help="no team folder holds any of the team's rules"
    )
    parser.add_argument(
        "--rule-page", action="store_true", help="time the rule page with its fixes (V2-3)"
    )
    parser.add_argument(
        "--verdicts",
        action="store_true",
        help="time the assistant's weekly review read (V2-9) for the heavy team alone",
    )
    parser.add_argument(
        "--old-tool-migrations",
        type=int,
        default=0,
        help="add this many migrations of the old tool (no team) over the heavy team's weeks",
    )
    args = parser.parse_args()
    if (
        args.requests < 4
        or not 0 <= args.old_tool_migrations <= 100_000
        or args.concurrency < 1
        or not 0 <= args.heavy_share <= 1
    ):
        parser.error(
            "Positive request and concurrency counts, a share from 0 to 1, up to 100,000 old rows"
        )
    if sum([args.search, args.rule_page, args.verdicts]) > 1:
        parser.error("--search, --rule-page and --verdicts time different reads")
    config = load_sql_config()
    if config.host not in ("localhost", "127.0.0.1") or config.test_database != "alerts_bi_test":
        raise SystemExit("Only local alerts_bi_test is allowed")
    if args.verdicts:
        verdicts_read()
        return

    with connect(config, config.test_database) as db:
        teams = load_teams(db)
        folders = add_missing_teams(db, teams)
        env = environment(db, teams)

    original = Database.query

    def measured(
        self: Database, sql: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        start = perf_counter()
        try:
            return original(self, sql, params)
        finally:
            seen = STATEMENTS.get()
            if seen is not None:
                seen.append((label(sql), (perf_counter() - start) * 1000))

    Database.query = measured  # type: ignore[method-assign]
    try:
        if args.old_tool_migrations:  # deleted below whatever happens
            with connect(config, config.test_database) as db:
                seed_old_tool(
                    db, max(teams, key=lambda team: team.alerts), args.old_tool_migrations
                )
        if args.rule_page:  # the big rule's rows, deleted below whatever happens
            with connect(config, config.test_database) as db:
                seed_flapping(db, max(teams, key=lambda team: team.alerts))
        rules = grafana_rules(teams, folders)
        if args.outside:  # no team folder holds a rule: every fired one is named from its alerts
            rules = [{**rule, "folderUID": SHARED_FOLDER} for rule in rules]
        with respx.mock(assert_all_called=False) as mock:
            mock_grafana(mock, rules, [*folders.values(), SHARED_FOLDER])
            outcome = asyncio.run(run(args, teams, rules))
    finally:
        Database.query = original  # type: ignore[method-assign]
        if args.old_tool_migrations:
            with connect(config, config.test_database) as db, db.transaction():
                db.execute(UNOLD_TOOL_SQL, {"like": f"{OLD_TOOL_PREFIX}%"})
        if args.rule_page:
            with connect(config, config.test_database) as db, db.transaction():
                db.execute(UNFLAP_SQL, {"rule": FLAPPING_RULE})

    answer = {
        "environment": env,
        "run": {
            "requests": args.requests,
            "concurrency": args.concurrency,
            "heavy_share": args.heavy_share,
            "elapsed_seconds": outcome["elapsed_seconds"],
            "timing": "a request through httpx.ASGITransport, to the whole body, after warm-up",
        },
        **report(outcome["results"]),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(answer, indent=2, default=str) + "\n", encoding="utf-8")

    print(json.dumps(env, indent=2, default=str))
    print(
        f"\n{'route':10} {'n':>4} {'p50 ms':>8} {'p95 ms':>8} {'max ms':>8} {'target':>7}  slowest statement (p95)"
    )
    for route, stats in answer["routes"].items():
        slow = stats["slowest_statement"]
        print(
            f"{route:10} {stats['requests']:>4} {stats['p50_ms']:>8} {stats['p95_ms']:>8} "
            f"{stats['max_ms']:>8} {stats['target_p95_ms']:>7}  "
            f"{'MET' if stats['met'] else 'MISSED'}  {slow['name']} {slow['p95_ms']} ms"
        )
    print(f"Evidence: {args.output}")
    if any(stats["failures"] for stats in answer["routes"].values()):
        raise SystemExit("Some requests failed; see the evidence")
    if not all(stats["met"] for stats in answer["routes"].values()):
        raise SystemExit("A target of NF-1 was missed")


if __name__ == "__main__":
    main()
