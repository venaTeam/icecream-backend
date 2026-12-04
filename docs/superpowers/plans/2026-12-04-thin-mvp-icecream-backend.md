# Thin Icecream MVP (icecream-backend) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every list, count, plan, tab and assistant team view is built from SQL only; Grafana is read one rule, one folder or one rule group at a time on a person's action; plus the thin V2 subset (forced operator, fixes, pace, weekly review).

**Architecture:** The hub `load_team_rules` drops `RuleCache` and reads `icecream_alerts`, `rule_migrations` and `rule_changes`; a new label read names each fired rule by its newest alert's message and groups lists by application. Opened pages and actions go through one helper, `open_rule` (`get_rule`, View, `get_folder`). The list methods of `GrafanaClient` are deleted, so no path can reach them; the V2 pieces are ported from tag `backup/2026-12-04-v2-acceleration` (`88901d1`) without anything that reads admin migration 028.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, httpx, SQLAlchemy Core + pymssql (`alerts_bi_shared` pools), pytest + respx (+ integration on SQL Server), ruff, strict mypy.

**Spec:** `alerts-bi-design` worktree `alerts-bi-design-assistant`, `docs/superpowers/specs/2026-12-04-thin-mvp-design.md` (binding). Call sites with line numbers: `2026-12-04-thin-mvp-inventory.md` beside it (at `edc32d3`). Texts and behaviour of the ported subset: `2026-12-04-v2-acceleration-design.md` (TX ids, rulings R-9, R-10, R-12). Port ledger: `backups/2026-12-04-v2-acceleration/ledgers/` (rulings R-B3, R-B4, R-B5, R-B16).

## Global Constraints

