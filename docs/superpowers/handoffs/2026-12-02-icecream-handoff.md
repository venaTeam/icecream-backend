# Handoff: Icecream, 2026-12-02 → next session

**Next session's job:** continue building Icecream. The foundation plan is done and reviewed.
1. Close its last open step, Task 3 Step 4 (below).
2. Write the next implementation plan: the rest of ICE-3, then ICE-4 to ICE-6 and ICE-10.
3. Build it.

## What Icecream is

One site, with one Grafana (LDAP) sign-in, that replaces alerts-bi-portal and the migration tool. A team reviews the alerts that fired in a week and then fixes or migrates the Grafana rules that produced them. The weekly run in alerts-bi-admin keeps publishing the review.

## Where the design is

| What | Where |
|---|---|
| Segev's spec, mock, technical plan, Jira tasks (ICE-1 to ICE-23) | alerts-bi-design, local branch `backup/icecream-spec` (`1826bac`). Read with `git show backup/icecream-spec:<path>`: `docs/icecream-spec.md`, `docs/icecream-technical-plan.md`, `docs/icecream-jira-tasks.md`, `docs/mockups/icecream/` |
| Our changes to the delivery plan | alerts-bi-design branch `feat/icecream-assistant-design`, worktree `worktrees/alerts-bi-design-assistant`: `docs/superpowers/specs/2026-12-02-icecream-plan-changes.md` |
| The assistant as an optional feature (after the MVP) | same branch: `docs/superpowers/specs/2026-12-02-icecream-assistant-design.md` |
| Foundation plan (done) | this repo: `docs/superpowers/plans/2026-12-02-icecream-foundation.md` |

To view the mock, extract it with `git archive` and serve it on any free port:

```
git -C alerts-bi-design archive backup/icecream-spec docs/mockups/icecream | tar -x -C <tmp>
python3 -m http.server <port> --directory <tmp>/docs/mockups/icecream
```

## Yarin's decisions (binding)

- **Not waiting for Segev.** We build now and hand off to him later. Never edit his branches.
- **The assistant is not part of Icecream.** It's an optional feature that depends on Icecream one way, and it comes after the MVP.
- **ICE-2 (production checks) is skipped for now.** There is no production access from home.
- **The weekly run uses the Anthropic API key locally** (Claude client in admin, below).
- **CI runs tests only:** lint, types and tests. No image builds.
- **Local development** runs on Docker Desktop with Grafana 12.
- **Code quality:** SOLID principles and well-organized code.
- **Features get browser tests** against their definition of done. UI/UX improvements go to Yarin as suggestions to approve, not applied directly.
- **Task changes** (details in the plan-changes doc):
  - ICE-1 dropped;
  - no write switch in the old tool;
  - redirects live in Icecream;
  - no portal merge;
  - the admin console form for team settings postponed;
  - a real Grafana container instead of a fake one;
  - Check fixed replays Prometheus rules only.
- **Repos:** icecream-backend starts from the Python migration backend; icecream-frontend starts from migration-frontend `dev`.

## Code state (all local; nothing is pushed)

| Repo | Branch, head | What it has |
|---|---|---|
| `icecream-backend` | `main`, `e452c54` | The `icecream` package under Poetry 2.3.1. A test-only CI workflow (`.github/workflows/test.yml`). A Dockerfile that installs the hash-checked lock export with pip. The local stack (`local/`). Still the migration backend's behavior: SQLite registry and in-memory sessions, which move to SQL Server in ICE-6 |
| `icecream-frontend` | `main`, `6fe3574` | The migration-frontend snapshot plus a test-only CI workflow |
| alerts-bi-admin | `feat/icecream`, `7ee553d` (worktree `worktrees/alerts-bi-admin-icecream`) | `dev` merged into `main` (migration head 022), and `AnthropicLlmClient`, chosen by `LLM_PROVIDER=anthropic`. It streams, with 64,000 max tokens and a cache breakpoint on the system prompt. Its base URL is pinned to `https://api.anthropic.com`. It sits in Poetry group `anthropic`, which the production image (`--only main`) leaves out. It's imported lazily, and both adapters have `close()` |

