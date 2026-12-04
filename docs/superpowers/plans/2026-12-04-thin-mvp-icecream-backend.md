# Thin Icecream MVP (icecream-backend) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** No full Grafana rule list. A team screen reads that team's folders when opened (one ruler GET and one `get_folder` per folder, cached per team for 60 s). Rules that fired from other folders are named from the BI output. Opened pages and actions read one rule at a time. Plus the thin V2 subset: the forced operator, the fixes, pace, and the weekly review.

**Architecture:** The global `RuleCache` (a full list every 30 s) becomes `TeamRuleCache`. It builds the same `Snapshot` from the team's folders only, keeps `put` and `drop`, and keeps the stale fallback. Every existing screen, the folder sections, quiet rules, live Migrated and Deleted, Can't fire and the folder page keep their code; only their data source changes. A new BI label read (`RULE_LABELS_SQL`) names fired rules that the team's folders don't hold. The list methods of `GrafanaClient` are deleted. The V2 pieces are ported from tag `backup/2026-12-04-v2-acceleration` (`88901d1`), without anything that reads admin migration 028.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, httpx, SQLAlchemy Core + pymssql (`alerts_bi_shared` pools), pytest + respx (+ integration on SQL Server), ruff, strict mypy.

**Spec:** worktree `alerts-bi-design-assistant` (commit `e0a86bf`), file `docs/superpowers/specs/2026-12-04-thin-mvp-design.md`. It is binding. **Its closing section "Amendment 2026-12-04 (owner)" overrides the earlier sections where they differ.**
- Call sites: `2026-12-04-thin-mvp-inventory.md` (at `edc32d3`).
- Ported texts and rulings: `2026-12-04-v2-acceleration-design.md` (TX ids, R-9, R-10, R-12).
- Port ledger: `backups/2026-12-04-v2-acceleration/ledgers/` (R-B3, R-B4, R-B5, R-B16).

## Global Constraints

- Local branch `feat/thin-mvp` from `plan/thin-mvp` (`main` `edc32d3` plus this plan), in `worktrees/icecream-backend-thin`. Commit locally only; **no push**; never touch `dev`, `main` or another person's branch.
- Every commit ends with a `Co-Authored-By:` line naming the implementing model, then `Claude-Session: https://claude.ai/code/session_013CMevdFjEhSxRLoQSvLWiL`.
- **No big Grafana reads:**
  - no full rule list, no folder sweep beyond the team's own folders, no many rules at once;
  - one request at a time, on a person's action; one rule group is one request;
  - a team screen reads only that team's folders, one after another: `GET /api/ruler/grafana/api/v1/rules/{folderUID}` plus `get_folder` per folder;
  - those reads are cached per team for 60 s and shared by the team;
  - no background refresh, and nothing is read for teams nobody is viewing.
- **No admin change.** Admin is its current Icecream branch, migrations 001–027 (`run_icecream_alerts` 024, `rule_migrations` 026, `rule_changes` 027, `teams`/`team_operators`/`team_folders` 023). Nothing reads `rule_drafts`, `rule_sightings`, `team_digests` or `team_defaults` (028).
- **The operator is forced from the team mapping, never sent in a body (G-2).** It is the team's first mapped v2 operator, by position. With none mapped: 400 `no_operator`, TX-3 "No v2 operator mapped".
- **G-1:** no Grafana write without a person's click. Only `migrate`, `create`, `edit_rule` and `delete_rule` write, as today.
- **G-3 (12M alerts/day):**
  - set-based SQL only, no Python loop over `icecream_alerts` rows;
  - string compares use `COLLATE Latin1_General_BIN2`;
  - every new statement has a `plan_check` test proving a seek on `run_id` (or on `ix_rule_changes_rule`);
  - measured with `scripts/benchmark_reads.py` against NF-1: 500 ms for Overview and Plan, 750 ms for Alerts and Rules.
- **Texts:** approved texts verbatim, by TX id. No new text: "No alerts fired for this team this week." is not used. No "guess" in model- or user-facing text.
- **Confirmed by Yarin on 2026-12-05:**
  - screen lists show the team's rule titles without the per-person folder View check; opened rules, the folder page and actions keep it;
  - "No alerts fired for this team this week." is not used;
  - a rule that fired from outside the team's folders is never marked Deleted unless Icecream deleted it.
- **Secrets never logged:** logs carry `failure(exc)` (the class only). Never a token, rule text, label value or alert message.
- **Test environment:**
  - Grafana is respx mocks in tests; `tests/conftest.py`'s `mock` fixture fails any unmocked call.
  - Never use ports :3000, :5180, :8000 or :8200, or the shared containers, for writes.
  - Integration tests read `alerts_bi_test` only.
- **Fixtures, Kafka-style:**
  - rules `kafka-broker-down`, `orders-consumer-lag`;
  - folders `kafka-ops`, `orders`;
  - applications `payments-api`, `orders-consumer`;
  - components `broker`, `consumer`;
  - operator `Appchi - Kafka-Ops`.