- Local branch `feat/thin-mvp` from `plan/thin-mvp` (`main` `edc32d3` plus this plan) in `worktrees/icecream-backend-thin`. Commit locally only; **no push**; never touch `dev`, `main` or another person's branch.
- Every commit ends with `Co-Authored-By:` naming the implementing model, then `Claude-Session: https://claude.ai/code/session_013CMevdFjEhSxRLoQSvLWiL`.
- **No big Grafana reads:** no full rule list, no folder sweep, no many rules at once. One request at a time, on a person's action. One rule group is one request.
- **No admin change:** no migration, no change to the weekly run. The MVP runs on admin's schema without `028_v2_acceleration` (`run_icecream_alerts` 024, `rule_migrations` 026, `rule_changes` 027, `teams`/`team_operators`/`team_folders` 023). Nothing reads `rule_drafts`, `rule_sightings`, `team_digests` or `team_defaults`.
- **The operator is forced from the team mapping, never sent in a body** (G-2): the team's first mapped v2 operator by position; none → 400 `no_operator` TX-3 "No v2 operator mapped".
- **G-1:** no Grafana write without a person's click (only `migrate`, `create`, `edit_rule`, `delete_rule`, as today).
- **G-3:** 12M alerts/day. Set-based SQL only, no Python loop over `icecream_alerts` rows; string compares `COLLATE Latin1_General_BIN2`; every new statement has a `plan_check` test proving a seek on `run_id` (or on `ix_rule_changes_rule`); measured with `scripts/benchmark_reads.py` against NF-1 (500 ms Overview and Plan, 750 ms Alerts and Rules).
- **Texts:** approved texts verbatim by TX id. New texts only these two: "Paste a rule URL." and "No alerts fired for this team this week." (the second is the frontend's). No "guess" in model- or user-facing text.
- **Secrets never logged:** logs carry `failure(exc)` (class only); never a token, rule text, label value or alert message.
- Tests in Grafana are respx mocks; `tests/conftest.py`'s `mock` fixture fails any unmocked call. Never use ports :3000, :5180, :8000, :8200 or the shared containers for writes; integration tests use `alerts_bi_test` read-only.
- Fixtures Kafka-style: rules `kafka-broker-down`, `orders-consumer-lag`; applications `payments-api`, `orders-consumer`; components `broker`, `consumer`; operator `Appchi - Kafka-Ops`.
- `tests/assistant/test_boundary.py` stays green: nothing outside `icecream/assistant/` imports it.
- Each task's checks: its tests, then `poetry run pytest -q && poetry run ruff check . && poetry run ruff format --check . && poetry run mypy icecream`. A changed model: `poetry run python -m icecream.contract > contract/openapi.json`, committed (the frontend pulls the committed file).

## Review Focus

1. **A team with no published week:** every screen answers its empty form (Overview `has_rules=False`, Rules `sections=[]`, Alerts `week=None`) with zero Grafana calls — test in Task 2.
2. **A rule whose alerts carry several applications:** it appears once, under its newest alert's application — test in Task 1.
3. **A rule whose newest alert has an empty message:** its label is the rule uid, never blank — test in Task 1.
4. **A copy deleted directly in Grafana:** opening it answers 404 `rule_deleted`; opening its original shows it not migrated, and Migrate is allowed again — test in Task 3.
5. **A pasted folder URL:** Resolve answers 400 `bad_request` "Paste a rule URL." and calls Grafana zero times — test in Task 1.

## Lanes

- Task 1 (contract) first: the frontend's Task 1 pulls its committed `contract/openapi.json`.
- Then Task 2 (the hub). Then three parallel lanes: **opened** Task 3, **team page** Task 4, **assistant** Task 5. Shared files: `icecream/actions/reads.py` (Tasks 3 and 5: Task 5 only imports `open_rule`, so it starts after Task 3's commit of that function, or stubs the import), `icecream/deps.py` (Task 4 adds a field; Task 6 removes one).
- Task 6 (deletions) after 3, 4 and 5.
- Then Tasks 7 and 8 in parallel; they share `icecream/weekly.py`, `tests/integration/test_query_plans.py` and `scripts/benchmark_reads.py` (append-only edits; rebase the second). Task 9 needs 8.

---

### Task 1: Contract, and the server shapes it forces (folder route, can't fire, forced operator, application sections)

**Files:**
- Modify: `icecream/contract/models.py`, `contract/openapi.json`, `tests/test_contract.py` (`PLANNED` 28 → 27)
- Modify: `icecream/states.py` (`Bit.CANT_FIRE` out of `PROBLEM_OF`, `PROBLEM_ORDER`, `DELETE_MASK`; `RuleFacts.cant_fire` gone), `icecream/plan.py` (the can't-fire loop), `icecream/rules.py` (`rules_page` → application sections; `cant_fire` gone from `TeamRules.build`), `icecream/weekly.py` (`RULE_LABELS_SQL`, `RuleLabel`, `rule_labels`)
- Modify: `icecream/routes/rules_api.py` (route `GET /api/folders/{uid}/rules` gone; `policy` out of `MIGRATE_CODES`, `CREATE_CODES`, `EDIT_CODES`, `no_operator` in), `icecream/actions/reads.py` (resolve's folder branch; `folder_rules` gone; `team_operator`), `icecream/actions/write.py` (`forced_operator`, `NO_OPERATOR`; `CHOOSE_POLICY` gone), `icecream/actions/migrate.py`, `icecream/actions/create.py`, `icecream/actions/edit.py`, `icecream/assistant/routes.py` (`CardIn`, `create_from_card`), `icecream/assistant/tools.py:521`, `icecream/assistant/backend.py:366`
- Port: backend `a216c50` + `a517510` (Task 13), as ledger R-B3, R-B4, R-B5
- Test: `tests/test_contract.py`, `tests/test_states.py`, `tests/test_plan.py`, `tests/integration/test_weekly_reader.py`, `tests/integration/test_rules_route.py`, `tests/integration/test_action_reads.py`, `tests/integration/test_migrate.py`, `tests/integration/test_create_rule.py`, `tests/integration/test_edit_rule.py`, `tests/assistant/test_routes.py`, `tests/integration/test_query_plans.py`; fixtures with folders or `cant_fire` (inventory §4)

**Interfaces — Produces** (exact; the frontend plan names the same):

```python
Problem = Literal[...]                       # "cant_fire" removed, the rest unchanged
class RuleRow(BaseModel):                     # + two fields; `title` is the §2 label in lists, the Grafana title on an opened rule
    application: str | None = None
    component: str | None = None
    folder: FolderRef | None                  # description: "None in lists; the rule's folder on an opened rule."
class ApplicationSection(BaseModel): application: str; v1_left: int; migrated: int; v2: int; rules: list[RuleRow]
class RulesPage(BaseModel): counts: dict[State, int]; sections: list[ApplicationSection]; rule_count: int
class RulePage(BaseModel): rule: RuleRow; labels: list[NameValue]; alerts: list[RuleAlert]; what_to_fix: list[Problem]; migration: MigrationInfo; fixes: list[Fix] = []
class Resolved(BaseModel): kind: Literal["rule"]; uid: str; schema_: SchemaVersion | None = Field(alias="schema"); migrated: MigrationRef | None
class AlertsPage(BaseModel): ...                # `omitted_folders` removed
class RuleSettings(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    for_: str | None = Field(default=None, alias="for")
    no_data_state: Literal["NoData", "Alerting", "OK", "KeepLast"] | None = None
    exec_err_state: Literal["Error", "Alerting", "OK", "KeepLast"] | None = None
class Fix(BaseModel): problem: Problem; settings: RuleSettings; share: int | None = None; updated: str
class Side(BaseModel): ...; migrated_this_week: int = 0; done_by: date | None = None
class EditIn(BaseModel): team: str; values: dict[str, str]; updated: str; settings: RuleSettings | None = None
class MigrateIn / CreateIn: ...                 # `policy` removed (extra keys ignored, R-B4)
class RuleForm(BaseModel): ...; policy: str | None   # description: "The operator the server will use: a v2 rule's own, else the team's first mapped. Read-only."
```

Removed: `FolderSection`, `FolderRules`, `RulesPage.as_of/stale/omitted_folders`, `RulePage.as_of/stale`. No `Plan.steps` (Task 9 keeps steps inside the assistant tool).

Server: `team_operator(team: TeamRecord) -> str | None` in `actions/reads.py`; `forced_operator(team: TeamRecord) -> str` in `actions/write.py` (raises 400 `no_operator` `NO_OPERATOR = "No v2 operator mapped"`). Edit keeps a v2 rule's own operator label and never changes it (R-B3). `CardIn` drops a `policy` key in a `model_validator(mode="before")` so cards shown before this change still create. `PASTE_A_RULE_URL = "Paste a rule URL."` in `actions/reads.py`.

Labels: `@dataclass(frozen=True) class RuleLabel: rule_uid: str; application: str; component: str; message: str; alert_schema: str`; `WeeklyReader.rule_labels(run_id: str) -> dict[str, RuleLabel]`. `RULE_LABELS_SQL`: over `icecream_alerts WHERE run_id = :run_id AND rule_uid IS NOT NULL`, `ROW_NUMBER() OVER (PARTITION BY rule_uid ORDER BY last_seen DESC, alert_id DESC)`, keep `n = 1`. `label_of(label: RuleLabel) -> str` = the message stripped, else the uid. `rules_page` sections: one per application of the rows' labels, sorted by application, rows by (application, label); per-section counts from the facts as `FolderSection` counted them.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_contract.py
def test_contract_has_no_folder_shapes(schema) -> None:
    assert ("get", "/api/folders/{uid}/rules") not in operations(schema)
    assert {"FolderSection", "FolderRules"}.isdisjoint(schema["components"]["schemas"])
    assert {"as_of", "stale", "omitted_folders"}.isdisjoint(schema["components"]["schemas"]["RulesPage"]["properties"])
    assert "cant_fire" not in schema["components"]["schemas"]["Problem"]["enum"]
def test_no_body_carries_an_operator(schema) -> None:
    for name in ("MigrateIn", "CreateIn", "EditIn"):
        assert "policy" not in schema["components"]["schemas"][name]["properties"]
def test_fix_requires_updated_and_speaks_for() -> None:
    assert Fix.model_fields["updated"].is_required()
    assert RuleSettings.model_validate({"for": "5m"}).for_ == "5m"
# tests/test_states.py
def test_delete_mask_has_no_cant_fire() -> None: assert not hasattr(Bit, "CANT_FIRE")
# tests/integration/test_weekly_reader.py (SQL Server)
def test_rule_with_two_applications_sits_under_its_newest_alert() -> None:   # Review Focus 2
    # kafka-broker-down: an older alert of payments-api, a newer one of orders-consumer
    assert reader.rule_labels(RUN)["kafka-broker-down"].application == "orders-consumer"
def test_empty_message_labels_the_rule_by_uid() -> None:                     # Review Focus 3
    assert label_of(reader.rule_labels(RUN)["orders-consumer-lag"]) == "orders-consumer-lag"
# tests/integration/test_rules_route.py
def test_rules_sections_are_applications_sorted() -> None:
    assert [s["application"] for s in body["sections"]] == ["orders-consumer", "payments-api"]
    assert body["sections"][0]["rules"][0]["folder"] is None and body["sections"][0]["rules"][0]["component"] == "consumer"
# tests/integration/test_action_reads.py
def test_resolve_refuses_a_folder_url(mock) -> None:                          # Review Focus 5
    r = client.post("/api/rules/resolve", json={"url": f"{GRAFANA}/dashboards/f/kafka-ops/"})
    assert (r.status_code, r.json()["code"], r.json()["message"]) == (400, "bad_request", "Paste a rule URL.")
    assert mock.calls.call_count == 0
# tests/integration/test_migrate.py, test_create_rule.py, test_edit_rule.py (ported from a216c50, a517510)
def test_body_policy_is_ignored_and_the_first_mapped_operator_written() -> None:  # body "Appchi - other"
def test_team_without_operator_is_400_no_operator_and_nothing_written() -> None:  # "No v2 operator mapped"; no POST
def test_edit_keeps_the_rules_own_operator() -> None:                             # v2 labelled "Appchi - Kafka-Ops" stays
# tests/assistant/test_routes.py
def test_old_card_with_policy_still_creates_with_the_forced_operator() -> None:
# tests/integration/test_query_plans.py
@pytest.mark.plan_check
def test_rule_labels_seeks_run_id() -> None:
```

- [ ] **Step 2: Run** `poetry run pytest tests/test_contract.py tests/test_states.py tests/assistant/test_routes.py -v` and, with SQL Server, `poetry run pytest -m integration tests/integration/test_weekly_reader.py tests/integration/test_action_reads.py tests/integration/test_migrate.py -v` — Expected: FAIL.
- [ ] **Step 3: Change the models; delete the folder route, `folder_rules` and the can't-fire entries; port Task 13; add the label read and the application sections.** Resolve: `parse_folder_url(value, ...)` or a folder-shaped value → `ApiError(400, "bad_request", PASTE_A_RULE_URL)` before any Grafana call. `RulesPage` no longer reads the snapshot's `as_of`; titles in list rows come from `label_of`. Regenerate `contract/openapi.json`. Rewrite only the fixtures the tests above break (folders, `cant_fire`, `policy`).
- [ ] **Step 4: Run** the full checks and both integration commands — Expected: PASS (History's two v1/v2 plan tests fail on `main` too; leave them).
- [ ] **Step 5: Commit** `git commit -m "Contract: application sections, no folder route, no can't fire, operator forced from the team"`.

---

### Task 2: The hub from SQL only, and the list screens with no Grafana call

**Files:**
- Create: `icecream/grafana/live_rule.py` (`LiveRule` and `live_rule(raw)`, moved from `rule_cache.py`, which imports them until Task 6), `tests/integration/test_screens_read_no_grafana.py`
- Modify: `icecream/rules.py` (`load_team_rules`, `TeamRules`, `OpenedRule`; `viewable`, `viewable_uids`, `named_uids`, `visible_uids`, `omitted_folders` gone), `icecream/audit.py` (`deleted_uids`), `icecream/overview.py`, `icecream/plan.py`, `icecream/weekly.py` (`ALERTS_SQL` loses `:visible`, `:title_uids` and `shown`; `LOUDEST_SQL` loses `:visible`), `icecream/routes/weekly.py`, `icecream/routes/teams.py` (`team_rules`), every caller of `load_team_rules` (`actions/reads.py`, `actions/edit.py`, `actions/delete.py`, `assistant/backend.py`)
- Modify: `scripts/benchmark_reads.py` (no `list_rules` mock; the Grafana mock must see zero calls), `docs/performance/icecream-reads.md` (a run 4 table)
- Test: `tests/test_team_rules.py`, `tests/test_overview.py`, `tests/test_plan.py`, `tests/integration/test_overview_route.py`, `tests/integration/test_plan_route.py`, `tests/integration/test_alerts_route.py`, `tests/integration/test_tabs.py`, `tests/integration/test_audit_sql.py`, `tests/integration/test_query_plans.py`

**Interfaces:**
- Consumes: Task 1's `RuleLabel`, `WeeklyReader.rule_labels`, `label_of`; `live_migrations(rows, live_uids) -> LiveMigrations`; `RegistryStore.created_by_team`, `originals_of_team`.
- Produces:
  - `@dataclass(frozen=True) class OpenedRule: rule: LiveRule; raw: Mapping[str, Any]; folder: FolderRef | None` (in `icecream/rules.py`)
  - `async def load_team_rules(services: Services, team: TeamRecord, week: date | None, app: str | None = None, *, opened: OpenedRule | None = None) -> tuple[TeamRules, list[RuleGroup], Week | None]`
  - `TeamRules.label(uid: str) -> RuleLabel | None`, `TeamRules.title(uid: str) -> str` (the opened rule's Grafana title, else `label_of`, else the registry title, else the uid)
  - `RuleChanges.deleted_uids(uids: Collection[str]) -> set[str]` (`action = 'delete'`; `OPENJSON` of the uids hash-joined to `rule_changes` by `rule_uid COLLATE Latin1_General_BIN2`, seek on `ix_rule_changes_rule`)

Rules of the hub (spec §1): the team's rules are the `rule_uid`s fired in the chosen week, plus the opened rule. `migrated` = a registry row with a `created_uid` not in `deleted_uids`; `deleted` = `deleted_original` or in `deleted_uids`; `schema` = the opened rule's, else `_schema_of(latest groups)`, else the label's `alert_schema`. Overview: `v1_left` = fired v1 not migrated; `migrated_all_time` = `originals_of_team` rows with a `created_uid` not in `deleted_uids`; `has_rules` = any fired rule. Plan, Alerts and Tabs: every rule is visible, and plan cards and the Alerts rule filter take `TeamRules.title` (§2); the Alerts search keeps its message, application and component match, only its title arm goes. Opened pages keep working in this task by passing an `OpenedRule` built from what they read today; Task 3 replaces that.

- [ ] **Step 1: Write the failing tests**

```python
# tests/integration/test_screens_read_no_grafana.py (SQL Server; respx counts every Grafana route)
SCREENS = ["rules", "overview", "plan", "alerts", "tabs", "weeks"]
@pytest.mark.parametrize("screen", SCREENS)
def test_screen_makes_no_grafana_request(screen, grafana) -> None:
    assert client.get(f"/api/teams/{TEAM}/{screen}").status_code == 200
    assert grafana.calls_after_login == 0
@pytest.mark.parametrize("screen", SCREENS)
def test_screens_answer_empty_without_a_published_week(screen, grafana) -> None:   # Review Focus 1
    r = client.get(f"/api/teams/{NO_WEEK_TEAM}/{screen}")
    assert r.status_code == 200 and grafana.calls_after_login == 0
def test_overview_empty_team_has_no_rules() -> None:
    assert overview(NO_WEEK_TEAM)["side"]["v1_left"] == 0 and overview(NO_WEEK_TEAM)["has_rules"] is False
# tests/test_team_rules.py
def test_copy_icecream_deleted_is_not_migrated() -> None:
def test_original_icecream_deleted_is_deleted() -> None:
def test_rule_that_did_not_fire_is_not_listed() -> None:
def test_opened_rule_is_included_with_its_grafana_title() -> None:
# tests/integration/test_overview_route.py
def test_migrated_all_time_skips_copies_icecream_deleted() -> None:
# tests/integration/test_query_plans.py
@pytest.mark.plan_check
def test_deleted_uids_seeks_the_rule_index() -> None:
```

- [ ] **Step 2: Run** `poetry run pytest -m integration tests/integration/test_screens_read_no_grafana.py -v` — Expected: FAIL (the screens call the rule list).
- [ ] **Step 3: Implement the hub and the screen changes** with the signatures above. `TeamRules.build` loses its `snapshot` parameter and takes `labels: Mapping[str, RuleLabel]`, `deleted: Collection[str]`, `opened: OpenedRule | None`.
- [ ] **Step 4: Run** the full checks, `-m integration`, `-m plan_check` — Expected: PASS.
- [ ] **Step 5: Measure** (local `alerts_bi_test`, nothing else using it): `poetry run python scripts/benchmark_reads.py --requests 400 --concurrency 8 --output out/icecream-reads.json`. Expected: p95 within NF-1 (500 ms Overview and Plan, 750 ms Alerts and Rules) and 0 Grafana calls; record the table as run 4 in `docs/performance/icecream-reads.md`.
- [ ] **Step 6: Commit** `git commit -m "Hub: the team's rules from SQL only; list screens make no Grafana request"`.

---

### Task 3: Opened pages and actions: one rule at a time

**Files:**
- Modify: `icecream/actions/reads.py` (`open_rule`; `rule_form`; `resolve` via `get_rule`; `_live_rule`'s cache path gone), `icecream/rules.py` (`rule_page`), `icecream/routes/rules_api.py`, `icecream/routes/weekly.py` (`alert`), `icecream/alerts.py`, `icecream/actions/edit.py` (`_row`, cache put/drop), `icecream/actions/delete.py` (`_reopened`, folder title), `icecream/actions/write.py` (`refuse_taken_title`, `cache_answer`, `undo_rule`), `icecream/actions/migrate.py`, `icecream/actions/create.py`, `icecream/grafana/client.py` (`group_path`, `get_rule_group`, `rule_group_interval` moved from `icecream/assistant/grafana.py`; `AssistantGrafana` inherits them)
- Test: `tests/integration/test_rule_page.py`, `tests/integration/test_alert_page.py`, `tests/integration/test_edit_rule.py`, `tests/integration/test_delete_rule.py`, `tests/integration/test_migrate.py`, `tests/integration/test_create_rule.py`, `tests/integration/test_action_reads.py`, `tests/test_grafana_client.py`

**Interfaces:**
- Consumes: Task 2's `OpenedRule`, `load_team_rules(..., opened=)`, `live_rule(raw)`.
- Produces:
  - `async def open_rule(services: Services, caller: Caller, uid: str, *, with_folder: bool = True) -> OpenedRule` — `get_rule` (Grafana 404 → `ApiError(404, "rule_deleted", ...)` as today), View check on its folder (403 `folder_access`), `get_folder` title when `with_folder`.
  - `GrafanaClient.get_rule_group(folder_uid: str, group: str) -> list[dict[str, Any]]` (404 → `[]`); `GrafanaClient.rule_group_interval(folder_uid: str, group: str) -> int`.
  - `refuse_taken_title(services: Services, folder_uid: str, group: str, folder_title: str, title: str) -> None` — one `get_rule_group` request.

The rule page always answers for the opened rule (no 404 `not_found` for a rule outside the team); its `migrated` and badge come from `live_copy` (one `get_rule` per recorded copy). The alert page reads its rule once with `open_rule(..., with_folder=False)`; a Grafana 404 gives `rule: None`. Form, Edit's returned row and Delete build their row with `load_team_rules(..., opened=)`. Delete's reopened check: `get_rule` on the original plus `live_copy`. Nothing calls `rule_cache.put` or `drop`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/integration/test_rule_page.py
def test_rule_page_reads_one_rule_its_folder_and_its_copies(mock) -> None:
    assert [c.request.url.path for c in mock.calls] == [
        f"/api/v1/provisioning/alert-rules/{UID}", f"/api/access-control/folders/{FOLDER}",
        f"/api/folders/{FOLDER}", f"/api/v1/provisioning/alert-rules/{COPY}"]
def test_copy_deleted_in_grafana_answers_rule_deleted(mock) -> None:          # Review Focus 4
    assert (r.status_code, r.json()["code"]) == (404, "rule_deleted")
def test_original_of_a_copy_deleted_in_grafana_is_not_migrated(mock) -> None:  # Review Focus 4
    assert body["migration"]["migrated"] is None and body["rule"]["state"] != "migrated"
# tests/integration/test_alert_page.py
def test_alert_page_reads_its_rule_once(mock) -> None:
def test_alert_of_a_rule_gone_from_grafana_has_no_rule(mock) -> None:   # rule is None, 200
# tests/integration/test_migrate.py, test_create_rule.py
def test_title_check_reads_only_the_destination_group(mock) -> None:     # one GET .../rule-groups/<group>
def test_taken_title_in_the_group_is_409_title_exists(mock) -> None:
# tests/integration/test_delete_rule.py
def test_delete_copy_reopens_the_original_read_by_uid(mock) -> None:
```

- [ ] **Step 2: Run** `poetry run pytest -m integration tests/integration/test_rule_page.py tests/integration/test_alert_page.py tests/integration/test_migrate.py tests/integration/test_delete_rule.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement `open_rule`, move the group reads to `GrafanaClient`, and switch every opened page and action to them.**
- [ ] **Step 4: Run** the full checks and `-m integration` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Opened pages and actions read one rule, its folder and one rule group"`.

---

### Task 4: Team page folder titles, one folder at a time

**Files:**
- Modify: `icecream/routes/teams.py` (`_folder_titles`), `icecream/grafana/access.py` (`FolderTitles`), `icecream/deps.py` (`Services.folder_titles`), `icecream/main.py`
- Test: `tests/test_teams_folders.py`

**Interfaces:**
- Consumes: `FolderAccess.can_view_all(folder_uids) -> FolderViews`, `GrafanaClient.get_folder(uid) -> str | None`, `Team.titled(titles)`.
- Produces: `class FolderTitles` (`get(folder_uid) -> str | None`, `put(folder_uid, title) -> None`, TTL `VIEW_TTL_SECONDS`, at most `_MAX_ANSWERS`, the clock injected like `ViewCache`); `async def _folder_titles(services: Services, caller: Caller, team: TeamRecord) -> dict[str, str]` — `get_folder` only for the team's folders the caller may View, one request each, cached. A folder the caller can't View keeps its UID as title (as `titled` does today).

- [ ] **Step 1: Write the failing tests**

```python
def test_team_page_reads_each_viewable_folder_once(mock) -> None:
    get_team(); get_team()
    assert folder_title_calls(mock) == {"kafka-ops": 1, "orders": 1}
def test_folder_the_caller_cannot_view_keeps_its_uid(mock) -> None:
    assert titles["payments-private"] == "payments-private" and folder_title_calls(mock).get("payments-private") is None
def test_team_page_never_lists_folders(mock) -> None:   # no /api/search, no /api/folders?…
```

- [ ] **Step 2: Run** `poetry run pytest tests/test_teams_folders.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement `FolderTitles` and `_folder_titles`.**
- [ ] **Step 4: Run** the full checks — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Team page: folder titles one folder at a time after the View check, cached"`.

---

### Task 5: Assistant without folder sweeps

**Files:**
- Modify: `icecream/assistant/tools.py` (`review_folder`, `open_folder_url` gone; `list_known_values`), `icecream/assistant/tool_types.py` (`TOOL_LABELS`), `icecream/assistant/backend.py` (`folder_scan`, `viewable_rules` gone; `known_values`; `migration_target`'s `existing_v2`), `icecream/assistant/routes.py` (`context_search`, `ChatContext.folder_url` gone, `ContextItem.kind`), `icecream/assistant/prompt.py` (folder lines and starters), `icecream/weekly.py` (`KNOWN_VALUES_SQL`, `SEARCH_RULES_SQL`)
- Test: `tests/assistant/test_tools.py`, `tests/assistant/test_backend.py`, `tests/assistant/test_routes.py`, `tests/assistant/test_prompt.py`, `tests/integration/test_weekly_reader.py`, `tests/integration/test_query_plans.py`

**Interfaces:**
- Consumes: Task 1's `RuleLabel`, `label_of`; Task 3's `open_rule`, `GrafanaClient.get_rule_group`; `RegistryStore.created_by_team`, `originals_of_team`.
- Produces:
  - `WeeklyReader.known_values(run_id: str) -> dict[str, list[dict[str, Any]]]` — `{"application": [{"value", "rules"}], "component": [...]}`, one `GROUP BY` statement; `KNOWN_VALUE_FIELDS = ("application", "component")`.
  - `WeeklyReader.search_rules(run_id: str, q: str, limit: int = 20) -> list[RuleLabel]` — fired rules whose newest alert's message, application or component matches `_like(q)`.
  - Context search body `{q: str, team: str}`; answer `{"rules": [{"uid", "title", "meta", "url", "v2"}]}` (`title` = `label_of` or the registry title, `meta` = `"application · component"`); a pasted rule link or uid goes through `open_rule`. `ContextItem.kind: Literal["rule"]`; `ChatContext` has `rule_url`, `items`, `team`.
  - `existing_v2`: the one rule group of the v1 rule (`get_rule_group(folder, ruleGroup)`), looking for `<title>-v2`.

- [ ] **Step 1: Write the failing tests**

```python
def test_review_folder_and_open_folder_url_are_gone() -> None:
    assert {"review_folder", "open_folder_url"}.isdisjoint(tool_names())
def test_known_values_come_from_sql_only(mock) -> None:
    assert set(await backend.known_values()) == {"application", "component"} and mock.calls.call_count == 0
def test_context_search_finds_fired_rules_by_message(mock) -> None:
    assert body == {"rules": [{"uid": "kafka-broker-down", "title": "Broker down", "meta": "payments-api · broker", "url": ANY, "v2": False}]}
    assert mock.calls.call_count == 0
def test_folder_context_is_dropped(mock) -> None:       # {"folder_url": ...} is ignored (StrictBody): no folder read, no folder line in the prompt
def test_existing_v2_reads_one_rule_group(mock) -> None:
@pytest.mark.plan_check
def test_known_values_and_search_seek_run_id() -> None:
```

- [ ] **Step 2: Run** `poetry run pytest tests/assistant -v` — Expected: FAIL.
- [ ] **Step 3: Implement.** The prompt keeps every approved line that does not mention folders.
- [ ] **Step 4: Run** the full checks and `-m plan_check` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Assistant: known values and context search from SQL; no folder review"`.

---

### Task 6: Deletions: legacy routes, status route, seed-registry, RuleCache and the list methods

**Files:**
- Delete: `icecream/routes/rules.py`, `icecream/routes/status.py`, `icecream/registry/seed_all.py`, `icecream/grafana/rule_cache.py`, `tests/test_rule_cache.py`, `tests/test_seed_all.py`, `tests/test_status.py`, and the legacy-route tests
- Modify: `icecream/main.py` (routers, `RuleCache` at :124), `icecream/deps.py` (`Services.rule_cache`), `icecream/__main__.py` (`seed-registry`), `icecream/registry/flags.py` and `icecream/registry/store.py` (`seed_folder`, `compute_migrated_flags`, `is_folder_seeded`, `mark_folder_seeded`, `migrations_for_folder` when nothing else uses them), `icecream/config.py` (`migration_status_token`), the deploy yaml, README and `secrets.example` entries for it, `tests/conftest.py` (`STATUS_TOKEN`), `icecream/assistant/routes.py` (`_bearer_token_matches` moved in from `status.py`), `icecream/grafana/client.py` (`list_rules`, `list_rules_in_folder`, `list_folders` deleted), `tests/test_contract.py` (`test_old_routes_hidden` keeps its list)
- Create: `tests/test_no_big_reads.py`

**Interfaces:** Consumes Tasks 2-5 (no caller left). Produces nothing new.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_no_big_reads.py
def test_client_has_no_list_methods() -> None:
    for name in ("list_rules", "list_rules_in_folder", "list_folders"):
        assert not hasattr(GrafanaClient, name)
def test_no_code_names_a_list_read() -> None:
    pattern = re.compile(r"list_rules|list_folders|/api/search|dash-folder|RuleCache")
    assert [p for p in (ROOT / "icecream").rglob("*.py") if pattern.search(p.read_text())] == []
def test_no_status_route_or_seed_command() -> None:
    assert "/api/rules/migration-status" not in paths(app) and "seed-registry" not in cli_commands()
```

- [ ] **Step 2: Run** `poetry run pytest tests/test_no_big_reads.py -v` — Expected: FAIL.
- [ ] **Step 3: Delete** the files and members above; `import-registry` stays.
- [ ] **Step 4: Run** the full checks — Expected: PASS; `rg "migration_status_token|STATUS_TOKEN|seed-registry" -g '!docs/**'` prints nothing.
- [ ] **Step 5: Commit** `git commit -m "Remove the legacy routes, the status route, seed-registry, RuleCache and Grafana's list reads"`.

---

### Task 7: Port the fixes (V2 Task 8: flapping and stuck, `Fix.updated`)

**Files:**
- Create: `icecream/fixes.py`, `tests/test_fixes.py`, `tests/integration/test_flapping_sql.py`, `tests/integration/test_edit_settings.py`
- Modify: `icecream/weekly.py` (`FLAPPING_SQL`, `flapping`), `icecream/rules.py` (`rule_page` fills `fixes`), `icecream/routes/rules_api.py`, `icecream/actions/edit.py` (`EditIn.settings`), `icecream/assistant/rule_condition.py` (imports `parse_for`, `ConditionError` from `icecream/fixes.py`), `tests/assistant/test_rule_condition.py`, `tests/integration/test_query_plans.py`, `scripts/benchmark_reads.py`
- Port: backend `946a0be` + `388ccb7` + the `Fix.updated` part of the final wave

**Interfaces:**
- Consumes: Task 1's `Fix`, `RuleSettings`, `EditIn.settings`, `RulePage.fixes`; Task 3's `OpenedRule.raw`, `GrafanaClient.rule_group_interval`.
- Produces: `parse_for(value: str) -> int`, `FOR_STEPS = (60, 120, 300, 600, 900)`, `propose_for(...) -> tuple[int, int] | None` (R-9: the first step at or above p80 + interval and above the current `for`), `stuck_settings(rule: Mapping[str, Any]) -> RuleSettings | None` (R-10), `async def rule_fixes(services: Services, raw: Mapping[str, Any], problems: Collection[Problem], run_id: str) -> list[Fix]` — the raw rule the page already read, so no second `get_rule`; `WeeklyReader.flapping(run_id: str, rule_uid: str) -> tuple[int, float, dict[int, int]] | None` (`FLAPPING_SQL`: two `ROW_NUMBER`s, not `PERCENTILE_CONT`).

Edit with `settings`: after the folder Edit check and the 409 `changed` check, apply `for`, `noDataState`, `execErrState`; with `values == {}` it skips the value checks (`388ccb7`). Texts TX-15 to TX-20 are the frontend's.

- [ ] **Step 1: Port the tests** from the tag: `tests/test_fixes.py` (steps, stuck, `parse_for`), `tests/integration/test_flapping_sql.py` (including the equivalence test against Python's p80), `tests/integration/test_edit_settings.py` (settings-only Apply; a stale `updated` is 409 and nothing written), plus:

```python
def test_rule_page_reads_the_rule_once_with_fixes(mock) -> None:     # one alert-rules GET + one rule-group GET
def test_fix_carries_the_rules_updated() -> None:
    assert body["fixes"][0]["updated"] == RAW["updated"]
@pytest.mark.plan_check
def test_flapping_seeks_run_id() -> None:
```

- [ ] **Step 2: Run** `poetry run pytest tests/test_fixes.py -v` and `-m integration tests/integration/test_flapping_sql.py tests/integration/test_edit_settings.py` — Expected: FAIL.
- [ ] **Step 3: Port `icecream/fixes.py` and the `FLAPPING_SQL` read; `rule_fixes` takes the raw rule; Edit applies `settings`.**
- [ ] **Step 4: Run** the full checks, `-m integration`, `-m plan_check`; the benchmark's rule-page row within 750 ms p95 — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Port the rule page's flapping and stuck fixes, applied through Edit"`.

---

### Task 8: Port pace and done-by (V2 Task 9)

**Files:**
- Create: `icecream/progress.py`, `tests/test_progress.py`
- Modify: `icecream/weekly.py` (`MigratedWeek`, `migrated_weeks`), `icecream/overview.py`, `icecream/routes/weekly.py`, `tests/integration/test_overview_route.py`, `tests/integration/test_history.py`
- Port: backend `076c0d1` (without `ready_by_folder`, `Plan.steps` and anything that reads drafts) and the half-up rounding of `da470c4`

**Interfaces:**
- Consumes: Task 1's `Side.migrated_this_week`, `Side.done_by`; Task 2's `TeamRules`.
- Produces: `PACE_WEEKS = 4`; `v1_left(rules: TeamRules) -> int`; `pace(history: Sequence[MigratedWeek], v1_left: int) -> tuple[int, date | None]` (R-12: mean of the last 4 weeks, rounded half up; done-by = newest week end + ceil(left / pace) weeks; `None` when `v1_left` is 0 or the pace is 0, R-B16); `WeeklyReader.migrated_weeks(team_id: str) -> list[MigratedWeek]` (weeks and their migrations, no alert read; counts every `created_via` main has).

- [ ] **Step 1: Port the tests** (`tests/test_progress.py` from the tag minus drafts and steps), plus:

```python
def test_pace_rounds_half_up() -> None:            assert pace(weeks(1, 2, 0, 0), 10)[1] == END + timedelta(weeks=10)
def test_no_done_by_without_progress() -> None:    assert pace(weeks(0, 0, 0, 0), 10) == (0, None)
def test_no_done_by_when_nothing_is_left() -> None: assert pace(weeks(3, 1, 0, 0), 0)[1] is None
def test_overview_side_has_pace(mock) -> None:     # migrated_this_week, done_by; zero Grafana calls
```

- [ ] **Step 2: Run** `poetry run pytest tests/test_progress.py -v` — Expected: FAIL.
- [ ] **Step 3: Port `pace`, `v1_left`, `migrated_weeks`; fill `Side` in `build_overview`.**
- [ ] **Step 4: Run** the full checks, `-m integration`; benchmark Overview within 500 ms p95 — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Port the Overview's pace and done-by"`.

---

### Task 9: Port the weekly review and `team_progress` (V2 Task 11)

**Files:**
- Modify: `icecream/weekly.py` (`VERDICTS_SQL`, `verdicts`), `icecream/progress.py` (`steps`, `team_progress`), `icecream/assistant/backend.py` (`_weekly_review`, `team_progress`), `icecream/assistant/tools.py`, `icecream/assistant/tool_types.py`, `icecream/assistant/prompt.py`, `tests/assistant/helpers.py`, `scripts/benchmark_reads.py`
- Create: `tests/integration/test_verdicts_sql.py`
- Port: backend `a50b521` without drafts and folders
- Test: `tests/assistant/test_backend.py`, `tests/assistant/test_tools.py`, `tests/assistant/test_prompt.py`, `tests/test_progress.py`, `tests/integration/test_query_plans.py`

**Interfaces:**
- Consumes: Task 8's `pace`, `v1_left`, `migrated_weeks`, `PACE_WEEKS`; Task 2's `load_team_rules`, `state_counts`.
- Produces: `WeeklyReader.verdicts(run_id: str, rule_uid: str) -> dict[str, Any]`; `steps(delete_lane: int) -> list[dict[str, Any]]` (`[{"kind": "delete_lane", "count": n}]` when n > 0, else `[]`); `team_progress(rules: TeamRules, history: Sequence[MigratedWeek]) -> dict[str, Any]` (keys `migrated_this_week`, `done_by`, `v1_left`, `recent_weeks`, `steps`); `get_rule_definition`'s `weekly_review`.

Texts verbatim: TX-47 label "Read the team's progress"; TX-48 tool description "The team's migration progress: rules migrated in each recent week, the date it finishes at this pace, and the biggest next step with its size. Read-only."; TX-49 prompt line "get_rule_definition includes weekly_review: the latest weekly review's verdicts on the rule's alerts. When it says the model checked them, use its verdict on the message and the noise and do not judge them again; say the weekly review found it."

- [ ] **Step 1: Port the tests**, plus:

```python
def test_team_progress_makes_no_grafana_request(mock) -> None:
    assert mock.calls.call_count == 0 and set(result) == {"migrated_this_week", "done_by", "v1_left", "recent_weeks", "steps"}
def test_steps_has_only_the_delete_lane() -> None: assert steps(3) == [{"kind": "delete_lane", "count": 3}] and steps(0) == []
def test_texts_are_verbatim() -> None:               # TX-47, TX-48, TX-49
@pytest.mark.plan_check
def test_verdicts_seeks_run_id() -> None:
```

- [ ] **Step 2: Run** `poetry run pytest tests/assistant tests/test_progress.py -v` — Expected: FAIL.
- [ ] **Step 3: Port** the verdicts read, the tool and the prompt line.
- [ ] **Step 4: Run** the full checks, `-m integration`, `-m plan_check` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Port the assistant's weekly review and team_progress"`.

## Self-review

- **Spec coverage:** §1 hub (Tasks 1, 2); §2 labels (1); §3 Rules (1), folder page and Resolve (1), Overview, Plan, Alerts, Tabs (2), History unchanged, Rule page, Alert page, Migrate, Edit, Delete, Create, Form (3), Team page (4), legacy, status, seed-registry (6); §4 one group (3 for the title check and `rule_group_interval`, 5 for `existing_v2`; `collect.py` already reads one group through `AssistantGrafana`, now inherited); §5 assistant (5); §6 port (1 for Task 13, 7, 8, 9). The Grafana rule is pinned twice: Task 6 deletes the list methods and scans the source; Task 2 counts every Grafana call on the six screen routes.
- **028 check:** dropped `ready_by_folder`, `biggest_step`'s folders, `drafts.summaries`, `Plan.steps`, `Step`, digest, sightings, team defaults; `migrated_weeks`, `VERDICTS_SQL` and `FLAPPING_SQL` read only `icecream_alerts`, `icecream_weeks` and `rule_migrations`.
- **Types:** `ApplicationSection`, `RuleRow.application/component`, `Fix.updated`, `RuleSettings.for_` (wire `for`), `Side.migrated_this_week/done_by`, `EditIn.settings`, `Resolved.kind = "rule"` are defined in Task 1 and named identically in the frontend plan. `OpenedRule` (Task 2) is what `open_rule` (Task 3) returns and `rule_fixes` (Task 7) reads `.raw` from.
- **Proportion:** nine tasks; bodies are left to the port commits and the signatures.
- **Handoff:** execution method not chosen; Yarin reviews this plan with the frontend plan.
