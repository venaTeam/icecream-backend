# Icecream backend: live rules, states, Teams, Rules and the rule page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build ICE-7, ICE-8 and what is left of ICE-9.
- ICE-7: the V2 standard and the v1/v2 decision, the rule and folder cache, the live Migrated answer, and every lane, state and category computed once in `icecream/states.py`.
- ICE-8: teams read and written in SQL, the Rules screen and the rule page.
- ICE-9: a one-time import of the old tool's `migrations.db`, and a one-time search for copies made before the registry. Detail 100 (a write switch in the old tool) is dropped by the plan-changes doc.

**Architecture:**
- `states.py` is pure: small frozen dataclasses in, contract literals out. Every screen of every later plan calls it; nothing else decides a lane, state or category.
- `RuleCache` holds one Grafana rule list for everybody (30 s) and the folder list (10 min). One request at a time refreshes; the others keep reading the previous list. A failed refresh keeps the last list and marks it stale (LM-3).
- `live_migrations()` joins registry rows with the cache's rule UIDs. That is the only place "migrated" is decided (LM-1).
- `TeamRules` (in `icecream/rules.py`) puts these together for one team and one latest published week. The Rules route, the rule page, and all of plan 4 read states from it, so a rule has one state on every screen (RS-6).
- Handlers stay `async`; SQL runs through `run_in_threadpool`, as the contract plan set.

**Tech Stack:** Python 3.12, FastAPI, Pydantic 2, httpx, respx, SQLAlchemy Core with pymssql, pytest, Poetry 2.3.1 (`~/.venvs/poetry231/bin/poetry`), SQL Server `alerts_bi_test` migrated to 026 by admin.

**Spec:** alerts-bi-design branch `backup/icecream-spec` (`git show backup/icecream-spec:<path>`):
- `docs/icecream-spec.md`: ST-1, ST-2, RS-1 to RS-6, LM-1 to LM-3, TM-1 to TM-5, RU-1 to RU-4, RU-7, RP-1 to RP-4, WK-7, WK-10, WK-11, GR-2, MG-6, NF-2.
- `docs/icecream-technical-plan.md`: "Backend API", "Where states are computed, and the rule cache", "Imports".
- `docs/icecream-jira-tasks.md`: ICE-7, ICE-8, ICE-9, and "Answers of 2026-12-02".
- The mock: `docs/mockups/icecream/app.js` (`reviewLane` `:450`, `ruleState` `:463`, `v2Cat` `:482`, `toFix` `:408`, `groupLetters` `:415`, `rulesPage` `:880`, `rulePage` `:910`, `submitTeam` `:1457`).
- Amended by `docs/superpowers/specs/2026-12-02-icecream-plan-changes.md` (branch `feat/icecream-assistant-design`).

**Depends on:**
- `2026-12-02-icecream-backend-contract-signin.md`, all six tasks (contract stubs, SQL sessions, `RegistryStore`, Grafana client with token only, `check_folder_permission`).
- `2026-12-02-icecream-admin-data.md`: Tasks 2, 3 (teams tables), 7 (`icecream_alerts`, `icecream_weeks`) and 10 (`rule_migrations`).

## Global Constraints

