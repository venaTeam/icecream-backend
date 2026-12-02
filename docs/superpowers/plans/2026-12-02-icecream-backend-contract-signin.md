# Icecream backend: contract, health and sign-in on SQL Server Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Finish ICE-3's backend part and build ICE-6.
- ICE-3: one error body, a log helper, `/healthz`, and the API contract as stub FastAPI routes published as a committed OpenAPI file.
- ICE-6: sessions and the migration registry on SQL Server instead of SQLite, a Grafana client that uses only the service-account token and never echoes Grafana's answers, and a tested folder-permission check.

**Architecture:**
- alerts_bi_shared 0.1.11 is vendored as a wheel, as the portal does. It brings `WebDatabasePool` (SQLAlchemy and pymssql), `configure_logging` and `RequestLogMiddleware`.
- The stores keep their current interfaces (`SessionStore`, the `Registry` methods), and SQL implementations replace the SQLite ones.
- Unit tests run against in-memory fakes of the same interfaces. A shared contract suite runs against both the fakes and real SQL Server, so the fakes can't drift.
- Handlers stay `async`. SQL calls run through `starlette.concurrency.run_in_threadpool`, because pymssql is synchronous.

**Tech Stack:** Python 3.12, FastAPI 0.141, Pydantic 2, httpx, respx, pytest, Poetry 2.3.1 (`~/.venvs/poetry231/bin/poetry`), SQL Server (`alerts-bi-sqlserver`, database `alerts_bi_test`, migrated to `026_rule_migrations` by the admin plan), local Grafana 12.3.0 on `127.0.0.1:3400`.

**Spec:** alerts-bi-design branch `backup/icecream-spec`, read with `git show`:
- `docs/icecream-technical-plan.md`: the sections "icecream-backend: modules", "Backend API", "Actions and their Grafana calls" and "Sign-in and sessions".
- `docs/icecream-jira-tasks.md`: ICE-3 and ICE-6.

Amended by `docs/superpowers/specs/2026-12-02-icecream-plan-changes.md` on `feat/icecream-assistant-design`.

**Depends on:** `docs/superpowers/plans/2026-12-02-icecream-admin-data.md`:
- Task 1 (shared 0.1.11) before Task 1 here.
- Task 10 (025, 026) before Tasks 4 and 5 here.

## Global Constraints

- Repository `icecream-backend`, local branch `main`. **Push nothing to any origin** until Yarin approves, and he approves only once the MVP is proven working (2026-12-02). Don't create a remote.
- The backend holds no migration and never uses SQLite (technical plan, Constraints). Delete `icecream/db.py` and every SQLite path by the end of Task 5.
- Error body on every route: `{"error": str, "message": str, "fields"?: {name: message}}`.
- Never log, return or store:
  - a password;
  - the service-account token;
  - a session id or cookie value;
  - a Grafana response body;
  - a rule's labels or annotations (NF-5, NF-6).
- Integration tests are marked `@pytest.mark.integration` and run against real SQL Server. CI runs `pytest -m "not integration"`, because it has no SQL Server migrated by admin. Locally, run both.
- Commands:
  - `poetry run ruff check .`
  - `poetry run mypy icecream`
  - `poetry run pytest -q -m "not integration"`
  - `poetry run pytest -q -m integration -rs`
- Every commit ends with the Co-Authored-By and Claude-Session lines.

## Review Focus

1. **SQL Server down during a request.** The request answers 503 with the error body. It is never treated as signed out (401) and never let through. Task 4: `test_sql_down_is_503_not_401`.
2. **The registry can't be read.** The answer is 503, never an empty map, because an empty map shows every rule as not migrated (LM-3). Task 5: `test_registry_read_failure_is_503`.
3. **Grafana answers 4xx or 5xx with a body that holds a token or a rule payload.** Neither the error body nor any log record contains that text. Task 6: `test_grafana_error_body_not_echoed`.
4. **A cookie whose row is gone.** If the row was deleted by sign out on another tab, expired, or removed by cleanup, the answer is 401 and the cookie is cleared, with no 500. Task 4: `test_cookie_without_row_is_401`.
5. **An unknown route, a wrong method, malformed JSON, or an oversized body.** Each gives the one error body, never `{"detail": ...}` or plain text. Task 2: `test_every_error_has_one_body`.

---

### Task 1: Shared library, SQL settings, log helper and `/healthz`

