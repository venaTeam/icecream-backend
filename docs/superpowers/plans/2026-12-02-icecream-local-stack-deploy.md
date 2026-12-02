# Icecream local stack with the mock's teams, OpenShift deployment and redirects Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build ICE-12 and ICE-13 as amended.
- ICE-12: one command starts Grafana, Prometheus and SQL Server, migrates the database, and loads the mock's six teams, so every screen shows the mock's numbers. This uses the real Grafana 12 container of `local/`, not a fake Grafana.
- ICE-13: the OpenShift template and runbook for both pods, the frontend's nginx image, and the old addresses of the portal and the migration tool mapped in Icecream's own router.

**Architecture:**
- **One sample file:** `icecream-backend/local/sample/mock_teams.json`, exported once from the mock's own `seedTeams()`. It feeds two loaders, so the live rules and the weekly rows can't disagree:
  - `local/seed_grafana.py` creates the mock's folders, policies and rules in Grafana;
  - admin's `scripts/load_icecream_sample.py` writes the teams, published weeks, `run_icecream_alerts` rows and registry rows through admin's own functions. Admin owns the schema.
- **Redirects** are client routes in icecream-frontend. nginx serves `index.html` for every path that is not `/api/` or a file, and the old hostnames are extra Routes to the same service. No code goes into alerts-bi-portal or migration-frontend (plan-changes doc).

**Tech Stack:** Node 22 (`node:vm`), Docker Desktop, Grafana 12.3.0, Prometheus, SQL Server 2022 (`alerts-bi-sqlserver`), Python 3.12 with Poetry 2.3.1, OpenShift templates, `nginxinc/nginx-unprivileged`, React Router 6, Vitest, pytest with PyYAML.

**Spec:** alerts-bi-design branch `backup/icecream-spec`:
- `docs/icecream-jira-tasks.md`: ICE-12 and ICE-13.
- `docs/icecream-technical-plan.md`: "Deployment on OpenShift", "Redirects (NF-8)".
- `docs/icecream-spec.md`: NF-3, NF-5, NF-6, NF-7, NF-8, FR-6.
- The mock's `app.js` `seedTeams` `:260-352` and `dataTeam` `:174-258`.
- Amended by `docs/superpowers/specs/2026-12-02-icecream-plan-changes.md`: a real Grafana for ICE-12; the redirects move into Icecream.

**Depends on:**
- Admin-data plan, Tasks 3 (`import_registry`), 7 (`alert_id_of`, `write_icecream_alerts`) and 10 (026).
- Backend contract plan, Task 1 (`/healthz`, SQL settings).
- Frame plan, Task 4 (routes).
- Backend rules plan, Task 6 (`TeamStore`), only for the stack check in Task 4.

## Global Constraints

- **Repositories and branches:**
  - `icecream-backend` and `icecream-frontend` on their local `main`;
  - admin only in the worktree `worktrees/alerts-bi-admin-icecream` on `feat/icecream`. Another agent may be editing it: pull nothing, rebase nothing, and commit only the files a task names.

  Never touch `dev`/`main` of existing repos, Segev's branches, alerts-bi-portal, migration-frontend or alerts-bi-design. **Push nothing to any origin** until Yarin approves after the MVP.