- `tests/assistant/test_boundary.py` stays green: nothing outside `icecream/assistant/` imports it.
- **Each task's checks:**
  - its own tests;
  - then `poetry run pytest -q && poetry run ruff check . && poetry run ruff format --check . && poetry run mypy icecream`;
  - after a model change, `poetry run python -m icecream.contract > contract/openapi.json`, committed (the frontend pulls the committed file).

## Review Focus

1. **A fired rule that the team's folders don't hold** (it lives in another folder, or was deleted in Grafana). It is listed once, under "Not in your folders":
   - its title is its newest alert's message, with meta `application · component`;
   - if the message is empty, its uid;
   - if its alerts name several applications, the newest alert's.

   Test in Task 2.
2. **Grafana fails on one of the team's folders.** Nothing partial is cached. A team read before gets its last snapshot, `stale=True` (as `RuleCache` did today). A team never read gets 503 `grafana_unavailable`. Test in Task 2.
3. **Two people of a team, or two tabs, open screens at the same moment.** The team's folders are read once. Test in Task 2.
4. **A copy deleted directly in Grafana.**
   - In a team folder, it shows Deleted on the next read.
   - Outside the team's folders, opening it answers 404 `rule_deleted`, and its original's page shows it not migrated.

   Test in Task 3.
5. **A team with no published week.** Its screens answer, quiet rules are listed, and Grafana is read only for the team's folders. Test in Task 2.

## Lanes

- **Task 1 (contract) first.** The frontend's Task 1 pulls its committed `contract/openapi.json`.
- **Then Task 2** (the team cache and the hub).
- **Then Tasks 3 and 4 in parallel.**
  - Task 3 is opened pages and actions; Task 4 is the assistant.
  - They share `icecream/actions/reads.py`. Task 4 only imports `open_rule`, so it starts after Task 3 commits that function.
- **Task 5 (deletions)** after Tasks 3 and 4.
- **Then Tasks 6 and 7 in parallel.**
  - They share `icecream/weekly.py`, `tests/integration/test_query_plans.py` and `scripts/benchmark_reads.py`.
  - Both make append-only edits; the second one rebases.
- **Task 8** needs Task 7.

---

### Task 1: Contract and the forced operator

**Files:**
- Modify: `icecream/contract/models.py`, `contract/openapi.json`, `tests/test_contract.py`
- Modify:
  - `icecream/rules.py` and `icecream/routes/weekly.py`: `omitted_folders` is no longer answered (the computation goes in Task 2);
  - `icecream/routes/rules_api.py`: `policy` out of `MIGRATE_CODES`, `CREATE_CODES` and `EDIT_CODES`; `no_operator` in;
  - `icecream/actions/reads.py`: `team_operator`;
  - `icecream/actions/write.py`: `forced_operator` and `NO_OPERATOR`; `CHOOSE_POLICY` goes;
  - `icecream/actions/migrate.py`, `icecream/actions/create.py`, `icecream/actions/edit.py`;
  - `icecream/assistant/routes.py`: `CardIn` and `create_from_card`;
  - `icecream/assistant/tools.py:521` and `icecream/assistant/backend.py:366`: use `team_operator`.
- Port: backend `a216c50` + `a517510` (V2 Task 13), per ledger R-B3, R-B4 and R-B5.
- Test:
  - `tests/test_contract.py`;
  - `tests/integration/test_migrate.py`, `tests/integration/test_create_rule.py`, `tests/integration/test_edit_rule.py`;
  - `tests/assistant/test_routes.py`;
  - the fixtures that carry `policy`.

**Interfaces — Produces** (exact; the frontend plan uses the same names):

```python
class RuleRow(BaseModel):                     # + two defaulted fields, from the BI output (Task 2 fills them)
    application: str | None = None
    component: str | None = None
class RulesPage / AlertsPage: ...             # `omitted_folders` removed; `as_of`, `stale`, `FolderSection`, `FolderRules`, `Resolved`, `Problem` unchanged
class RuleSettings(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    for_: str | None = Field(default=None, alias="for")
    no_data_state: Literal["NoData", "Alerting", "OK", "KeepLast"] | None = None
    exec_err_state: Literal["Error", "Alerting", "OK", "KeepLast"] | None = None
class Fix(BaseModel): problem: Problem; settings: RuleSettings; share: int | None = None; updated: str
class RulePage(BaseModel): ...; fixes: list[Fix] = []
class Side(BaseModel): ...; migrated_this_week: int = 0; done_by: date | None = None
class EditIn(BaseModel): team: str; values: dict[str, str]; updated: str; settings: RuleSettings | None = None
class MigrateIn / CreateIn: ...               # `policy` removed (extra keys ignored, R-B4)
class RuleForm(BaseModel): ...; policy: str | None   # description: "The operator the server will use: a v2 rule's own, else the team's first mapped. Read-only."
```

- There is no `Plan.steps`; Task 8 keeps the steps inside the assistant tool. `PLANNED` stays at 28.
- New server functions:
  - `team_operator(team: TeamRecord) -> str | None`, in `actions/reads.py`;
  - `forced_operator(team: TeamRecord) -> str`, in `actions/write.py`.