Neither new repo has a GitHub remote. Don't create or push one without Yarin's OK.

## Open items

1. **Task 3 Step 4: done 2026-12-02.** Live run `faa53247…` on `claude-opus-5-5`: 7 batches in 34.1 s, 0 retries, 7 `succeeded` rows in `llm_review_attempts` (all `end_turn`). Tokens: 3,039 input, 57,306 cache reads (batches 2–7, 9,551 each), 2,968 output, plus about 9,551 cache-write tokens on batch 1. Cost about $0.13 at $4/$20/$0.20/$5 per MTok. Verdicts: 2 flagged, 5 good; readiness 60%.
2. **Example rule titles in the seed** (`local/seed_data.py`) need Yarin's approval: Kafka, PostgreSQL, Redis, HTTP 5xx, disk, Elasticsearch, Airflow, Spark.
3. **The v1 rule shape in the seed is a placeholder** (`v1_rule` in `local/seed_data.py`). Ask Yarin for one real v1 rule example: labels, annotations and how it routes to Appchi v1.
4. **The seeded v2 rules missing `site` show in the v1 lane** until ICE-7 follows ST-1: a rule sending to Appchi V2 is v2 even if it fails the standard.

Deferred minor items, none blocking:
- **CI hardening:** `permissions: contents: read`, `timeout-minutes`, Poetry on 3.12, `mypy icecream local tests`. The frontend has no linter.
- **Admin client:**
  - `_retry_after` is duplicated;
  - the audit records `max_completion_tokens` as None while 64,000 applies;
  - `ImportError` is caught too broadly;
  - `provider` could be a `Literal`;
  - the audit doesn't record `cache_creation_input_tokens` (`anthropic_client.py:119` stores only cache reads), so cache-write cost isn't visible.
- **Seed:**
  - write `.env` atomically (temp file plus rename);
  - the policy update replaces the whole tree;
  - `has_site` and `operator` naming;
  - bare-name imports in `local/`.

## Next plan

**Written 2026-12-02, waiting for Yarin's review.** It is three plans, one per repository, in `docs/superpowers/plans/`:
- `2026-12-02-icecream-admin-data.md`: ICE-4, ICE-5, migrations 023 to 026, and `rule_uid_of` in shared 0.1.11.
- `2026-12-02-icecream-backend-contract-signin.md`: the rest of ICE-3, and ICE-6.
- `2026-12-02-icecream-frontend-frame.md`: ICE-3's frontend part, and ICE-10.

Run admin Task 1 first. The backend needs admin Tasks 1 and 10; the frontend's Task 2 needs the backend's Task 3.

The scope notes below were the input to these plans.


Follow the Jira task order and dependencies (`docs/icecream-jira-tasks.md`), as amended by the plan-changes doc. Next up:
- **ICE-3, the rest:** the API contract as stub FastAPI routes with generated TypeScript types, `/healthz`, one error body, and the log helper.
- **ICE-4:** teams in SQL (migration 023), loaded by the weekly run.
- **ICE-5:** cycles and active time, and `run_icecream_alerts` (migration 024).
- **ICE-6:** sign-in on SQL sessions (025, 026), the Grafana client and folder permissions.
- **ICE-10:** the page frame and common parts.

Ask Yarin which tasks are his and which go to the team.

Sign-in per Segev's design (SI-1 to SI-3, NF-5):
- **Login:** username and password checked once against Grafana `GET /api/user`. The password is never stored.
- **Sessions:** a 32-byte HttpOnly session cookie, hashed in SQL; 7 days idle, 30 days at most.
- **Daily check:** every 24 h, the server checks the user still exists and is enabled.
- **Writes:** go through one service account after a folder Edit permission check.

## Environment

