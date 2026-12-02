# Icecream backend: migrate, create, edit and delete rules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build ICE-17: the audit table (027), URL resolving, the migration form and the folder page, migrate once, migrate and delete, create a v2 rule, edit v1 and v2 rules, and delete a rule. Every write is checked before anything changes, and every partial failure says what was done.

**Architecture:**
- Each action is one async function in `icecream/actions/`, with its checks in the order of the technical plan's "Actions and their Grafana calls". Routes only map the request to the action and the action's `ActionError` to the error body.
- **Writes:**
  - Grafana writes go through `GrafanaClient` with the service account, sending `X-Disable-Provenance: true` on POST and PUT (already in `_request`).
  - Registry and audit writes go through SQL. From this plan on, **a failed registry write fails the action**; the contract plan's log-and-continue ends here.
  - Every write updates `RuleCache` at once (`put` or `drop`), so the change shows to everyone (NF-2).
- **Payloads:** `build_cloned_rule` and `build_skeleton_rule` move out of the legacy `routes/rules.py` into `icecream/actions/payloads.py` unchanged; the legacy routes import them from there.

**Tech Stack:** Python 3.12, FastAPI, httpx, respx, SQLAlchemy Core with pymssql (`sp_getapplock`), SQL Server 2022, pytest, Alembic in admin.

**Spec:** alerts-bi-design branch `backup/icecream-spec`:
- `docs/icecream-spec.md`: GR-1 to GR-6, MG-2, MG-3, MG-6, MG-9, NW-1, ED-1 to ED-3, ED-7, LM-1, LM-2, RS-3, RU-2, RP-3, WK-10, NF-6.
- `docs/icecream-technical-plan.md`: "Backend API", "Actions and their Grafana calls", "Tables".
- `docs/icecream-jira-tasks.md`: ICE-17.
- The mock `app.js`: `loadTarget` `:1232`, `createRule` `:1250`, `createCurrent` `:1265`, `saveEdit` `:1325`, `deleteRule`.