- Edit keeps a v2 rule's own operator label (R-B3).
- `CardIn` drops a `policy` key in a `model_validator(mode="before")`, so a card shown before this change still creates.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_contract.py
def test_no_body_carries_an_operator(schema) -> None:
    for name in ("MigrateIn", "CreateIn", "EditIn"):
        assert "policy" not in schema["components"]["schemas"][name]["properties"]
def test_lists_have_no_omitted_folders(schema) -> None:
    for name in ("RulesPage", "AlertsPage"):
        assert "omitted_folders" not in schema["components"]["schemas"][name]["properties"]
def test_new_fields_default_and_fix_requires_updated() -> None:
    assert RuleRow.model_fields["application"].default is None and RulePage.model_fields["fixes"].default == []
    assert Fix.model_fields["updated"].is_required() and RuleSettings.model_validate({"for": "5m"}).for_ == "5m"
# tests/integration/test_migrate.py, test_create_rule.py, test_edit_rule.py (ported from a216c50, a517510)
def test_body_policy_is_ignored_and_the_first_mapped_operator_written() -> None:  # the body sends "Appchi - other"
def test_team_without_operator_is_400_no_operator_and_nothing_written() -> None:  # "No v2 operator mapped"; no POST
def test_edit_keeps_the_rules_own_operator() -> None:
# tests/assistant/test_routes.py
def test_old_card_with_policy_still_creates_with_the_forced_operator() -> None:
```

- [ ] **Step 2: Run the tests; expect FAIL.**
  - `poetry run pytest tests/test_contract.py tests/assistant/test_routes.py -v`
  - with SQL Server: `poetry run pytest -m integration tests/integration/test_migrate.py tests/integration/test_create_rule.py tests/integration/test_edit_rule.py -v`
- [ ] **Step 3: Change the models, port Task 13, and regenerate `contract/openapi.json`.**
- [ ] **Step 4: Run the full checks and both integration commands; expect PASS.** History's two v1/v2 plan tests also fail on `main`; leave them.
- [ ] **Step 5: Commit** `git commit -m "Contract: BI meta on rows, V2 fields, operator forced from the team"`.

---

### Task 2: The team's folders, read when a screen opens; fired rules from elsewhere named from the BI output

**Files:**
- Modify `icecream/grafana/rule_cache.py`:
  - `RuleCache` becomes `TeamRuleCache`;
  - `LiveRule`, `Snapshot`, `GrafanaUnavailable` and `_live_rule` stay.
- Modify `icecream/grafana/client.py`: add `get_folder_rules` and `ruler_rules`.
- Modify `icecream/deps.py`, `icecream/main.py`: `Services.rule_cache` keeps its name and gets the new class.
- Modify `icecream/rules.py`:
  - `load_team_rules`, `team_uids`, `TeamRules.build` and `_title`;
  - `viewable_uids`, `named_uids`, `visible_uids` and `omitted_folders` go.
- Modify `icecream/audit.py`: add `deleted_uids`.
- Modify `icecream/weekly.py`:
  - add `RULE_LABELS_SQL`, `RuleLabel` and `rule_labels`;
  - `ALERTS_SQL` loses `:visible` and `shown`; `LOUDEST_SQL` loses `:visible`.
- Modify every caller of `rule_cache.snapshot()` that serves a team: `icecream/plan.py`, `icecream/overview.py`, `icecream/routes/weekly.py`, `icecream/routes/teams.py` (`_folder_titles`, `team_rules`), and `folder_rules` in `icecream/actions/reads.py`.
- Modify `scripts/benchmark_reads.py`: mock the ruler GET per team folder, not `list_rules`.
- Modify `docs/performance/icecream-reads.md`: add a run 4 table.
- Create: `tests/integration/test_screens_read_team_folders.py`
- Test:
  - `tests/test_rule_cache.py` (rewritten for the team cache), `tests/test_grafana_client.py`, `tests/test_team_rules.py`;
  - `tests/integration/test_weekly_reader.py`, `tests/integration/test_rules_route.py`, `tests/integration/test_audit_sql.py`, `tests/integration/test_query_plans.py`, `tests/integration/test_action_reads.py`;
  - the fixtures that mock `list_rules` or `/api/search` (inventory §4).

**Interfaces:**
- Consumes: Task 1's `RuleRow.application` and `RuleRow.component`; the existing `Snapshot`, `live_migrations`, `FolderAccess`.
- Produces `GrafanaClient.get_folder_rules(folder_uid: str) -> list[dict[str, Any]]`:
  - one `GET /api/ruler/grafana/api/v1/rules/{folderUID}`; 404 gives `[]`;
  - it returns `ruler_rules(answer, folder_uid)`: each `rules[].grafana_alert` mapped to the provisioning shape `_live_rule` already reads (`uid`, `title`, `folderUID`, `ruleGroup`, `labels`, `annotations`, `for`, `updated`, `data`, `condition`, `noDataState`, `execErrState`).
- Produces `class TeamRuleCache`, built as `TeamRuleCache(admin: GrafanaClient, clock: Callable[[], float], ttl: float = TEAM_TTL_SECONDS)` with `TEAM_TTL_SECONDS = 60`:
  - `async def snapshot(self, team: TeamRecord) -> Snapshot` reads each team folder in turn: `get_folder_rules`, then `get_folder`;
  - one `asyncio.Lock` per team, so concurrent opens wait for one read;
  - kept per `team_id` for the TTL;
  - a failed read caches nothing: the team's last snapshot comes back with `stale=True` for one TTL, or `GrafanaUnavailable` (503) when there is none;
  - `put(rule)` and `drop(uid)` keep today's signatures and change every cached team that holds the rule's folder;
  - at most `_MAX_TEAMS = 1_000` entries.
- Produces `@dataclass(frozen=True) class RuleLabel: rule_uid: str; application: str; component: str; message: str; alert_schema: str`.
- Produces `WeeklyReader.rule_labels(run_id: str) -> dict[str, RuleLabel]`. `RULE_LABELS_SQL` keeps the row where `ROW_NUMBER() OVER (PARTITION BY rule_uid ORDER BY last_seen DESC, alert_id DESC)` is 1, over `run_id = :run_id AND rule_uid IS NOT NULL`.
- Produces `label_of(label: RuleLabel) -> str`: the message, stripped; else the uid.
- Produces `RuleChanges.deleted_uids(uids: Collection[str]) -> set[str]`:
  - rows with `action = 'delete'`;
  - `OPENJSON` of the uids, hash-joined on `rule_uid COLLATE Latin1_General_BIN2`;
  - seeks `ix_rule_changes_rule`.
- Produces `load_team_rules(services, team, week, app=None, *, opened: LiveRule | None = None)`. `opened` replaces `extra`; Task 3 passes the rule it read. The answer is unchanged.

**The hub's rules:**
- **Which rules are the team's:** the rules in the team's folders, quiet ones included, plus the rules that fired, plus the registry's, plus the opened rule.
- **Title:**
  - a rule in the team's folders keeps its Grafana title and folder;
  - a fired rule that the snapshot doesn't hold goes in the `folder=None` section, titled by `label_of`, with `application` and `component` set;
  - rows in that section sort by application, then title.
- **Migrated:**
  - a copy in the team's folders is migrated when it is live (as today);
  - a recorded copy outside them is migrated when its uid is not in `deleted_uids`.
- **Deleted:**
  - when Icecream deleted it: `deleted_original`, or `deleted_uids`;
  - or when the registry places it in a team folder, that folder no longer holds it, and the snapshot is not stale;
  - any other fired rule that the snapshot doesn't hold is not Deleted.
- **Lists have no View filter.** The team screens call no folder-permission read.
- **Unchanged:**
  - the folder page keeps its View check; it reads a team folder from the team cache, any other folder with one `get_folder_rules` and one `get_folder`;
  - Can't fire, the folder sections, `as_of` and `stale`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/integration/test_screens_read_team_folders.py (SQL Server; respx counts every Grafana call after login; clock injected)
SCREENS = ["rules", "overview", "plan", "alerts", "tabs"]
@pytest.mark.parametrize("screen", SCREENS)
def test_screen_reads_each_team_folder_twice_then_nothing_for_60_s(screen, grafana, clock) -> None:
    folders = len(TEAM.folder_uids)
    assert get(screen).status_code == 200 and grafana.calls == 2 * folders     # a ruler GET and a get_folder each
    clock.advance(59); get(screen); assert grafana.calls == 2 * folders
    clock.advance(2);  get(screen); assert grafana.calls == 4 * folders
def test_weeks_and_history_read_no_grafana(grafana) -> None:
def test_two_people_of_a_team_share_one_read(grafana) -> None:                    # Review Focus 3
async def test_concurrent_first_opens_read_once(grafana) -> None:                 # asyncio.gather of 5 → 2 * folders
def test_a_failed_folder_serves_the_last_snapshot_stale(grafana, clock) -> None:  # Review Focus 2: stale=True, as_of unchanged
def test_a_failed_folder_with_no_snapshot_is_503(grafana) -> None:
def test_team_with_no_week_lists_its_quiet_rules(grafana) -> None:                # Review Focus 5
# tests/test_team_rules.py
def test_fired_rule_outside_the_folders_is_named_from_its_alert() -> None:        # Review Focus 1
    assert (row.title, row.folder, row.application, row.component) == ("Broker down", None, "payments-api", "broker")
    assert row.state != "deleted"
def test_recorded_copy_outside_the_folders_is_migrated_unless_icecream_deleted_it() -> None:
# tests/integration/test_weekly_reader.py
def test_rule_with_two_applications_sits_under_its_newest_alert() -> None:        # Review Focus 1
def test_empty_message_labels_the_rule_by_uid() -> None:                          # Review Focus 1
# tests/test_grafana_client.py
def test_ruler_answer_maps_to_the_provisioning_shape() -> None:                   # a recorded Grafana 12 ruler answer
# tests/integration/test_query_plans.py
@pytest.mark.plan_check
def test_rule_labels_seeks_run_id() -> None:
@pytest.mark.plan_check
def test_deleted_uids_seeks_the_rule_index() -> None:
```

