# Icecream data in alerts-bi-admin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Teams live in SQL and the weekly run reads them from there (ICE-4). Each run also writes the Icecream read model with cycles and active time (ICE-5). The schema gains the session and migration-registry tables that icecream-backend needs (ICE-6, detail 37).

**Architecture:** Admin owns the only migration chain, so 023 to 026 are all added here. In `alerts_bi_operations`, a pure builder turns team rows into the same `LoadedRegistry` the file gives. The SQL reader and the import live in admin's engine. The run hash becomes a hash of one team's entry. `build_icecream_alerts` maps each finding to a `run_icecream_alerts` row inside `persist_run`'s transaction. A backfill command uses the same function for past runs.

**Tech Stack:** Python 3.12, Poetry 2.3.1 (`~/.venvs/poetry231/bin/poetry`; the `poetry` on PATH is 1.8.3), SQLAlchemy Core with pymssql on real SQL Server (`alerts-bi-sqlserver`, database `alerts_bi_test`), Alembic, pytest, ruff, strict mypy.

**Spec:** alerts-bi-design local branch `backup/icecream-spec`, read with `git -C alerts-bi-design show backup/icecream-spec:<path>`:
- `docs/icecream-technical-plan.md`: sections "Data", "The weekly run" and "Imports".
- `docs/icecream-jira-tasks.md`: ICE-4 and ICE-5.

Amended by `docs/superpowers/specs/2026-12-02-icecream-plan-changes.md` on branch `feat/icecream-assistant-design`. Handoff: `icecream-backend/docs/superpowers/handoffs/2026-12-02-icecream-handoff.md`.

**Where:** worktree `worktrees/alerts-bi-admin-icecream`, branch `feat/icecream`. Head at the start: the Anthropic adapter commit `7ee553d`.

## Global Constraints

- Never edit:
  - an applied migration (001 to 022);
  - prompt text, `PROMPT_VERSION`, `RULESET_VERSION`, `response_json_schema()`;
  - the expected-results oracle;
  - the LLM retry and audit behaviour.
