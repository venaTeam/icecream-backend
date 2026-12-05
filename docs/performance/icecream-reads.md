# Icecream weekly reads at full size (NF-1, NF-3)

Measured on 2026-12-03 with `scripts/benchmark_reads.py`, on the data of alerts-bi-admin's
`scripts/benchmark_reads.py --seed --icecream` in `alerts_bi_test`. The plans are checked by
`tests/integration/test_query_plans.py` (`pytest -m plan_check`).

## Result

**What was measured meets NF-1 in two cases and misses it in two.** Met: the 50,000-alert team alone,
one request at a time (run 3: 5 requests for each route, so its p95 is its slowest), and 400
requests over all 100 teams at 8 in flight with that team at about 1% of them (run 2). Not met: the
same load with 1 in 5 requests for that team (run 1), and that team alone with 8 in flight (run 4).
No other team was measured alone. There were two rounds:

- Round 1 (commit 8a5441d): the heaviest team's Overview took 36 s alone and more than 60 s under
  load, which is the SQL timeout, so it answered 503. The statement was `LOUDEST_SQL`.
- Round 2 (commit 42e553f): `LOUDEST_SQL` joins the visible rules with
  `LEFT HASH JOIN OPENJSON`. The Overview of that team is 366 ms alone. Under the load of the
  brief's command the four routes are still at 5.9 to 6.7 s p95, with no request failing, and the
  time is queueing for one worker (below).

NF-1: 95% of answers within 500 ms (Overview, Action plan) and 750 ms (Alerts, Rules). Each of the
first two runs is 400 requests, 100 for each route, 8 at a time, each for a random team and week of
27.

| Run | Route | p50 ms | p95 ms | max ms | Target | Met | Failed |
|---|---|---:|---:|---:|---:|---|---:|
| **1. The brief's command**, 20% of the requests for the heavy team. Before | Overview | 341.6 | 61,700.9 | 62,454.5 | 500 | no | 19 |
| | Action plan | 224.0 | 1,249.2 | 2,608.4 | 500 | no | 0 |
| | Alerts | 386.6 | 3,565.4 | 4,762.4 | 750 | no | 0 |
| | Rules | 219.5 | 2,043.1 | 2,989.3 | 750 | no | 0 |
| After | Overview | 137.3 | 5,859.9 | 6,482.9 | 500 | no | 0 |
| | Action plan | 113.6 | 5,849.8 | 6,449.2 | 500 | no | 0 |
| | Alerts | 217.2 | 6,704.9 | 7,169.7 | 750 | no | 0 |
| | Rules | 131.7 | 5,873.8 | 6,408.4 | 750 | no | 0 |
| **2. No extra share for the heavy team** (`--heavy-share 0`). Before | Overview | 169.9 | 359.0 | 39,188.4 | 500 | yes | 0 |
| | Action plan | 143.6 | 280.3 | 777.0 | 500 | yes | 0 |
| | Alerts | 232.1 | 344.3 | 1,148.0 | 750 | yes | 0 |
| | Rules | 123.3 | 259.2 | 817.1 | 750 | yes | 0 |
| After | Overview | 159.3 | 283.7 | 1,010.5 | 500 | yes | 0 |
| | Action plan | 140.5 | 264.4 | 1,494.5 | 500 | yes | 0 |
| | Alerts | 219.9 | 398.3 | 1,328.3 | 750 | yes | 0 |
| | Rules | 106.5 | 250.2 | 1,457.6 | 750 | yes | 0 |
| **3. The heavy team alone, one request at a time**, 5 each. Before | Overview | 36,413.6 | 36,650.3 | 36,650.3 | 500 | no | 0 |
| | Action plan | 465.6 | 554.5 | 554.5 | 500 | no | 0 |
| | Alerts | 554.6 | 576.7 | 576.7 | 750 | yes | 0 |
| | Rules | 309.2 | 319.8 | 319.8 | 750 | yes | 0 |
| After | Overview | 365.6 | 485.0 | 485.0 | 500 | yes | 0 |
| | Action plan | 346.0 | 392.2 | 392.2 | 500 | yes | 0 |
| | Alerts | 479.9 | 585.6 | 585.6 | 750 | yes | 0 |
| | Rules | 297.5 | 355.9 | 355.9 | 750 | yes | 0 |
| **4. The heavy team alone, 8 at a time**, 20 each (after only) | Overview | 5,701.8 | 6,274.3 | 6,511.1 | 500 | no | 0 |
| | Action plan | 5,784.2 | 6,351.0 | 6,451.1 | 500 | no | 0 |
| | Alerts | 6,687.6 | 6,963.4 | 7,056.3 | 750 | no | 0 |
| | Rules | 5,765.8 | 6,088.6 | 6,234.5 | 750 | no | 0 |

1. `--requests 400 --concurrency 8`, 20% of the requests for the heavy team (`--heavy-share 0.2`,
   the default). With more than 5% of the requests for one team, the p95 is that team's: in the
   run after, the heavy team's own p50 is 5.5 s (Overview), 5.7 s (Action plan), 6.3 s (Alerts) and
   5.6 s (Rules), and the p50 over all requests, 114 to 217 ms, is the other teams'. The run took 68 s, from 219 s.
2. `--heavy-share 0`: the 100 teams at the same odds, so the heavy team is about 1% of the requests.
   The one Overview of it before took 39 s, and was the max.
3. `--heavy-share 1 --concurrency 1 --requests 20`, with `SQL_REQUEST_TIMEOUT_MS=600000` so the
   Overview could finish before.
4. `--heavy-share 1 --concurrency 8 --requests 80`: 58 s for 80 requests, 1.4 requests a second.

### Why run 1 and run 4 are still over