**Files:**
- Create:
  - `vendor/alerts_bi_shared-0.1.11-py3-none-any.whl`
  - `vendor/SHA256SUMS`
  - `icecream/sql.py`
  - `icecream/logs.py`
  - `icecream/health.py`
- Modify:
  - `pyproject.toml`: `alerts-bi-shared = {path = "vendor/alerts_bi_shared-0.1.11-py3-none-any.whl"}`, as `alerts-bi-portal/pyproject.toml:20`
  - `poetry.lock`
  - `Dockerfile` (`COPY vendor ./vendor` before the install; fix the stale "in memory" comment at `:28`)
  - `icecream/__main__.py:16` (stale comment)
  - `icecream/config.py` (add `sql_database: str` from `SQL_DATABASE`; the other `SQL_*` are read by `load_sql_config()`)
  - `icecream/main.py`:
    - drop `/api/health` (`:146`), `basicConfig` and `_LOG_LEVELS` (`:35-40`, `:64-65`);
    - `openapi_url` stays None until Task 3.
  - `.env.example`, `README.md`, `local/README.md` (SQL settings, and `alerts-bi-admin db setup` first)
  - tests that call `/api/health`: `tests/test_auth_session.py:270,382`, `tests/test_origin.py:32,35,84`
- Test: `tests/test_health.py`, `tests/integration/test_health_sql.py`

**Interfaces:**
- Produces:
  - `open_pool(settings: Settings) -> WebDatabasePool`, which uses `load_sql_config()` and `settings.sql_database`.
  - `configure(settings: Settings) -> None`, which calls `configure_logging("icecream", level=settings.log_level)`. `create_app` adds `RequestLogMiddleware` outermost.
  - `schema_problems(db: Database) -> list[str]`. For each table it runs `SELECT TOP 0 <columns> FROM <table>` and returns the tables that fail. The tables are:
    - `web_sessions`, `rule_migrations`, `rule_migration_seed_scans`
    - `teams`, `team_operators`, `team_folders`
    - `icecream_alerts`, `icecream_weeks`

    The columns are as named in the admin plan's Tasks 2, 7 and 10.
  - `GET /healthz`: 200 `{"status": "ok"}`, or 503 `{"error": "schema_missing", "message": "The database schema is not ready."}`. No session and no origin check.

- [ ] **Step 1: Build and vendor the wheel.**
  - In `worktrees/alerts-bi-admin-icecream/packages/shared`, run `poetry build -f wheel`.
  - Copy the wheel into `vendor/`.
  - Write its `shasum -a 256` line into `vendor/SHA256SUMS`.
  - Run `poetry lock && poetry install`.
  - Expected: `poetry run python -c "import alerts_bi_shared, sqlalchemy, pymssql"` exits 0.
- [ ] **Step 2: Write the failing tests.**
  - `test_healthz_ok`: the pool's query succeeds, and the answer is 200.
  - `test_healthz_503_body`: the pool raises, and the answer is 503 with exactly the body above.
  - Integration `test_healthz_with_schema`: `alerts_bi_test` gives 200.
  - Integration `test_healthz_without_schema`: `SQL_DATABASE=master` gives 503.
  - `test_logs_go_to_icecream_stream`: a request's log record has stream `icecream`.
- [ ] **Step 3: Run them.** Expected: FAIL.
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run all the checks.** Expected: PASS. There are still 172 or more tests, minus the replaced `/api/health` asserts.
- [ ] **Step 6: Commit.** `Add SQL settings, the icecream log stream and /healthz`.

### Task 2: One error body

**Files:**
- Modify:
  - `icecream/errors.py`:
    - `ApiError` gains `fields: dict[str, str] | None = None`;
    - `error_response(status, error, message, fields=None)`;
    - handlers for `RequestValidationError`, Starlette `HTTPException` and `Exception`;
    - `BodyError` answered as JSON.
  - `icecream/cors.py:102` (the origin 403 uses `error_response`)
  - `tests/test_status.py:109` (expects `{"error": "not_found", ...}`)
- Test: `tests/test_errors.py`

**Interfaces:**
- Errors and their answers:

| Case | Status | Body |
|---|---|---|
| `RequestValidationError` | 422 | `error="invalid_request"`, `message="Some fields are not valid."`, `fields` = `{dotted location without "body": first message}` |
| Unknown route | 404 | `error="not_found"`, `message="Not found."` |
| Wrong method | 405 | `error="method_not_allowed"` |
| `BodyError` | its own status | `error="bad_request"` or `"too_large"` |
| Unhandled exception | 500 | `error="internal"`, `message="Something went wrong."`; the traceback goes to the log only, with no request body |