- [ ] **Step 2: Run** `poetry run pytest -m integration tests/integration/test_screens_read_team_folders.py -v`. Expect FAIL: the screens call the full list.
- [ ] **Step 3: Implement** the cache, the ruler read, the label read and the hub rules above.
- [ ] **Step 4: Run the full checks, then `-m integration` and `-m plan_check`; expect PASS.**
- [ ] **Step 5: Measure** on the local `alerts_bi_test`, with nothing else using it: `poetry run python scripts/benchmark_reads.py --requests 400 --concurrency 8 --output out/icecream-reads.json`.
  - Expect p95 within NF-1, with Grafana's own time left out as before.
  - Record the table as run 4 in `docs/performance/icecream-reads.md`.
- [ ] **Step 6: Commit** `git commit -m "Team screens read the team's folders on open, 60 s per team; other fired rules named from BI"`.

---

### Task 3: Opened pages and actions, one rule at a time

**Files:**
- Modify `icecream/actions/reads.py`:
  - add `open_rule`;
  - `_live_rule` keeps only its `get_rule` path;
  - `resolve` and `rule_form` change.
- Modify `icecream/rules.py` (`rule_page`), `icecream/routes/rules_api.py`, `icecream/routes/weekly.py` (`alert`), `icecream/alerts.py`.
- Modify `icecream/actions/delete.py`: `_reopened` and the folder title.
- Modify `icecream/actions/write.py` (`refuse_taken_title`), `icecream/actions/edit.py` (`_row`).
- Modify `icecream/grafana/client.py`: `group_path`, `get_rule_group` and `rule_group_interval` move here from `icecream/assistant/grafana.py`; `AssistantGrafana` inherits them.
- Test:
  - `tests/integration/test_rule_page.py`, `tests/integration/test_alert_page.py`;
  - `tests/integration/test_delete_rule.py`, `tests/integration/test_migrate.py`, `tests/integration/test_create_rule.py`;
  - `tests/test_grafana_client.py`.