- **Poetry 2.3.1** is at `~/.venvs/poetry231/bin/poetry`; the `poetry` on PATH is 1.8.3 and gives false errors. Use Python 3.12.
- **Admin install,** per its README: `poetry sync --no-root`, then `pip install --no-deps -e .`. 6 tests in `tests/unit/test_logging_setup.py` and `tests/unit/test_log_forwarding.py` fail on `main` itself, not because of this work.
- **Docker, running:**
  - `alerts-bi-sqlserver` (:1433), `alerts-bi-es` (:9200);
  - `icecream-grafana-1` (127.0.0.1:3400, admin/admin, 10 seeded rules), `icecream-prometheus-1` (:9092);
  - `assistant-grafana` (:3300) and `assistant-prometheus` (:9091), which belong to the assistant work. Leave them alone.
- **Local stack** (`icecream-backend/local/README.md`):
  - start with `docker compose -f local/docker-compose.yml up -d --wait`;
  - seed with `poetry run python local/seed_grafana.py`, which writes `GRAFANA_URL` and `GRAFANA_ADMIN_TOKEN` into `.env`;
  - restart the backend after re-seeding.
- **Grafana 12.3.0 with the seeded `icecream-local` token** (org role Admin, not a server admin), checked 2026-12-03 for backend Task 6:
  - `GET /api/users/lookup?loginOrEmail=admin` gives **403**. The session re-check falls back to the org endpoints (`/api/org/users/search` and `/api/teams/search`), which give 200.
  - `GET /api/folders/checkout/permissions` gives **200**. Each item has `userLogin`, `teamId`, `team`, `role` (not `builtInRole`), a numeric `permission` (1, 2, 4), `permissionName` and `inherited: false`. A new root folder lists its creator (Admin), `role: Editor` (Edit) and `role: Viewer` (View).
  - Test: subfolder `checkout-sub` under `checkout`, with Edit granted to a test team on `checkout`. **`GET /api/folders/checkout-sub/permissions` gives 200 and `[]`.** The inherited grant is not listed: no item, no `inherited`, `role` or `builtInRole` fields. `GET /api/access-control/folders/checkout-sub` lists every inherited grant with `isInherited: true`, `builtInRole`, `teamId`, `userLogin` and a text `permission` (`"View"`, `"Edit"`, `"Admin"`).
  - **Since the Task 6 follow-up, `check_folder_permission` reads `GET /api/access-control/folders/<uid>`.**
    - The service-account token gets 200. Each item has `isManaged`, `isInherited`, `userId`/`userLogin`, `teamId`/`team`, `builtInRole`, `actions` and a text `permission`. The list also holds the unmanaged `builtInRole: "Admin"` entry.
    - Levels map as View→1, Edit→2, Admin→4. Any other value grants nothing.
    - For `checkout-sub` the endpoint lists the inherited team Edit, admin Admin, Editor Edit and Viewer View, each with `isInherited: true`, plus Admin with `isInherited: false`.
    - Live check (2026-12-03): a member of the granted team passed View and Edit on `checkout-sub`, and a non-member was refused both.
    - For a folder Grafana doesn't have, this endpoint answers **500, not 404**. The client then asks `GET /api/folders/<uid>`, and a 404 there means "folder not found".
  - The test team, users, grant and subfolder were deleted after both checks, and `checkout` has its default grants again.
- **Test totals:** icecream-backend 172 tests, icecream-frontend 24 tests plus typecheck, admin 1,179 (plus the 6 that fail on `main`).

## Rules

- Local branches only. **No push to any origin** until Yarin approves, and he approves only once the MVP is proven working (2026-12-02). No merge or PR either.
- Never touch `dev`/`main` of the existing repos or Segev's branches.
- Never print keys or tokens: the admin worktree `.env`, the icecream-backend `.env`, `migration-ui-backend/.env`.
- Examples use generic systems (Kafka, PostgreSQL…), never internal names.
- Use the official SDK for standard protocols.
- Commits end with the Co-Authored-By and Claude-Session lines.