- [ ] **Step 1: Write the failing tests.**
  - `test_every_error_has_one_body`, parametrized over these cases:
    - an unknown path;
    - `PATCH /api/auth/login`;
    - malformed JSON;
    - a body over the size limit;
    - a missing required field on a typed route (add a test-only route);
    - a cross-site write;
    - a raising route.

    Each body's keys are a subset of `{"error", "message", "fields"}`, and `error` and `message` are strings.
  - `test_422_fields`: a missing `password` gives `fields == {"password": ...}`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all the checks.** Expected: PASS.
- [ ] **Step 5: Commit.** `Answer every error with one body`.

### Task 3: The API contract

**Files:**
- Create:
  - `icecream/contract/__init__.py`
  - `icecream/contract/models.py`
  - `icecream/contract/__main__.py` (prints the OpenAPI document)
  - `contract/openapi.json`
  - `icecream/routes/teams.py`, `icecream/routes/weekly.py`, `icecream/routes/rules_api.py`, `icecream/routes/checks.py`
- Modify:
  - `icecream/main.py:142`: `openapi_url="/api/openapi.json"`; docs stay off.
  - The existing routes in `routes/rules.py`, `routes/backtest.py`, `routes/standard.py` and `routes/policies.py`, and `/api/rules/migration-status`: add `include_in_schema=False`. They stay for today's screens and are removed when ICE-11 and ICE-18 replace those screens.
  - `routes/auth.py`: login and logout get the typed models.
- Test: `tests/test_contract.py`

**Interfaces:**
- **Every route of the technical plan's "Backend API" table** exists with its method and path.
  - Each declares the error responses as `responses={401: ..., 403: ..., 422: ..., 502: ..., 503: ...}` with model `ErrorBody`, plus its own errors from the table.
  - Until a later task builds it, a route answers 501 `{"error": "not_implemented", "message": "Not built yet."}`.
- **Request and response models are complete for the routes of stages 1 and 2.** These are the routes Teams, Rules and the rule page need (ICE-8, ICE-11). The names below are exact; the field types are the implementer's to write in Pydantic.
  - `ErrorBody {error, message, fields: dict[str, str] | None}`
  - `LoginIn {username, password}`, `Me {login}`, `Status {status}`
  - `TeamSummary {team_id, name}`
  - `Team {team_id, name, v1_operators: list[str], v2_operators: list[str], folders: list[FolderRef], version: int}`
  - `TeamIn {name, v1_operators, v2_operators, folders: list[str] (folder URLs), version: int | None}`
  - `FolderRef {uid, title, url}`
  - `Policy {name, used_by: list[str]}`
  - `StandardField {name, kind: "label" | "annotation", required: bool, allowed: list[str] | None, max_length: int | None, description: str}`
  - `State`, a `Literal` of: `delete_first`, `fix_noise_first`, `review_first`, `ready_to_migrate`, `migrated`, `v2_delete`, `v2_better_message`, `v2_not_checked`, `v2`, `deleted`
  - `Problem`, a `Literal` of: `heartbeat`, `generic_message`, `critical_no_runbook`, `stuck`, `flapping`, `hidden_in_panel`
  - `MigrationRef {copy_uid, copy_title, migrated_at: datetime}`. The time only; who migrated is not shown (product activity shows the time).
  - `RuleRow {uid, title, schema: "v1" | "v2", state: State, problems: list[Problem], alerts: int, url, migrated: MigrationRef | None}`
  - `RulesPage {as_of: datetime, stale: bool, counts: dict[State, int], omitted_folders: int, sections: list[FolderSection]}`
  - `FolderSection {folder: FolderRef, rules: list[RuleRow]}`
  - `RulePage {rule: RuleRow, folder: FolderRef, labels: dict[str, str], annotations: dict[str, str], as_of: datetime}`
  - `FolderRules {folder: FolderRef, v1: list[RuleRow], v2: list[RuleRow], as_of: datetime}`
  - `ResolveIn {url}`, `Resolved {kind: "rule" | "folder", uid, schema: "v1" | "v2" | None, migrated: MigrationRef | None}`
- **The routes of stages 3 to 5** (weeks, overview, plan, alerts, form, migrate, create, edit, delete, fixed checks) get their request parameters and `ErrorBody` responses. Their success models are added by the task that builds them: ICE-14, ICE-17 and ICE-19. **This is a deviation from ICE-3** ("every route, field and error"), made because those screens' fields are decided with their tasks. Yarin must approve it.
- `python -m icecream.contract > contract/openapi.json` regenerates the file.