- Repository `icecream-backend`, local branch `main`. **Push nothing to any origin**, and create no remote, until Yarin approves after the MVP (through ICE-18) is proven working.
- The backend holds no migration. Admin owns the only chain. Never edit an applied migration, prompt text or the oracle.
- SQL Server only, through `WebDatabasePool`. Integration tests run on real SQL Server and are marked `@pytest.mark.integration`; CI runs `-m "not integration"`. Grafana is faked over HTTP with respx in unit tests.
- States are computed only in `icecream/states.py`. No route, SQL string or frontend recomputes a lane.
- Error body `{error, message, fields?}` on every answer (contract plan Task 2).
- Never log, return or store a password, token, cookie value, Grafana response body, rule labels, annotations or alert message (NF-5, NF-6). Log UIDs and counts.
- All migrated rules query Prometheus; nothing here reads a query.
- Every screen text is the spec's or the mock's; the mock wins where they differ. Texts neither gives are listed under "Texts to approve".
- Generic examples only (Kafka, PostgreSQL, Redis…) in tests and fixtures.
- Commands: `poetry run ruff check .`, `poetry run mypy icecream`, `poetry run pytest -q -m "not integration"`, `poetry run pytest -q -m integration -rs`.
- Each task that changes a model regenerates `contract/openapi.json` with `poetry run python -m icecream.contract > contract/openapi.json`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` only.

## Review Focus

1. **Grafana down at the first request after a restart.** There is no last list, so the answer is 502 `grafana_unavailable`, never an empty Rules page and never "not migrated" (LM-3). Task 4: `test_no_list_yet_is_502`.
2. **A copy deleted in Grafana while an older copy of the same original still exists.** The original stays Migrated, dated by the live copy's record, not by the newest record (LM-1). Task 5: `test_older_live_copy_keeps_migrated`.
3. **Two people save the same team, or two teams take names that differ only in case and spaces.** The second gets 409 and nothing is written (TM-2, TM-3). Task 6: `test_second_save_409` and `test_name_clash_ignores_case_and_spaces`.
4. **A rule that fired for the team and is gone from Grafana, when it was the original of a live copy.** It shows Migrated and keeps its rule; without a live copy it is Deleted, and its page answers "This rule was deleted." (RS-3, WK-10). Task 2: `test_deleted_original_with_copy_is_migrated`; Task 8: `test_deleted_rule_page`.
5. **A folder the person can't view.** Its rules leave the rows, while the state counts and the tab number keep them, and `omitted_folders` says so (GR-2). Task 7: `test_unviewable_folder_rows_omitted_counts_kept`.

---

### Task 1: The stage 2 contract models

**Files:**
- Modify: `icecream/contract/models.py`, `icecream/routes/teams.py` (remove `GET /api/team-names`), `tests/test_contract.py` (the route list loses `/api/team-names`), `contract/openapi.json`

**Interfaces:**
- Produces, beside the contract plan's models (unchanged names keep their fields):
  - `RuleRef {uid, title}`.
  - `StandardField` gains `min_length: int | None`, `default: str | None`, `exact: str | None`, `starts_with: str | None` (the mock's `valid` checks all four).
  - `RuleRow` gains `folder: FolderRef`, `copy_of: RuleRef | None`, `new: bool`, `elsewhere: dict[State, int]` (AP-3).
  - `FolderSection {folder: FolderRef | None, v1_left: int, migrated: int, v2: int, rules: list[RuleRow]}`. `folder` is None for **Not in your folders**.
  - `RulesPage` gains `rule_count: int` (the Rules tab number, copies not counted).
  - `Category`, a `Literal` of `meets_standard`, `better_message`, `should_delete`, `not_checked`.
  - `RuleAlert {alert_id: str (hex), message, application, component, lane: State | None, category: Category | None, cycles: int | None, events: int}`.
  - `NameValue {name, value}`.
  - `MigrationInfo {migrated: MigrationRef | None, original: RuleRef | None, new: bool}`.
  - `RulePage` becomes `{rule: RuleRow, labels: list[NameValue], alerts: list[RuleAlert], what_to_fix: list[Problem], migration: MigrationInfo, as_of: datetime, stale: bool}`.
- `/api/team-names` leaves the contract: OQ-16 says nothing is suggested.

- [ ] **Step 1: Write the failing test.** `test_stage2_models`: the OpenAPI schemas named above exist with exactly these properties; `/api/team-names` is absent.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement**, then regenerate `contract/openapi.json`.
- [ ] **Step 4: Run all the checks.** Expected: PASS.
- [ ] **Step 5: Commit.** `Complete the stage 2 contract models`.

### Task 2: Lanes, states and categories in one place

**Files:**
- Create: `icecream/states.py`, `tests/test_states.py`, `tests/fixtures/mock_checkout.py` (the mock's Checkout Platform alerts and rules from `app.js:260-310`, as `AlertFacts` and `RuleFacts`)

**Interfaces:**
- Produces (all pure, no I/O):
  - `class Bit(IntFlag)`: `HEARTBEAT = 1`, `GENERIC_MESSAGE = 2`, `CRITICAL_NO_RUNBOOK = 4`, `STUCK = 8`, `FLAPPING = 16`, `HIDDEN_IN_PANEL = 32` (admin-data Task 7).
  - `PROBLEM_OF: dict[Bit, Problem]`, `PROBLEM_ORDER` = Heartbeat, Hidden in panel, Stuck, Flapping, Generic message, Critical no runbook (the mock's `PROBLEM_FILTERS`).
  - `LANES = ("delete_first", "fix_noise_first", "review_first", "ready_to_migrate")`.
  - `STATE_ORDER`: the four lanes, `migrated`, `v2_delete`, `v2_better_message`, `v2_not_checked`, `v2` (mock `:44`).
  - `@dataclass(frozen=True) RuleFacts: schema: Literal["v1","v2"]; migrated: bool; deleted: bool; ready: bool = False; fixed_mask: int = 0`. `deleted` means not in Grafana; `ready` and `fixed_mask` stay False and 0 until ICE-19.
  - `@dataclass(frozen=True) AlertFacts: schema: Literal["v1","v2"]; mask: int; checked: bool`.
  - `review_lane(mask: int) -> State`: the first of Delete (Heartbeat or Hidden in panel), Fix the noise (Stuck or Flapping), Review (Generic message or Critical no runbook), else Ready (RS-1).
  - `alert_lane(alert: AlertFacts, rule: RuleFacts | None) -> State`: v1 only. `migrated` when the rule is migrated, `deleted` when deleted, else `review_lane(mask & ~fixed_mask)`, moved to `ready_to_migrate` when `rule.ready`. A v2 alert raises `ValueError`.
  - `v2_category(mask: int, checked: bool) -> Category`: Should be deleted (Heartbeat or Hidden in panel), Better message (Generic message), Not checked (`not checked`), else Meets the standard. Critical no runbook, Stuck and Flapping change nothing (RS-4, WK-7).
  - `rule_state(rule: RuleFacts, alerts: Iterable[AlertFacts]) -> State`:
    - v1: `migrated`, then `deleted`, then the most urgent lane of its alerts, else `ready_to_migrate` (RS-2, RS-3; OQ-4);
    - v2: `deleted`, then the worst of `v2_delete`, `v2_better_message`, `v2_not_checked`, else `v2`.
  - `to_fix(alert: AlertFacts, rule: RuleFacts | None) -> bool`: the rule is not deleted, and either an open Heartbeat, Hidden in panel, Generic message or Critical no runbook bit (Stuck and Flapping don't count), or a v1 alert of a rule not migrated (FR-5, mock `toFix`).
  - `shown_rule(rule: RuleFacts | None) -> bool`: False when deleted and not migrated (WK-10).
  - `@dataclass(frozen=True) PlanCandidate: uid: str; title: str; review_state: State; alerts: int; cycles: int`.
  - `start_here(rules: Sequence[PlanCandidate]) -> list[PlanCandidate]`: lanes in order, at most 2 a lane, 5 in all; inside a lane most alerts, then most cycles, then title, then UID (AP-1).
  - `Todo`, a `Literal` of `delete_rule`, `fix_noise`, `fix_message`, `add_runbook`, `fix_message_add_runbook`, `migrate`, `verified`.
  - `todo(mask: int, lane: State, verified: bool) -> Todo` (mock `todo` `:607`; `verified` wins).
  - `@dataclass(frozen=True) MaskGroup: rule_uid: str | None; mask: int; alerts: int; fixed_mask: int = 0`.
  - `@dataclass(frozen=True) ProblemCount: problem: Problem; alerts: int; rules: int`.
  - `problems_this_week(groups: Iterable[MaskGroup]) -> list[ProblemCount]`: open bits only; no zero rows; most alerts first, ties in `PROBLEM_ORDER` (OV-4).
  - `group_letters(counts: Mapping[str, int]) -> dict[str, str]`: a letter for each rule with more than one alert, in the mapping's order (the caller orders by each rule's loudest alert). Letters `A`…`Z`, then `AA`, `AB`… as the mock's `groupLetter` (AL-4).
  - `elsewhere(own: State, lanes: Iterable[State]) -> dict[State, int]`: counts of the rule's alert lanes other than its own, without `v2` (AP-3).

- [ ] **Step 1: Write the failing tests.**
  - `test_review_lane_every_mask`: all 64 masks against a table written out by hand for the six single bits and these pairs: Heartbeat+Stuck → `delete_first`, Stuck+Generic message → `fix_noise_first`, Generic message+Critical no runbook → `review_first`, 0 → `ready_to_migrate`.
  - `test_rule_takes_most_urgent`: one Review alert and nine Ready alerts give `review_first` (RS-2).
  - `test_quiet_v1_rule_is_ready`: no alerts, not migrated, not deleted → `ready_to_migrate` (OQ-4).
  - `test_deleted_original_with_copy_is_migrated`: `RuleFacts("v1", migrated=True, deleted=True)` → `migrated`, and `shown_rule` is True.
  - `test_v2_unchecked_stuck_not_meeting`: mask Stuck, `checked=False` → `not_checked`; Critical no runbook alone with `checked=True` → `meets_standard` (OQ-14).
  - `test_mock_checkout_states`: with the fixture, the states equal the mock's: `disk` `delete_first`, `restarts` `fix_noise_first`, `lat` and `queue` `review_first`, `nodemem` `ready_to_migrate`, `err` `migrated`, `cpu` `v2` (its Flapping alert was checked), `q1` `ready_to_migrate` (no alerts). Copy every rule of the fixture into the table.
  - `test_to_fix_matches_mock`: the fixture's To fix count is 12 (Checkout's 13 alerts minus the migrated rule's one alert).
  - `test_start_here_limits`: seven Delete and three Review candidates give 2 Delete, 2 Review, and nothing more from empty lanes; ties order by title.
  - `test_group_letters_order_and_wrap`: 28 rules with two alerts each give `A` first and `AB` for the 28th.
  - `test_problems_this_week_order`.
- [ ] **Step 2: Run them.** `poetry run pytest tests/test_states.py -q`. Expected: FAIL (import error).
- [ ] **Step 3: Implement** `icecream/states.py`.
- [ ] **Step 4: Run them, ruff and mypy.** Expected: PASS.
- [ ] **Step 5: Commit.** `Compute lanes, states and categories in one pure module`.

### Task 3: The V2 standard, v1 or v2, and field values refused in the backend

**Files:**
- Modify: `icecream/standard.py`, `icecream/routes/standard.py` (serve `GET /api/standard`; the old `/api/standard/schema` stays hidden for `/legacy`)
- Create: `contract/field-cases.json`, `tests/test_standard_fields.py`

**Interfaces:**
- Produces:
  - `sends_to_v2(labels: Mapping[str, str]) -> bool`: a label whose key starts with `Appchi - ` and whose trimmed value is `true`, case-insensitive (ST-1). Leave `# shortcut: routing read from the operator label, ICE-2 must confirm how live Grafana shows V2 routing` on it.
  - `standard_fields(schema: StandardSchema) -> list[StandardField]` (the contract model; `kind` from `location`, `allowed`, `min_length`, `max_length`, `default`, `description`).
  - `field_state(field: StandardField, value: str | None) -> FieldState(kind, reason)`, a port of the mock's `fieldState` and `invalidReason` (`app.js:497-520`). `kind` is `carried`, `default`, `needs`, `empty` or `optional`; `reason` is `“<v>” is not an allowed value`, `Shorter than N characters`, `Longer than N characters` or `Value does not meet the standard`.
  - `invalid_values(schema: StandardSchema, values: Mapping[str, str]) -> dict[str, str]`: field name → `reason`, for each non-empty value that `field_state` calls `needs`.
  - `StandardSchemaCache` keeps the schema 10 minutes (`ttl_seconds=600`, `clock` injected), and keeps the old copy when a refresh fails.
  - `GET /api/standard` answers `list[StandardField]`, every field of the schema in its order.