**Interfaces:**
- Consumes: Task 2's `load_team_rules(..., opened=)`, `get_folder_rules` and `TeamRuleCache.put`/`drop` (writes keep calling them).
- Produces `async def open_rule(services: Services, caller: Caller, uid: str) -> tuple[LiveRule, Mapping[str, Any]]`:
  - one `get_rule`; a Grafana 404 answers 404 `rule_deleted`;
  - then the View check on its folder; refused, 403 `folder_access`.
- Produces `GrafanaClient.get_rule_group(folder_uid: str, group: str) -> list[dict[str, Any]]`; 404 gives `[]`.
- Produces `GrafanaClient.rule_group_interval(folder_uid: str, group: str) -> int`.
- `refuse_taken_title(services, folder_uid, folder_title, title)` keeps its signature. It reads the destination folder with one `get_folder_rules` request; titles are unique per folder.

**Which page reads what:**
- **Rule page:** `open_rule`; the folder title from the team cache, else `get_folder`; `live_copy` for the badge.
- **Alert page:** `open_rule` for its rule. A Grafana 404 gives `rule: None`.
- **Resolve, Form, Edit's returned row:** each opened rule comes from `open_rule`.
- **Delete:** the reopened check is a `get_rule` of the original, plus `live_copy`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/integration/test_rule_page.py
def test_rule_page_reads_the_rule_once_and_never_a_list(mock) -> None:
    assert paths(mock).count(f"/api/v1/provisioning/alert-rules/{UID}") == 1 and not any("ruler" in p and FOREIGN in p for p in paths(mock))
def test_copy_outside_the_folders_deleted_in_grafana_answers_rule_deleted(mock) -> None:   # Review Focus 4
    assert (r.status_code, r.json()["code"]) == (404, "rule_deleted")
def test_its_original_shows_not_migrated(mock) -> None:                                     # Review Focus 4
    assert body["migration"]["migrated"] is None