- [ ] **Step 1: Write the failing tests.**
  - `test_openapi_is_committed`: `app.openapi()` equals `json.load(open("contract/openapi.json"))`.
  - `test_every_planned_route_exists`: a literal list of the 28 (method, path) pairs from the table, `/healthz` included is a subset of the schema's operations.
  - `test_old_routes_hidden`: `/api/rules/load` is not in the schema.
  - `test_stub_answers_501`: `GET /api/teams/x/overview` with a session answers 501 with the error body.
  - `test_rules_read_names_team`: `GET /api/rules/{uid}` and `GET /api/folders/{uid}/rules` require the query parameter `team` (RS-6).
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement**, then generate `contract/openapi.json`.
- [ ] **Step 4: Run all the checks.** Expected: PASS.
- [ ] **Step 5: Commit.** `Publish the API contract as stub routes and a committed OpenAPI file`.

### Task 4: Sessions on SQL Server

**Files:**
- Modify:
  - `icecream/session/store.py`: replace `SqliteSessionStore` (`:88`) with `SqlSessionStore`.
  - `icecream/main.py`: `create_app(settings=None, *, clock=time.time, sessions: SessionStore | None = None, registry: RegistryStore | None = None, pool: WebDatabasePool | None = None)`. The default is SQL.
  - `icecream/routes/auth.py`: add `GET /api/auth/me`.
  - `tests/conftest.py`: the `app` fixture injects the fakes.
- Create:
  - `tests/fakes.py` (`MemorySessionStore`)
  - `tests/contracts/session_store_contract.py` (the shared suite)
  - `tests/integration/test_sessions_sql.py`
- Modify: the session tests that open `sessions.db` with sqlite3 (`tests/test_auth_session.py:7,75,135,353,413`). They read through the store instead.

**Interfaces:**
- `SqlSessionStore(pool: WebDatabasePool, settings: Settings, clock: Callable[[], float])` implements the `SessionStore` Protocol (`store.py:54`) on table `web_sessions`:
  - `id_hash` is the SHA-256 of the id;
  - times are stored as UTC `DATETIME2(3)` from `clock()`.
- `GET /api/auth/me` answers `Me`.
- When the pool raises, the session middleware answers 503 `{"error": "database_unavailable", "message": "The database can't be reached. Try again."}`.

- [ ] **Step 1: Write the failing tests.**
  - The shared contract suite, run against `MemorySessionStore` in unit tests and against `SqlSessionStore` in integration tests:
    - create, then get;
    - touch is throttled;
    - idle 7 days expires;
    - 30 days caps;
    - `delete_expired` counts;
    - two sessions of one user are separate.
  - Integration:
    - wrong password gives 401;
    - an empty field gives 400 with no Grafana call;
    - a disabled user is signed out at the next 24 h check;
    - Grafana down at the check keeps the session;
    - a restart (a new app on the same database) keeps the session;
    - sign out deletes the row;
    - a cross-site write gets 403;
    - `test_no_password_stored`: after a login, no column of any `web_sessions` row contains the password.
  - `test_sql_down_is_503_not_401`.
  - `test_cookie_without_row_is_401`: the answer is 401 and the `Set-Cookie` clears `sessionId`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all the checks, unit and integration.** Expected: PASS.
- [ ] **Step 5: Commit.** `Keep sessions in SQL Server`.

### Task 5: The migration registry on SQL Server

**Files:**
- Modify: `icecream/registry/store.py`. Replace `Registry` and `RegistryTx` with `SqlRegistry` and `SqlRegistryTx` over `rule_migrations` and `rule_migration_seed_scans`, keeping every public method listed in `store.py:~148-268`.
- Delete: `icecream/db.py`, `REGISTRY_FILE_NAME`, `Settings.registry_data_dir` (`config.py:43`).
- Modify: `tests/test_registry_flags.py:13-15,59,210-249`, `tests/test_units.py:11,127-136`, `tests/test_recheck.py:234`. They use the fake, or move to integration.
- Create: `tests/contracts/registry_contract.py`, `tests/integration/test_registry_sql.py`; `MemoryRegistry` in `tests/fakes.py`.