- **CI runs tests only:** lint, types and unit tests. No image is built in CI; image checks run locally.
- **Never print or commit a secret.** `.env` files are written with mode 600 and never printed. Tokens, passwords and the SQL password never appear in a ConfigMap, a log line or a script's output (NF-5).
- **The sample data is the mock's invented data** (Kafka, PostgreSQL, Redis…). The list needs Yarin's approval (see the index); nothing internal is added.
- **Every redirect target is an Icecream address;** nothing redirects off-site.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` only.

## Review Focus

1. **An old portal link whose team id is a `~` hex token, or a token that doesn't decode.** The token decodes to the team's Icecream address; a bad one lands on Teams, never on an error page (NF-8). Task 6: `team token decoded` and `bad token to Teams`.
2. **Reload or a shared deep link such as `/teams/checkout/rules/pg-disk-usage` in the built image.** nginx answers `index.html` with 200, not 404, and `/api/` still reaches the backend (FR-6). Task 5: `deep link served`.
3. **Loading the sample twice.** The second run replaces the six teams' rows and leaves the same counts, with no doubles, and other teams untouched. Task 2: `test_load_twice_same_counts`.
4. **The mock's v1 Critical, no runbook alerts** (Legacy Batch Jobs). The weekly engine can't produce them yet (admin-data Task 7 leaves the v1 bit to ICE-2), so the loader writes masks directly; they must load into Review. Task 2: `test_batch_v1_critical_in_review`.
5. **A secret in the template's ConfigMap, or a printed password.** A test fails when a ConfigMap key matches the Secret's keys or `TOKEN|PASSWORD|KEY`, and the stack script's output holds no value from `.env`. Task 4: `test_stack_prints_no_secret`; Task 5: `test_no_secret_in_configmap`.

---

### Task 1: Export the mock's sample data once

**Files (icecream-backend):**
- Create: `local/sample/export_mock.mjs`, `local/sample/mock_teams.json`, `local/sample/README.md`

**Interfaces:**
- Produces: `mock_teams.json` = `{ "grafana": "https://grafana.example.com", "folders": FOLDERS, "policies": POLICIES, "weeks": WEEKS, "teams": seedTeams() }`, taken from the mock after `seedTeams()` ran (which fills `FOLDERS` for the Data Pipelines folders).
- `export_mock.mjs <path to app.js>` needs no package:
  - it runs `app.js` in a `node:vm` context whose `document`, `window` and storage are inert proxies;
  - it calls `seedTeams()` there;
  - it writes the JSON with two-space indent.

  It runs once: `node local/sample/export_mock.mjs <tmp>/app.js`, with the mock taken by `git show backup/icecream-spec:docs/mockups/icecream/app.js` in alerts-bi-design. (A probe on 2026-12-03 gave Checkout 13 alerts, 12 to fix, 107 cycles, 1,164 events; Data Pipelines 221 alerts, 201 to fix.) The committed JSON is the source; the script records how it was made.

- [ ] **Step 1: Run the export** and commit the JSON.
- [ ] **Step 2: Check the JSON** with a one-off `jq`:
  - six teams;
  - Checkout Platform has 13 alerts whose cycles add to 107 and events to 1,164 (OV-1's example);
  - Data Pipelines has 221 alerts;
  - every alert's `rule` names a rule of its team.
- [ ] **Step 3: Commit.** `Export the mock's sample teams as the local stack's data`.

### Task 2: Load the sample into SQL through admin's functions

**Files (admin worktree, `feat/icecream`):**
- Create: `scripts/load_icecream_sample.py`, `tests/engine/integration/test_load_icecream_sample.py`

**Interfaces:**
- Consumes: `import_registry` (admin-data Task 3), `persist_run` (`src/engine/db/repositories.py:314`), `alert_id_of` and `write_icecream_alerts` (admin-data Task 7), the run dict built as `scripts/benchmark_reads.py:payload` (`:65`) builds it, and the publication insert of `benchmark_reads.publish` (`:219`).
- Produces: `python scripts/load_icecream_sample.py --sample <mock_teams.json> [--big-week N]`. On the database of `SQL_*`, in one transaction per team:
  1. **Clear:** delete the six sample teams' runs (`delete_run`), their `rule_migrations` rows with `team_id` among them, and their team rows.
  2. **Teams:** write them with `import_registry` on a `LoadedRegistry` built from the JSON (`id`, `name`, `v1ops`, `v2ops` as `v2_operators`, `folders`, panels `[]`). Because `import_registry` refuses a non-empty `teams` table, add `import_registry(..., allow_existing=True)` as a keyword for this loader only.
  3. **Weeks:** six published weeks per team with alerts, the week index `i` ending at `2026-11-23T00:00Z − 7·i days`. `phase_derived` is `phase_<phaseIdx>` this week and `phase_<history[i-1].phase>` before; a phase of 3 is `done`.
  4. **This week's rows:** one `run_icecream_alerts` row per mock alert:
     - `problem_mask` from `problems` and `pattern` with the bits of admin-data Task 7;
     - `checked = (checked !== false)`;
     - `rule_url = <grafana>/alerting/grafana/<rule uid>/view`;
     - `cycles` and `events` as given;
     - `active_seconds` parsed from `"6 d 20 h"`, `"25 min"`, `"1 h"`;
     - `first_seen` and `last_seen` parsed from `"Nov 16, 08:12"` in 2026 UTC.
  5. **Earlier weeks:** synthetic rows whose totals equal that history row: `v1a` alerts with `v1c` cycles over `rl` distinct v1 rules of the team, and `v2a` alerts of which `v2ok` meet the standard.
  6. **Registry:** one `rule_migrations` row per migrated rule: `source = 'icecream'`, `created_via = 'clone'`, `team_id`, `migrated_by` from the mock, and `migrated_at` = the mock's `migratedAt` at 12:00 UTC.
  7. `--big-week N` replaces Data Pipelines' latest week with `N` alerts spread over its rules (NF-3).

- [ ] **Step 1: Write the failing tests** (integration, `alerts_bi_test`).
  - `test_checkout_numbers`: in `icecream_alerts`, Checkout's latest week has 13 rows, 107 cycles and 1,164 events.
  - `test_data_pipelines_221`.
  - `test_history_totals`: Checkout's week 2 (`Nov 2 to 8`) has `v1a = 13`, `v1c = 112`, `rl = 6` (mock `:266`).
  - `test_batch_v1_critical_in_review`: `nightly-export` alerts have bit 4.
  - `test_registry_rows_in_their_weeks`: Checkout's `Payment error rate` row has `migrated_at` 2026-11-12T12:00Z, in the week ending 2026-11-16. (The mock's history `mig` numbers are drawn separately and need not match the rows; History reads the rows.)
  - `test_load_twice_same_counts`.
  - `test_big_week`: `--big-week 50000` leaves 50,000 rows in Data Pipelines' latest week.
- [ ] **Step 2: Run them.** `poetry run pytest tests/engine/integration/test_load_icecream_sample.py -q -rs`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them, ruff and mypy.** Expected: PASS.
- [ ] **Step 5: Commit** only the two files and the `import_registry` change. `feat(local): load the icecream mock teams into SQL`.

### Task 3: Seed Grafana with the mock's folders, policies and rules

**Files (icecream-backend):**
- Modify: `local/seed_data.py` (`TEAMS` and `all_rules()` read `local/sample/mock_teams.json`), `local/seed_grafana.py` (contact points and policy routes for every name in `policies`), `tests/local/test_seed_grafana.py`, `local/README.md`

**Interfaces:**
- Produces:
  - **Folders:** every folder of the sample, with its title from `folders` (for example `ckt-api` "Checkout / API").
  - **Rules:** every rule of every team, with the mock's UID, title and folder, in group `local`:
    - v1 through the placeholder `v1_rule` with the mock's labels, `object` kept as `object`;
    - v2 through `v2_rule`, with the label `<operator>: "true"` and the mock's labels and annotations.
  - **Query:** each rule uses `prometheus_query("vector(0)", 1)`, so nothing fires locally.
  - **Ownership:** a rule shared by two teams' data (same UID) is created once.

- [ ] **Step 1: Write the failing tests** (respx, as the file's existing tests do):
  - the rule bodies for `pg-disk-usage` (v1, `object: postgres`) and `apigw-cpu` (v2, label `Appchi - checkout: "true"`);
  - eight policy routes;
  - no duplicate UID.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; then reseed the local Grafana.** `poetry run python local/seed_grafana.py`. Expected: PASS; Grafana lists the sample's rules.
- [ ] **Step 5: Commit.** `Seed the local Grafana with the mock's folders, policies and rules`.