**Depends on:**
- Rules plan `2026-12-02-icecream-backend-rules-teams.md`: Tasks 1 to 7 (`states.py`, `field_state`, `RuleCache`, `live_migrations`, `TeamStore`, `TeamRules`, `FolderAccess`).
- Contract plan: Tasks 5 (`RegistryStore`) and 6 (the Grafana client).
- Admin-data plan, Task 10 (026). Task 1 here adds 027 in the admin worktree.
- Backend weekly plan, Task 1 (`WeekRef`; the form shows this week's alerts of the rule).

## Global Constraints

- **Repositories and branches:**
  - `icecream-backend`, local branch `main`;
  - Task 1 only: the admin worktree `worktrees/alerts-bi-admin-icecream` on `feat/icecream`, where another agent may be working; commit only the files Task 1 names.

  **Push nothing to any origin** until Yarin approves after the MVP (through ICE-18). Never touch `dev`/`main` of existing repositories.
- **Admin owns the only migration chain;** 027 is the next number. Never edit an applied migration.
- **Every write:**
  - uses the service account token;
  - reads the rule and checks the folder's Edit permission with `check_folder_permission(..., FolderPermission.EDIT)`, fresh, never cached;
  - fails closed;
  - checks everything before the first change (GR-2).
- **Migration:**
  - holds the SQL application lock `icecream-migrate:<uid>` from the check of the registry to the registry insert;
  - inserts into the registry after the POST, and deletes the new rule again if the insert fails (GR-5).
- **Never log** a password, token, rule payload, label or annotation value, or alert text (NF-5, NF-6). Log the action, UIDs, the outcome, the Grafana status code, and field names only.
- **SQL Server only;** integration tests are marked `integration` and use real SQL Server and respx Grafana. Each failing step is a test.
- **Texts:**
  - screen texts are the mock's; the spec's where the mock has none; others under "Texts to approve";
  - GR-5's delete failure uses the mock's text "The v2 rule was created. The original was not deleted." (the spec writes a semicolon; see the index).
- **Check fixed** stays the contract's 501 stub. Saves return the new state; the ED-5 and ED-6 checks are ICE-19.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` only.

## Review Focus

1. **Two people press Migrate on the same rule within the same second.** One copy, one registry row. The second gets 409 `already_migrated` with the date, and nothing more is created (GR-4). Task 4: `test_two_at_once_one_copy` (two concurrent requests against real SQL Server and a respx Grafana that delays the POST).
2. **The registry insert fails after the copy was POSTed, and then deleting the copy fails too.** The answer names the new rule, so a person can remove it, and the original is untouched (GR-5). Task 4: `test_record_and_undo_fail_names_copy`.
3. **Migrate and delete without Edit on the source folder** (Edit on the destination only). Nothing is created and nothing is deleted. On `dev` the source is checked after the copy is made (GR-2). Task 5: `test_no_source_edit_nothing_made`.
4. **A v1 edit whose labels would route the rule to Appchi V2**, or whose message is spaces only. It is refused before the PUT; `object`, `component` and unknown labels are kept byte for byte on a passing edit (ED-3). Task 7: `test_v1_edit_cannot_switch_to_v2`, `test_v1_edit_keeps_other_labels`.
5. **Deleting a copy whose original had been deleted by migrate-and-delete.** The original's alerts become Rule deleted, it has no page, and the answer says which original lost its Migrated status (ED-7, LM-1, WK-10). Task 8: `test_delete_copy_of_deleted_original`.

---

### Task 1: Migration 027, the rule changes audit (admin worktree)

**Files (admin worktree):**
- Create: `src/engine/db/migrations/027_rule_changes.sql`, `src/engine/db/migrations/versions/027_rule_changes.py`, `tests/engine/integration/test_migration_027_upgrade.py`
- Modify: the per-migration files the admin-data plan lists: `src/readiness.py` (version list and `REQUIRED_COLUMNS`), `tests/engine/unit/test_package_boundary.py` (heads), `deploy/openshift/README.md` (last migration)

**Interfaces:**
- **Table `rule_changes`:**
  - `id BIGINT IDENTITY`, primary key;
  - `rule_uid NVARCHAR(64)` BIN2, `rule_title NVARCHAR(512)`, `folder_uid NVARCHAR(64)` BIN2;
  - `team_id NVARCHAR(128) NULL`;
  - `action NVARCHAR(16)`, `CHECK IN ('edit_v1','edit_v2','delete','delete_original')`;
  - `fields NVARCHAR(MAX) NULL`: a JSON array of the changed field names, never their values (NF-6);
  - `reopened_original_uid NVARCHAR(64) NULL` BIN2;
  - `changed_by NVARCHAR(256)`, `changed_at DATETIME2(3)`.
- Index on `(rule_uid, changed_at)`. A trigger `INSTEAD OF UPDATE, DELETE` raises error 50027, "rule_changes is append-only", so records are never changed (ICE-17).
- `DENY SELECT, INSERT, UPDATE, DELETE ON rule_changes TO alerts_bi_reader`.
- **If 026 holds `rule_migrations.original_uid NOT NULL`,** 027 also runs `ALTER COLUMN original_uid NVARCHAR(64) COLLATE Latin1_General_100_BIN2 NULL`. A New v2 rule and a copy found without its original have no original (LM-2, the old tool's `create` rows).
- Head after this task: `027_rule_changes`.

- [ ] **Step 1: Write the failing tests** (upgrade from 026 with rows):
  - an insert works;
  - an `UPDATE` and a `DELETE` each raise 50027;
  - `alerts_bi_reader` can't read it;
  - a `rule_migrations` row with `original_uid NULL` inserts;
  - `check_schema` passes.
- [ ] **Step 2: Run them.** `poetry run pytest tests/engine/integration/test_migration_027_upgrade.py -q -rs`. Expected: FAIL.
- [ ] **Step 3: Write the SQL and the revision file;** change the per-migration files.
- [ ] **Step 4: Run the unit and integration suites,** then `poetry run alerts-bi-admin db setup` on `alerts_bi_test` and on `icecream_local`. Expected: PASS, except the six known failures.
- [ ] **Step 5: Commit** only these files. `feat(db): add 027 rule_changes`.

### Task 2: The stage 4 models, and writes that fail the action

**Files:**
- Modify:
  - `icecream/contract/models.py`, `contract/openapi.json`
  - `icecream/registry/store.py`: `record_migration` raises; add `undo_migration` and `mark_original_deleted`
  - `tests/fakes.py`, `tests/contracts/registry_contract.py`
- Create: `icecream/audit.py`, `icecream/actions/__init__.py`, `icecream/actions/errors.py`, `icecream/actions/payloads.py`
- Test: `tests/integration/test_audit_sql.py`, `tests/test_action_errors.py`

**Interfaces:**
- Produces:
  - **Models:**
    - `RuleForm {rule: RuleRow, folder: FolderRef, values: dict[str, str | None], carried: list[str], updated: str, alerts: list[AlertRef], policy: str | None}`;
    - `MigrateIn {team: str, values: dict[str, str], policy: str, folder_url: str | None, delete_original: bool, updated: str}`;
    - `Migrated {copy: RuleRef, copy_url: str, folder: FolderRef, original_deleted: bool, warning: str | None}`;
    - `CreateIn {team, folder_url: str | None, title: str | None, values: dict[str, str], policy: str | None}`;
    - `Created {rule: RuleRef, url: str, folder: FolderRef}`;
    - `EditIn {team, values: dict[str, str], policy: str | None, updated: str}`;
    - `Saved {rule: RuleRow, state: State, previous: State}`;
    - `Deleted {deleted: RuleRef, folder: FolderRef, alerts: int, reopened_original: RuleRef | None}`.
  - `RegistryStore.record_migration(...) -> int` (the row id) now raises `RegistryUnavailable` on failure. Also `undo_migration(id) -> None` and `mark_original_deleted(id) -> None`.
  - **`class RuleChanges(pool)`:** `record(rule_uid, rule_title, folder_uid, team_id, action, fields: list[str] | None, by, reopened_original_uid=None) -> None`. It raises on failure. There is no update or delete method.
  - **`class ActionError(Exception)`:** `status: int`, `error: str`, `message: str`, `fields: dict[str, str] | None`. One handler in `main.py` turns it into the error body.
  - `payloads.build_labels(schema: StandardSchema, values: Mapping[str, str], policy: str) -> tuple[dict[str, str], dict[str, str]]`, a port of the frontend's `buildRulePayload` (`src/utils/ruleHelpers.ts:39`): label fields go to labels and annotation fields to annotations; `labels[policy] = "true"`; `labels["Send-Alert"] = "true"`; empty values are dropped.
  - `payloads.check_values(schema, values) -> None`. It raises 400 `missing_fields` with "Fill in the required fields: a, b." when required fields are empty, or 400 `invalid_values` with `fields` from `invalid_values` (MG-6).

- [ ] **Step 1: Write the failing tests.**
  - `test_record_migration_failure_raises` (contract suite, SQL and fake).
  - `test_rule_changes_append_only`: the class has no update or delete; SQL refuses both.
  - `test_build_labels_equals_frontend`: the cases of `src/utils/ruleHelpers.test.ts` give the same labels and annotations.
  - `test_missing_fields_message`: `"Fill in the required fields: component, severity."`.
  - `test_error_body`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement;** move the two payload builders and update the legacy imports.
- [ ] **Step 4: Run all the checks.** Expected: PASS.
- [ ] **Step 5: Commit.** `Make registry and audit writes fail the action`.

### Task 3: Resolve a URL, the folder page and the form

**Files:**
- Create: `icecream/actions/reads.py`
- Modify: `icecream/routes/rules_api.py` (`POST /api/rules/resolve`, `GET /api/folders/{uid}/rules`, `GET /api/rules/{uid}/form`)
- Test: `tests/integration/test_action_reads.py`

**Interfaces:**
- **`resolve(url, caller) -> Resolved`** (MG-2, mock `loadTarget`). It accepts a rule URL (`/alerting/grafana/<uid>`), a bare UID (`^[\w-]+$`) or a folder URL (`parse_folder_url`):
  - **Refusals:**
    - empty: 400 `empty` "Paste the URL of a rule or a folder from Grafana.";
    - anything else: 400 `not_grafana` "That isn't a Grafana alert rule or folder URL. Copy it from the rule's page in Grafana.";
    - a folder without View: 403 "This folder requires Grafana folder access.";
    - a rule without View: 403 "This rule requires Grafana folder access.".
  - **A rule missing from the cache** is read from Grafana with `get_rule` and `put` into the cache. A 404 there answers 404 `rule_deleted` "This rule was deleted.".
  - **A migrated v1 rule:** 409 `already_migrated` `“<title>” was already migrated on <d MMM yyyy>.`.
  - **Otherwise** `Resolved` with `schema`; a v2 rule opens Edit (ED-1).
- **`folder_rules(folder_uid, team, caller) -> FolderRules`** (MG-9). `FolderRules` gains `v1_left: int` and `v1_migrated: int`.
  - **v1:** the rules not migrated, in the mock's `FOLDER_ORDER` (Ready to migrate, Review, Fix the noise, Delete), then the migrated ones with `MigrationRef`.
  - **v2:** by title, with `new` and `copy_of`.
  - States are the team's (`TeamRules`).
  - **Refusals:** 403 without View; 404 for an unknown folder.
- **`rule_form(uid, team, caller) -> RuleForm`:**
  - `values`: the standard's fields from the live rule (`resolve_field_value`). For a v1 rule, `component` is taken from the `object` label when it is set, and `carried` lists it; otherwise `component` is None (MG-6).
  - `alerts`: this week's alerts of the rule (MG-4).
  - `policy`: the team's first v2 operator (MG-5).
  - `updated`: Grafana's `updated`.
  - Reading changes nothing in Grafana (GR-1).

- [ ] **Step 1: Write the failing tests.**
  - Each kind of URL and each refusal.
  - A rule only in Grafana.
  - A rule URL with `?orgId=1#x`.
  - A subfolder URL.
  - No View.
  - Compliance down: the form still loads, with the cached standard.
  - Grafana down: 502 `grafana_unavailable`.
  - The folder page: empty; all migrated; both lanes in order.
  - `test_form_component_from_object`.
  - `test_form_no_object_component_empty`.
  - `test_reads_change_nothing`: respx records no POST, PUT or DELETE.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.** `Resolve URLs and serve the folder page and the form`.

### Task 4: Migrate a rule once

**Files:**
- Create: `icecream/actions/migrate.py`, `icecream/actions/lock.py`
- Modify: `icecream/routes/rules_api.py` (`POST /api/rules/{uid}/migrate`)
- Test: `tests/integration/test_migrate.py`

**Interfaces:**
- Produces:
  - `migration_lock(pool, uid) -> ContextManager[None]`: `sp_getapplock @Resource = 'icecream-migrate:<uid>', @LockMode = 'Exclusive', @LockOwner = 'Session', @LockTimeout = 15000` on its own connection, released on exit. A timeout raises 409 `migration_running` (text to approve).
  - **`migrate(services, caller, uid, body: MigrateIn) -> Migrated`**, in this order:
    1. `check_values` and the destination: `folder_url` None means the original's folder; else `parse_folder_url`, or 400 `folder_url` "Paste the folder's URL from Grafana; it contains /dashboards/f/.".
    2. Take the lock.
    3. Read the original. Gone: 409 `unavailable` "This rule is no longer available for creation or migration.". `updated` differs from `body.updated`: 409 `changed` (GR-6).
    4. A live copy in the registry (`live_migrations`): 409 `already_migrated` `“<title>” was already migrated on <date>.` (GR-4).
    5. Edit on the destination: 403 "The destination requires Grafana folder access.". With `delete_original`, also Edit on the source: 403 "This rule requires Grafana folder access.".
    6. A rule titled `<title>-v2` in the destination (fresh `list_rules_in_folder`): 409 `title_exists` `“<title>-v2” already exists in <folder title>.`. Nothing is overwritten (GR-3).
    7. POST `build_cloned_rule(original, labels, annotations, dest)`. A failure answers 502 `create_failed` "The v2 rule could not be created. The original is still in Grafana.".
    8. `record_migration(..., team_id=body.team, created_via='clone' or 'clone-and-delete', migrated_by=caller.login)`. On failure, DELETE the copy and answer 503 `record_failed` "The v2 rule could not be created. The original is still in Grafana.". If that DELETE fails too, answer 503 `record_and_undo_failed`, naming the copy (text to approve).
    9. Task 5's delete step, when asked.
    10. `RuleCache.put(copy)`; release the lock; answer `Migrated`.
- Migration never reads a check result, whatever the rule's state (MG-3).

- [ ] **Step 1: Write the failing tests** (real SQL; respx Grafana; each step failing in turn).
  - `test_copy_matches_original`: query, condition, group, timing kept; title + `-v2`; labels from the form; annotations merged; folder chosen (GR-1).
  - `test_another_folder`.
  - `test_wrong_value_refused`: nothing POSTed (MG-6).
  - `test_changed_refused`.
  - `test_title_exists_nothing_changes`: the existing rule is unchanged and no record is added.
  - `test_no_destination_edit`.
  - `test_create_fails`.
  - `test_record_fails_copy_deleted`.
  - `test_record_and_undo_fail_names_copy`.
  - `test_two_at_once_one_copy`.
  - `test_copy_deleted_later_can_migrate_again` (LM-1).
  - `test_rule_in_delete_lane_migrates` (MG-3).
  - `test_logs_no_values`: `caplog` holds no label value and no token.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.** `Migrate a rule once, with every step checked`.

### Task 5: Migrate a rule and delete the original

**Files:**
- Modify: `icecream/actions/migrate.py`
- Test: `tests/integration/test_migrate_and_delete.py`

**Interfaces:**
- With `delete_original`, after step 8 of Task 4:
  - DELETE the original;
  - `mark_original_deleted(row_id)`;
  - `RuleChanges.record(action='delete_original', by=caller.login)`;
  - `RuleCache.drop(original)`.
- **When something fails:**
  - the DELETE fails: answer 200 with `original_deleted=False` and `warning` "The v2 rule was created. The original was not deleted." (GR-5). The copy and its record stay.
  - `mark_original_deleted` or the audit fails after the DELETE: answer 200 with `original_deleted=True` and log the failure by row id. Grafana and the copy are right, and Migrated is decided live (LM-1).
- The original is deleted only after the copy and its record exist (GR-1, ED-7).
- An original that is already gone at step 3 answers 409 `unavailable`.

- [ ] **Step 1: Write the failing tests.**
  - `test_deleted_after_copy_and_record`: the order of the respx calls and the SQL rows.
  - `test_no_source_edit_nothing_made`.
  - `test_delete_fails_warning`.
  - `test_record_update_fails_still_deleted`.
  - `test_original_already_gone`.
  - `test_original_shows_migrated_and_keeps_rule`: the rules plan's rule page for the original shows Migrated (RS-3).
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.** `Delete the original only after the copy and its record exist`.

### Task 6: Create a v2 rule

**Files:**
- Create: `icecream/actions/create.py`
- Modify: `icecream/routes/rules_api.py` (`POST /api/rules`)
- Test: `tests/integration/test_create_rule.py`

**Interfaces:**
- **`create_rule(services, caller, body: CreateIn) -> Created`** (NW-1), checking in the mock's order:
  1. no usable `folder_url`: 400 `folder_url` "Paste the folder's URL from Grafana; it contains /dashboards/f/.";
  2. an empty title: 400 `title` "Give the rule a title.";
  3. no policy: 400 `policy` "Choose a notification policy.";
  4. then `check_values`;
  5. Edit on the folder: 403 "The destination requires Grafana folder access.";
  6. the same title in the folder: 409 `title_exists`;
  7. POST `build_skeleton_rule`;
  8. `record_migration(original_uid=None, original_title=title, created_via='create', team_id=body.team)`, with the same undo as Task 4;
  9. `RuleCache.put`.
- The rule then shows **new** on Rules, also in a folder the team did not add (RU-2, LM-2).

- [ ] **Step 1: Write the failing tests.**
  - Each missing part in order.
  - No Edit.
  - Title taken.
  - Record fails, so the rule is deleted.
  - `test_new_rule_listed_outside_team_folders`: the rules plan's Rules route lists it under Not in your folders with `new`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.** `Create a v2 rule`.

### Task 7: Save edits of v1 and v2 rules

**Files:**
- Create: `icecream/actions/edit.py`
- Modify: `icecream/routes/rules_api.py` (`PUT /api/rules/{uid}`)
- Test: `tests/integration/test_edit_rule.py`

**Interfaces:**
- `V1_FIELDS = ("message", "Runbook_url", "application", "severity", "node_name", "environment")`. `message` is an annotation, `Runbook_url` an annotation, the rest labels (the mock's `V1_FIELDS`).
- **`edit_rule(services, caller, uid, body: EditIn) -> Saved`:**
  - **v1** (ED-3):
    - only `V1_FIELDS` are read from `values`; any other key is 400;
    - a message empty after trimming: 400 `message` "The message can't be empty.";
    - the new labels are the old labels with only these keys changed; an emptied optional field is removed; `object`, `component` and every other label stay;
    - `sends_to_v2(new labels)` true: 400 `would_be_v2` (text to approve);
    - `invalid_values` on the changed fields.
  - **v2** (ED-2):
    - `check_values` on the merged result;
    - a changed `policy` replaces the old `Appchi - …` label;
    - the title never changes.
  - **Both, in order:**
    1. Edit on the folder (403 "This rule requires Grafana folder access.");
    2. read the rule and compare `updated` (409 `changed`, GR-6);
    3. PUT;
    4. `RuleChanges.record(action='edit_v1' or 'edit_v2', fields=<changed names>)`, whose failure answers 503 `record_failed` "Saved in Grafana, but the change was not recorded." (text to approve);
    5. `RuleCache.put`;
    6. answer `Saved` with the state before and after (from `TeamRules`).

- [ ] **Step 1: Write the failing tests.**
  - `test_v1_edit_keeps_other_labels`: `object`, `component` and a `Team` label with capitals stay.
  - `test_v1_edit_cannot_switch_to_v2`.
  - `test_empty_message`.
  - `test_emptied_optional_removed`.
  - `test_v2_policy_change_replaces_label`.
  - `test_template_and_quotes_kept`: `{{ $labels.instance }} "x"` is saved exactly.
  - `test_changed_meanwhile`.
  - `test_no_edit_right`.
  - `test_record_fails`.
  - `test_audit_has_names_not_values`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit.** `Save edits of v1 and v2 rules`.

### Task 8: Delete a rule

**Files:**
- Create: `icecream/actions/delete.py`
- Modify: `icecream/routes/rules_api.py` (`DELETE /api/rules/{uid}?team=`)
- Test: `tests/integration/test_delete_rule.py`

**Interfaces:**
- **`delete_rule(services, caller, uid, team) -> Deleted`** (ED-7). The confirmation is the frontend's; there is no pause here. In order:
  1. Edit on the folder (403);
  2. read the rule: gone gives 404 `rule_deleted` "This rule was deleted.";
  3. DELETE: a refusal answers 502 `delete_failed` (text to approve) and changes nothing;
  4. `RuleChanges.record(action='delete', reopened_original_uid=<original when this was a live copy>)`;
  5. `RuleCache.drop`.
- `Deleted.alerts` is the team's alerts of the rule in the latest week. `reopened_original` is the original that loses Migrated (LM-1).
- The rule leaves Rules and the Action plan at once, and its alerts stay in the weekly numbers as Rule deleted (WK-10).

- [ ] **Step 1: Write the failing tests.**
  - v1.
  - v2.
  - `test_delete_copy_reopens_original`: the original reads not migrated on the next Rules read.
  - `test_delete_copy_of_deleted_original`.
  - No right.
  - Already gone.
  - Grafana refuses.
  - `test_shared_rule_two_teams`: both teams see it as Deleted, and its rule page answers "This rule was deleted.".
  - Audit failure after the DELETE answers 200 and logs it.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all the checks and both suites.** Expected: PASS.
- [ ] **Step 5: Commit.** `Delete a rule after confirmation, with the audit`.

## Requirement coverage

NF-6, GR-1 audit (Tasks 1, 2, 7, 8). MG-2, MG-9, ED-1 (Task 3). GR-1 to GR-6, MG-3, MG-6, LM-1 (Tasks 4, 5). RS-3, ED-7 (Tasks 5, 8). NW-1, RU-2, LM-2 (Task 6). ED-2, ED-3 (Task 7). WK-10, RP-3 (Task 8).

## Texts to approve

- 409 `migration_running`: "Someone is migrating this rule right now. Try again in a moment."
- 409 `changed` (GR-6): "This rule changed in Grafana after you opened it. Load it again to see the changes."
- 503 `record_and_undo_failed`: "The v2 rule “<title>” was created in Grafana but could not be recorded or removed. Delete it in Grafana, then try again."
- 400 `would_be_v2` (ED-3): "This edit would send the rule to Appchi V2. Migrate the rule instead."
- 503 `record_failed` on an edit: "Saved in Grafana, but the change was not recorded."
- 502 `delete_failed`: "Grafana did not delete the rule. Nothing changed."

## Not in this plan

- **Check fixed** (`/fixed-checks` routes stay 501) and **ED-5/ED-6** save checks: ICE-19.
- **The forms, the queue and the screens:** `2026-12-02-icecream-frontend-actions.md`.
- **Removing the legacy routes** in `routes/rules.py`: after ICE-18, when nothing calls them.