- `contract/field-cases.json`: a list of `{field, value, kind, reason}` cases. The frontend runs the same file (plan `2026-12-02-icecream-frontend-weekly.md`, Task 5), so both sides agree (ICE-7 "the backend's answer equals the frontend's").

- [ ] **Step 1: Write the failing tests.**
  - `test_sends_to_v2`: `{"Appchi - checkout": "true"}` → True; `"TRUE "` → True; `"false"` → False; `{"site": "x"}` → False; a rule without `site` but with the label → True (the handoff's open item 4).
  - `test_field_cases`: every case of `field-cases.json` against the seeded schema fixture; `field_state` gives its `kind` and `reason`. Include: `severity` `"warn"` → `“warn” is not an allowed value`; `application` `"a"` → `Shorter than 2 characters`; a 201-character `component` → `Longer than 200 characters`; `message` `"{{ $labels.instance }} is down"` → null; a value with quotes and `<b>` → null.
  - `test_schema_refreshes_after_10_minutes` and `test_schema_kept_when_refresh_fails`.
  - `test_get_standard_route`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all the checks.** Expected: PASS.
- [ ] **Step 5: Commit.** `Serve the V2 standard, decide v2 by routing, refuse wrong values`.

### Task 4: The rule and folder cache

**Files:**
- Modify: `icecream/grafana/client.py` (add `list_folders()`), `icecream/deps.py` (`Services.rule_cache`), `icecream/main.py` (build it once)
- Create: `icecream/grafana/rule_cache.py`, `tests/test_rule_cache.py`

**Interfaces:**
- Consumes: `GrafanaClient.list_rules()` (raises on every failure, contract plan Task 6), `sends_to_v2`.
- Produces:
  - `GrafanaClient.list_folders() -> list[dict[str, Any]]`: `GET /api/folders?limit=1000&page=N` until a short page.
  - `@dataclass(frozen=True) LiveRule: uid; title; folder_uid; labels: Mapping[str, str]; annotations: Mapping[str, str]; updated: str; schema: Literal["v1","v2"]`.
  - `@dataclass(frozen=True) Snapshot: rules: Mapping[str, LiveRule]; folders: Mapping[str, str] (uid → title); as_of: datetime; stale: bool`.
  - `class RuleCache(admin: GrafanaClient, *, clock: Callable[[], float], rules_ttl: float = 30, folders_ttl: float = 600)`:
    - `async snapshot() -> Snapshot`. A fresh list is returned as is. An expired list starts one refresh under an `asyncio.Lock`; while it runs, other callers get the previous snapshot. With no list at all, callers wait for the refresh. A failed refresh keeps the last snapshot with `stale=True` and its old `as_of`. With no list and a failure it raises `GrafanaUnavailable`, which answers 502 `{"error": "grafana_unavailable", "message": "Grafana can't be reached. Try again."}`.
    - `put(rule: Mapping[str, Any]) -> None` and `drop(uid: str) -> None` change the current snapshot at once (NF-2: a change made in icecream shows at once).

- [ ] **Step 1: Write the failing tests** (respx, with a movable clock).
  - `test_fresh_within_30s`: two calls make one Grafana request.
  - `test_refresh_after_30s`: a rule deleted in Grafana is gone after the clock moves 31 s (NF-2).
  - `test_one_refresh_at_a_time`: ten concurrent callers on an expired list make one request; nine get the previous snapshot.
  - `test_failure_keeps_last_list`: the refresh answers 500; the snapshot has the old rules, `stale=True`, the old `as_of` (LM-3).
  - `test_no_list_yet_is_502`.
  - `test_put_and_drop_show_at_once`.
  - `test_folders_kept_10_minutes`.
  - `test_v2_by_routing`: a rule with the operator label and no `site` has schema `v2`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all the checks.** Expected: PASS.
- [ ] **Step 5: Commit.** `Keep the rule and folder lists in one cache`.

### Task 5: Live Migrated

**Files:**
- Modify: `icecream/registry/store.py` (`RegistryStore` and `SqlRegistry` gain `migrations_for`), `tests/fakes.py` (`MemoryRegistry`), `tests/contracts/registry_contract.py`
- Create: `icecream/registry/live.py`, `tests/test_live_migrations.py`, `tests/integration/test_live_migrations_sql.py`

**Interfaces:**
- Produces:
  - `RegistryStore.migrations_for(uids: Collection[str]) -> list[MigrationRow]`: rows whose `original_uid` or `created_uid` is in `uids`. SQL passes the UIDs as one JSON parameter through `OPENJSON`, never as an `IN` list (the 2,100-parameter limit). It raises `RegistryUnavailable` on failure.
  - `@dataclass(frozen=True) LiveMigrations: migrated: Mapping[str, MigrationRow]; copy_of: Mapping[str, MigrationRow]; created_new: frozenset[str]`.
  - `live_migrations(rows: Iterable[MigrationRow], live_uids: Collection[str]) -> LiveMigrations`:
    - `migrated`: for each original, the latest row whose `created_uid` is live (LM-1);
    - `copy_of`: for each live copy, its row with an original;
    - `created_new`: live copies whose row has `created_via = 'create'` (LM-2 "new").
  - `migration_ref(row: MigrationRow) -> MigrationRef` (no name: LM-2).

- [ ] **Step 1: Write the failing tests.**
  - Unit: `test_copy_deleted_not_migrated`, `test_copy_in_other_folder_counts`, `test_older_live_copy_keeps_migrated` (two rows; the newer copy is gone; the result is the older row), `test_record_without_name` (shown the same), `test_new_rule_is_new`, `test_chain_v2_v2` (A → A-v2 → A-v2-v2: A and A-v2 are both migrated).
  - The contract suite adds `migrations_for` with 3,000 UIDs.
  - Integration: the same cases on SQL Server, and `test_registry_read_failure_is_503` for `migrations_for`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run unit and integration.** Expected: PASS.
- [ ] **Step 5: Commit.** `Answer Migrated live from the registry and the rule cache`.

### Task 6: Teams in SQL, with versions and the team window's rules

**Files:**
- Create: `icecream/teams.py`, `tests/test_teams_validation.py`, `tests/integration/test_teams_sql.py`
- Modify: `icecream/routes/teams.py` (`GET /api/teams`, `GET /api/teams/{team_id}`, `POST /api/teams`, `PUT /api/teams/{team_id}`, `GET /api/policies`), `icecream/urls.py` (`parse_folder_url`), `icecream/deps.py` (`Services.teams`)

**Interfaces:**
- Consumes: tables `teams`, `team_operators`, `team_folders`, `team_changes` (admin-data Task 2); `ComplianceClient` for the policies; `RuleCache.snapshot().folders` for folder titles.
- Produces:
  - `parse_folder_url(value: str) -> str | None`: the UID of an absolute URL with `/dashboards/f/<uid>` or `/folders/<uid>`; a bare UID is refused (TM-3).
  - `class TeamStore(pool)`, synchronous:
    - `list() -> list[TeamSummary]`, ordered by `display_name` with a case-insensitive collation (TM-1);
    - `get(team_id) -> TeamRecord | None`, where `TeamRecord` has the `Team` fields plus `folder_uids`;
    - `create(body: TeamIn, actor: str) -> TeamRecord`;
    - `update(team_id: str, body: TeamIn, actor: str) -> TeamRecord`;
    - `v2_users() -> dict[str, list[str]]` (policy → team names).
  - `new_team_id(name: str, taken: Collection[str]) -> str`: lower-case, runs of other characters become `-`, trimmed, at most 100 characters, `team` when empty, then `-2`, `-3`… on a clash. The id never changes (TM-4).
  - **Writes** are one transaction each:
    - create: `weekly_enabled = 1`, `panels = '[]'`, `v1_rule_effort_days = NULL`, `version = 1`, `created_at = updated_at = now`;
    - update: `WHERE team_id = ? AND version = ?`, version + 1, and the untouched settings (`panels`, `weekly_enabled`, `v1_rule_effort_days`) stay (TM-5);
    - both: operators and folders are replaced in their given order; one `team_changes` row with `before` (NULL on create) and `after` as JSON of name, operators and folders, `changed_by = actor` (TM-2).
  - **Validation**, all in one 422 with `fields`:
    - empty name: `name` → "Enter a team name.";
    - a URL that `parse_folder_url` refuses: `folders` → "That isn't a Grafana folder URL. Copy it from the folder's page; it contains /dashboards/f/.";
    - a second URL of a folder already listed is dropped, the first URL kept.
  - Operators are stored exactly as sent: case, order and repeats.
  - **Conflicts:**
    - 409 `name_taken`, "A team with this name already exists.", when the trimmed lower-case name clashes;
    - 409 `version_changed`, a text to approve, when the version moved.
  - `GET /api/policies` answers `list[Policy]`: the `Appchi - ` policy names compliance returns, read as `fetchNotificationPolicies` reads them today (`icecream-frontend/src/api/client.ts:61`), with `used_by` from `v2_users()`.

- [ ] **Step 1: Write the failing tests.**
  - Unit `test_parse_folder_url`:
    - `https://g.example/dashboards/f/ckt-api/checkout-api` → `ckt-api`;
    - `.../folders/ckt-db` → `ckt-db`;
    - `ckt-api` → None;
    - `https://g.example/d/x` → None.
  - Unit `test_new_team_id`: `"Identity & Access"` → `identity-access`; taken → `identity-access-2`.
  - Integration:
    - `test_list_alphabetical_ignoring_case`;
    - `test_create_then_get`;
    - `test_operators_kept_exactly`: `["Kafka-A", "kafka-a", "Kafka-A"]` reads back equal;
    - `test_name_clash_ignores_case_and_spaces`: `" checkout platform "` against `Checkout Platform` → 409;
    - `test_second_save_409`: two updates from version 1, the second is 409 and the first stays;
    - `test_settings_kept_on_edit`: an imported team's `panels`, `weekly_enabled = 0` and effort survive an update;
    - `test_rename_keeps_id`;
    - `test_change_recorded`: a `team_changes` row with actor and before/after;
    - `test_folder_both_url_forms_one_folder`;
    - `test_policies_used_by`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run unit and integration.** Expected: PASS.
- [ ] **Step 5: Commit.** `Serve and save teams in SQL with versions and a change record`.

### Task 7: The Rules screen

**Files:**
- Create:
  - `icecream/weekly.py` (the reads this plan needs; plan `2026-12-02-icecream-backend-weekly.md` extends it)
  - `icecream/rules.py`
  - `icecream/grafana/access.py`
  - `tests/test_team_rules.py`, `tests/integration/test_rules_route.py`
- Modify: `icecream/routes/teams.py` (`GET /api/teams/{team_id}/rules`)

**Interfaces:**
- Consumes: Tasks 2, 4, 5, 6; views `icecream_weeks` and `icecream_alerts` (admin-data Task 7).
- Produces:
  - In `weekly.py`:
    - `@dataclass(frozen=True) Week: run_id; window_start; window_end; key: date` (`window_end.date()`, the portal's URL key, so old links map one to one);
    - `class WeeklyReader(pool)`:
      - `weeks(team_id) -> list[Week]`, newest first;
      - `week(team_id, key: date | None) -> Week | None`: None means the latest; an unknown key raises `WeekNotFound` (404 `week_not_found`);
      - `rule_groups(run_id, app: str | None = None) -> list[RuleGroup]`.
    - `@dataclass(frozen=True) RuleGroup: rule_uid: str | None; schema; mask: int; checked: bool; alerts: int; cycles: int | None; events: int`, from one `GROUP BY rule_uid, alert_schema, problem_mask, checked` (NF-3).
  - In `access.py`: `class FolderAccess(admin, caller, cache)` with `async can_view(folder_uid) -> bool`. Results are kept 30 s per (login, folder) for reads only; writes call `check_folder_permission` directly. A failed check is False (fail closed).
  - In `rules.py`:
    - `@dataclass(frozen=True) RuleView: rule: LiveRule | None; uid: str; facts: RuleFacts; state: State; in_team_folder: bool`;
    - `class TeamRules`, built by `TeamRules.build(team: TeamRecord, snapshot: Snapshot, live: LiveMigrations, latest: Sequence[RuleGroup], made_here: Collection[str])`. The team's rules are:
      - live rules in its folders;
      - live rules that fired in its latest published week;
      - live copies or new rules recorded with this team's `team_id` (RU-2, also before they fire);
      - rules that fired and are gone (Deleted, or Migrated when their copy lives).
    - Methods: `facts(uid) -> RuleFacts | None`, `state(uid) -> State`, `views() -> list[RuleView]`, `row(uid, groups: Sequence[RuleGroup]) -> RuleRow`. `row` counts alerts and problems from the given week's groups; the state is always today's (RS-6).
  - `GET /api/teams/{team_id}/rules?state=<State|all>&week=<date>` → `RulesPage`:
    - **Sections:** first **Not in your folders** (`folder` None), only when it has rules, then one per team folder in the team's order (RU-1).
    - **Rows:** ordered by `STATE_ORDER`, then title. Deleted rules are not listed.
    - **Counts:** `counts` counts every listed rule per state; `rule_count` leaves copies out; both include folders the person can't view.
    - **Section numbers:** `v1_left`, `migrated` and `v2` count every rule of the section.
    - **No View on a folder:** its rows are left out and counted in `omitted_folders` (GR-2).
    - **Freshness:** `as_of` and `stale` come from the snapshot.
    - **Folder of a row:** `RuleRow.folder.url` is the URL the team stored for its own folders, else `<GRAFANA_URL>/dashboards/f/<uid>/`; `title` comes from the snapshot, else the UID.
    - A team without a published week has states from no alerts.

- [ ] **Step 1: Write the failing tests.**
  - Unit `TeamRules`, with the mock's Checkout fixture:
    - `nodemem` (folder `shared-infra`, fired) is outside;
    - a new rule recorded with the team in `pay-core` is outside before it fires (RU-2);
    - a fired rule missing from the snapshot is Deleted;
    - with the snapshot stale, a missing rule is not called Deleted (LM-3).
  - Integration, with real SQL and respx Grafana:
    - `test_sections_order`;
    - `test_state_filter_and_counts`;
    - `test_shared_rule_two_teams_own_states`: one rule, two teams, two published weeks with different masks give two states (WK-1);
    - `test_unviewable_folder_rows_omitted_counts_kept`;
    - `test_no_published_week`;
    - `test_withdrawn_week_ignored`;
    - `test_rule_without_uid_not_listed` (WK-11);
    - `test_grafana_down_stale`: `stale=True`, and no rule is reported not migrated.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Run the SQL reads, the registry read and `snapshot()` concurrently.
- [ ] **Step 4: Run unit and integration.** Expected: PASS.
- [ ] **Step 5: Commit.** `Serve the Rules screen with live states by folder`.

### Task 8: The rule page

**Files:**
- Modify: `icecream/weekly.py` (`rule_alerts`), `icecream/routes/rules_api.py` (`GET /api/rules/{uid}`)
- Test: `tests/integration/test_rule_page.py`

**Interfaces:**
- Produces:
  - `WeeklyReader.rule_alerts(run_id, rule_uid) -> list[AlertRecord]`, most events first. `AlertRecord` holds every column of `icecream_alerts` except `team_id`, with `alert_id` as hex.
  - `GET /api/rules/{uid}?team=&week=` → `RulePage`:
    - `labels`: in this order, the set ones only (RP-4): `application`, `object` (v1) or `component` (v2), `severity`, `site`, `environment`, then the `message` annotation, then `operator`. `operator` is the `Appchi - …` label key for v2, or the `operator` label for v1. Values are the live rule's.
    - `alerts`: v1 alerts carry `lane`, v2 alerts carry `category`.
    - `what_to_fix`: the open problems of this week's alerts.
    - `migration`: `migrated` (with its date), or `original` for a copy, or `new`.
  - **Errors:**
    - 404 `rule_deleted` "This rule was deleted." (mock `:915`) when the rule fired for the team and is Deleted;
    - 404 `not_found` otherwise;
    - 403 `folder_access` "Some details require Grafana folder access." without View (GR-2).

- [ ] **Step 1: Write the failing tests.**
  - `test_migrated_page`: `migration.migrated.migrated_at` is set and nothing names a person.
  - `test_copy_page`: `original` names the original.
  - `test_new_page`.
  - `test_no_alerts`: `alerts == []`.
  - `test_labels_only_set_in_order`.
  - `test_values_verbatim`: a message `<b>{{ $labels.x }}</b> "quoted"` comes back unchanged (escaping is the frontend's).
  - `test_deleted_rule_page`.
  - `test_unknown_rule_404`.
  - `test_no_view_403`.
  - `test_grafana_down_uses_last_list`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run unit and integration.** Expected: PASS.
- [ ] **Step 5: Commit.** `Serve the rule page`.

### Task 9: Import the old registry once, and find copies made before it

**Files:**
- Create: `icecream/registry/old_import.py`, `icecream/registry/seed_all.py`, `tests/integration/test_old_import.py`, `tests/test_seed_all.py`
- Modify: `icecream/__main__.py` (subcommands; no argument still serves), `README.md` (cutover steps)

**Interfaces:**
- Produces:
  - `python -m icecream import-registry <path>`, which runs `import_old_registry(path: Path, pool: WebDatabasePool) -> ImportCounts(read: int, inserted: int, already_there: int)`:
    - it opens the file read-only (`sqlite3.connect(f"file:{path}?mode=ro", uri=True)`);
    - it writes every `migrations` row with `source = 'old tool'`, `source_id = str(id)`, `team_id = NULL`, and `migrated_at` read as UTC;
    - it runs in one transaction, and a row whose `(source, source_id)` exists is counted in `already_there` and not written;
    - it prints the three counts.
  - `python -m icecream seed-registry`, which runs `seed_registry(cache: RuleCache, registry: RegistryStore, schema: StandardSchema) -> int`: `seed_folder` (`icecream/registry/flags.py`) over every folder of the snapshot that holds rules, each once.
- This is the one place SQLite is read: the old tool's file is input data, not a store. The contract plan's `grep -rn "sqlite" icecream tests` check excludes `icecream/registry/old_import.py` and its test.

- [ ] **Step 1: Write the failing tests.**
  - Integration, with a `migrations.db` made by the test using the old schema (`REGISTRY_SCHEMA_SQL` copied into the test):
    - rows of each `created_via` (`clone`, `clone-and-delete`, `create`, `seed`, `view-delete`);
    - a row without `migrated_by`;
    - after the import, the same count and dates;
    - a second run inserts 0 and reports all as `already_there`;
    - an imported migration whose copy is in the respx Grafana list shows Migrated through `live_migrations`.
  - Unit `test_seed_all`: the cases of `tests/test_registry_flags.py` hold across two folders; `-v2-v2` chains give one row per hop; a copy without an original gives a row with `original_uid` None; a hand-made `-v2` that fails the standard gives none.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run unit and integration.** Expected: PASS.
- [ ] **Step 5: Commit.** `Import the old registry once and find older copies`.

## Requirement coverage

ST-1 (Tasks 3, 4). ST-2: the frame plan. RS-1 to RS-4 (Task 2), RS-6 (Task 7). LM-1, LM-2 (Task 5), LM-3 (Tasks 4, 7). TM-1 to TM-5 (Task 6). RU-1 to RU-4 (Task 7); RU-7 is frontend. RP-1 to RP-4 (Task 8). WK-7, WK-10 (Task 2), WK-11 (Task 7). GR-2 (Tasks 7, 8). MG-6 (Task 3). NF-2 (Task 4). FR-5, AP-1, AL-4 as pure functions (Task 2); their routes are in the weekly plan. ICE-9 GR-1, LM-1, ST-1 (Task 9).

## Texts to approve

- 409 `version_changed` on a team: "Someone else changed this team. Reload it to see their changes."

## Not in this plan

- **The weekly routes** (`/weeks`, overview, plan, alerts, the alert page, history) and the SQL lane test: `2026-12-02-icecream-backend-weekly.md`.
- **The 750 ms gate for Rules:** measured in the weekly plan's benchmark task.
- **Writes to Grafana and the folder page:** `2026-12-02-icecream-backend-actions.md`.
- **ICE-9 detail 100** (a write switch in the old tool): dropped. At cutover the old tool is scaled to zero, then `import-registry` runs once (ICE-23).
- **Check fixed** (ICE-19): `RuleFacts.ready` and `fixed_mask` stay at their defaults.