def test_copy_in_a_team_folder_deleted_in_grafana_shows_deleted_after_the_ttl(mock, clock) -> None:   # Review Focus 4
# tests/integration/test_alert_page.py
def test_alert_of_a_rule_gone_from_grafana_has_no_rule(mock) -> None:
# tests/integration/test_migrate.py
def test_title_check_reads_only_the_destination_folder(mock) -> None:   # one ruler GET of that folder
def test_new_copy_is_listed_at_once_after_migrate(mock) -> None:        # the cache's put; no second folder read
```

- [ ] **Step 2: Run** `poetry run pytest -m integration tests/integration/test_rule_page.py tests/integration/test_alert_page.py tests/integration/test_migrate.py tests/integration/test_delete_rule.py -v`. Expect FAIL.
- [ ] **Step 3: Implement `open_rule`, move the group reads into `GrafanaClient`, and switch each opened page and action.**
- [ ] **Step 4: Run the full checks and `-m integration`; expect PASS.**
- [ ] **Step 5: Commit** `git commit -m "Opened pages and actions read one rule; the title check reads one folder"`.

---

### Task 4: The assistant reads the team's folders, never the list

**Files:**
- Modify `icecream/assistant/backend.py`:
  - `viewable_rules` and `known_values` read the team's snapshot;
  - `folder_scan` makes one `get_folder_rules`;
  - `migration_target`'s `existing_v2` makes one `get_folder_rules` of the rule's folder.
- Modify `icecream/assistant/routes.py`: `context_search` takes the team.
- Modify `icecream/assistant/tools.py`: `list_known_values` with no team.
- Test: `tests/assistant/test_backend.py`, `tests/assistant/test_routes.py`, `tests/assistant/test_tools.py`.

**Interfaces:**
- Consumes: Task 2's `TeamRuleCache.snapshot(team)` and `get_folder_rules`; Task 3's `open_rule`.
- Produces the context search:
  - body `{q: str, team: str}`;
  - it searches the team snapshot's titles (as today, over the team's folders) and the fired rules the snapshot doesn't hold, by `label_of`;
  - the answer keeps today's `{"rules": [{uid, title, folder_uid, folder_title, url, v2}], "folders": [...]}`, with `folder_uid` and `folder_title` set to `""` for a rule outside the folders;
  - a pasted link or uid goes through `open_rule`.
- `known_values` keeps `KNOWN_VALUE_FIELDS` and `count_known_values`, over the team's rules. It returns `{}` when the chat has no team.
- `review_folder`, folder context and folder starters stay. Each reads one folder.

- [ ] **Step 1: Write the failing tests**

```python
def test_known_values_read_only_the_teams_folders(mock) -> None:   # no list_rules route mocked; 2 * folders calls
def test_context_search_without_team_is_400(client) -> None:
def test_context_search_finds_a_fired_rule_outside_the_folders(mock) -> None:
    assert body["rules"][0] == {"uid": "kafka-broker-down", "title": "Broker down", "folder_uid": "", "folder_title": "", "url": ANY, "v2": False}
def test_review_folder_reads_one_folder(mock) -> None:
def test_existing_v2_reads_one_folder(mock) -> None:
```

- [ ] **Step 2: Run** `poetry run pytest tests/assistant -v`. Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full checks; expect PASS.**
- [ ] **Step 5: Commit** `git commit -m "Assistant: team views from the team's folders; one folder per review"`.

---

### Task 5: Deletions: legacy routes, the status route, seed-registry and the list methods

**Files:**
- Delete:
  - `icecream/routes/rules.py`, `icecream/routes/status.py`, `icecream/registry/seed_all.py`;
  - `tests/test_seed_all.py`, `tests/test_status.py` and the legacy-route tests.
- Modify `icecream/main.py` (the routers), `icecream/__main__.py` (`seed-registry`).
- Modify `icecream/registry/flags.py` and `icecream/registry/store.py`: delete `seed_folder`, `compute_migrated_flags`, `is_folder_seeded`, `mark_folder_seeded` and `migrations_for_folder` once nothing else uses them.
- Modify `icecream/config.py`: delete `migration_status_token`, along with its entries in the deploy yaml, the README and `secrets.example`.
- Modify `tests/conftest.py`: delete `STATUS_TOKEN`.
- Modify `icecream/assistant/routes.py`: `_bearer_token_matches` moves here from `status.py`.
- Modify `icecream/grafana/client.py`: delete `list_rules`, `list_rules_in_folder` and `list_folders`.
- Create: `tests/test_no_big_reads.py`

**Interfaces:** Consumes Tasks 2–4, which leave no caller. Produces nothing new.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_no_big_reads.py
def test_client_has_no_list_methods() -> None:
    for name in ("list_rules", "list_rules_in_folder", "list_folders"):
        assert not hasattr(GrafanaClient, name)
def test_no_code_names_a_list_read() -> None:
    pattern = re.compile(r"list_rules|list_folders|/api/search|dash-folder|\bRuleCache\b")
    assert [p for p in (ROOT / "icecream").rglob("*.py") if pattern.search(p.read_text())] == []
def test_no_status_route_or_seed_command() -> None:
    assert "/api/rules/migration-status" not in paths(app) and "seed-registry" not in cli_commands()
```

- [ ] **Step 2: Run** `poetry run pytest tests/test_no_big_reads.py -v`. Expect FAIL.
- [ ] **Step 3: Delete** the files and members above. `import-registry` stays.
- [ ] **Step 4: Run the full checks; expect PASS.** `rg "migration_status_token|STATUS_TOKEN|seed-registry" -g '!docs/**'` prints nothing.
- [ ] **Step 5: Commit** `git commit -m "Remove the legacy routes, the status route, seed-registry and Grafana's list reads"`.

---

### Task 6: Port the fixes (V2 Task 8: flapping and stuck, `Fix.updated`)

**Files:**
- Create: `icecream/fixes.py`, `tests/test_fixes.py`, `tests/integration/test_flapping_sql.py`, `tests/integration/test_edit_settings.py`
- Modify:
  - `icecream/weekly.py`: `FLAPPING_SQL` and `flapping`;
  - `icecream/rules.py` and `icecream/routes/rules_api.py`: `rule_page` fills `fixes`;
  - `icecream/actions/edit.py`: `EditIn.settings`;
  - `icecream/assistant/rule_condition.py`: imports `parse_for` and `ConditionError` from `icecream/fixes.py`;
  - `tests/assistant/test_rule_condition.py`, `tests/integration/test_query_plans.py`, `scripts/benchmark_reads.py`.