### Task 4: One command for the whole stack

**Files (icecream-backend):**
- Create: `local/stack.py`, `local/grafana_ctl.py`, `tests/local/test_stack.py`
- Modify: `local/README.md`, `.env.example`

**Interfaces:**
- **`poetry run python local/stack.py up`** needs `ALERTS_BI_ADMIN_DIR` (the admin worktree). In order, it:
  1. runs `docker compose -f local/docker-compose.yml up -d --wait`;
  2. runs `docker compose -f $ALERTS_BI_ADMIN_DIR/docker-compose.yml up -d sqlserver` and waits for it to answer;
  3. creates database `icecream_local` if it is missing;
  4. runs `poetry run alerts-bi-admin db setup` in the admin directory with `SQL_DATABASE=icecream_local`;
  5. seeds Grafana (Task 3);
  6. runs Task 2's loader;
  7. writes `SQL_DATABASE` and the SQL connection settings into `.env` with `update_env_file`.

  It prints step names and counts only.
- `stack.py down` stops both compose projects. `stack.py reset` also drops `icecream_local` and Grafana's volume.
- **`local/grafana_ctl.py`** drives the cases the old fake Grafana was for:
  - `stop` and `start` (Grafana down: LM-3);
  - `touch <uid>`, which rewrites the rule's `summary` annotation through the API, so its `updated` moves behind Icecream's back (GR-6).

  A slow Grafana is covered by the respx unit tests only (rule cache Task 4 of the rules plan); the real container has no delay switch.

