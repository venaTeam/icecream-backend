# Icecream backend: the weekly screens, their speed and their agreement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build ICE-14 and the backend half of ICE-16.
- ICE-14: published weeks and filters, Overview, Action plan, lanes in SQL equal to `states.py`, Alerts, the alert page and History.
- ICE-16, backend half: the read speed at full size, a query-plan check, and the proof that every screen gives the same counts.

**Architecture:**
- Every route builds one `TeamRules` (rules plan, Task 7) for today's states, and reads the chosen week from `icecream_alerts`.
- **Overview, Action plan and the tab numbers** read `RuleGroup`s (one row per rule, schema, mask and checked), never single alerts (NF-3), and assign lanes in Python with `states.py`.
- **Alerts** must filter, count and page in SQL, so it computes the lane in SQL: the rules whose facts are not the default go in one JSON parameter read with `OPENJSON`, and a `CASE` over `problem_mask & ~fixed_mask` gives the lane. One test proves that this SQL and `states.py` agree on every combination.
- SQL lives in `icecream/weekly.py` only. Routes stay thin.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy Core, pymssql, SQL Server 2022, pytest, respx.

**Spec:** alerts-bi-design branch `backup/icecream-spec`:
- `docs/icecream-spec.md`: OV-1 to OV-6, AP-1 to AP-5, AL-1 to AL-4, PG-1 to PG-4, HI-1 to HI-3, WK-1, WK-3, WK-4, WK-5, WK-10, WK-11, FR-5, GR-2, RS-1, RS-4, RS-6, NF-1, NF-3.
- `docs/icecream-technical-plan.md`: "Backend API", "Where states are computed, and the rule cache".
- `docs/icecream-jira-tasks.md`: ICE-14 and ICE-16.
- The mock `app.js`: `overviewPage`, `planPage`, `alertsPage`, `alertPage` `:967`, `historyPage`, `groupLetters` `:415`, `fieldState` `:514`.