- Port: backend `946a0be` + `388ccb7`, and the `Fix.updated` part of the final wave.

**Interfaces:**
- Consumes: Task 1's `Fix`, `RuleSettings`, `EditIn.settings` and `RulePage.fixes`; Task 3's `open_rule` raw rule and `GrafanaClient.rule_group_interval`.
- Produces:
  - `parse_for(value: str) -> int`;
  - `FOR_STEPS = (60, 120, 300, 600, 900)`;
  - `propose_for(...) -> tuple[int, int] | None`. R-9: the first step that is at or above p80 + interval and above the current `for`;
  - `stuck_settings(rule: Mapping[str, Any]) -> RuleSettings | None` (R-10);
  - `async def rule_fixes(services: Services, raw: Mapping[str, Any], problems: Collection[Problem], run_id: str) -> list[Fix]`. It takes the raw rule the page already read, so there is no second `get_rule`;
  - `WeeklyReader.flapping(run_id: str, rule_uid: str) -> tuple[int, float, dict[int, int]] | None`. `FLAPPING_SQL` uses two `ROW_NUMBER`s, not `PERCENTILE_CONT`.

Edit with `settings`, as `388ccb7` does:
- it runs after the folder Edit check and the 409 `changed` check;
- it applies `for`, `noDataState` and `execErrState`;
- with `values == {}`, it skips the value checks.

- [ ] **Step 1: Port the tests from the tag**, and add these:
  - `tests/test_fixes.py`;
  - `tests/integration/test_flapping_sql.py`, including the equivalence test;
  - `tests/integration/test_edit_settings.py`: a settings-only Apply, and a stale `updated` gives 409 with nothing written.

```python
def test_rule_page_reads_the_rule_once_with_fixes(mock) -> None:   # one alert-rules GET + one rule-group GET
def test_fix_carries_the_rules_updated() -> None:
    assert body["fixes"][0]["updated"] == RAW["updated"]
@pytest.mark.plan_check
def test_flapping_seeks_run_id() -> None:
```

- [ ] **Step 2: Run** `poetry run pytest tests/test_fixes.py -v` and `poetry run pytest -m integration tests/integration/test_flapping_sql.py tests/integration/test_edit_settings.py`. Expect FAIL.
- [ ] **Step 3: Port** `icecream/fixes.py` and the flapping read. `rule_fixes` takes the raw rule. Edit applies `settings`.
- [ ] **Step 4: Run the full checks, `-m integration` and `-m plan_check`; expect PASS.** The benchmark's rule-page p95 stays within 750 ms.
- [ ] **Step 5: Commit** `git commit -m "Port the rule page's flapping and stuck fixes, applied through Edit"`.

---

### Task 7: Port pace and done-by (V2 Task 9)

**Files:**
- Create: `icecream/progress.py`, `tests/test_progress.py`
- Modify:
  - `icecream/weekly.py`: `MigratedWeek` and `migrated_weeks`;
  - `icecream/overview.py`, `icecream/routes/weekly.py`;
  - `tests/integration/test_overview_route.py`, `tests/integration/test_history.py`.
- Port: backend `076c0d1` and the half-up rounding of `da470c4`. Leave out `ready_by_folder`, `Plan.steps` and anything that reads drafts.

**Interfaces:**
- Consumes: Task 1's `Side.migrated_this_week` and `Side.done_by`.
- Produces:
  - `PACE_WEEKS = 4`;
  - `v1_left(rules: TeamRules) -> int`;
  - `pace(history: Sequence[MigratedWeek], v1_left: int) -> tuple[int, date | None]`. R-12: the pace is the mean of the last 4 weeks, rounded half up; done-by is the newest week's end + ceil(left / pace) weeks. Done-by is `None` when `v1_left` is 0 or the pace is 0 (R-B16);
  - `WeeklyReader.migrated_weeks(team_id: str) -> list[MigratedWeek]`: the weeks and their migrations, with no alert read.

- [ ] **Step 1: Port the tests** (`tests/test_progress.py` from the tag, without drafts and steps), and add these:

```python
def test_pace_rounds_half_up() -> None:
def test_no_done_by_without_progress() -> None:     assert pace(weeks(0, 0, 0, 0), 10) == (0, None)
def test_no_done_by_when_nothing_is_left() -> None: assert pace(weeks(3, 1, 0, 0), 0)[1] is None
def test_overview_side_has_pace() -> None:
```

- [ ] **Step 2: Run** `poetry run pytest tests/test_progress.py -v`. Expect FAIL.
- [ ] **Step 3: Port** `pace`, `v1_left` and `migrated_weeks`, and fill `Side` in `build_overview`.
- [ ] **Step 4: Run the full checks and `-m integration`; expect PASS.** The benchmark's Overview p95 stays within 500 ms.
- [ ] **Step 5: Commit** `git commit -m "Port the Overview's pace and done-by"`.