- [ ] **Step 1: Write the failing tests.**
  - `test_stack_prints_no_secret` (unit): run `up` with subprocess calls stubbed, and its output holds no value written to `.env`.
  - `test_stack_up` (integration, skipped unless `ICECREAM_STACK=1`): after `up`, `GET /healthz` is 200, and signed in as admin/admin, `GET /api/teams` lists the six sample teams.
  - `test_touch_moves_updated`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `ICECREAM_STACK=1 poetry run pytest tests/local -q -rs`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Start the local stack with the mock's teams in one command`.

### Task 5: The OpenShift template, the frontend image and the runbook

**Files:**
- Create in icecream-backend:
  - `deploy/openshift/icecream.yaml`
  - `deploy/openshift/values.example.env`
  - `deploy/openshift/README.md`
  - `tests/test_openshift_deploy.py`
- Create in icecream-frontend: `deploy/nginx.conf.template`, `scripts/check-image.sh`
- Modify in icecream-frontend: `Dockerfile` (a Node 22 build stage, then `nginxinc/nginx-unprivileged` pinned by digest, port 8080, `envsubst` of `BACKEND_URL`)
- Modify in the admin worktree: `deploy/openshift/logging.yaml` (the collector's NetworkPolicy admits `app: icecream-backend`), and the admin test that pins the admitted apps

**Interfaces:**
- **Template parameters:**
  - `BACKEND_IMAGE` and `FRONTEND_IMAGE`, by digest;
  - `HOST`;
  - `LEGACY_HOSTS`, a comma list of the portal's and the migration tool's hostnames;
  - `GRAFANA_URL`, `COMPLIANCE_URL`, `ORIGIN`, `SQL_SERVER`, `SQL_PORT`, `SQL_DATABASE`, `LOG_LEVEL`.
- **Objects:**
  - ConfigMap `icecream-config`, holding the non-secret parameters.
  - Secret `icecream-secrets`. Its keys are exactly the secret settings `Settings.from_env` and `load_sql_config()` read (`GRAFANA_ADMIN_TOKEN`, `SQL_USER`, `SQL_PASSWORD` as of the contract plan), with no values.
  - Backend Deployment: replicas 1, strategy `Recreate` (one replica: the rule cache), port 8000, `runAsNonRoot`, read-only root filesystem, readiness and liveness on `/healthz`, label `app: icecream-backend`.
  - Frontend Deployment on port 8080.
  - Two Services.
  - One Route with edge TLS for `HOST`, and one per `LEGACY_HOSTS` entry to the same frontend Service (NF-8).
- **nginx:**
  - `location /api/` proxies to `${BACKEND_URL}`;
  - `location /assets/` is cached for a year (immutable);
  - every other path is `try_files $uri /index.html`;
  - the header `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'`;
  - no outside address (NF-7).
- **Runbook sections:** "Install", "Upgrade", "Check" (`/healthz`, sign-in, one team's Rules), "Rollback" (the previous image digests; the tables stay), "Import the old registry at cutover" (`python -m icecream import-registry`, then `seed-registry`).

- [ ] **Step 1: Write the failing tests.**
  - `test_openshift_deploy.py`:
    - backend replicas 1 and `Recreate`;
    - both containers `runAsNonRoot`;
    - `test_no_secret_in_configmap`;
    - the Secret keys equal the settings' secret names;
    - one Route per legacy host;
    - the backend label matches the admin NetworkPolicy's.
  - `check-image.sh` (local only): build the image, run it with `BACKEND_URL` set to a stub server, then:
    - `deep link served`: `/teams/checkout/rules/pg-disk-usage` answers 200 with the app's `index.html`;
    - `/api/x` reaches the stub;
    - a missing asset answers 404;
    - the CSP header is set.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `poetry run pytest tests/test_openshift_deploy.py -q` and `scripts/check-image.sh`.** Also start the backend image locally with `values.example.env` and check `/healthz`. Expected: PASS.
- [ ] **Step 5: Commit** in each repository. `Add the OpenShift template, the nginx image and the runbook`.

### Task 6: Old addresses open the same thing in Icecream

**Files (icecream-frontend):**
- Create: `src/legacy/redirects.ts`, `src/legacy/redirects.test.ts`, `src/legacy/LegacyRedirect.tsx`
- Modify: `src/routes.tsx` (the old paths route to `LegacyRedirect`)

**Interfaces:**
- Produces `legacyTarget(pathname: string, search: string) -> Promise<string | null>`. It is async because an alert address needs SHA-256 through `crypto.subtle`. Its table:

| Old address (portal on `dev`, migration tool) | Icecream address |
|---|---|
| `/` with `?rule_url=` or `?folder_url=` | `/teams` (no team is known; NF-8 minimum) |
| `/teams/{t}` | `/teams/{t}/overview` |
| `/teams/{t}/weeks?week=W&tab=X` | the row for tab X, week W |
| `/teams/{t}/weeks/{W}` | `/teams/{t}/overview?week=W` |
| `/teams/{t}/weeks/{W}/fix?schema=S…` | `/teams/{t}/alerts?week=W&schema=S` (other parameters dropped) |
| `/teams/{t}/weeks/{W}/volume` | `/teams/{t}/alerts?week=W` |
| `/teams/{t}/weeks/{W}/dashboards`, `/slides` | `/teams/{t}/overview?week=W` |
| `/teams/{t}/weeks/{W}/migration` | `/teams/{t}/plan?week=W` |
| `/teams/{t}/weeks/{W}/history` | `/teams/{t}/history` |
| `/teams/{t}/weeks/{W}/alert?schema&application&key` | `/teams/{t}/alerts/{hex sha256(schema␟application␟key)}?week=W`, the id of admin's `alert_id_of` |

- **Team ids:** `{t}` is decoded as `alerts_bi_shared.team_urls.decode_team_id` does (`~` + UTF-8 hex), then `encodeURIComponent`-ed. A bad token gives `/teams`.
- **Weeks:** `W` is the portal's key, the week's end date (`window_end.date()`), which is also Icecream's `week` key (rules plan, Task 7).
- **Applications:** `apps` with one value becomes `app`; several are dropped (one value now: FR-5).
- **`LegacyRedirect`** navigates with `replace` to the target, or to `/teams` when the target is null.

- [ ] **Step 1: Write the failing tests.**
  - One case per table row.
  - `team token decoded`: `/teams/~636865636b6f7574/weeks/2026-11-23` → `/teams/checkout/overview?week=2026-11-23`.
  - `bad token to Teams`: `/teams/~zz/weeks/2026-11-23` → `/teams`.
  - The alert id of `("v1", "payments-db", "disk-full")` equals the hex computed in Python with `hashlib.sha256("v1\x1fpayments-db\x1fdisk-full".encode())`; write the expected hex into the test.
  - `apps=a&apps=b` drops the filter.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`, and add one Playwright case: `/teams/checkout/weeks/2026-11-23/fix?schema=v1` lands on the Alerts address.** Expected: PASS.
- [ ] **Step 5: Commit.** `Map the portal's and the migration tool's old addresses`.

## Requirement coverage

NF-3 (Task 2, `--big-week`). NF-5 (Tasks 4, 5). NF-6 (Task 5: the log stream reaches the collector). NF-7 (Task 5). NF-8, FR-6 (Tasks 5, 6). LM-3, GR-6 on the stack (Task 4). NF-9: every screen can be opened with the mock's teams (Tasks 1 to 4).

## Not in this plan

- **A hand-written fake Grafana, and a slow-Grafana switch.** Replaced by the real container (plan-changes doc). Slowness is tested with respx.
- **`ADMIN_URL` and `ICECREAM_CHECK_TOKEN`.** They belong to Check fixed (ICE-19) and join the template then.
- **Applying the template.** No deployment is authorized; ICE-23 does it.
- **A SQL login limited to Icecream's tables.** It needs the database-owning team.
- **Opening a rule or folder from an old `?rule_url=` link.** There is no team in that address; see the index's open questions.