**Depends on:**
- Rules plan `2026-12-02-icecream-backend-rules-teams.md`: Tasks 2 (`states.py`), 3 (`field_state`), 4 (`RuleCache`), 5 (`live_migrations`), 7 (`WeeklyReader`, `TeamRules`, `FolderAccess`).
- Admin-data plan, Task 7 (the two views). Admin's `portal_reviews` view (migration 020) for the phase.
- Local stack plan, Task 2 (the mock's teams in SQL), for the "equals the mock" tests.

## Global Constraints

- Repository `icecream-backend`, local branch `main`; the admin worktree only where a task names it. **Push nothing to any origin** until Yarin approves after the MVP (through ICE-18).
- Read only published, not withdrawn weeks, through the views `icecream_weeks` and `icecream_alerts`. Never write a weekly table. The backend holds no migration.
- Real SQL Server in integration tests (`@pytest.mark.integration`); never SQLite. CI runs `-m "not integration"`.
- States, lanes, categories, To do and letters come from `icecream/states.py`. The only exception is the SQL `CASE` of Task 5, which is pinned to it by a test.
- Parameters are always bound: lists go as one JSON string through `OPENJSON`, and search text has `%`, `_` and `[` escaped with `ESCAPE '\'`.
- A folder without View: its rows, details and actions are left out on the server, before search and paging. Totals keep them, and the answer says so (GR-2).
- Never log alert messages, labels or values (NF-5). Log the team id, the week key and counts.
- Week addresses use the key `YYYY-MM-DD` = `window_end` UTC date (rules plan, Task 7).
- Commands: `poetry run ruff check .`, `poetry run mypy icecream`, `poetry run pytest -q -m "not integration"`, `poetry run pytest -q -m integration -rs`. Regenerate `contract/openapi.json` after a model change.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` only.

## Review Focus

1. **Search text with `%`, `_`, `[` or a quote** ("50%_disk", "o'brien"). It matches literally and never widens the result or fails (AL-2). Task 6: `test_search_wildcards_literal`.
2. **An alert of a rule deleted in Grafana, searched by the rule's title or filtered by its rule.** It is not found by the title, and the rule is not in the Rule filter. Its row has no rule and no letter, but the alert stays in the counts as Rule deleted (WK-10, AL-4). Task 6: `test_deleted_rule_hidden_from_rule_filter_and_search`.
3. **Paging through alerts that tie on cycles and events.** Every alert appears exactly once across the pages (AL-1). Task 6: `test_paging_ties_stable`.
4. **A week chosen while a rule was migrated since.** The week's alerts and counts are unchanged, but their lane is today's: the rule's alerts move to Already migrated (RS-6, HI-2). Task 3: `test_old_week_today_state`; Task 2: `test_past_week_unchanged_by_later_migration`.
5. **The application filter.** Overview, Action plan and Alerts must count the same filtered alerts. **Show alerts** on a problem must give the Overview's number on Alerts (OV-4, AP-5). Task 9: `test_counts_agree_across_screens` with and without `app`.

---

### Task 1: The stage 3 contract models and the tab numbers route

**Files:**
- Modify: `icecream/contract/models.py`, `icecream/routes/weekly.py` (add `GET /api/teams/{team_id}/tabs`), `tests/test_contract.py` (the route list gains it), `contract/openapi.json`

**Interfaces:**
- Produces:
  - **Shared:**
    - `WeekRef {key: date, window_start: datetime, window_end: datetime, latest: bool, applications: list[str]}`. `applications` is the week's distinct applications, sorted, for the filter;
    - `Phase`, a `Literal` of `no_data`, `phase_0`, `phase_1`, `phase_2`, `done` (admin's `phase_derived`);
    - `Totals {alerts: int, cycles: int | None, events: int}`. `cycles` is None when the week has no cycles (WK-3).
  - **`GET /weeks`:**
    - `HistoryRow {week: WeekRef, phase: Phase, v1_alerts: int, v1_cycles: int | None, v1_rules_fired: int, v2_alerts: int, v2_meeting: int, rules_migrated: int}`;
    - `Weeks {weeks: list[HistoryRow], phase: Phase}`.
  - **Overview:**
    - `Box {key: State | Literal["deleted"], alerts: int, rules_now: int}`;
    - `Panel {schema, rules: int, totals: Totals, meeting: int | None, boxes: list[Box]}`;
    - `ProblemRow {problem: Problem, alerts: int, rules: int}`;
    - `Loudest {alert_id, application, component, events}`;
    - `Side {phase: Phase, v1_left: int, migrated_all_time: int, v1_operators: list[str], v2_operators: list[str], loudest: Loudest | None}`;
    - `Overview {week: WeekRef, alerts: int, panels: list[Panel], problems: list[ProblemRow], side: Side, has_rules: bool}`.
  - **Action plan:**
    - `PlanRow {rule: RuleRow, todo: Todo, cycles: int | None, events: int}`;
    - `LaneColumn {lane: State, total: int, rules: list[PlanRow]}`;
    - `Plan {week: WeekRef, alerts: int, start: list[PlanRow], lanes: list[LaneColumn], v2: list[PlanRow], v2_alerts: int, v2_meeting: int}`.
  - **Alerts:**
    - `AlertRow {alert_id, message, application, component, schema, lane: State | None, category: Category | None, problems: list[Problem], checked: bool, cycles: int | None, events: int, rule: RuleRef | None, no_rule: bool, rule_migrated: bool, rule_deleted: bool, letter: str | None, migratable: bool}`;
    - `AlertsPage {week: WeekRef, rows: list[AlertRow], page: int, visible: int, found: Totals, omitted_folders: int, rules: list[RuleRef], letters_total: int}`.
  - **The alert page:**
    - `FieldValue {name, value: str | None}`;
    - `AlertPage {week: WeekRef, alert: AlertRow, active_seconds: int | None, first_seen: datetime, last_seen: datetime, node_name: str | None, severity: str | None, key: str, rule: RuleRow | None, siblings: list[AlertRef], fields: list[FieldValue], what_to_fix: list[Problem]}`, with `AlertRef {alert_id, message}`.
  - **Tabs:** `TabCounts {to_fix: int, rules: int}`.
- **Routes and parameters:**
  - `/weeks` takes no parameter;
  - `overview` and `plan` take `week: date | None`, `app: str | None`;
  - `alerts` takes `week`, `app`, `fix: bool = True`, `schema: Literal["v1","v2"] | None`, `bucket: State | Category | Literal["deleted"] | None`, `problem: Problem | None`, `rule: str | None`, `q: str | None` (at most 200 characters), `page: int >= 1`;
  - `alerts/{alert_id}` takes `week`; `alert_id` is 64 hex characters, else 404;
  - `tabs` takes `week`.

- [ ] **Step 1: Write the failing test.** `test_stage3_models`: each schema and each route parameter above exists, and `/api/teams/{team_id}/tabs` is in the route list.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement** the models and the parameter declarations; regenerate the contract.
- [ ] **Step 4: Run all the checks.** Expected: PASS.
- [ ] **Step 5: Commit.** `Complete the stage 3 contract models`.

### Task 2: Weeks and History

**Files:**
- Modify: `icecream/weekly.py` (`history`), `icecream/routes/weekly.py` (`GET /api/teams/{team_id}/weeks`)
- Test: `tests/integration/test_history.py`

**Interfaces:**
- Produces `WeeklyReader.history(team_id) -> list[HistoryRow]`, newest first. Its values:
  - `phase` from `portal_reviews.phase_derived` of the week's `run_id`;
  - `v1_alerts`, `v1_cycles` and `v1_rules_fired`: the week's v1 alerts, their cycles (NULL when any is NULL), and their distinct `rule_uid`s;
  - `v2_alerts` and `v2_meeting`: the v2 alerts, and those whose `v2_category` is `meets_standard`;
  - `rules_migrated`: the `rule_migrations` rows with `original_uid` set and `created_via` in `clone` or `clone-and-delete`, whose `migrated_at` falls in `[window_start, window_end)` (UTC). The row counts when its `team_id` is this team, or when its `team_id` is NULL and its original fired for the team in any published week (HI-2). Old-tool `seed` rows are not counted (see the index).
- `Weeks.phase` is the newest week's phase, or `no_data`.
- The History columns follow the mock: **Appchi alerts** and **Appchi alert cycles** are the v1 numbers (see the index: the spec's wording differs).

- [ ] **Step 1: Write the failing tests** (real SQL; runs made with admin's `persist_run` and published as the loader of the local-stack plan does).
  - `test_five_weeks_newest_first`.
  - `test_withdrawn_week_absent`.
  - `test_week_without_cycles`: `v1_cycles` is None.
  - `test_rules_migrated_in_utc_week`: a migration at `2026-11-15T23:30:00-02:00` counts in the week holding `2026-11-16T01:30Z`.
  - `test_past_week_unchanged_by_later_migration`: migrating a rule today changes no older row.
  - `test_no_week`: empty list and phase `no_data`.
  - `test_checkout_history_equals_mock`: for the local stack's sample, every column but Rules migrated equals the mock's Checkout rows (the sample's registry rows decide Rules migrated).
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** with one grouped query per team, not one per week.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.** `Serve the published weeks with their History numbers`.

### Task 3: Overview

**Files:**
- Create: `icecream/overview.py`, `tests/test_overview.py`
- Modify: `icecream/weekly.py` (`rule_groups` gains `app`; add `applications(run_id) -> list[str]` for `WeekRef`, and `loudest(run_id, app) -> Loudest | None`), `icecream/routes/weekly.py`
- Test: `tests/integration/test_overview_route.py`

**Interfaces:**
- Consumes: `TeamRules`, `RuleGroup`, `states.py`.
- Produces:
  - `build_overview(team: TeamRecord, rules: TeamRules, week: Week, groups: Sequence[RuleGroup], phase: Phase, loudest: Loudest | None, latest: bool) -> Overview`, pure. Its values:
    - `alerts`: the distinct alerts of the week (OV-1);
    - **v1 boxes:** each v1 group goes to `alert_lane(...)`, with Already migrated and Rule deleted as their own boxes (WK-10);
    - **v2 boxes:** each v2 group goes to `v2_category`;
    - **`rules_now`** per box: how many of the team's rules are in that state today;
    - `meeting`: the v2 alerts that meet the standard;
    - a panel without alerts is absent;
    - `problems` from `problems_this_week`, over groups whose rule is not deleted plus groups without a rule;
    - `side.v1_left`: the team's v1 rules today not migrated and not deleted;
    - `side.migrated_all_time`: the team's live Migrated originals;
    - `has_rules`: false when the team has no rule at all (OV-6).
  - `GET /api/teams/{team_id}/overview?week=&app=` → `Overview`. An unknown week answers 404 `week_not_found`. A week before any published week answers the empty form.

- [ ] **Step 1: Write the failing tests.**
  - Unit, with the mock's Checkout groups:
    - `alerts == 13`;
    - the v1 boxes and their alerts equal the mock's `overviewPage` (the numbers are copied from the mock's `overviewPage` output for that team);
    - `meeting` equals the mock;
    - the problems are ordered as the mock's.
  - Unit:
    - `test_old_week_today_state`: a group of a rule migrated after that week lands in `migrated`;
    - `test_v2_deleted_rule_keeps_category` (WK-10);
    - `test_no_alerts_no_panels`.
  - Integration:
    - `test_app_filter_counts_only_that_app`;
    - `test_unknown_week_404`;
    - `test_overview_equals_mock` for Checkout Platform and Data Pipelines, from the local stack's sample.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run unit and integration.** Expected: PASS.
- [ ] **Step 5: Commit.** `Serve the Overview from rule groups`.

### Task 4: Action plan

**Files:**
- Create: `icecream/plan.py`, `tests/test_plan.py`
- Modify: `icecream/routes/weekly.py`
- Test: `tests/integration/test_plan_route.py`

**Interfaces:**
- Produces:
  - `build_plan(rules: TeamRules, week: Week, groups: Sequence[RuleGroup], latest: bool) -> Plan`, pure. Its values:
    - **Candidates:** every v1 rule with alerts in the filtered groups, not migrated and not deleted, once, in its review lane (the most urgent lane of its masks, `review_lane` of the OR of the open masks).
    - `start`: `start_here`.
    - `lanes`: four columns. Each has its `total` and its first 8 rules, by most alerts, then most cycles, then title (AP-2).
    - `todo`: `todo(mask, lane, verified=False)` until ICE-19.
    - `rule.elsewhere`: the rule's alerts in other lanes (AP-3).
    - `v2`: the v2 rules with alerts in Should be deleted, then those in Better message (AP-4).
    - `v2_alerts` and `v2_meeting` as the Overview.
  - `GET /api/teams/{team_id}/plan?week=&app=` → `Plan`.

- [ ] **Step 1: Write the failing tests.**
  - Unit, with the mock's Checkout groups: `start` lists the mock's five rules in order; each lane's `total` and first cards equal the mock's.
  - Unit `test_rule_once_in_most_urgent_lane`.
  - Unit `test_nine_cards_eight_shown_total_nine`.
  - Unit `test_elsewhere_excludes_own_lane`.
  - Unit `test_v2_delete_before_message`.
  - Unit `test_app_filter_no_alerts`: everything empty and `alerts == 0` (AP-5).
  - Integration `test_plan_route_equals_mock` and `test_lane_totals_equal_alerts`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.** `Serve the Action plan`.

### Task 5: Lanes in SQL, pinned to states.py

**Files:**
- Create: `icecream/lane_sql.py`, `tests/integration/test_lane_sql_agrees.py`

**Interfaces:**
- Produces:
  - `facts_json(rules: TeamRules) -> str`: a JSON array of `{uid, migrated, deleted, ready, fixed_mask}` for every rule of the week whose facts are not all default.
  - `BUCKET_SQL: str`, a SQL expression over `a.alert_schema`, `a.problem_mask`, `a.checked` and the `LEFT JOIN OPENJSON(:facts) WITH (...) f ON f.uid = a.rule_uid`. It yields the same strings as `alert_lane` for v1 (with `deleted` for Rule deleted) and `v2_category` for v2. The order of the `CASE` follows `alert_lane`: migrated, deleted, ready, then the lanes over `problem_mask & ~ISNULL(f.fixed_mask, 0)`.
  - `TO_FIX_SQL: str`, equal to `to_fix`.
- The two strings are constants in this one file; Task 6 uses them.

- [ ] **Step 1: Write the failing test.** `test_sql_equals_states_every_combination` (integration):
  - a temp table holds every combination of schema (2) × mask (64) × checked (2) × facts (none; migrated; deleted; ready; fixed_mask 1, 8, 33) × rule (with a uid; NULL);
  - `SELECT BUCKET_SQL, TO_FIX_SQL` over it equals `alert_lane` or `v2_category`, and `to_fix`, in Python, row for row.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run it.** Expected: PASS.
- [ ] **Step 5: Commit.** `Compute lanes in SQL and prove they equal states.py`.

### Task 6: Alerts

**Files:**
- Modify: `icecream/weekly.py` (`alerts_page`), `icecream/routes/weekly.py`
- Test: `tests/integration/test_alerts_route.py`

**Interfaces:**
- Consumes: Task 5, `TeamRules`, `FolderAccess`, `group_letters`.
- Produces: `WeeklyReader.alerts_page(run_id, filters: AlertFilters, facts: str, hidden_rules: str, title_uids: str, problem_bits: int) -> (rows, visible, found, letters_input)`.
  - `AlertFilters` is a frozen dataclass of the route's parameters.
  - **The route prepares, in Python:**
    - `hidden_rules`: the rules in folders without View;
    - `title_uids`: the rules whose shown title contains `q`, ignoring case. A shown title is the live one, or the registry's `original_title` for a Migrated original gone from Grafana; a Deleted rule has none (WK-10);
    - `problem_bits`: the problems whose tag text contains `q`.
  - **The SQL, one statement with CTEs:**
    - `filtered` holds the week's alerts within `app`, `schema`, `bucket` (over `BUCKET_SQL`), `problem` (over the open mask), `rule`, `fix` (over `TO_FIX_SQL`) and search. Search is `message`, `application` or `component` `LIKE`, or `rule_uid IN OPENJSON(:title_uids)`, or `problem_mask & :problem_bits <> 0`.
    - `found` is the totals of `filtered`, hidden rows included (GR-2).
    - `visible` is the rows of `filtered` whose rule is not hidden.
    - The page is `ORDER BY ISNULL(cycles, -1) DESC, events DESC, alert_id` with `OFFSET (page-1)*25 ROWS FETCH NEXT 25 ROWS ONLY` (AL-1).
  - **Letters** are computed from the whole week, not the filtered rows (AL-4): one grouped query gives, per rule that is not deleted, its alert count and loudest events. `group_letters` runs over the rules ordered by loudest events, then UID.
  - **Each row:**
    - `rule` is None and `no_rule` is True for an alert without `rule_uid` (WK-11);
    - a Deleted rule gives `rule` None and `rule_deleted` True;
    - `migratable` is v1, with a rule, not migrated and not deleted (AL-3).
  - **`rules`** (the Rule filter) lists the week's rules that are not deleted and not hidden, by title.
  - A `page` beyond the end answers an empty `rows` with the totals.

- [ ] **Step 1: Write the failing tests** (real SQL).
  - Each filter alone and all together, against counts computed in the test.
  - `test_opens_on_to_fix`: the mock's Checkout To fix count, 12.
  - `test_paging_ties_stable`: 60 alerts with equal cycles and events give 60 distinct ids over three pages.
  - `test_letters_same_on_every_page_and_filter`.
  - `test_search_wildcards_literal`.
  - `test_search_finds_rule_title_and_problem`: `"flapping"` finds the Flapping alerts.
  - `test_deleted_rule_hidden_from_rule_filter_and_search`.
  - `test_no_rule_row`.
  - `test_hidden_folder_rows_left_out_totals_kept`.
  - `test_50000_alerts_returns_25`: the local stack's `--big-week` data; 25 rows, and `visible` equals the count.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.** `Serve Alerts with filters, paging and letters in SQL`.

### Task 7: The alert page and the tab numbers

**Files:**
- Modify: `icecream/weekly.py` (`alert(run_id, alert_id)`, `to_fix_count(run_id, facts)`), `icecream/routes/weekly.py` (`GET /api/teams/{team_id}/alerts/{alert_id}`, `GET /api/teams/{team_id}/tabs`)
- Test: `tests/integration/test_alert_page.py`, `tests/integration/test_tabs.py`

**Interfaces:**
- Produces:
  - **`GET /api/teams/{team_id}/alerts/{alert_id}?week=` → `AlertPage`:**
    - `fields`: the mock's eight (`ALERT_FIELDS`), in order: `application`, `component`, `message` and `node_name` from the alert; `severity` from the live rule's label, else the alert's; `environment`, `impact` and `Runbook_url` from the live rule. A value not set is None. The badges are the frontend's, from `fieldState` (frontend weekly plan, Task 5).
    - `siblings`: the week's other alerts of the same rule, most events first. They are empty when the rule is Deleted (PG-2).
    - `key`: `key_field`.
  - **Refusals:**
    - another team's alert, or an unknown one: 404 `not_found`;
    - an alert in a folder without View: 403 `folder_access` "Some details require Grafana folder access.".
  - **`GET /api/teams/{team_id}/tabs?week=` → `TabCounts`:**
    - `to_fix`: the week's alerts with `TO_FIX_SQL`, every application;
    - `rules`: `RulesPage.rule_count`, from `TeamRules` without the per-folder rows.

- [ ] **Step 1: Write the failing tests.**
  - `test_v1_alert_page`.
  - `test_v2_alert_page`.
  - `test_no_rule_alert_page`: `rule` None, no siblings.
  - `test_deleted_rule_alert_page`.
  - `test_values_with_html_verbatim`.
  - `test_long_message`: 512 characters back whole.
  - `test_week_without_cycles`: `cycles` and `active_seconds` are None.
  - `test_other_team_alert_404`.
  - `test_tabs_equal_alerts_and_rules`: `to_fix` equals Alerts' `visible + hidden` with the defaults, and `rules` equals Rules' `rule_count`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.** `Serve the alert page and the tab numbers`.

### Task 8: Read speed at full size, and a plan check

**Files:**
- Create in icecream-backend:
  - `scripts/benchmark_reads.py`
  - `tests/integration/test_query_plans.py`
  - `docs/performance/icecream-reads.md` (the report, written from the run)
  - `.github/workflows/plan-check.yml`: a second workflow with a SQL Server 2022 service, running `pytest -m plan_check`. It needs Yarin's approval (see the index).
- Modify in the admin worktree: `scripts/benchmark_reads.py`. Its `payload()` also fills the icecream rows through `write_icecream_alerts`, so `--seed` makes 100 teams × 27 weeks with one 50,000-alert week.

**Interfaces:**
- **`poetry run python scripts/benchmark_reads.py --requests 400 --concurrency 8 --output out/icecream-reads.json`** runs on the data admin's `--seed` made in `alerts_bi_test`:
  1. it inserts a `teams` row for each seeded team without one;
  2. it serves the app in process, with `httpx.ASGITransport`, a signed-in session, and a respx Grafana that lists 5,000 rules;
  3. it times Overview, Action plan, Alerts and Rules for random teams and weeks, the heavy team included;
  4. it prints p50, p95 and max per route, and the environment (CPU, memory, SQL Server version, row counts).

  Pass: p95 ≤ 500 ms for Overview and Action plan, ≤ 750 ms for Alerts and Rules (NF-1).
- **`test_query_plans.py`** (marked `integration` and `plan_check`) takes the statements of Overview, Plan, Alerts and History for one team and week, with `SET SHOWPLAN_XML ON`. It fails when a plan holds a `Table Scan` or a `Clustered Index Scan` of `run_icecream_alerts` without a seek predicate on `run_id`.

- [ ] **Step 1: Write the failing plan check, and run it.** Expected: FAIL until the queries are seen to seek. If one scans, the index belongs to admin: write the needed index into the index file's open questions, and don't add it here.
- [ ] **Step 2: Implement both scripts and the workflow file.**
- [ ] **Step 3: Seed and run the benchmark.** Run admin's `--seed` (only `alerts_bi_test`; never alongside the test suite), then the benchmark. Expected: the targets met. If not, record the numbers and the slow statement in the report; do not tune by guessing.
- [ ] **Step 4: Write the report.** Expected: environment, row counts, p50, p95 and max per route.
- [ ] **Step 5: Commit** in each repository. `Measure the weekly reads at full size and check their plans`.

### Task 9: Every screen gives the same counts

**Files:**
- Create: `tests/integration/test_counts_agree.py`

- [ ] **Step 1: Write the failing test.** `test_counts_agree_across_screens`, for every sample team, for the latest and an older week, and with and without `app`:
  - each Overview box's alerts equals Alerts' `found.alerts` with `bucket=<box>&fix=false`;
  - each problem row equals Alerts with `problem=<p>&fix=false` (OV-4);
  - each Action plan lane's `total` rules equal the distinct rules of Alerts with that `bucket`;
  - the Rules `counts` per state equal the Overview's `rules_now`;
  - `tabs.to_fix` equals Alerts' defaults;
  - the Overview's `alerts` equals Alerts with `fix=false`.
- [ ] **Step 2: Run it.** Expected: FAIL where Tasks 3 to 7 disagree. Fix the code, not the test.
- [ ] **Step 3: Run the whole integration suite.** Expected: PASS.
- [ ] **Step 4: Commit.** `Prove every screen gives the same counts`.

## Requirement coverage

WK-1 (Tasks 2, 3). WK-3, WK-4 (Tasks 2, 6, 7). WK-5, OV-4 (Task 3). WK-10 (Tasks 3, 6, 7). WK-11 (Task 6). OV-1, OV-2, OV-5, OV-6 (Task 3). AP-1 to AP-5 (Task 4). RS-1, RS-4, RS-6 (Tasks 3, 5). AL-1 to AL-4, FR-5, GR-2 (Tasks 6, 7). PG-1 to PG-4 (Task 7). HI-1, HI-2 (Task 2). NF-1, NF-3 (Task 8). The ICE-16 agreement (Task 9). OV-3, HI-3 and the browser half are frontend.

## Not in this plan

- **"N verified fixed"** under Problems this week, the green To do and every Check fixed result: ICE-19 and ICE-20. `todo` gets `verified=False`.
- **Problems fixed by a saved edit (WK-8, ED-5):** ICE-19. `fixed_mask` stays 0.
- **The browser half of ICE-16:** `2026-12-02-icecream-frontend-weekly.md`, Task 7.
- **A new index on `run_icecream_alerts`:** admin's, only if Task 8 shows a scan.