---

### Task 8: Port the weekly review and `team_progress` (V2 Task 11)

**Files:**
- Modify:
  - `icecream/weekly.py`: `VERDICTS_SQL` and `verdicts`;
  - `icecream/progress.py`: `steps` and `team_progress`;
  - `icecream/assistant/backend.py`: `_weekly_review` and `team_progress`;
  - `icecream/assistant/tools.py`, `icecream/assistant/tool_types.py`, `icecream/assistant/prompt.py`;
  - `tests/assistant/helpers.py`, `scripts/benchmark_reads.py`.
- Create: `tests/integration/test_verdicts_sql.py`
- Port: backend `a50b521`, without drafts or folders.
- Test: `tests/assistant/test_backend.py`, `tests/assistant/test_tools.py`, `tests/assistant/test_prompt.py`, `tests/test_progress.py`, `tests/integration/test_query_plans.py`.

**Interfaces:**
- Consumes: Task 7's `pace`, `v1_left`, `migrated_weeks` and `PACE_WEEKS`; `load_team_rules` and `state_counts`.
- Produces:
  - `WeeklyReader.verdicts(run_id: str, rule_uid: str) -> dict[str, Any]`;
  - `steps(delete_lane: int) -> list[dict[str, Any]]`: `[{"kind": "delete_lane", "count": n}]` when n > 0, else `[]`;
  - `team_progress(rules: TeamRules, history: Sequence[MigratedWeek]) -> dict[str, Any]`, with the keys `migrated_this_week`, `done_by`, `v1_left`, `recent_weeks` and `steps`;
  - `weekly_review` in `get_rule_definition`'s answer.

Texts, verbatim:
- TX-47 (the tool's label): "Read the team's progress".
- TX-48 (the tool's description): "The team's migration progress: rules migrated in each recent week, the date it finishes at this pace, and the biggest next step with its size. Read-only."
- TX-49 (the prompt line): "get_rule_definition includes weekly_review: the latest weekly review's verdicts on the rule's alerts. When it says the model checked them, use its verdict on the message and the noise and do not judge them again; say the weekly review found it."

- [ ] **Step 1: Port the tests**, and add these:

```python
def test_team_progress_reads_only_the_teams_folders(mock) -> None:   # at most 2 * folders Grafana calls
def test_steps_has_only_the_delete_lane() -> None: assert steps(3) == [{"kind": "delete_lane", "count": 3}] and steps(0) == []
def test_texts_are_verbatim() -> None:                                 # TX-47, TX-48, TX-49
@pytest.mark.plan_check
def test_verdicts_seeks_run_id() -> None:
```

- [ ] **Step 2: Run** `poetry run pytest tests/assistant tests/test_progress.py -v`. Expect FAIL.
- [ ] **Step 3: Port** the verdicts read, the tool and the prompt line.
- [ ] **Step 4: Run the full checks, `-m integration` and `-m plan_check`; expect PASS.**
- [ ] **Step 5: Commit** `git commit -m "Port the assistant's weekly review and team_progress"`.

## Self-review

- **Spec coverage:**

  | Spec item | Task |
  |---|---|
  | Amendment: read on open, the 60 s team cache, titles, quiet rules, live Migrated and Deleted, Can't fire, the folder page | 2 |
  | Amendment: other-folder rules from BI | 2 |
  | Amendment: what stays removed | 5 |
  | §1 `deleted` through Icecream | 2 |
  | §2 labels | 2 |
  | §3 Rule page, Alert page, actions | 3 |
  | §3 Team page titles | 2 |
  | §4 one group: `rule_group_interval` | 3 |
  | §4 one group: `collect.py` | unchanged; inherits |
  | §5 assistant | 4 |
  | §6 port | 1, 6, 7, 8 |

- **The Grafana rule is pinned three ways:**
  - Task 5 deletes the list methods and scans the source;
  - Task 2 counts exactly 2 × the team's folders on first open, 0 within 60 s, and the same again after it;
  - Task 2 also proves concurrent opens share one read.
- **Dropped from the first version by the amendment:** the folder-route removal, "Paste a rule URL.", the `cant_fire` removal, `ApplicationSection`, the `as_of`/`stale` removal, and the separate team-page task.
- **Types:** these are defined in Task 1 and named the same in the frontend plan: `RuleRow.application`/`component`, `Fix.updated`, `RuleSettings.for_` (`for` on the wire), `Side.migrated_this_week`/`done_by`, `EditIn.settings`, and the removal of `omitted_folders`. `TeamRuleCache.snapshot(team)` (Task 2) is what Tasks 3 and 4 read. `open_rule` (Task 3) returns the raw rule that `rule_fixes` (Task 6) takes.
- **028 check:** `ready_by_folder`, folder steps, `drafts.summaries`, `Plan.steps`, the digest, sightings and team defaults are dropped. The ported SQL reads only `icecream_alerts`, `icecream_weeks` and `rule_migrations`.
- **Handoff:** no execution method chosen yet. Yarin reviews this plan together with the frontend plan.