**Interfaces:**
- `RegistryStore` Protocol, with the public methods of today's `Registry`. `record_migration` gains `team_id: str | None = None`, and rows are written with `source = 'icecream'`.
- **Reads raise** `RegistryUnavailable`, which answers 503 `{"error": "database_unavailable", ...}`, instead of returning empty. The reads are `latest_migration_for_original`, `latest_migrations_for_originals`, `migrations_for_folder` and `is_folder_seeded`.
- **Writes keep today's behaviour** (log and continue). Stage 4 (GR-5) changes them.

- [ ] **Step 1: Write the failing tests.**
  - The shared contract suite, run on both:
    - record, then read the latest by original;
    - the latest of several;
    - a folder's migrations;
    - seed once;
    - `mark_original_deleted`;
    - UIDs that differ only in case are two rules (BIN2).
  - `test_registry_read_failure_is_503`.
  - Integration: a `seed_folder` transaction that fails half-way leaves no rows.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Run SQL calls from async routes through `run_in_threadpool`.
- [ ] **Step 4: Run all the checks.** Expected: PASS, and `grep -rn "sqlite" icecream tests` prints nothing.
- [ ] **Step 5: Commit.** `Keep the migration registry in SQL Server and drop SQLite`.

### Task 6: One Grafana client with the service account, and the folder check

**Files:**
- Modify:
  - `icecream/config.py`: remove `grafana_admin_username` and `grafana_admin_password`; `GRAFANA_ADMIN_TOKEN` is required.
  - `icecream/grafana/client.py`:
    - the admin client takes a token only;
    - `GrafanaAPIError` keeps the status and the request path, never the response body (`:92`).
  - `icecream/routes/rules.py:92,554,613,632,634`: log the rule UID and status only.
  - `icecream/compliance/client.py:81`: log the exception type and status only.
  - `icecream/permissions.py`.
- Test: `tests/test_grafana_client.py`, `tests/test_permissions.py`, `tests/test_logs_clean.py`

**Interfaces:**
- `check_folder_permission(admin, folder_uid, caller, level)` keeps its signature (`permissions.py:26`).
- `list_rules()` raises on every failure, never `[]` (LM-3).

- [ ] **Step 1: Check on the local Grafana 12** with the seeded `icecream-local` token, and record the answers in the handoff's environment section:
  - Does `GET /api/users/lookup?loginOrEmail=admin` give 200?
  - Does `GET /api/folders/checkout/permissions` give 200?
  - Create subfolder `checkout-sub` under `checkout`, grant Edit to team X on `checkout`, then read `GET /api/folders/checkout-sub/permissions`. Is the inherited grant listed, and with which fields (`inherited`, `role`, `builtInRole`)?
- [ ] **Step 2: Write the failing tests.**
  - `test_permissions` is parametrized over these callers: Viewer, Editor, Admin and no role, by login, and by a team they are in. It runs against these grants: `role`, `builtInRole`, team, `userLogin`, View, Edit, Admin, an empty list, an inherited grant (the shape from Step 1) and a failing call. Each case expects the documented answer. An empty list and a failure are refused.
  - `test_list_rules_failure_raises`: 500, timeout and connection error each raise.
  - `test_grafana_error_body_not_echoed`: Grafana answers 500 with body `"sk-SECRET rule payload"`, and neither the response nor `caplog` contains it.
  - `test_no_secret_in_logs`: run a login and a rule load at `DEBUG`. No record contains the password, the token, the cookie value or an annotation text of the fixture rule.
  - `test_admin_token_required`: settings without `GRAFANA_ADMIN_TOKEN` raise `ValueError`.
- [ ] **Step 3: Run them.** Expected: FAIL.
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run all the checks.** Then start the backend on the local stack (`poetry run python -m icecream`), sign in as admin/admin, and load folder `checkout` through `/api/rules/load-folder-classified`. Expected: 200 with both lanes.
- [ ] **Step 6: Commit.** `Use only the service-account token, never echo Grafana's answers, test the folder check`.

## Not in this plan

- **The compliance token (ICE-6, detail 42).** `feat/folder-uid-token-auth` of migration-compliance already makes the change. Merging it is outside our local-only rules, so it needs Yarin's call.
- **The rule cache, `migrated_originals` and `classify` on live routing (ICE-7).**
- **The registry import from `migrations.db` and the seed from Grafana (ICE-9).**
- **The application lock and the registry write that fails the action (GR-5, stage 4).**
- **A SQL login limited to Icecream's own tables,** and the role test "cannot write the weekly tables". Both wait for the database-owning team.