Run 3 is the cost of one request for the heavy team: 300 to 490 ms, of which `RULE_GROUPS_SQL` is
80 to 170 ms (called twice, for the latest week and the chosen one) and the rest is Python (the
5,000-rule snapshot, the team's 2,500 rules, the page). Run 4 puts 8 of them in flight: the
benchmark's process is at about 280% CPU and SQL Server at about 100% of one of its 10 CPUs
(`ps` and `docker stats`, sampled every 5 s), so the app, not SQL Server, is what is full: it
answers 1.4 heavy requests a second with 8 in flight (2.6 a second one at a time), so each of 8
in flight waits for the others, 5.8 s. The statements' p95 in run 1 (`RULE_GROUPS_SQL` 2.9 s) is the same wait, as
`Database.query` is timed to the last row converted. No statement is slow: `LOUDEST_SQL` is 97 ms
p95 and the others are under 600 ms, and a second worker would shorten the wait, but nothing here
shows that a worker's service time is within NF-1 for a team of this size (366 ms for the Overview
is already 73% of its target). No profile of the Python part has been made.

### The statement fixed in round 2

`LOUDEST_SQL` in `icecream/weekly.py` (`WeeklyReader.loudest`, OV-5) finds the loudest alert among
those of the rules the caller may View. It was `rule_uid IN (SELECT uid FROM OPENJSON(:visible)
...)`: with that shape SQL Server parses the JSON again for each alert, so the time is the alerts
of the week times the rules in `:visible`. For the heavy team's newest week (50,000 alerts),
measured directly before:

| Rules in `:visible` | Time |
|---:|---:|
| 20 | 0.96 to 1.2 s |
| 200 | 5.6 s |
| 600 | 15.4 s |
| 2,500 (an org Admin, all of the team's rules) | 36 s alone, 60 s and over under load |

The plan seeked `run_icecream_alerts` on `run_id`, so the plan check passed: the cost was in the
OPENJSON, which the plan's estimate did not show (est. cost 4.3). It is now `LEFT HASH JOIN
OPENJSON ... AS v ON v.uid = a.rule_uid` with `a.rule_uid IS NULL OR v.uid IS NOT NULL`, as
`ALERTS_SQL` and `FACTS_JOIN` do (see the comment in `icecream/lane_sql.py`).

| `LOUDEST_SQL` | Before | After |
|---|---:|---:|
| Heavy team alone (run 3), p50 / p95 | 36,098 / 36,300 ms | 66.2 / 101.7 ms |
| Run 1, p50 / p95 of the statement | 55.0 / 60,111 ms | 18.3 / 97.0 ms |
| Run 4, p95 | not run | 185 ms |
| Direct, 2,500 rules | 36 s | 50 to 63 ms |

`tests/integration/test_overview_route.py::test_the_loudest_statement_answers_as_before_its_hash_join`
runs the old statement (kept in the test) and the new one for 8 sets of visible rules and 4
application filters on a seeded week (ties of events, an alert with no rule, a rule not visible, a
uid that differs by case, the empty list, a rule twice) and demands the same row; the Overview
tests of the route pin the loudest alert as well.

### Other statements with the same pattern, and the title search fixed in round 3

Of the statements of Overview and Action plan, only `LOUDEST_SQL` had an OPENJSON in a subquery
(`FIND_WEEK_SQL`, `RULE_GROUPS_SQL`, `APPLICATIONS_SQL` and `PHASE_SQL` have none). One more was
in Alerts: `ALERTS_SQL` had `a.rule_uid IN (SELECT uid ... FROM OPENJSON(:title_uids) ...)` for the
rules whose title has the search text. The benchmark does not search, so it was measured directly.
It is now `LEFT HASH JOIN OPENJSON(:title_uids) WITH (uid NVARCHAR(256) COLLATE
Latin1_General_100_BIN2 '$') AS tm ON tm.uid = a.rule_uid` with `tm.uid IS NOT NULL` in the search's
`CASE`, as `LOUDEST_SQL` and `FACTS_JOIN` have it. Both OPENJSON joins need each rule once: the
caller binds a set (`icecream/alerts.py`), and a repeat would repeat the rule's alerts.

Direct timing (a script of the session, not in the repository) of `ALERTS_SQL` through
`Database.query` (to the last row), alone, on the heavy team's newest week (50,000 alerts, 2,500
rules, all of them visible, with facts for every rule, some Migrated, Deleted or Ready as
`test_query_plans.py` has them), `fix` on, a search text that no message, application or component
has, so only the titles decide, `title_uids` the first N rules. 5 runs of each; median, then (min to
max), in ms. Before is the old form of the statement with the same parameters; `found` and
`visible` were the same for both.

| Alerts | `found.alerts` | Before | After |
|---|---:|---:|---:|
| No search | 29,157 | 211 (168 to 310) | 202 (196 to 226) |
| Search, no title has it | 0 | 259 (243 to 293) | 223 (206 to 318) |
| Search, 20 titles | 296 | 342 (325 to 358) | 269 (234 to 358) |
| Search, 600 titles | 8,648 | 1,813 (1,797 to 1,903) | 306 (232 to 379) |
| Search, 2,500 titles | 27,826 | 4,970 (4,390 to 5,518) | 262 (225 to 363) |
| Search, 2,500 titles, page 1,000 | 27,826 | 9,239 (8,719 to 14,456) | 254 (232 to 303) |
| Search, 2,500 titles, past the end | 27,826 | 9,682 (9,444 to 11,015) | 302 (246 to 322) |
| No search, page 1,000 | 29,157 | 199 (188 to 281) | 213 (184 to 265) |

Before, the cost followed the titles that match, and page 1,000 took about twice as long as page 1
(the cause was not examined). After, no run is over 0.4 s; `weekly.py` says so only as far as this
table. `test_title_search_answers_as_before_its_hash_join`
(`tests/integration/test_alerts_route.py`) runs the old statement (the new one with the join cut and
the IN put back) and the new one for 7 sets of titles, 4 search texts and 3 filter sets, and demands
the same rows and totals; the route's tests pin the hidden-rule cases (a shown title finds its rows
and the hidden rows are counted by the non-text filters only). Not measured: a search as one
request among 8 in flight, which the benchmark does not do.

### Statements

p95 of the statements of the whole run (`out/icecream-reads.json`, `statements`), in ms, after:
`RULE_GROUPS_SQL` 2,875 (781 calls: two for each request, the latest week and the chosen one; the
queueing above), `LETTERS_SQL` 571, `ALERTS_SQL` 334, `LOUDEST_SQL` 97, `APPLICATIONS_SQL` 46,
`PHASE_SQL` 22, `FIND_WEEK_SQL` 18. Before: `LOUDEST_SQL` 60,111, `ALERTS_SQL` 1,600,
`RULE_GROUPS_SQL` 631, `LETTERS_SQL` 152, `PHASE_SQL` 95, `APPLICATIONS_SQL` 92, `FIND_WEEK_SQL` 56.
In run 2 after: none over 135 ms p95 (`ALERTS_SQL` 134, `RULE_GROUPS_SQL` 50, `LOUDEST_SQL` 49).

## Run 5: team screens read the team's folders (thin MVP, Task 2), 2026-12-05

The app no longer reads Grafana's full rule list. A team screen reads the team's own folders (one
ruler GET and one `get_folder` each), kept 60 s for the team, and adds two reads, both only for the
rules the team's folders don't hold: the chosen week's newest alert of each fired one
(`RULE_LABELS_SQL`, one seek of `ix_run_icecream_alerts_rule` per uid, skipped when there are none)
and Icecream's deletes (`RuleChanges.deleted_uids`). Lists no longer read folder permissions. The
benchmark's Grafana mock answers each folder's ruler GET and title. The clock stands still, so each
team's folders are read once, in the timed part for every team but the heavy one. Same data as
above, re-seeded with admin's `--resume-seed --icecream --seed-only --heavy-teams 1
--heavy-identities 50000` (1,732 s). The machine was busy with other work (load average 9 to 12,
one unrelated process at 100% of a CPU), so these are slower than an idle machine's.

| Run | Route | p50 ms | p95 ms | max ms | Target | Met | Failed |
|---|---|---:|---:|---:|---:|---|---:|
| **5a. The brief's command** (`--requests 400 --concurrency 8`, heavy share 0.2) | Overview | 278.3 | 6,125.0 | 6,994.4 | 500 | no | 0 |
| | Action plan | 157.4 | 5,282.7 | 6,153.4 | 500 | no | 0 |
| | Alerts | 313.4 | 7,097.1 | 7,791.8 | 750 | no | 0 |
| | Rules | 191.3 | 5,737.3 | 6,204.4 | 750 | no | 0 |
| **5b. No extra share for the heavy team** (`--heavy-share 0`) | Overview | 128.6 | 310.6 | 1,046.9 | 500 | yes | 0 |
| | Action plan | 111.6 | 285.0 | 1,552.6 | 500 | yes | 0 |
| | Alerts | 161.8 | 404.9 | 2,111.2 | 750 | yes | 0 |
| | Rules | 99.5 | 395.1 | 1,819.3 | 750 | yes | 0 |
| **5c. The heavy team alone, one at a time** (`--heavy-share 1 --concurrency 1 --requests 80`) | Overview | 428.2 | 561.2 | 789.1 | 500 | no | 0 |
| | Action plan | 370.2 | 425.4 | 450.8 | 500 | yes | 0 |
| | Alerts | 555.2 | 674.8 | 704.4 | 750 | yes | 0 |
| | Rules | 347.9 | 397.6 | 401.0 | 750 | yes | 0 |

- **5a** is as run 1 after: the p95 is the heavy team's queue (its own p50 is 4.6 to 6.4 s).
- **5b** meets NF-1, as run 2 did. Its max (1.0 to 2.1 s) is the first open of a team, which in this
  benchmark reads the mock's folders inside the timed part.
- **5c**: the Overview's p95 misses by 61 ms; its p50 is 428 ms (run 3: 366). With the labels read
  for every rule of the week, before the fix, the same run gave p50 523 / 532 / 678 / 501 ms and
  missed three routes (`RULE_LABELS_SQL` 164 ms p50). Back to back on the same busy machine, 10
  requests a route, before and after: Overview p95 1,171 → 601 and 688 → 440 ms, Action plan
  1,000 → 459 and 650 → 389, Alerts 1,178 → 712 and 963 → 654, Rules 933 → 540 and 811 → 399.
  Every seeded rule is in its team's folder, so neither new read runs here. The rest is SQL and
  Python as in run 3 (the team's 2,500 rules and the page), and the machine's noise is as large as
  the miss.

## Run 6: the assistant's context search (thin MVP, Task 4), 2026-12-05

Each context search reads the team's folders (the 60 s team cache), the latest week
(`FIND_WEEK_SQL`), its fired rules (`RULE_UIDS_SQL`, a seek of `ix_run_icecream_alerts_rule` on
`run_id`, plan-checked as `search:rule_uids`), and the newest alert of each fired rule the folders
don't hold (`RULE_LABELS_SQL`, skipped when there are none). `scripts/benchmark_reads.py --search`
times it through the route, on a real session, with its rate limit off; `--outside` puts every rule
in a folder of no team, so every fired rule is named from its alerts. The heavy team alone, one at a
time (`--heavy-share 1 --concurrency 1`), same data as run 5, load average 5 to 6.

| Run | Route | p50 ms | p95 ms | max ms | Target | Met | Failed |
|---|---|---:|---:|---:|---:|---|---:|
| **6a. The team's folders hold its rules** (`--search --requests 80`) | Search | 39.7 | 47.3 | 81.1 | 750 | yes | 0 |
| **6b. No team folder holds its rules** (`--search --outside --requests 80`) | Search | 41,238.8 | 42,875.0 | 43,627.1 | 750 | no | 0 |
| **6c. The screens, the same** (`--outside --requests 8`, 2 a route) | Overview | 29,947.7 | 32,865.1 | 32,865.1 | 500 | no | 0 |
| | Action plan | 30,522.8 | 32,432.9 | 32,432.9 | 500 | no | 0 |
| | Alerts | 29,898.5 | 33,141.1 | 33,141.1 | 750 | no | 0 |
| | Rules | 31,323.5 | 31,479.9 | 31,479.9 | 750 | no | 0 |

- **6a**: `RULE_UIDS_SQL` p50 21.0 / p95 24.2 ms, `FIND_WEEK_SQL` p95 4.1 ms; no label read.
- **6b**: `RULE_UIDS_SQL` p95 80.5 ms. The rest is `RULE_LABELS_SQL` for the week's 2,500 rules
  (p95 42,774 ms). Run on its own it takes 1.0 s for 50 uids, 3.6 s for 200 and 43.4 s for 2,500:
  about 17 ms a uid, though its plan seeks.
- **6c**: the team screens run the same `RULE_LABELS_SQL` for the same rules (Task 2's
  `load_team_rules`), and miss by as much. A team whose folders hold few of the rules that fired
  for it (no folder mapped yet, or rules kept in a shared folder) pays this on every open. Fixed in
  run 7.

## Run 7: `RULE_LABELS_SQL` reads the week once (thin MVP, Task 4 fix), 2026-12-05

**Cause** (the heavy week's estimated plan, 2,500 uids): a Nested Loops over the uids (OPENJSON,
estimated at 50 rows) whose inner side is an Index Spool over a Top N Sort over a Clustered Index
Seek of `pk_run_icecream_alerts` on `run_id` only, with `rule_uid = w.uid` a residual Predicate. Each
uid read the week's 50,000 alerts. Neither guess (a) nor (b) is the cause: `rule_uid` is already
`Latin1_General_100_BIN2`, as the OPENJSON column is, and no rule has more than a few dozen alerts.
`ix_run_icecream_alerts_rule` (run_id, rule_uid; includes alert_schema, problem_mask, checked,
cycles, events, application) lacks `last_seen`, `component` and `message`, so the optimizer chose
the primary key. The plan-check world (50 rules, 1,000 alerts each) planned it differently, so the
old check passed.

**Fix**, in the query (no schema change): the week read once by a seek on `run_id`, `INNER HASH
JOIN`ed to the uids (the list builds), `ROW_NUMBER()` by rule on `last_seen DESC, alert_id DESC`,
the first kept. "Newest" stays (review focus 1: the newest alert's application). A uid differing in
case, or only by a trailing space (which `=` ignores, even binary: the old query matched it), finds
nothing (`DATALENGTH`). The plan check now fails on a residual Predicate on the table and on a
Nested Loops join of the OPENJSON list: the old statement fails it.

Direct timings on the heavy week, 9 runs each: 5 uids, median 21 ms (old 84); 2,500 uids, median
79 ms (old 43,397). The heavy team alone, one at a time (`--heavy-share 1 --concurrency 1
--requests 80`), load average 8 to 10 (other work on the machine):

| Run | Route | p50 ms | p95 ms | max ms | Target | Met | Failed |
|---|---|---:|---:|---:|---:|---|---:|
| **7a. Search, folders hold the rules** (`--search`) | Search | 39.4 | 56.6 | 83.4 | 750 | yes | 0 |
| **7b. Search, no folder holds them** (`--search --outside`) | Search | 122.7 | 155.7 | 186.9 | 750 | yes | 0 |
| **7c. Screens, no folder holds them** (`--outside`) | Overview | 515.9 | 551.5 | 578.0 | 500 | no | 0 |
| | Action plan | 490.8 | 568.0 | 582.9 | 500 | no | 0 |
| | Alerts | 635.1 | 699.4 | 830.3 | 750 | yes | 0 |
| | Rules | 465.9 | 518.5 | 521.8 | 750 | yes | 0 |
| **7d. Screens, folders hold the rules** (no flag; as 5c) | Overview | 445.1 | 520.4 | 571.9 | 500 | no | 0 |
| | Action plan | 370.5 | 431.7 | 471.2 | 500 | yes | 0 |
| | Alerts | 546.7 | 665.1 | 693.1 | 750 | yes | 0 |
| | Rules | 347.9 | 377.8 | 465.9 | 750 | yes | 0 |

- 7b: `RULE_LABELS_SQL` p50 79 / p95 108 ms (run 6b: 42,774 ms p95).
- 7c: `RULE_LABELS_SQL` p95 162 to 170 ms. Overview misses by 52 ms and Action plan by 68 ms. On the
  same busy machine, minutes later, 7d's Overview misses by 20 ms with no label read at all (5c: by
  61). The label read adds about 100 to 130 ms to a screen of a team whose folders hold none of its
  2,500 rules.

## Run 8: the rule page with its fixes (thin MVP, Task 6), 2026-12-05

`scripts/benchmark_reads.py --rule-page`. The page of a rule with an open flapping or stuck problem
adds `rule_fixes` to Run 7's page: no second read of the rule (it uses the one `open_rule` made),
`FLAPPING_SQL` (R-9) for a flapping problem, and one rule-group GET for the group's interval. The
run adds one rule to the heavy team's newest week (5,000 flapping and stuck alerts, mean episodes
30 s to about 10 min; one set-based INSERT, deleted by its rule uid when the run ends, and
`run_icecream_alerts` is back to 1,957,500 rows), and the mock Grafana answers each rule's own read
with the stuck states and each group with a 60 s interval. Half of the heavy team's requests are the
page of that rule, the rest are rules of the seed (about 20 alerts each). Every page of the big rule
is checked to carry both fixes. The heavy team alone, one at a time (`--heavy-share 1 --concurrency 1
--requests 80`), four runs, load average 8 to 12 (another project's test run was using a CPU):

| | p50 ms | p95 ms | max ms | Target | Met |
|---|---:|---:|---:|---:|---|
| **8a. Rule page, heavy team alone** (4 runs) | 205 to 370 | **409 to 480** | 447 to 664 | 750 | yes |
| 8a, the 5,000-alert rule's page (2 of the runs) | 363 to 371 | 430 to 441 | 447 to 500 | 750 | yes |
| **8b. Default mix** (`--rule-page`, 400 requests, 8 in flight), `rule_fixes` returning `[]` (baseline), 2 runs | 100 to 112 | 7,282 to 7,558 | 8,225 to 8,308 | 750 | no |
| 8b, the real code, run in the same sitting, between the baseline's runs | 108 to 143 | 7,352 to 7,490 | 8,185 to 8,265 | 750 | no |

- `FLAPPING_SQL` p50 39 to 56 ms, p95 52 to 110 ms (one run of four is over V2's 100 ms budget for the
  read, at 109.5 ms, with the machine busy; max 270 ms in that run). `RULE_ALERTS_SQL` (half of its
  calls read the big rule's 5,000 rows) p95 145 to 164 ms. The fixes add that read and an in-process group GET to the page; no
  other statement is new.
- **Under load, missed, and not because of the fixes.** With the default mix (`--requests 400
  --concurrency 8`, 20% of the requests for the heavy team, so 12.5% are the 5,000-alert rule's
  page) the p95 is 7.0 to 8.3 s (six runs); the big rule's page waits about 7 s (p50). It is the
  queue of Open question 1: one worker, and the Python part of a 5,000-alert page (about 370 ms
  alone) is what is full, not SQL Server. The baseline shows it: with `rule_fixes` replaced by one
  that returns `[]` (a scratchpad copy of the script, `icecream/` untouched), the same mix gives
  7.28 to 7.56 s against 7.35 to 7.49 s with the fixes (means 7,420 and 7,421 ms; the runs differ
  by up to 280 ms among themselves), so the fixes add none of the miss. `FLAPPING_SQL` under 8 in
  flight: p50 69 to 80 ms, p95 140 to 247 ms. With no request for the heavy team
  (`--heavy-share 0`) the p95 is 201 ms with 8 in flight (met); the 4 requests of 400 that drew
  the big rule waited 3.8 to 4.2 s.
- The plan: `test_flapping_seeks_run_id` (`tests/integration/test_query_plans.py`) proves the seek
  on `run_id` and `rule_uid` (`ix_run_icecream_alerts_rule`) and the key lookup for a rule of 20
  alerts, as in V2-3's measurement of the same statement.

## Run 9: the Overview's pace and done-by (thin MVP, Task 7), 2026-12-05

The Overview now reads `WeeklyReader.migrated_weeks` (V2-5, R-12): the team's published weeks and
the rules migrated in each, with no alert row aggregated or returned. It has no statement of its
own: it runs the two History statements, `HISTORY_WEEKS_SQL` and `HISTORY_MIGRATED_SQL`, in the
same `gather` as `PHASE_SQL`, `APPLICATIONS_SQL` and `LOUDEST_SQL`. Run 9a ran the first
version (commit 5f4de4e, History's statements unchanged, every week) with 0 rows in
`rule_migrations`, where the `EXISTS` for the old tool's rows never ran; run 9b is the fix for
what that hid. Statements on the heavy team, 0 rows: `HISTORY_WEEKS_SQL` p50 7.4 to 7.7 / p95 12.8
to 15.3 ms, `HISTORY_MIGRATED_SQL` p50 1.1 to 1.4 / p95 1.9 to 13.3 ms.

The heavy team alone, one at a time (`--heavy-share 1 --concurrency 1 --requests 80`, 20 requests a
route), the code of this task and, straight after it, the same code with `migrated_weeks` returning
`[]` (a scratchpad wrapper that patches it, `icecream/` untouched), so what the pace costs is
measured on the same machine in the same minutes. The machine was busy with other work (Media
Analysis and Spotlight at 60% and 37% of a CPU); the load average at the start of each run is in
the table (the 15-minute average was 6.0 to 7.1).

| Overview | Load | p50 ms | p95 ms | max ms | Target | Met |
|---|---:|---:|---:|---:|---:|---|
| 9a-0. First run, with the pace (`LOUDEST_SQL` p95 422 ms; Action plan and Alerts, untouched, missed too) | 6.6 | 551.6 | 840.8 | 841.4 | 500 | no |
| 9a-1 with the pace | 6.7 | 444.8 | 493.3 | 537.9 | 500 | yes |
| 9a-1 without | 5.5 | 427.9 | 504.3 | 582.1 | 500 | no |
| 9a-2 with | 4.8 | 434.5 | 512.1 | 545.6 | 500 | no |
| 9a-2 without | 4.0 | 439.0 | 522.5 | 588.6 | 500 | no |
| 9a-3 with | 5.2 | 454.1 | 573.7 | 655.7 | 500 | no |
| 9a-3 without | 5.4 | 436.5 | 489.7 | 556.4 | 500 | yes |
| 9a-4, 50 requests, with (`LOUDEST_SQL` p95 301 ms) | 5.5 | 472.5 | 674.3 | 724.7 | 500 | no |
| 9a-4, 50 requests, without | 5.2 | 445.9 | 558.5 | 566.9 | 500 | no |

- **The gate is not met on this machine, with or without the pace.** Without it the Overview's p95
  is 490 to 559 ms in four runs (met in one), as in run 5c (561) and 7d (520); with it 493 to 674
  (met in one). The pace is not what moves it: the p50 is 14 ms higher on average with it (-4 to
  +27), about the two statements' own time (the SQL runs next to the other reads, not after them),
  and the p95 of the runs differs by more than that either way (-11 to +116 ms) with the same
  untouched `LOUDEST_SQL` moving between 134 and 301 ms. A quiet machine is needed to tell 14 ms
  from the noise.
- The same runs, with the pace: Action plan p95 414, 395, 421 ms (met), Alerts 708, 663, 877 (one
  miss, of a route this task does not touch), Rules 424, 444, 558.
- The plan: the two statements seek as above; no index is needed and none is proposed to admin.

### Run 9b: the pace bounded to the newest weeks, with the old tool's rows

Run 9a had 0 rows in `rule_migrations`, so the `EXISTS` for a migration of the old tool with no team
(its original fired for the team in any published week) never ran, and the statement read every week
and, through the `icecream_alerts` view, did that `EXISTS` for every such migration of the
organisation. With 3,000 of them it takes 4.4 s (below). The fix, in `HISTORY_WEEKS_SQL` and
`HISTORY_MIGRATED_SQL` (History's results are the same):

- `:weeks` keeps the newest that many weeks (`TOP`; NULL is all, as History reads them), and the
  Overview passes PACE_WEEKS (4, R-12). The migrations take their windows from the same CTE.
- Each window is counted by a `CROSS APPLY` that reads `rule_migrations` by that window, so the
  `EXISTS` runs only for the migrations in the weeks kept. A join made the optimizer run the
  `EXISTS` first, for every migration of the organisation, and join the windows after (a Table Spool
  of all 3,060 rows in its plan).
- The `EXISTS` reads `icecream_weeks` joined to `run_icecream_alerts` (a seek of
  `ix_run_icecream_alerts_rule` on `run_id` and `rule_uid` in each of the team's weeks), not
  `icecream_alerts`, which repeats that view's two joins for each probe: 4 times the time.
- Plan checks (`pytest -m plan_check`, 35 pass, 32 before): `test_the_pace_reads_the_newest_weeks_only`
  (a Top N of `PACE_WEEKS` in each statement's plan, none of 4 in History's, no read of the alerts
  without a seek on `run_id`) and `test_the_migrations_are_read_by_the_windows_of_the_weeks_kept`
  (the window is in the scan of `rule_migrations`; the statement of 5f4de4e fails it). The plan
  check's world now has 3,000 such rows over its 27 weeks, none of a rule of the team.

`scripts/benchmark_reads.py --old-tool-migrations 3000` seeds them: no team, none of a rule of the
heavy team's, spread over its 27 windows (set-based, 111 a week), deleted in a `finally`, in
`alerts_bi_test` only; `rule_migrations` was back to 0 rows after each run. The statements alone, on
the heavy team (`bench-000`, 27 weeks), median and p95 of 15 runs (7 for the two After rows at 10,000), load average 5 to 7:

| `HISTORY_MIGRATED_SQL` | 3,000 rows p50 / p95 ms | 10,000 rows p50 / p95 ms |
|---|---:|---:|
| Before (5f4de4e: every week, `EXISTS` through the view) | 4,478 / 4,794 | 15,913 / 16,178 |
| After, History (every week) | 785 / 858 | 2,566 / 2,691 |
| **After, the Overview (4 weeks)** | **138 / 182** | **374 / 378** |

The Overview, the heavy team alone, one at a time (`--heavy-share 1 --concurrency 1 --requests 80`,
20 requests a route), 3,000 old-tool rows, three rounds of before, after and no pace (the
benchmark's `migrated_weeks` returning `[]`), load average at the start of each run. "Before" runs
the statements of 5f4de4e verbatim from a scratchpad wrapper, `icecream/` untouched:

| Overview | Load | p50 ms | p95 ms | max ms | Target | Met |
|---|---:|---:|---:|---:|---:|---|
| Before, round 1 / 2 / 3 | 7.6 / 6.0 / 6.5 | 4,809 / 4,754 / 5,182 | 5,059 / 5,267 / 5,614 | 5,168 / 5,287 / 5,685 | 500 | no |
| **After, round 1 / 2 / 3** | 5.9 / 5.2 / 6.4 | 546 / 538 / 520 | 686 / 576 / 697 | 692 / 686 / 748 | 500 | no |
| No pace, round 1 / 2 / 3 | 5.2 / 6.9 / 6.8 | 471 / 462 / 470 | 514 / 520 / 638 | 540 / 539 / 748 | 500 | no |

- **Before the bound the Overview takes 4.8 to 5.2 s** (p50), all of it `HISTORY_MIGRATED_SQL`
  (p50 4.4 to 4.8 s). After it is 520 to 546 ms: the statement is 161 to 168 ms p50 (p95 209 to 249)
  and is the slowest read of the `gather` in two rounds of three (`LOUDEST_SQL` is about 110 ms), so
  the Overview's p50 is 50 to 76 ms above no pace. **The gate is still not met** at 3,000 rows: the p95 is 576 to 697 ms,
  and the Overview without the pace misses it on this machine too (514 to 638; run 9a: 490 to 559).
- The statement costs 0.25 to 0.35 ms for each old-tool row in the 4 windows (27 seeks each), so it
  grows with that count: 374 ms at 10,000 rows spread the same way, and, extrapolated, about 1 s if
  3,000 rows fell in the newest 4 weeks. Bounding the `EXISTS` itself to the weeks kept would take 81 ms instead of
  142 (3,000 rows, direct), but then a rule that fired for the team only in an older week would not
  count, and the pace would differ from History's `rules_migrated`; not done.
- **Not this task's, found by the seeding: every team screen takes 9 to 10 s with 3,000 rows in
  `rule_migrations`.** `SqlRegistry.migrations_for` (`WITH wanted AS (... OPENJSON(:uids) ...)`, the
  registry read of `load_team_rules`) takes 8.9 s for the heavy team's 2,500 uids: the optimizer
  runs the OPENJSON for each row of `rule_migrations` (nested loops). With `OPTION (HASH JOIN)` it
  takes 26 ms. Run as it is, with `--old-tool-migrations 3000`, the four routes were at p50 9.0 to
  9.2 s and p95 9.2 to 11.7 s. The rounds above use a scratchpad wrapper that adds `OPTION (HASH
  JOIN)` to that statement in all three modes, so they measure the pace alone. It needs its own fix
  (it is the same shape as run 7's), and its own plan check: both are in run 10.

## Run 10: `migrations_for` reads by seek, not by a per-row OR (thin MVP, Task 7 fix round 2), 2026-12-05

Run 9b found it: every team screen takes 9 to 10 s once `rule_migrations` holds 3,000 rows (the old
tool's), because `SqlRegistry.migrations_for` (the registry read of `load_team_rules`, with the
team's 2,500 uids for the heavy team) was

```sql
WITH wanted AS (SELECT uid COLLATE Latin1_General_100_BIN2 AS uid FROM OPENJSON(:uids) WITH (uid NVARCHAR(256) '$'))
SELECT ... FROM rule_migrations
WHERE original_uid IN (SELECT uid FROM wanted) OR created_uid IN (SELECT uid FROM wanted)
ORDER BY id
```

Its plan scans `rule_migrations` (3,060 rows) and, for each row, runs the OPENJSON twice (a
Concatenation under a Filter, 3,059 rebinds; the optimizer estimates 7 uids for each OPENJSON). Admin's migration 026
indexes both columns (`ix_rule_migrations_original`, `ix_rule_migrations_created`; no schema change,
admin stays at 027), so the statement now joins each column on its own, from the one uid list:

```sql
..., found AS (
    SELECT m.id FROM wanted AS w JOIN rule_migrations AS m
        ON m.original_uid = w.uid AND DATALENGTH(m.original_uid) = DATALENGTH(w.uid)
    UNION
    SELECT m.id FROM wanted AS w JOIN rule_migrations AS m
        ON m.created_uid = w.uid AND DATALENGTH(m.created_uid) = DATALENGTH(w.uid))
SELECT ... FROM rule_migrations WHERE id IN (SELECT id FROM found) ORDER BY id
```

`UNION` keeps a row that both columns match once, `ORDER BY id` is kept, and the compare stays in the
column's binary collation. Two things about the semantics:

- `DATALENGTH`: `=` ignores trailing spaces, even in a binary collation, so the old statement
  returned a row for "uid" when asked for "uid " (or "uid  "); `RULE_LABELS_SQL` (run 7) has the same
  check. The contract test `test_migrations_for_compares_uids_exactly` now asks for that, and the old
  statement fails it on SQL Server (the in-memory registry already passed it). No real uid has
  trailing spaces; the change only makes the SQL match what the in-memory registry does.
- The OPENJSON width stays 256, more than the column's 64: a longer uid matches nothing
  (`test_migrations_for_does_not_cut_a_uid_to_the_column`, unchanged).

The plan check `test_migrations_for_reads_the_list_once_and_seeks_the_table` (the world's 3,000
rows, 2,500 uids) asserts that no table-valued function (the OPENJSON) is rebound or rewound, and
that both uid indexes are read by a seek (`SeekPredicates`), never a scan. The old statement fails
it: `assert [3059.0, 3059.0] == [0.0, 0.0]`, "the uid list runs again for each row of the table".

**Why a seek and not `OPTION (HASH JOIN)`.** Both fix the 3,000-row case; the statement alone, the
heavy team's 2,500 uids (10 of them in the table), p50 of 7 runs, load average 6 to 10:

| `rule_migrations` rows | 2,500 uids | 5 uids | 0 uids |
|---|---:|---:|---:|
| 3,000: the OR (before) | 7,071 | 22 | 8 |
| 3,000: the OR with `OPTION (HASH JOIN)` | 19 | 8 | 2 |
| **3,000: two joins and UNION (after)** | **40** | **1.3** | **0.7** |
| 3,000: two joins and UNION with `OPTION (HASH JOIN)` | 23 | 9 | 2 |
| 50,000: the OR with `OPTION (HASH JOIN)` | 49 | 28 | 2 |
| 50,000: two joins and UNION (after) | 50 | 1.4 | 1.3 |

With many uids the hash join is 21 ms faster at 3,000 rows and the same at 50,000; with a few uids
(the rule page, the assistant's tools, a small team) it scans the whole table for 8 to 28 ms and
grows with the table, where the seek takes 1 ms whatever the table holds. A hash hint would also fix
the plan by a hint, not by the shape. The seek is kept.

The statement alone for the heavy team's 2,500 uids, the committed code, p50 / p95 / max of 15 runs
(7 for the before), `time_registry2.py` in the scratchpad (not committed), load average 9 to 10:

| `rule_migrations` rows | Before (OR) p50 / p95 / max ms | After p50 / p95 / max ms |
|---|---:|---:|
| 0 | 15 / 26 / 27 | 28 / 41 / 50 |
| 3,000 | 10,502 / 10,622 / 10,874 | **48 / 65 / 129** |
| 50,000 | not run (estimated at 2 minutes, it grows with the rows) | 62 / 70 / 122 |

At 0 rows the new statement is 13 ms slower (two joins from a 2,500-value list before any row is
found); that is the cost of the 2,500-uid `OPENJSON` twice, not of the table.

**The four team screens, the heavy team alone, one at a time** (`--heavy-share 1 --concurrency 1
--requests 80 --old-tool-migrations 3000`, 20 requests a route; the before is 40 requests, 10 a
route, from a scratchpad wrapper that puts the old statement back, `icecream/` untouched; no
`OPTION (HASH JOIN)` wrapper is in any row, unlike run 9b). Load average at the start of each run:

| Screen | Before (OR) p50 / p95 ms | After, round 1 / 2 / 3 p50 ms | After p95 ms | Target | Run 9b, p50 (the hash wrapper) | No old-tool rows p50 / p95 |
|---|---:|---:|---:|---:|---:|---:|
| Overview | 9,012 / 11,007 | 656 / 588 / 572 | 868 / 686 / 657 | 500 | 520 to 546 | 486 / 612 |
| Plan | 8,816 / 10,814 | 488 / 437 / 429 | 685 / 478 / 564 | 500 | n/a | 409 / 513 |
| Alerts | 9,101 / 11,136 | 760 / 657 / 611 | 1,065 / 778 / 913 | 750 | n/a | 600 / 816 |
| Rules | 8,706 / 10,574 | 484 / 397 / 408 | 656 / 481 / 473 | 750 | n/a | 369 / 459 |

Load averages: before 6.0, after 8.1 / 7.2 / 7.4, no old-tool rows 6.9 (1-minute figures at the
start of each run; the machine runs other work, see Environment).

- **Every screen drops from about 9 s (p50 8.7 to 9.1 s, p95 10.6 to 11.1 s) to 0.4 to 0.8 s**, the
  registry read going from 7 to 10 s to 48 ms. With the 3,000 rows the four screens are 10 to 170 ms
  above the same screens without them: the Overview most (86 to 170 ms), where
  `HISTORY_MIGRATED_SQL` (the pace's `EXISTS`, run 9b) is the slowest read in two rounds (215 and
  241 ms); the others are within the spread of the load.
- **The gates are still not all met on this machine.** Rules (750 ms p95) is met in all rounds,
  Plan (500) in one round of three, the Overview (500) in none (657 to 868 ms p95; without the
  old-tool rows 612) and Alerts (750) in none (778 to 1,065; 816 without the rows). The Overview and
  Alerts are slow without the 3,000 rows as well, at load 6 to 8 here (run 9a: Overview 490 to 559),
  so it is the load of this machine and the ordinary cost of the screens, not the registry read. The slowest read in each round is
  `LOUDEST_SQL`, `HISTORY_MIGRATED_SQL`, `RULE_GROUPS_SQL` or `ALERTS_SQL`, not the registry.

## Run 11: the assistant's weekly review read (thin MVP, Task 8), 2026-12-05

`scripts/benchmark_reads.py --verdicts`. `get_rule_definition` now reads `VERDICTS_SQL`
(`WeeklyReader.verdicts`, V2-9) once for the open team's newest week. It is not a route, so the
script times the read itself: the heavy team's rule of 5,000 alerts (the one of run 8, added to its
newest week and deleted again by its rule uid; `run_icecream_alerts` is back to 1,957,500 rows),
one call at a time, 50 calls after a warm-up, three runs. `team_progress` adds no statement: it is
the Overview's reads (`load_team_rules`, the team's folders) and `migrated_weeks` bounded to
`PACE_WEEKS`, as run 9b measured.

**Budget (V2-9's, not NF-1's, which names screens): p95 under 50 ms. Met.** Load average 7.6, 7.1
and 6.9 at the start of the runs (the machine runs other work).

| `VERDICTS_SQL`, 5,000 alerts of one rule | p50 ms | p95 ms | max ms |
|---|---:|---:|---:|
| 3 runs | 6.9 to 14.1 | 10.4 to 18.1 | 11.4 to 20.9 |

- **Plan.** `test_verdicts_seeks_run_id` (`tests/integration/test_query_plans.py`) pins an Index Seek
  of `ix_run_icecream_alerts_rule` on `run_id` and `rule_uid`, with no other read of the table and no
  key lookup (the index includes `problem_mask` and `checked`), for a rule of 20 alerts and for one
  with a large share of the week.
- **Cost at full size.** Independent of the week's size: one rule's alerts in one week, grouped to at
  most 128 rows (64 masks x checked), one read per `get_rule_definition` call that has a team.

## Run 12: the whole branch, in a window with no other test runs (thin MVP, final), 2026-12-05

Commit `527e7cc`. The heavy team alone, one request at a time (`--heavy-share 1 --concurrency 1
--requests 80`), 20 of each screen. Another session held its tests for the window, and the media
indexer was stopped. Load average was 4.4 at the start and 6.5 to 8.2 during the runs (the
benchmark, the SQL Server VM and a browser).

| Run | Overview p95 (500) | Plan p95 (500) | Alerts p95 (750) | Rules p95 (750) | Rule page p95 (750) | Search p95 (750) |
|---|---:|---:|---:|---:|---:|---:|
| 12a screens, first run (cold) | 1,675 | 978 | 1,296 | 768 | | |
| 12b + 3,000 old-tool migrations (warm) | 769 | 648 | 834 | 571 | | |
| 12c `--outside` | 1,045 | 915 | 963 | 739 | | |
| 12d `--rule-page` | | | | | 448 | |
| 12e `--search` | | | | | | 55 |

- Met: Rules (12b, 12c), the rule page and the search.
- Missed: Overview, Action plan and Alerts. The slowest statements are `LOUDEST_SQL`,
  `ALERTS_SQL` and `RULE_GROUPS_SQL` (340 to 1,095 ms p95). This branch did not change them.
- The statements this branch added or changed are not what is left: `RULE_LABELS_SQL`,
  `migrations_for`, `originals_of_team`, the pace, `FLAPPING_SQL`, `VERDICTS_SQL` and the
  search's reads stay within 30 to 450 ms p95 here.
- No quiet run was possible on this machine. NF-1 for Overview, Plan and Alerts still needs a run
  on a SQL Server host like production's (Open question 5).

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
`run_icecream_alerts`, or a seek of it with no seek predicate on `run_id`, fails the case. Three
controls prove the check can see: a statement on `application` must fail it, a seek on another
column than `run_id` must fail it (no index of the table starts with another column, so a
temporary table with one on `application` stands in), and the primary key's seek must pass.

**Every statement seeks on `run_id`**, both on an empty `alerts_bi_test` (19 tests in 7 s) and on
the full-size data above (19 tests in 37 s): `ix_run_icecream_alerts_rule` for the groups, the
applications, the letters, the To fix count and History, `pk_run_icecream_alerts` for the loudest
alert and the page's rows. No index is needed, and no case is marked `xfail`. The 17 cases and the
controls pass again with the hash joins of `LOUDEST_SQL` and of the title search, which still seek on
`run_id`; `WEEK_ALERTS_SQL` (the Alerts page's `week_alerts`, a count of the week's shown alerts
under the application filter) is the 18th case, and with the third control there are 21 tests. It
takes 34 ms (median of 7, 32 to 102) on the heavy team's newest week with all 2,500 rules visible,
and 26 ms with an application.

A plan check does not see a slow statement that seeks: `LOUDEST_SQL` and `ALERTS_SQL`'s title search
passed it.

## Open questions

1. **The heavy team under load (decision).** Alone it meets NF-1 on all four routes (run 3), and the
   app answers 1.4 of its requests a second (run 4), so 8 in flight at 20% of the load wait
   5.8 s. Whether NF-1 means that load, what share of the requests a 50,000-alert team can be, and
   whether a second worker or a cut of the Python part (no profile yet) is the answer, are for
   Yarin and Segev; the benchmark's flags make each case one command.
2. **An index on `run_icecream_alerts`:** none needed by these reads. Nothing is proposed to admin.
3. **The plan-check workflow** (`.github/workflows/plan-check.yml`) is written and was never run:
   nothing is pushed. It needs Yarin's approval, a secret `ADMIN_REPO_TOKEN` that can read
   alerts-bi-admin, and the `ref` of admin's branch with migrations 024 to 027 until they merge.
4. **How much of the load is the heavy team's.** NF-1 says "a week of 50,000 alerts", not how many
   requests are for such a team. Run 1 gives it 20%, so the p95 is its p95; run 2 gives it 1%. The
   spec could say which one it means.
5. **NF-1 on a production-like host (decision).** Run 12 misses Overview, Plan and Alerts on a
   laptop whose SQL Server runs in a VM, with load 6 to 8. The statements that set the time
   (`LOUDEST_SQL`, `ALERTS_SQL`, `RULE_GROUPS_SQL`) are not this branch's. Measure on a server like
   production's before deciding on any change.