- Never touch `dev` or `main`. Commit locally on `feat/icecream`. **Push nothing to any origin** until Yarin approves, and he approves only once the MVP is proven working (2026-12-02).
- `uid` and operator columns are `NVARCHAR(…) COLLATE Latin1_General_100_BIN2`. People's names are the Grafana login.
- No new object name starts with `portal_`.
- Every new table with a `run_id` gets `FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE`, as `012_read_models.sql` does, so `delete_run` (`src/runs.py:121-132`) needs no change.
- Every migration is a pair: `src/engine/db/migrations/NNN_name.sql` and `versions/NNN_name.py`, with `upgrade()` calling `apply_sql(revision)` and `downgrade()` raising `NotImplementedError`, as in `versions/022_long_key_fields.py`.
- Each migration also changes:
  - `src/readiness.py:91` (version list) and `REQUIRED_COLUMNS` (`:10-70`);
  - `tests/engine/unit/test_package_boundary.py:18` (heads);
  - `deploy/openshift/README.md:546` (the last migration's name).
- New tables are closed to the portal's role, with `DENY SELECT, INSERT, UPDATE, DELETE ON <table> TO alerts_bi_reader`, as in `004_llm_review_audit.sql`.
- Unit tests: `poetry run pytest tests/unit tests/engine/unit -q`.
- Integration tests: `poetry run pytest tests/integration tests/engine/integration -q -rs`, run serially against `alerts_bi_test`. Six tests in `tests/unit/test_logging_setup.py` and `tests/unit/test_log_forwarding.py` already fail on `main`; leave them.
- Every commit ends with the Co-Authored-By and Claude-Session lines.
- Generic examples only (Kafka, PostgreSQL…), never internal system names.

## Review Focus

1. **Names differing only in case or spaces.** Importing two teams named "Checkout" and " checkout " must refuse the whole import and change nothing (TM-3). Task 3: `test_import_refuses_name_clash`.
2. **Operators kept exactly.** Case, order, duplicates within a team, and one operator shared by two teams must all read back equal to the file (TM-4). Task 3: `test_db_entry_equals_file_entry`.
3. **A job submitted before the switch.** A job whose stored `registry_sha256` is a whole-file hash must be refused with "Registry changed since submission", never run under a mixed identity. Task 4: `test_job_from_file_hash_is_refused`.
4. **A clear at the same instant as a firing, and a page border inside a cycle.** The stream and the reference must agree on `cycles` and `active_seconds` (WK-3, WK-4). Task 6: `test_stream_matches_reference_on_random_rows`.
5. **Links that hold no rule UID.** A rule link with a query, a fragment or spaces, a dashboard link, or `None` must give the right UID or `None`, never a wrong rule (WK-11). Task 1: `test_rule_uid_of_forms`.

---

### Task 1: `rule_uid_of` and an `icecream` log stream in alerts_bi_shared, released as 0.1.11

**Files:**
- Modify: `packages/shared/src/alerts_bi_shared/insights/estimate.py` (beside `v1_rule_key_of`), `packages/shared/src/alerts_bi_shared/insights/__init__.py` (export)
- Modify: `packages/shared/src/alerts_bi_shared/logging_setup.py:90-91`. Add `"icecream"` to `STREAMS`, and `"icecream": "icecream"` to `_PROC_STREAMS`, so `configure_logging("icecream")` writes to its own stream (ICE-3, NF-6).
- Modify (version 0.1.10 → 0.1.11):
  - `packages/shared/pyproject.toml:3`
  - `pyproject.toml:8`
  - `packages/operations/pyproject.toml:7`
  - `poetry.lock` (run `poetry lock`)
  - `README.md:360`
  - `packages/operations/README.md:19`
  - `docs/decisions/009-log-shipping.md:21-22`
  - `docs/upstream/alerts_bi_design.md:285`
- Test: `packages/shared/tests/test_rule_uid.py` (or the shared package's existing test folder)

**Interfaces:**
- Produces: `rule_uid_of(url: str | None) -> str | None`.

- [ ] **Step 1: Write the failing test** `test_rule_uid_of_forms`, parametrized:
  - `"https://g.example/alerting/grafana/abc123/view"` → `"abc123"`
  - `".../alerting/grafana/abc123/edit?orgId=1"` → `"abc123"`
  - `"  https://g.example/alerting/abc-1_x/view#top  "` → `"abc-1_x"`
  - `".../alerting/grafana/abc123/view/"` → `"abc123"`
  - `"https://g.example/d/xyz/dash?viewPanel=2"` → `None`
  - `"https://g.example/alerting/list"` → `None`
  - `""` → `None`
  - `None` → `None`

  Also write `test_icecream_stream`: after `configure_logging("icecream")`, a record's stream is `icecream`, and `configure_logging("ui")` still gives `admin`.
- [ ] **Step 2: Run it.** `poetry run pytest packages/shared -k rule_uid -q`. Expected: FAIL (import error).
- [ ] **Step 3: Implement.** Trim, cut at `?` and `#`, then match `/alerting/(?:grafana/)?([^/]+)/(?:view|edit)/?$`.
- [ ] **Step 4: Bump to 0.1.11** in every file listed above, then `poetry lock && poetry install`. Expected: `grep -rn "0\.1\.10" --include=*.toml --include=*.md . | grep -i shared` prints nothing.
- [ ] **Step 5: Run the unit tests, ruff and mypy.** Expected: pass, apart from the six known failures.
- [ ] **Step 6: Commit.** `feat(shared): add rule_uid_of and the icecream log stream, release 0.1.11`.

### Task 2: Migration 023, the team tables

**Files:**
- Create: `src/engine/db/migrations/023_teams.sql`, `src/engine/db/migrations/versions/023_teams.py`
- Modify: the per-migration files in Global Constraints
- Test: `tests/engine/unit/test_migration_023.py`, `tests/engine/integration/test_migration_023_upgrade.py` (copy the shape of the 022 pair)

**Interfaces:**
- Produces:
  - **`teams`:**
    - `team_id NVARCHAR(128)` BIN2, primary key
    - `display_name NVARCHAR(200)`
    - `name_key NVARCHAR(200)`, unique: the lower-case, trimmed name
    - `weekly_enabled BIT`
    - `v1_rule_effort_days FLOAT NULL`
    - `panels NVARCHAR(MAX)`: the file's `panels` array as JSON
    - `version INT`
    - `created_at DATETIME2(3) NULL`: NULL for imported teams
    - `updated_at DATETIME2(3)`
    - `updated_by NVARCHAR(256)`
  - **`team_operators`:** `team_id` (FK), `schema` (`CHECK IN ('v1','v2')`), `position INT`, `operator NVARCHAR(256)` BIN2. Primary key `(team_id, schema, position)`. Duplicates are allowed.
  - **`team_folders`:** `team_id`, `position`, `folder_uid NVARCHAR(64)` BIN2, `url NVARCHAR(1024)`. Unique `(team_id, folder_uid)`.
  - **`team_changes`:** `id` identity, `team_id`, `changed_by`, `changed_at`, `before NVARCHAR(MAX) NULL`, `after NVARCHAR(MAX)`.
  - **View `icecream_team_operators`:** `team_id`, `schema`, `position`, `operator`.

- [ ] **Step 1: Write the failing tests.**
  - Unit: `heads() == ["023_teams"]`.
  - Integration, after an upgrade from 022 with rows in `runs`:
    - inserting two teams whose `name_key` is `checkout` raises `IntegrityError`;
    - a `team_operators` row with schema `v3` raises;
    - `alerts_bi_reader` cannot `SELECT` from `teams`;
    - `check_schema` passes.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Write the SQL, the revision file and the readiness entries.**
- [ ] **Step 4: Run the unit and integration tests.** Expected: PASS. The 022 upgrade test still passes.
- [ ] **Step 5: Commit.** `feat(db): add 023 team tables`.

### Task 3: Teams from rows, and `teams import`

**Files:**
- Modify:
  - `packages/operations/src/alerts_bi_operations/registry.py` (`TeamEntry`, `LoadedRegistry`, new `registry_from_rows`)
  - `packages/operations/src/alerts_bi_operations/resources/teams.schema.json` (optional `v2_operators`)
  - `src/cli.py` (a `teams` group beside `registry`, `:91-98`; handler in `:321-329`)
  - `tests/engine/unit/test_package_boundary.py:22-34` (parse list)
- Create: `src/engine/db/teams.py`
- Test: `packages/operations/tests/test_registry_rows.py`, `tests/engine/integration/test_teams_store.py`, `tests/unit/test_cli.py` (add a case)

**Interfaces:**
- Consumes: Task 2's tables.
- Produces:
  - `TeamEntry` gains three fields:
    - `v2_operators: tuple[str, ...]`
    - `version: int | None = None`
    - `created_at: datetime | None = None`

    `v2_operator` becomes a read-only property: the first operator, or None. Every `TeamEntry(...)` call that passed `v2_operator=` passes `v2_operators=` instead.
  - `LoadedRegistry.file_path` becomes `Path | None`.
  - New method `LoadedRegistry.entry_sha256(team_id: str) -> str`: the SHA-256 of `json.dumps(team.raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
  - New method `LoadedRegistry.version_of(team_id: str) -> str`: `str(team.version)` when set, else `registry_version`.
  - `registry_from_rows(teams: Sequence[Mapping], operators: Sequence[Mapping], folders: Sequence[Mapping]) -> LoadedRegistry`:
    - builds the same `raw` document per team that the file holds;
    - runs `validate_registry` with the "a team needs an operator" rule off;
    - leaves out teams without operators;
    - sets `registry_version = "db"` and `file_path = None`;
    - writes `v2_operators` into `raw` only when there are two or more, so a one-operator team's `raw`, and so its basis hash, stays as it is today.
  - `load_registry_from_db(db: Database) -> LoadedRegistry` in `src/engine/db/teams.py`.
  - `import_registry(db: Database, loaded: LoadedRegistry, *, actor: str) -> int` in `src/engine/db/teams.py`:
    - one transaction;
    - refuses with `TeamsAlreadyImported` when `teams` has rows;
    - refuses with `TeamNameClash(names)` when two `name_key`s collide;
    - writes `version = 1`, `created_at = NULL`, `updated_by = actor`, and a `team_changes` row with `before = NULL`.
  - CLI: `alerts-bi-admin teams import --registry <path>`. It prints the count, or the refusal and its reason, and exits 1 on a refusal.

- [ ] **Step 1: Write the failing tests.**
  - `test_db_entry_equals_file_entry` (integration): for `config/teams.json` and the test registry, the import followed by `load_registry_from_db` gives, for every team, `raw` equal to the file's and `entry_sha256` equal to the hash of the file entry. Add one fixture team with v1 operators `["Kafka-A", "kafka-a", "Kafka-A"]`, shared with a second team.
  - `test_team_without_operators_is_left_out` (unit, `registry_from_rows`), and `test_empty_tables_are_valid`.
  - `test_import_refuses_second_import` and `test_import_refuses_name_clash` (`"Checkout"` and `" checkout "`): nothing is written, and the error names the clash.
  - `test_one_operator_raw_has_no_v2_operators_key` and `test_two_operators_raw_has_both_keys`.
  - `test_cli_teams_import`: exit 0 with the count; exit 1 on the second import.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** the interfaces above. `registry_from_rows` is pure, with no SQL import, so the operations package stays free of the engine.
- [ ] **Step 4: Run the unit tests, the integration tests in `test_teams_store.py`, ruff and mypy.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(teams): build the registry from SQL rows and import the file once`.

### Task 4: The run reads its team from SQL, with a hash per team and several v2 operators

**Files:**
- Modify the runtime calls of `load_registry` so they use `load_registry_from_db`:
  - `src/app.py:245`
  - `src/cli.py:221`
  - `src/engine/api/backfill.py:119`
  - `src/engine/api/jobs.py:183, 697, 831`
  - `src/engine/api/service.py:69`
  - `src/engine/run/orchestrator.py:146`
  - `src/engine/weekly/runner.py:103, 353`
  - `scripts/benchmark_streaming.py:93`, `scripts/benchmark_reads.py:296`
- Modify the hash reads, from `.file_sha256` to `.entry_sha256(team_id)`:
  - `src/cli.py:229`
  - `backfill.py:144, 315, 467`
  - `jobs.py:200, 238, 699`
  - `orchestrator.py:155, 302`
  - `weekly/runner.py:362`

  Wherever `registry_version` is written into `runs`, use `version_of(team_id)`.
- Modify the operator reads to use the list `v2_operators`:
  - `src/engine/es/reader.py:293`
  - `src/engine/run/streaming.py:328`
  - `orchestrator.py:170`
  - `src/engine/api/service.py:77`
  - `src/engine/api/schemas.py` (the field becomes `v2_operators: list[str]`)
  - `src/engine/api/ui/pages.py:33` (show every operator)

  The snapshot readers in `src/summary.py`, `src/pages.py` and `src/app.py:450` are not changed.
- Modify: `deploy/openshift/admin.yaml` (remove ConfigMap `alerts-bi-registry`, its mount and `--registry`), and the `tests/...test_openshift_deploy.py` that pins them.
- Test: `tests/engine/integration/test_run_from_db.py`, plus the tests that construct a registry from a file for a run (they call `import_registry` first).

**Interfaces:**
- Consumes: Task 3.
- `run --registry <path>` stays and forces the file. It's used only by Task 9's comparison. Without it, the run reads SQL.

- [ ] **Step 1: Write the failing tests.**
  - `test_run_reads_team_from_db`: after an import, `run --team checkout-api` completes, and `runs.registry_sha256 == loaded.entry_sha256("checkout-api")`.
  - `test_edit_changes_only_that_team`: bumping one team's `version` and operators in SQL changes that team's next `compute_run_id` and leaves the other team's unchanged.
  - `test_two_v2_operators`: a team with two v2 operators reads v2 alerts of both from the ES mock.
  - `test_snapshot_keeps_first_v2_operator`: `portal_reviews` still shows the first operator.
  - `test_job_from_file_hash_is_refused`: a queued job with a whole-file hash fails with "Registry changed since submission".
  - `test_admin_starts_without_configmap`: `test_openshift_deploy.py` asserts that no `alerts-bi-registry` volume is present.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** `compute_run_id` keeps its signature; callers pass `registry_sha256=loaded.entry_sha256(team_id)`.
- [ ] **Step 4: Run the full unit and integration suites.** Expected: PASS, apart from the six known failures. Also `poetry run pytest tests/engine/acceptance -q -rs` gives the same numbers as before this task: record both outputs.
- [ ] **Step 5: Commit.** `feat(run): read teams from SQL with a hash per team and several v2 operators`.

### Task 5: The first week of a new team

**Files:**
- Modify: `src/engine/weekly/plan.py:68` (`plan_weeks`); its caller in `src/engine/weekly/runner.py`
- Test: `tests/engine/unit/test_weekly_plan.py` (or the existing `plan_weeks` test file)

**Interfaces:**
- `plan_weeks(latest_published_end: datetime | None, now: datetime, *, retention_days: int = RETENTION_DAYS, first_week_end: datetime | None = None) -> WeeklyPlan`.
- The runner passes `first_week_end`: the Monday 00:00 UTC after `team.created_at`, or None when `created_at` is None.

- [ ] **Step 1: Write the failing tests.**
  - A team created on Wednesday 2026-12-02 10:00 UTC with `now` = Thursday has nothing due.
  - With `now` = Monday 2026-12-07 00:00:00 exactly, the week ending 2026-12-07 is due and the week before is not.
  - `first_week_end=None` keeps today's result.
  - A team with a published week ignores `first_week_end`.
  - Retention still expires old weeks.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** With no published week and `first_week_end` set, due weeks are those ending at or after `first_week_end` and at or before `latest_week_end(now)`.
- [ ] **Step 4: Run them, plus the integration test of the daily run.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(weekly): start a new team with the week it was created in`.

### Task 6: Cycles and active time

**Files:**
- Modify: `src/engine/rules/firing.py` (`FiringFacts` at `:44-58`, `firing_facts` at `:68`), `src/engine/rules/firing_stream.py` (`FiringAccumulator` at `:22-33`, `_flush` at `:60-70`, `finish` at `:93`), `src/engine/run/checkpoint.py:27` (`FORMAT = 2`), `src/engine/run/orchestrator.py:575-657` (`_build_finding_row`)
- Test: `tests/engine/unit/test_firing_cycles.py`

**Interfaces:**
- `FiringFacts` gains `cycles: int` and `active_seconds: int`.
- The finding dict gains the keys `cycles` and `active_seconds`. They aren't columns of `alert_findings`, so check that `insert_rows` (`src/engine/db/bulk.py:9`) takes only `_FINDING_COLUMNS`. If it takes every key, drop the two keys before that insert.

**Rules:**
- A cycle starts at a firing row while none is open.
- Firing rows inside it start no new cycle.
- A clear (v1) or resolved (v2) row ends it.
- A cycle's active time runs from its first to its last firing row.
- A cycle still open at the window's end counts, and its time runs to its last firing row.
- R6 and its outputs do not change.

- [ ] **Step 1: Write the failing tests.**
  - One firing message gives 1 cycle and 0 s.
  - Fire, fire, clear, fire gives 2 cycles.
  - No clear at all gives 1 cycle.
  - A clear at the same instant as a firing row: the clear is applied in the order the stream already sorts.
  - A page border falls inside a cycle.
  - A window border.
  - `test_stream_matches_reference_on_random_rows`: 500 random sequences, seeded with `random.Random(7)`, give equal `cycles` and `active_seconds` from `firing_facts` and `FiringAccumulator`.
  - A checkpoint written with `FORMAT = 1` is discarded and the week is read again.
  - The existing R6 tests pass unchanged.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** in both the reference and the stream.
- [ ] **Step 4: Run the unit suite and the acceptance run.** Expected: PASS, and the acceptance numbers equal Task 4's record.
- [ ] **Step 5: Commit.** `feat(rules): count cycles and active time`.

### Task 7: Migration 024 and `run_icecream_alerts` written with each run

**Files:**
- Create: `src/engine/db/migrations/024_icecream_alerts.sql`, `versions/024_icecream_alerts.py`, `src/engine/db/icecream_models.py`
- Modify: `src/engine/db/repositories.py:396` (call `write_icecream_alerts` beside `rebuild_read_models`), and the per-migration files
- Test: `tests/engine/unit/test_icecream_models.py`, `tests/engine/integration/test_icecream_alerts.py`, `tests/engine/integration/test_migration_024_upgrade.py`

**Interfaces:**
- Produces:
  - **Table `run_icecream_alerts`.** The columns are as in the technical plan's "Tables" section:
    - `run_id`, `alert_id BINARY(32)`, `alert_schema`, `application`, `key_field`
    - `component`, `node_name`, `message NVARCHAR(512)`, `severity`
    - `rule_uid NVARCHAR(64) NULL` BIN2, `rule_url`
    - `problem_mask INT`, `checked BIT`
    - `cycles INT NULL`, `events INT`, `active_seconds BIGINT NULL`
    - `first_seen`, `last_seen`

    Key `(run_id, alert_id)`. Index `(run_id, rule_uid) INCLUDE (alert_schema, problem_mask, cycles, events, application)`; no index names `key_field`. FK cascade to `runs`.
  - **View `icecream_alerts`:** the rows of published, not withdrawn, runs, with `team_id`, `window_start` and `window_end`. Use the same publication filter as `020_portal_review_operators.sql:59` (`withdrawn_at IS NULL`).
  - **View `icecream_weeks`:** one row per team and published week: `team_id`, `run_id`, `window_start`, `window_end`, `published_at`.
  - `alert_id_of(schema: str, application: str, key_field: str) -> bytes`: the SHA-256 of `"\x1f".join(parts).encode()`.
  - `build_icecream_alerts(run_id: str, findings: Sequence[Mapping]) -> list[dict]`.
  - `write_icecream_alerts(db: Database, run_id: str, rows: list[dict]) -> None`, which deletes the run's rows, then inserts.

**Mapping:**
- Only findings with `provider == "grafana"` give a row.
- Problem bits:
  - 1 Heartbeat: `R2` in `core_rule_ids`.
  - 2 Generic message: `R1` in `core_rule_ids`.
  - 4 Critical, no runbook: v2 with `R9` in `readiness_rule_ids` and severity `critical` (case-insensitive). The bit is never set for v1; leave a `shortcut:` comment that ICE-2 must name the v1 runbook field (OQ-10).
  - 8 Stuck: `fire_pattern == "stuck"`.
  - 16 Flapping: `fire_pattern == "flapping"`. Use the exact pattern values in `firing.py`.
  - 32 Hidden in panel: `R5` in `core_rule_ids`.
- `checked`: the model assessed the alert, so `quality_state` is `llm_flagged`, `needs_review` or the state the orchestrator writes for a good verdict. Read the exact names at `orchestrator.py:642`. A `rule_flagged` alert (R3, R4, R5, R7) is not checked (WK-7).
- `events`: `row_count`.
- `rule_uid`: `rule_uid_of(alert_rule_url)`.
- `message`: cut to 512 characters.

- [ ] **Step 1: Write the failing tests.**
  - Unit: one test per bit, and every combination of schema, state, principle and confidence that changes `checked`.
  - Unit: a non-grafana provider gives no row.
  - Unit: `quality_state="rule_flagged"` gives `checked=False`.
  - Unit: a link without a UID gives `rule_uid=None`.
  - Unit: fixtures use `provider="grafana"` and `alert_rule_url=".../alerting/grafana/<uid>/view"`.
  - Integration `test_rows_written_with_run`: persist a run, and the row count equals its grafana findings; on a rerun the rows are replaced, not doubled.
  - Integration `test_withdrawn_week_hidden`: after withdrawal the view is empty.
  - Integration `test_delete_run_deletes_rows`.
  - Integration: two keys that differ only in case give two rows.
  - Integration: `alerts_bi_reader` can't read `run_icecream_alerts`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** `write_icecream_alerts` runs inside `persist_run`'s existing `with db.transaction()`.
- [ ] **Step 4: Run the unit, integration and acceptance suites.** Expected: PASS; acceptance numbers unchanged.
- [ ] **Step 5: Commit.** `feat(db): add 024 and write run_icecream_alerts with each run`.

### Task 8: Past weeks

**Files:**
- Modify: `src/cli.py` (an `icecream backfill` command; the plan-changes doc allows this instead of filling in SQL inside 024, so past and new rows come from one mapping)
- Test: `tests/engine/integration/test_icecream_backfill.py`

**Interfaces:**
- `backfill_icecream_alerts(db: Database, *, batch_runs: int = 20) -> int` in `src/engine/db/icecream_models.py`.
  - For each completed run without rows, it reads `alert_findings` and calls `build_icecream_alerts`.
  - It writes with `cycles` and `active_seconds` set to None, one transaction per run.
  - It returns the number of runs filled.

- [ ] **Step 1: Write the failing tests.**
  - A stored run backfilled gives the same bits as `build_icecream_alerts` over the same findings, with `cycles` and `active_seconds` NULL.
  - A second backfill fills 0 runs.
  - A run that already has rows is skipped.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS. Then run the backfill on `alerts_bi_test` and record the time and row count in `deploy/openshift/README.md` (runbook: "Fill Icecream's past weeks").
- [ ] **Step 5: Commit.** `feat(icecream): backfill past weeks`.

### Task 9: Prove the database runs equal the file runs

**Files:**
- Create: `scripts/compare_registry_runs.py`
- Test: `tests/engine/integration/test_compare_registry_runs.py`

**Interfaces:**
- `compare(team_id: str, run_at: datetime, *, registry_path: Path, database: str) -> list[str]`.
  - It runs the week twice, once with `--registry` and once from SQL.
  - It compares `alert_findings` (without `run_id`), `daily_metrics`, `daily_rule_counts` and the three CSV exports, row for row.
  - It returns the differences; an empty list means equal.

- [ ] **Step 1: Write the failing test.** For `checkout-api` at `2026-08-24T00:00:00Z` and `2026-08-17T00:00:00Z` with `--no-llm`, `compare(...) == []`.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement.** Explain or fix every difference it finds before going on.
- [ ] **Step 4: Run it.** Expected: PASS.
- [ ] **Step 5: Commit.** `test: prove database runs equal file runs`.

### Task 10: Migrations 025 and 026, the sessions and the migration registry

**Files:**
- Create: `src/engine/db/migrations/025_web_sessions.sql`, `026_rule_migrations.sql`, and their `versions/*.py`
- Modify: the per-migration files
- Test: `tests/engine/integration/test_migration_026_upgrade.py`

**Interfaces** (icecream-backend's plan builds its stores on these exact names):
- **`web_sessions`:**
  - `id_hash BINARY(32)`, primary key
  - `login NVARCHAR(256)`
  - `user_id INT`
  - `org_role NVARCHAR(32)`
  - `teams NVARCHAR(MAX)`: a JSON array of team ids
  - `created_at`, `last_used_at` and `last_verified_at`, each `DATETIME2(3)`

  Index on `last_used_at`. There is no column that could hold a password.
- **`rule_migrations`:**
  - `id BIGINT IDENTITY`, primary key
  - `original_uid NVARCHAR(64)` BIN2, `original_title NVARCHAR(512)`
  - `created_uid NVARCHAR(64) NULL` BIN2, `created_title NVARCHAR(512) NULL`
  - `folder_uid NVARCHAR(64)` BIN2
  - `deleted_original BIT`
  - `created_via NVARCHAR(32)`
  - `migrated_by NVARCHAR(256)`
  - `migrated_at DATETIME2(3)`
  - `team_id NVARCHAR(128) NULL`
  - `source NVARCHAR(16)` (`CHECK IN ('icecream','old tool')`)
  - `source_id NVARCHAR(64) NULL`

  Unique `(source, source_id)` where `source_id IS NOT NULL`. Indexes on `original_uid`, `created_uid` and `team_id`.
- **`rule_migration_seed_scans`:** `folder_uid NVARCHAR(64)` BIN2 primary key, `seeded_at DATETIME2(3)`, `pairs_found INT`. Today's backend seeds each folder once (`icecream/registry/store.py`).
- Head after this task: `026_rule_migrations`.

- [ ] **Step 1: Write the failing tests** (upgrade from 024 with rows):
  - the unique `(source, source_id)` rejects a second `('old tool', '7')`;
  - two rows with `source_id NULL` are allowed;
  - no column of `web_sessions` is named like `%pass%`;
  - `alerts_bi_reader` can't read either table;
  - `check_schema` passes.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Write the SQL and the revision files.**
- [ ] **Step 4: Run the integration suite.** Expected: PASS. Then run `poetry run alerts-bi-admin db setup` on `alerts_bi_test`, so icecream-backend can use it.
- [ ] **Step 5: Commit.** `feat(db): add 025 web_sessions and 026 rule_migrations`.

## Not in this plan

- **Detail 19, the console form for team settings.** Postponed by the plan-changes doc. The runbook gives one SQL statement for each setting. A team created in Icecream has no panels until someone sets them.
- **Team writes (a save with a version check, and `team_changes` for edits).** These come in ICE-8's routes; this plan writes `team_changes` only on import.
- **Design-repo pins.** `contracts/migrations.json`, `contracts/console-http.json` and `scripts/check_docs.py:64-65` in alerts-bi-design are updated when the work is handed to Segev. His branches are never edited.
- **The Critical, no runbook bit for v1 alerts.** It waits for ICE-2.
- **A SQL login for Icecream with rights on its own tables only.** That needs the database-owning team, so the shared login is used until then.
