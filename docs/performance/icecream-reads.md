# Icecream weekly reads at full size (NF-1, NF-3)

Measured on 2026-12-03 with `scripts/benchmark_reads.py`, on the data of alerts-bi-admin's
`scripts/benchmark_reads.py --seed --icecream` in `alerts_bi_test`. The plans are checked by
`tests/integration/test_query_plans.py` (`pytest -m plan_check`).

## Result

**NF-1 is not met.** The Overview of the heaviest team (a week of 50,000 alerts, 2,500 rules) takes
36 s alone and more than 60 s with other requests at the same time, which is the SQL timeout, so it
answers 503. The statement is `LOUDEST_SQL`. Every other team meets every target.

NF-1: 95% of answers within 500 ms (Overview, Action plan) and 750 ms (Alerts, Rules). Each run is
400 requests, 100 for each route, 8 at a time, each for a random team and week of 27, unless
the table says otherwise.

| Run | Route | p50 ms | p95 ms | max ms | Target | Met | Failed |
|---|---|---:|---:|---:|---:|---|---:|
| The brief's command (1) | Overview | 341.6 | 61,700.9 | 62,454.5 | 500 | no | 19 |
| | Action plan | 224.0 | 1,249.2 | 2,608.4 | 500 | no | 0 |
| | Alerts | 386.6 | 3,565.4 | 4,762.4 | 750 | no | 0 |
| | Rules | 219.5 | 2,043.1 | 2,989.3 | 750 | no | 0 |
| Teams drawn at random, no extra share for the heavy team (2) | Overview | 169.9 | 359.0 | 39,188.4 | 500 | yes | 0 |
| | Action plan | 143.6 | 280.3 | 777.0 | 500 | yes | 0 |
| | Alerts | 232.1 | 344.3 | 1,148.0 | 750 | yes | 0 |
| | Rules | 123.3 | 259.2 | 817.1 | 750 | yes | 0 |
| The heavy team alone, one request at a time, 5 each (3) | Overview | 36,413.6 | 36,650.3 | 36,650.3 | 500 | no | 0 |
| | Action plan | 465.6 | 554.5 | 554.5 | 500 | no | 0 |
| | Alerts | 554.6 | 576.7 | 576.7 | 750 | yes | 0 |
| | Rules | 309.2 | 319.8 | 319.8 | 750 | yes | 0 |

1. `--requests 400 --concurrency 8`, 20% of the requests for the heavy team (`--heavy-share 0.2`,
   the default). With more than 5% of the requests for one team, the p95 is that team's. 24 of the
   100 Overview requests were the heavy team's: 19 failed at the 60 s SQL timeout and the other 5
   took close to 60 s.
2. `--heavy-share 0`: the 100 teams at the same odds, so the heavy team is about 1% of the requests.
   The one Overview of it in this run took 39 s, and is the max.
3. `--heavy-share 1 --concurrency 1 --requests 20`, with `SQL_REQUEST_TIMEOUT_MS=600000` so the
   Overview can finish.

In run 1, the Action plan, Alerts and Rules of the heavy team wait for a connection: the pool has 10,
and up to 8 of them were held for 60 s each by the Overview's statement. Their numbers in run 1 are
not their own. Run 3 is: the heavy team's Action plan is 466 ms p50 and 555 ms p95 (RULE_GROUPS_SQL
176 ms, the rest is the 5,000-rule snapshot and building the page), just over the target; its Alerts
and Rules meet theirs. Run again after the fix below.

### The slow statement

`LOUDEST_SQL` in `icecream/weekly.py` (`WeeklyReader.loudest`, OV-5) finds the loudest alert among
those of the rules the caller may View: `rule_uid IN (SELECT uid FROM OPENJSON(:visible) ...)`. With
that shape SQL Server parses the JSON again for each alert, so the time is the alerts of the week
times the rules in `:visible`. For the heavy team's newest week (50,000 alerts), measured directly:

| Rules in `:visible` | Time |
|---:|---:|
| 20 | 0.96 to 1.2 s |
| 200 | 5.6 s |
| 600 | 15.4 s |
| 2,500 (an org Admin, all of the team's rules) | 36 s alone, 60 s and over under load |

The plan seeks `run_icecream_alerts` on `run_id`, so the plan check passes: the cost is in the
OPENJSON, which the plan's estimate does not show (est. cost 4.3). `ALERTS_SQL` and `FACTS_JOIN`
had the same trap and use `LEFT HASH JOIN OPENJSON`; see the comment in `icecream/lane_sql.py`.

A candidate, measured and **not applied** (the brief says to record the slow statement, not to tune
it): the same statement as a hash join,

```sql
SELECT TOP 1 a.alert_id, a.application, a.component, a.events FROM icecream_alerts AS a
LEFT HASH JOIN OPENJSON(:visible) WITH (uid NVARCHAR(256) COLLATE Latin1_General_100_BIN2 '$') AS v
  ON v.uid = a.rule_uid
WHERE a.run_id = :run_id AND (:app IS NULL OR a.application = :app)
  AND (a.rule_uid IS NULL OR v.uid IS NOT NULL)
ORDER BY a.events DESC, a.first_seen, a.alert_id
```

took 40 to 108 ms for 20 rules and 50 to 63 ms for 2,500, and gave the same alert as `LOUDEST_SQL`
for 20 rules (not checked for 2,500, where `LOUDEST_SQL` does not finish in time). Whoever changes it
runs `tests/integration/test_overview_route.py`, which has the loudest alert's rules.

### Statements, run 1

p95 of the statements of the whole run (`out/icecream-reads.json`, `statements`), in ms:
`LOUDEST_SQL` 60,111 (100 calls), `ALERTS_SQL` 1,600, `RULE_GROUPS_SQL` 631 (781 calls: two for each
request, the latest week and the chosen one), `LETTERS_SQL` 152, `PHASE_SQL` 95, `APPLICATIONS_SQL`
92, `FIND_WEEK_SQL` 56. In run 2 (no extra share): `LOUDEST_SQL` 136, `ALERTS_SQL` 108,
`RULE_GROUPS_SQL` 35; the one slow call is the heavy team's `LOUDEST_SQL`, 38 s.

## Environment

| | |
|---|---|
| Host | Apple M1 Pro, 10 logical CPUs, 16 GiB, macOS 15.7.4 (arm64), Python 3.12.8 |
| SQL Server | Microsoft SQL Server 2022 (RTM-CU14) 16.0.4135.4, Linux container `mssql/server:2022-CU14-ubuntu-22.04` on the same machine through Docker (no limits set on the container; the VM has 10 CPUs and 16 GiB, SQL Server sees 12,776 MiB and a target of 10,109 MiB) |
| Database | `alerts_bi_test`, `READ_COMMITTED_SNAPSHOT` off, the default |
| App | this repository at the commit of this file, in the benchmark's process behind `httpx.ASGITransport`, one worker, a pool of 10 connections, a real session in `web_sessions`, an org Admin |
| Grafana | a respx mock listing 5,000 rules (generic Kafka, PostgreSQL and Redis titles), 3,580 of them fired by the seeded alerts; the clock stands still, so the list is read once and Grafana's own time is not in the numbers |

Rows: 100 teams, 27 weeks each, 2,700 runs and publications, 1,957,500 rows in
`run_icecream_alerts` (alert findings: the same number), 100 `teams` rows added by the benchmark.
Newest week of each team: bench-000 50,000 alerts and 2,500 rules; bench-001 to bench-009 2,000
alerts and 100 rules each; the other 90, 50 alerts and 2 rules each (72,500 alerts in the newest
weeks). Loading took 1,185 s.

## Method

- **Data.** In alerts-bi-admin, with nothing else using `alerts_bi_test`:
  `poetry run python scripts/benchmark_reads.py --seed --icecream --seed-only --heavy-teams 1 --heavy-identities 50000`.
  `--icecream` fills `run_icecream_alerts` with `write_icecream_alerts` for week 0 of each team, with
  a rule of the team for all but one alert in 29 (half of a team's rules v1, half v2), cycles
  and active seconds, and copies it with the other tables to the other 26 weeks. Without it nothing
  changes, and `--seed-only` stops before the portal benchmark, which this machine cannot run
  (`alerts_bi_portal` is not installed).
- **Run.** `poetry run python scripts/benchmark_reads.py --requests 400 --concurrency 8 --output out/icecream-reads.json`
  (`out/` is ignored). It adds a `teams` row and a folder for each seeded team that has none, reads
  the rules each team's newest week names, starts the app, signs in, makes one request of each route
  for the heavy team (the warm-up, and a check that the week has its alerts), and times the rest from
  the client's `get` to the whole body. Requests are drawn from a fixed random sequence.
- **Statements.** `Database.query` is timed for each request, so each statement has its name
  (the constant of `icecream/weekly.py`) and its time.
- **Not measured.** Grafana's own time (NF-1 excludes it), the browser's 1.5 s for the main content
  (the frontend's), and a signed-in user who is not an org Admin (the folder checks then call
  Grafana).

## Plans

`pytest -m plan_check` runs the statements of Overview, Action plan, Alerts (with the To fix
count) and History under `SET SHOWPLAN_XML ON` for one team: 27 weeks, the newest of 50,000
alerts, the others of 2,000. A Table Scan, a Clustered Index Scan or an Index Scan of
`run_icecream_alerts`, or a seek of it with no seek predicate on `run_id`, fails the case. Two
controls prove the check can see: a statement on `application` must fail it, and the primary key's
seek must pass.

**Every statement seeks on `run_id`**, both on an empty `alerts_bi_test` (19 cases in 7 s) and on
the full-size data above (19 cases in 37 s): `ix_run_icecream_alerts_rule` for the groups, the
applications, the letters, the To fix count and History, `pk_run_icecream_alerts` for the loudest
alert and the page's rows. No index is needed, and no case is marked `xfail`.

A plan check does not see a slow statement that seeks: `LOUDEST_SQL` passes it.

## Open questions

1. **`LOUDEST_SQL` (decision for the owner of `weekly.py`).** Join the visible rules with
   `LEFT HASH JOIN OPENJSON`, as above, and run this benchmark again with the same command; the
   heavy team's Action plan (555 ms p95 alone) may still be over 500 ms and would then be the next
   statement to read (`RULE_GROUPS_SQL` 176 ms and the building of the page).
2. **An index on `run_icecream_alerts`:** none needed by these reads. Nothing is proposed to admin.
3. **The plan-check workflow** (`.github/workflows/plan-check.yml`) is written and was never run:
   nothing is pushed. It needs Yarin's approval, a secret `ADMIN_REPO_TOKEN` that can read
   alerts-bi-admin, and the `ref` of admin's branch with migrations 024 to 027 until they merge.
4. **How much of the load is the heavy team's.** NF-1 says "a week of 50,000 alerts", not how many
   requests are for such a team. Run 1 gives it 20%, so the p95 is its p95; run 2 gives it 1%. The
   spec could say which one it means.
