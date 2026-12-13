# Icecream thin MVP on-prem: deployment runbook

Date written: 2026-12-06. For the on-prem deployment of the Icecream thin MVP and the
alerts-bi-admin service it depends on.

Every command, path, variable, port, migration and probe below comes from the three repositories
at the commits in section 0. A "(from `path`)" note names the source file. The source repository is
named first where it is not clear: `backend:`, `frontend:` or `admin:`. When the repositories do not
give a value, this runbook says **OPERATOR INPUT** or **OPEN ITEM** and does not guess.

---

## 0. Purpose, components and versions

### What this deploys

| Component | Repo, branch, commit | What runs | Port |
|---|---|---|---|
| Icecream backend | `venaTeam/icecream-backend`, `main`, `15781a15bc44bd6ef0c1fd9d4be62c048ad9e09b` | Deployment `icecream-backend` (FastAPI, `python -m icecream`), 1 replica, Recreate | 3000 |
| Icecream frontend | `venaTeam/icecream-frontend`, `main`, `60b09c9c058a5bdc647a1c17e68143bc29b0fedc` | Deployment `icecream-frontend` (nginx-unprivileged). It serves the app and sends `/api/` to the backend | 8080 |
| alerts-bi-admin | `venaTeam/alerts-bi-admin`, `feat/icecream`, `c4549ca513965c46cac368b7e982e1514b4a1304` (PR #52 into `dev`, **not merged**) | Deployment `alerts-bi-admin` (init container `migrate`, containers `admin` and `run-worker`), CronJob `alerts-bi-weekly`, one-off Jobs | 8200 |

The backend uses the shared library `alerts_bi_shared` 0.1.11 as a wheel in `vendor/`
(backend: `vendor/SOURCE`, `vendor/SHA256SUMS`). It is built from alerts-bi-admin
`feat/icecream`, `packages/shared`.

### What it needs that this package does not hold

- **SQL Server.** One database that admin's migrations own. Icecream has no schema of its own
  (backend: `README.md`, "SQL Server").
- **Grafana.** Sign-in, folders and alert rules. For this first deploy, the **integration** Grafana,
  not production (1.9). Which credential each component uses: 1.8. Icecream never creates folders. Another system,
  Pandora, owns them.
- **The compliance service.** The backend reads the Alert Standard from it at `COMPLIANCE_URL`
  (backend: `icecream/compliance/client.py`, paths `/api/v1/standard/schema` and `/api/v1/evaluate`).
  It is not in this package. **OPERATOR INPUT:** it must already run and be reachable from the cluster.
- **Elasticsearch.** Admin reads alerts from it.
- **The on-prem model gateway.** An OpenAI-compatible `/v1` chat-completions endpoint with tool
  calling. Admin's weekly assessment uses it, and so does the optional Icecream assistant.
- **Optional:** admin's log collector `alerts-bi-logs`. The Icecream ConfigMap always sets
  `LOG_FORWARD_URL=http://alerts-bi-logs:9880`. Without the collector, Icecream still works and
  logs `log.forward_failed` (backend: `deploy/openshift/icecream.yaml`, `deploy/openshift/README.md`).

### Label injection (part of `main` since 2026-12-07)

`main`, the build this runbook deploys, includes the former branch `feat/label-injection` of **both**
Icecream repos. It adds only assistant behaviour:

- When asked to migrate a v1 rule, the assistant previews the rule's query once
  (Grafana `POST /api/v1/eval`) and fills a field with `{{ $labels.<label> }}` first, when that label is
  on every series and the field has no allowed-values list (never severity or environment). A fixed v1
  label of the same key no longer hides it. The card shows the values the template gives today and, when
  it replaces a v1 label, the line "Replaces the V1 label {label} = {value}".
- Grafana evaluates a rule's query **at most once per rule version** (rule uid + `updated`), also when two
  people ask at once. A preview is kept in memory until the rule is edited or the backend restarts. The
  per-person folder View and data-source Query checks still run on every use.

No new setting, secret, table or migration. It matters only when the assistant is on (D4 = yes).

### Metrics (part of `main` since 2026-12-07)

`main` adds Prometheus metrics. Each service has its own `/metrics`, with no token, reachable
inside the cluster only (the Route and nginx's `/api/` do not reach either):

| Service | Port | What it serves |
|---|---|---|
| `icecream-backend` | 3000 | Requests by method, route and status, and their times. With the assistant on, its usage too (answers, cards shown, answer time, active users, migrations by surface) |
| `icecream-frontend` | 9113 | nginx's own counters (requests, connections), from the container `nginx-exporter` in the frontend pod |

What changes for this deploy:

- **A third image.** `nginx-exporter` runs the official `nginx/nginx-prometheus-exporter`, version
  `1.4.2`. It is not built from this package. It must come from the image mirror of the air-gapped
  network: 6.5 finds it. The Template has a new required parameter, `NGINX_EXPORTER_IMAGE`.
- **The frontend pod has two containers**, so it shows `2/2 Running`.
- **Both repos must be at or after these commits**, or the frontend's metrics show `nginx_up 0`:
  backend `567f81f`, frontend `7a75332`. The commits in the table above are older.
  **OPERATOR INPUT:** Yarin confirms the commits to build before section 6.
- `ASSISTANT_METRICS_TOKEN` and `GET /api/assistant/metrics` no longer exist. Remove the variable
  if an older deploy set it.
- No new secret, table or migration. Prometheus itself is not part of this package: 8.7 checks
  the two endpoints, and pointing Prometheus at them is the cluster's own work (section 13).

### The order of the work

1. Collect the inputs (section 1), with the Grafana token (1.8) and the integration check (1.9).
2. Get the code (section 2).
3. Database: migrations 023 to 030, then the teams import (section 3).
4. Deploy admin and run the weekly job (section 4).
5. Grafana prerequisites (section 5).
6. Build the Icecream images, and find the exporter image in the mirror (section 6).
7. Deploy Icecream (section 7).
8. Smoke test (section 8).
9. Read the inventory of the old services (section 9).
10. Cut over the old hosts, only when D5 = yes (section 10). Never on the integration Grafana (1.9).

### The old services

Icecream replaces the alerts-bi portal and the old migration tool (frontend and backend). The
compliance service stays as its own service for now. Section 9 lists each old service and the
hosts before and after cutover. Section 10 moves the old hosts to Icecream.

### Two meanings of "migrations"

This runbook uses the word for two unrelated things. Always say which one.

**1. SQL schema migrations: admin's `001` to `030`.**

They change the database's tables and views. This deploy needs `023_teams`,
`024_icecream_alerts`, `025_web_sessions`, `026_rule_migrations`, `027_rule_changes`,
`028_team_links_requests`, `029_team_department_group` and `030_deleted_rule_backups` (section 3).

- **Files.** Each is a SQL file `src/engine/db/migrations/0NN_<name>.sql` with an Alembic revision
  `src/engine/db/migrations/versions/0NN_<name>.py`. `env.py` builds the connection from the
  application's own settings.
- **Records.** The database records the head in `alembic_version` and keeps each file's checksum
  in `schema_migrations` (admin: `src/engine/db/ledger.py`, `src/engine/db/migrate.py`).
- **How they run.** Always through `alerts-bi-admin db setup`: it creates `SQL_DATABASE` if
  needed, applies only the pending migrations, and refuses a changed file. It runs in one of two ways:
  1. the init container `migrate` of the Deployment `alerts-bi-admin`, at every admin rollout
     (admin: `deploy/openshift/admin.yaml`);
  2. a one-off Job from `admin-job.yaml`, with the console stopped (admin: README,
     "Maintenance migration").

  This runbook uses the Job, in 3.5. The init container then finds nothing to do (4.1).
- **List the pending ones.** `alerts-bi-admin db status`, as a Job (3.4) or in the pod (4.2).
  Each line says `applied` or `pending`.
- **See that they applied.** In 3.5, the Job prints one `applied <revision>` line for each. After
  4.1, the `migrate` log says `database is up to date`, and `db status` shows every line
  `applied`, the last one `029_team_department_group`. In SQL, `SELECT version_num FROM
  alembic_version` answers `029_team_department_group` (4.2).
- **No way back.** They only go forward. Downgrades are not implemented, and going back means a
  database restore (11.2).

**2. Rule migrations: copying a v1 Grafana alert rule to a v2 rule.**

These are Grafana rules, and the records of which rule became which.

- **The old tool's records.** The old migration tool kept them in a SQLite file `migrations.db`,
  in `REGISTRY_DATA_DIR` (default `./data`), on a PVC (migration-ui-backend:
  `docs/PLAN-v1-migrated-flag.md` section 4; `src/registry/store.ts`).
  - The table `migrations` has one row per action: `id`, `original_uid`, `original_title`,
    `created_uid`, `created_title`, `folder_uid`, `deleted_original`, `created_via`,
    `migrated_by` and `migrated_at` (UTC, no zone).
  - `created_via` is `clone`, `clone-and-delete`, `create`, `seed` or `view-delete`.
  - Its one-time folder seeder wrote `seed` rows for "`<title>`" and "`<title>-v2`" pairs it found,
    and listed each scanned folder in a second table, `seed_scan`.
- **How the old records reach Icecream.** Once, at cutover:
  `python -m icecream import-registry <file>` (10.6).
  - It copies every row of `migrations` into `rule_migrations`, with `source = 'old tool'`,
    `source_id` = the old `id`, and `team_id` NULL.
  - A unique index on (`source`, `source_id`) makes a second import add nothing (admin:
    `026_rule_migrations.sql`; backend: `icecream/registry/old_import.py`).
  - `seed_scan` is not imported. Icecream's `rule_migration_seed_scans` stays empty. Only
    `/healthz` reads it, and nothing writes it (backend: `icecream/registry/store.py`). The
    thin MVP removed the seeder (`seed-registry`; backend: handoff `2026-12-05-thin-mvp-handoff.md`).
  - **OPEN ITEM, for Yarin:** a pair the old tool never recorded (a folder it never scanned) is
    unknown to Icecream.
- **What Icecream records.** Each new migration is one `rule_migrations` row (backend:
  `icecream/actions/migrate.py`, `icecream/actions/create.py`, `icecream/assistant/routes.py`):
  - `source = 'icecream'`;
  - `team_id` = the team page it was made from;
  - `migrated_by` = the person's Grafana login;
  - `created_via` = `clone`, `clone-and-delete` (the original deleted), `create`, or `assistant`;
  - `folder_uid`: the destination for a clone, create or assistant clone, and the source folder
    for a clone-and-delete (`icecream/rules.py`);
  - `deleted_original` is set when the original is later deleted.

  Edits and deletes of rules go to `rule_changes`, the append-only audit, not to `rule_migrations`.
- **How old rows count for a team.** Old rows have no team. Icecream counts them for a team
  through the team's folders (a clone-and-delete) or through the rules in its published weeks
  (backend: `icecream/registry/store.py`, `icecream/weekly.py`).
- **How to check the numbers.** After the import, 10.7 compares `rule_migrations` with the old
  file. 10.10 lists the counts by `source` and `created_via`.

### How an AI assistant must use this runbook

1. Follow the sections in order. Do not skip a step, and do not reorder steps.
2. Before section 2, ask the operator for every value in section 1. Each `<INPUT:NAME>` in a
   command is one of those values. Never invent a value, and never use an `example.internal`
   placeholder as a real value.
3. Run the **Verify** after every step. Compare the output with **Expect**. If they differ,
   **STOP**. Report the command, its output and the step number. Do not try a fix that this
   runbook does not give.
4. A line marked **STOP** is a hard stop. Continue only after the person named there confirms
   in writing.
5. **Never print a secret.** Do not run `cat`, `env`, `printenv`, `oc get secret -o yaml`,
   `oc set env --resolve` or `oc describe` on anything that holds a secret. The operator types
   every secret into the value files in an editor. Never ask for a secret in chat. To check a
   secrets file, print only its key names (the command is given).
6. Run every command in **bash**, not zsh or sh. The loops need bash (backend:
   `deploy/openshift/README.md`, "Install").
7. Change nothing in Grafana yourself. Section 5 is done by the Grafana administrator.
8. Stop only processes and objects that this runbook names. Never delete data.

---

## 1. Inputs to collect first

Ask for all of these before section 2. **Secret** values are typed by the operator straight into
the files named in the table. The AI assistant never sees them.

### 1.1 Decisions and approvals

| # | Input | Used in | Notes |
|---|---|---|---|
| D1 | Written approval from Yarin to apply admin migrations 023 to 028 from the **unmerged** branch `feat/icecream` (PR #52) to this database | 3.4 | **STOP without it.** Migrations only go forward. If PR #52 changes one of these files before it merges, a later image refuses the database with `APPLIED BUT FILE CHANGED` (admin: `deploy/openshift/README.md` 7.3). |
| D2 | Fresh install or upgrade of alerts-bi-admin | 3.2 | Found by a command in 3.2. Do not ask. |
| D3 | On an upgrade with pending migrations: the database owner's four written confirmations (backup, window size, window outside the weekly schedule, how to run the migrations) | 3.4 | admin: `deploy/openshift/README.md` 7.4. **STOP without them.** |
| D4 | Turn on the Icecream assistant now? (`yes` or `no`) | 6.3, 7.4 | `no` skips 7.4 and 8.6. |
| D5 | Cut over the old portal and migration-tool hosts now? (`yes` or `no`) | 10 | **`no` for this first deploy**, because it uses the integration Grafana (1.9). The cutover is for production only. Default `no`. `yes` runs section 10 after section 8 passed, and needs the inputs of 1.7. It moves the old hosts to Icecream, imports the old rule-migration registry once, and scales the old portal and migration tool to 0 |
| D6 | Enable the weekly scheduler now? | 4.4 | On an upgrade, keep what runs today. With `LLM_ENABLED` false, unassessed weeks are published after three days (admin: README section 9). |

### 1.2 Cluster, registry and build

| # | Input | Used in | Secret |
|---|---|---|---|
| C1 | `NS`: the OpenShift project. Use the project that holds alerts-bi-admin and its log collector | everywhere | no |
| C2 | The path where the zip was unpacked (`PKG`) | 2 | no |
| C3 | `ADMIN_REPO`, `BACKEND_REPO` and `FRONTEND_REPO`: where the code is checked out (made in 2.2) | 3 to 7 | no |
| C4 | `ADMIN_VALUES_DIR` and `ICECREAM_VALUES_DIR`: two private folders outside every repository | 3, 7 | no (they will hold secrets) |
| C5 | The registry and repository for each image, for example `<registry>/alerts-bi/icecream-backend` | 3.1, 6 | no |
| C6 | Registry login for `podman login` / `docker login` | 3.1, 6 | **yes** (the operator types it) |
| C7 | A build host with podman or docker that can pull `python:3.12-slim`, `node:22-alpine` and `nginxinc/nginx-unprivileged:1.30-alpine@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03` (from the three Dockerfiles), directly or through a mirror | 3.1, 6 | no |
| C8 | Package mirrors. They must serve the three lockfiles: admin `poetry.lock`, backend `poetry.lock` (plus the vendored wheel), frontend `package-lock.json` | 3.1, 6 | Yarin's own concern. The backend build takes `PIP_INDEX_URL` as a build argument. The admin and frontend Dockerfiles have no mirror argument (**OPEN ITEM**, for Yarin). |
| C9 | Does the admin image come from the private GitLab pipeline, or is it built by hand? | 3.1 | admin: README section 2 says CI or GitLab builds it |
| C10 | A private CA bundle file (PEM), if Elasticsearch, the model gateway, Grafana or the compliance service uses a private CA | 3.3, 7.2 | no |
| C11 | `IMAGE_MIRROR`: the registry (and path prefix) where the air-gapped network mirrors Docker Hub images, and whether pods of the cluster can pull from it. Used to find `nginx/nginx-prometheus-exporter` | 6.5 | no |

### 1.3 Database (SQL Server)

| # | Input | Used in | Secret |
|---|---|---|---|
| S1 | `SQL_HOST` (admin) = `SQL_SERVER` (Icecream values): the host name, reachable from the cluster | 3.3, 7.2 | no |
| S2 | `SQL_PORT` (default `1433`) | 3.3, 7.2 | no |
| S3 | `SQL_DATABASE`: the one database admin migrates. Use the same value in admin and Icecream | 3.3, 7.2 | no |
| S4 | `SQL_ENCRYPT`: `true` or `false`. Use the same value in admin and Icecream | 3.3, 7.2 | no |
| S5 | Admin SQL login `SQL_USER` / `SQL_PASSWORD`. It must be able to connect to `master`, and be `db_owner` on `SQL_DATABASE` (admin: README section 2) | admin `secrets.env` | **yes** |
| S6 | Icecream SQL login `SQL_USER` / `SQL_PASSWORD`. It needs read and write access to the tables in 7.1. It needs no schema-change rights (backend: `deploy/openshift/secrets.example.env`). **OPEN ITEM:** the repositories hold no grant script for this login. The database owner either grants the tables in 7.1 or reuses the admin login. The login must **not** be a member of `alerts_bi_reader`, because migrations 023 to 028 DENY that role on these tables | Icecream `secrets.env` | **yes** |

### 1.4 alerts-bi-admin

| # | Input | Used in | Secret |
|---|---|---|---|
| A1 | `ADMIN_IMAGE` digest (from 3.1) | 3.3 `values.env` | no |
| A2 | `ADMIN_ROUTE_HOST` (empty generates one; on an upgrade, the live host) | 3.3 | no |
| A3 | `WEEKLY_SCHEDULE` in UTC (default `30 2 * * *`; on an upgrade, the live schedule) | 3.3 | no |
| A4 | `ES_URL`, `ES_V1_INDEX`, `ES_V2_INDEX`, `ES_CA_CERT` | admin `config.env` | no |
| A5 | `ES_USERNAME`, `ES_PASSWORD` | admin `secrets.env` | **yes** |
| A6 | `LLM_ENABLED`, `LLM_PROVIDER` (empty means `openai`, the on-prem gateway), `LLM_BASE_URL`, `LLM_MODEL`, `LLM_MODEL_REVISION` | admin `config.env` | no |
| A7 | Admin `LLM_API_KEY` (empty when the gateway needs none) | admin `secrets.env` | **yes** |
| A8 | `teams.json`, the team registry file, from its owner. Never the repository's `config/teams.json`, which is the mock (admin: README section 3) | 3.5 | no |

### 1.5 Icecream

| # | Input | Used in | Secret |
|---|---|---|---|
| I1 | `HOST`: the Icecream host name, without a scheme | 7.2 | no |
| I2 | `ORIGIN`: exactly `https://` followed by `HOST` | 7.2 | no |
| I3 | `LEGACY_HOSTS`: the old portal and migration-tool hosts, comma separated. Only the cutover reads it. **Empty for this first deploy** (D5 = no, 1.9) | 7.2, 10 | no |
| I4 | `GRAFANA_URL`: Grafana's base URL. **Required, with no default.** For this first deploy it is the **integration** Grafana, confirmed in 1.9 (**STOP** without the confirmation). Every place that names Grafana uses the same one (1.9) | 1.8, 1.9, 7.2 | no |
| I5 | `COMPLIANCE_URL`: the compliance service's base URL | 7.2 | no |
| I6 | `GRAFANA_ADMIN_TOKEN`: a Grafana service-account token (`glsa_...`) of the integration Grafana. What it needs, how it is made and how it is proven: 1.8 | Icecream `secrets.env` | **yes** |
| I7 | `SESSION_SECRET`: generated in 7.2 without being printed | Icecream `secrets.env` | **yes** |
| I8 | `SSL_CERT_FILE`: empty, or `/etc/alerts-bi-ca/ca-bundle.crt` when a private CA is used | 7.2 | no |
| I9 | Each team's Grafana folder links, to add in Icecream after the deploy (8.3). Links of the **integration** Grafana (1.9) | 8.3 | no |
| I10 | A Grafana test team in the integration Grafana, with one test folder that Pandora already made, and a throwaway v1 rule in it. Their uids are `FOLDER_UID` and `RULE_UID` in 1.8 c. Example names: team `orders-platform`, folder `kafka-consumers`, rule `orders-consumer lag high (runbook test)` | 1.8, 8.4 | no |

### 1.6 Assistant (only when D4 = yes)

| # | Input | Used in | Secret |
|---|---|---|---|
| L1 | `LLM_BASE_URL`: the gateway's `/v1` base URL. The `openai` SDK adds `/chat/completions` to it (backend: `icecream/assistant/llm.py`). Do not put credentials in the URL, because 8.6 prints it | 7.4 | no |
| L2 | `LLM_MODEL`: the exact model id | 7.4 | no |
| L3 | `LLM_API_KEY` (leave empty when the gateway needs none) | Icecream `secrets.env` | **yes** |
| L4 | `LLM_MAX_TOKENS_FIELD`: `max_tokens` (default) or `max_completion_tokens` (only for OpenAI reasoning models) | 7.4 | no |
| L5 | Does the gateway's certificate come from a private CA? If yes, that CA must be in the bundle of 7.2, because `SSL_CERT_FILE` replaces the default trust store | 7.2 | no |

### 1.7 Cutover (only when D5 = yes)

| # | Input | Used in | Secret |
|---|---|---|---|
| X1 | The service owner's written go and the cutover time. The old hosts answer 503 for the minutes of 10.8 | 10.2 h | no |
| X2 | The `edit` role in each old project (to scale and to delete Routes), and the right to list Routes in every project (`oc get route -A`). Without it, each project's owner names its Routes | 10.2 c | no |
| X3 | For each old host: the project and name of the Route that holds it, and its Service (found in 10.2 c) | 10.2, 10.8 | no |
| X4 | The old backend, old frontend and portal Deployments, with their projects and replica counts (found in 10.2 d). **OPEN ITEM:** the old tool's repositories hold no deploy files, so the names come only from the cluster | 10.2 to 10.9 | no |
| X5 | The folder of `migrations.db` (`REGISTRY_DATA_DIR`) and its PVC (found in 10.2 e) | 10.4 | no |
| X6 | `CUT_DIR`: a new private folder outside every repository. It will hold Route files that may contain private keys, and the registry copy | 10.1 | no (but private) |
| X7 | Whether `oc debug` is allowed in the old project. If not, the project's owner copies `migrations.db` out of the PVC | 10.4 | no |

### 1.8 Grafana access: which token or credential, for what

Only Icecream's backend calls Grafana. The compliance service calls Grafana too, but only for
Icecream, with Icecream's token. Admin, the portal and the old tool need nothing new.

| # | Input | Used in | Secret |
|---|---|---|---|
| G1 | A host that reaches Grafana over HTTPS, with `curl` and `python3`: the build host (C7) or a bastion. The checks of 1.8 and 1.9 run there | 1.8, 1.9 | no |
| G2 | The Grafana administrator has made the service account and its token in the **integration** Grafana, in the org that holds the team folders (steps below). The operator types the token into `$IVALUES/grafana-token` in an editor (one line, nothing else) | 1.8, 7.2 | **yes** |
| G3 | The token's expiry date and who renews it. When it expires, every Grafana call after sign-in fails with HTTP 401 (table below) | 1.8 | no |
| G4 | Does the integration Grafana accept a username and password for the people who will sign in? Icecream's sign-in sends them as HTTP Basic (backend: `icecream/grafana/client.py` `_authorization`, `icecream/routes/auth.py`). A person whose account has no Grafana password cannot sign in. **OPERATOR INPUT**, from the Grafana administrator | 8.2 | no |
| G5 | The uid of a data source that the test rule (I10) queries. 1.8 c prints it. Only when D4 = yes | 1.8 c | no |

#### a. Each component, and what it uses

| Component | Env var or Secret key | Kind of credential | Rights it needs | What breaks without it, or when it is too weak |
|---|---|---|---|---|
| **Icecream backend: sign-in** | Nothing is stored. The person types their Grafana username and password on Icecream's sign-in page | The person's own **username and password**. They are sent once, as HTTP Basic, to `GET /api/user`, `GET /api/user/teams` and `GET /api/user/orgs`, then dropped (backend: `icecream/routes/auth.py`; `icecream/deps.py` `user_grafana`, "used only to check them at login") | The person must be a member of the org that the service account works in (`role_in_org`, with the org from `GET /api/org`). Section 5.1 makes them Viewer | Wrong password, or not in that org: "The username or password is not valid." Grafana down or refusing: "Grafana can't be reached. Try again." (`icecream/routes/auth.py`, `icecream/grafana/client.py`) |
| **Icecream backend: every call after sign-in** | `GRAFANA_ADMIN_TOKEN`, a key of the Secret `icecream-secrets` (I6). It works with `GRAFANA_URL` in the ConfigMap `icecream-config` (I4) | A Grafana **service-account token** (`glsa_...`) (backend: `deploy/openshift/secrets.example.env`). The backend does not start without it: `GRAFANA_ADMIN_TOKEN must be set` (`icecream/config.py`) | Org role **Admin** in the org of the team folders, which is how the local stack makes it (backend: `local/seed_grafana.py`, `"role": "Admin"`; `local/README.md`). Each call is in table b. **OPEN ITEM** (5.5): whether a weaker role is enough. The checks in c prove every read | `/healthz` stays `ok`, because it does not call Grafana. But every team page, rule and write fails with "Grafana rejected the alerts-migration admin account (HTTP 401)" (or `403`), error `grafana_admin_error` (`icecream/grafana/errors.py`, `icecream/errors.py`). The Verify of 8.2 shows it |
| **migration-compliance** | **None of its own.** On every call, Icecream sends `X-Grafana-Url` (its `GRAFANA_URL`) and `X-Grafana-Token` (its `GRAFANA_ADMIN_TOKEN`) (backend: `icecream/compliance/client.py`). The service reads `COMPLIANCE_GRAFANA_INSECURE_TLS` (default `false`). It also defines `COMPLIANCE_GRAFANA_URL`, but no route reads it, because `X-Grafana-Url` is a required header (compliance `feat/folder-uid-token-auth`: `src/config.py`, `src/api/grafana_credentials.py`) | Icecream's service-account token, forwarded. Only the build from `feat/folder-uid-token-auth` accepts a token (9.1) | The rights of Icecream's token. `evaluate` calls `GET /api/v1/provisioning/alert-rules/<uid>` and `GET /api/v1/provisioning/policies`; `notification-policies` calls the second (`src/api/evaluate.py`, `src/api/policies.py`, `src/grafana/client.py`). `backtest` calls `POST /api/v1/eval`, and on a 404 it falls back to `GET /api/datasources/proxy/uid/prometheus/api/v1/query_range` (`src/api/backtest.py`, `src/grafana/eval_client.py`) | The team policy list, backtest and the assistant's evaluate fail. A `main` build answers 422 (9.1) |
| **alerts-bi-admin and its weekly run** | None | None | **None. Admin never calls Grafana.** No Grafana setting is in its code or deploy files (admin `feat/icecream`; `docs/upstream/contracts/teams.schema.json`: "The MVP never calls Grafana"). It reads the alerts from Elasticsearch (A4). It takes each rule's uid from the alert's `alert_rule_url` (admin: `packages/shared/src/alerts_bi_shared/insights/estimate.py` `rule_uid_of`; `src/engine/db/icecream_models.py` `_rule_uid`, stored in `run_icecream_alerts.rule_uid`) | Nothing |
| **Old migration tool backend, at cutover** | Its own `GRAFANA_URL`, and `GRAFANA_ADMIN_TOKEN` or `GRAFANA_ADMIN_USERNAME` and `GRAFANA_ADMIN_PASSWORD` (migration-ui-backend `main`: `src/config.ts`, `src/grafana/client.ts`) | Already set in its Deployment | **Nothing new is made for it.** The cutover scales it to 0 and keeps its Secret, for rollback (10.3, 10.12). Its Grafana is the one its users work in today, so its registry names that Grafana's rules (1.9) | Nothing while it runs 0 replicas |
| **alerts-bi-portal** | None | None | **None.** It only shows the rule links that are in the alerts (portal `main`: `src/tabs.py`). On `feat/migrate-button` it calls the old tool, not Grafana, with `PORTAL_MIGRATION_STATUS_TOKEN` (10.11) | Nothing |

#### b. The calls of Icecream's service account, and what a person needs

After sign-in, Grafana never sees the person's own credentials. For each action, Icecream uses
the service account to read the grants of the folder, or of the data source, and checks that the
person holds the level by role, team or user grant. Then the service account makes the call
(backend: `icecream/permissions.py`, `icecream/grafana/access.py`, `icecream/deps.py`: "Every
Grafana call after login goes through the admin account"). An org Admin passes every check
(`is_org_admin`).

| Call, made with `GRAFANA_ADMIN_TOKEN` | What it is for | Source (backend) |
|---|---|---|
| `GET /api/org` | The org the token works in. Sign-in accepts only people in this org | `icecream/grafana/client.py` `current_org_id`; `icecream/routes/auth.py` |
| `GET /api/access-control/folders/<uid>` | The person's **View** check (a folder's rules, opening a rule, adding a folder to a team) and **Edit** check (create, edit, delete, the destination of Migrate) | `icecream/permissions.py` `check_folder_permission`; `icecream/grafana/access.py` `may_view` |
| `GET /api/folders/<uid>` | A folder's title, and whether it exists | `icecream/grafana/client.py` `get_folder` |
| `GET /api/ruler/grafana/api/v1/rules/<folder uid>` | A team folder's rules. The ruler API is used **only to read** | `icecream/grafana/client.py` `get_folder_rules` |
| `GET /api/v1/provisioning/alert-rules/<uid>`, `GET /api/v1/provisioning/folder/<uid>/rule-groups/<group>` | One rule, and its group's interval | `icecream/grafana/client.py` `get_rule`, `get_rule_group` |
| `POST /api/v1/provisioning/alert-rules`, `PUT /api/v1/provisioning/alert-rules/<uid>`, both with `X-Disable-Provenance: true` | Migrate, create and edit. The header keeps the rule editable in Grafana | `icecream/grafana/client.py` `create_editable_rule`, `update_rule` |
| `DELETE /api/v1/provisioning/alert-rules/<uid>`, sent without that header | Delete, and the undo of a failed Migrate | `icecream/grafana/client.py` `delete_rule`; `icecream/actions/write.py` |
| `GET /api/org/users/search`, `GET /api/teams/search`, `GET /api/teams/<id>/members` | The session re-check, every `SESSION_RECHECK_HOURS` (24) | `icecream/session/recheck.py` |
| `GET /api/users/lookup`, `GET /api/users/<id>/orgs`, `GET /api/users/<id>/teams` | The same re-check when the account is a Grafana **server admin**. On a 403 it falls back to the row above. Optional | `icecream/grafana/client.py` `lookup_user` |
| `GET /api/frontend/settings` | Assistant only: Grafana's edition, Open Source or Enterprise | `icecream/assistant/grafana.py` |
| `GET /api/access-control/datasources/<uid>` | Assistant only: the person's **Query** check on each data source of a rule, before a preview or a backtest. On Open Source this answers 404, and there is no per-data-source check | `icecream/assistant/grafana.py` `datasource_permissions`; `icecream/assistant/backend.py` |
| `POST /api/v1/eval` | Assistant only: the rule preview (read-only) | `icecream/assistant/grafana.py` `eval_rule` |
| `POST /api/v1/rule/backtest` | Assistant only: the backtest (read-only). It needs Grafana's feature toggle `alertingBacktesting`. Without it, Grafana answers 404 and the assistant reports backtest as off | `icecream/assistant/grafana.py` |

What a **person** needs in Grafana:

| To | The person needs | Source (backend) |
|---|---|---|
| Sign in | A Grafana account with a password (G4) in the service account's org. Viewer is enough (5.1) | `icecream/routes/auth.py` |
| See a team's rules, alerts and folders, and add a folder to a team | **View** on the folder. Without it, Icecream answers "Some details require Grafana folder access." or "You don't have access to that folder in Grafana." | `icecream/grafana/access.py`; `icecream/rules.py`; `icecream/teams.py` |
| Migrate a rule | **View** on the rule's folder (**Edit** when the original is deleted), and **Edit** on the destination folder | `icecream/actions/migrate.py`; `icecream/actions/write.py` `destination` |
| Create, edit or delete a rule | **Edit** on the rule's folder | `icecream/actions/write.py` `edit_folder`, `destination`; `icecream/actions/edit.py`; `icecream/actions/delete.py` |
| Use the assistant (D4 = yes) | **View** on the folders of the rules it reads. For a preview or a backtest on Grafana Enterprise, also **Query** on each data source the rule uses | `icecream/assistant/backend.py` |

Icecream matches team grants against the person's teams stored at sign-in. They are refreshed
every 24 hours (12.5).

#### c. Create the token (Grafana administrator), then prove it (operator)

The Grafana administrator does these steps in the **integration** Grafana (1.9), in the org that
holds the team folders:

1. Administration, then Service accounts, then **Add service account**. Give it a name, for
   example `icecream-backend`, and the role **Admin** (table a; **OPEN ITEM** in 5.5).
2. On that service account, **Add service account token**. Choose an expiry and write it down (G3).
3. Give the token to the operator by a private channel. **Never in chat**, and never to the AI
   assistant.
4. For the assistant's backtest (D4 = yes) only: the feature toggle `alertingBacktesting` must
   be on. Without it, everything else still works.

These steps use Grafana's own screens, which no repository describes. The operator puts the token
into a file without showing it:

```bash
IVALUES=<INPUT:ICECREAM_VALUES_DIR>      # C4, private
umask 077; mkdir -p "$IVALUES"
# The operator opens "$IVALUES/grafana-token" in an editor and pastes the token: one line.
chmod 600 "$IVALUES/grafana-token"
grep -c '' "$IVALUES/grafana-token"; grep -c '^glsa_' "$IVALUES/grafana-token"
```

**Expect** `1` and `1`: one line that starts with `glsa_`. The token itself is never printed.

**Verify** each read that Icecream makes, on G1. Run it in bash, with `set +x`:

```bash
set +x
GRAFANA_URL=<INPUT:GRAFANA_URL>          # I4: the integration Grafana, confirmed in 1.9
FOLDER_UID=<INPUT:FOLDER_UID>            # the test folder of I10
RULE_UID=<INPUT:RULE_UID>                # the throwaway v1 rule of I10
CACERT=<INPUT:CA bundle file or empty>   # C10; empty uses the default trust store
G=${GRAFANA_URL%/}
TOKEN=$(tr -d '\r\n' < "$IVALUES/grafana-token")
code() { curl -sS ${CACERT:+--cacert "$CACERT"} -o /dev/null -w '%{http_code}' \
  -H "Authorization: Bearer $TOKEN" -H 'Accept: application/json' -H 'Content-Type: application/json' "$@"; }
for p in /api/org "/api/folders/$FOLDER_UID" "/api/access-control/folders/$FOLDER_UID" \
         "/api/ruler/grafana/api/v1/rules/$FOLDER_UID" "/api/v1/provisioning/alert-rules/$RULE_UID" \
         "/api/org/users/search?perpage=1&page=1" "/api/teams/search?perpage=1&page=1" \
         /api/v1/provisioning/policies; do
  echo "$(code "$G$p") GET $p"
done
```

**Expect** `200` on every line. If the Grafana administrator has not made the throwaway rule yet
(8.4), its line answers `404`: run that line again after the rule exists.

- `401` on every line: the token is wrong, or it was made in another Grafana. **STOP.**
- `403` on a line: the service account's role is too weak for that call. **STOP.** Send the
  lines, never the token, to the Grafana administrator.
- `404` on the folder or rule lines: a wrong uid, or the token works in another org than the
  folder. **STOP.**

Writes cannot be proven without writing. 8.4 proves them on the throwaway rule: a Migrate (`POST`
with `X-Disable-Provenance`) and a delete (`DELETE`).

**The compliance service, with the same token** (only when the compliance URL is reachable from
G1; otherwise 7.5 runs the same check from the backend pod):

```bash
COMPLIANCE_URL=<INPUT:COMPLIANCE_URL>    # I5
curl -sS ${CACERT:+--cacert "$CACERT"} -o /dev/null -w '%{http_code}\n' \
  -H "X-Grafana-Url: $G" -H "X-Grafana-Token: $TOKEN" "${COMPLIANCE_URL%/}/api/v1/notification-policies?prefix=x"
```

**Expect** `200`. A `422` means a `main` build of the compliance service, which needs a username
and password (9.1). **STOP**, and ask for the `feat/folder-uid-token-auth` build.

**The assistant's calls** (only when D4 = yes). First, find the test rule's data sources and
Grafana's edition (neither is secret):

```bash
curl -sS ${CACERT:+--cacert "$CACERT"} -H "Authorization: Bearer $TOKEN" -H 'Accept: application/json' \
  "$G/api/v1/provisioning/alert-rules/$RULE_UID" \
  | python3 -c 'import json,sys; print("data sources:", sorted({q.get("datasourceUid") for q in json.load(sys.stdin).get("data") or []} - {"__expr__"}))'
curl -sS ${CACERT:+--cacert "$CACERT"} -H "Authorization: Bearer $TOKEN" -H 'Accept: application/json' \
  "$G/api/frontend/settings" | python3 -c 'import json,sys; print("edition:", (json.load(sys.stdin).get("buildInfo") or {}).get("edition"))'
```

Use one of the printed uids as G5. Then:

```bash
DS_UID=<INPUT:G5>
echo "$(code "$G/api/access-control/datasources/$DS_UID") GET data source permissions"
echo "$(code -X POST --data '{"data":[],"condition":"A"}' "$G/api/v1/eval") POST /api/v1/eval (empty body on purpose)"
echo "$(code -X POST --data '{}' "$G/api/v1/rule/backtest") POST /api/v1/rule/backtest (empty body on purpose)"
unset TOKEN
```

**Expect:**

- Data source permissions: `200` on Enterprise. On `edition: Open Source`, `404` is expected,
  because Open Source has no per-data-source permissions.
- `/api/v1/eval`: not `401`, `403` or `404`. The body is empty on purpose, so Grafana refuses it,
  and a `400` is the normal answer.
- `/api/v1/rule/backtest`: not `401` or `403`. A `404` means `alertingBacktesting` is off, so
  the assistant's backtest is off (not a stop). Write it down.

**STOP** on a `401` or `403` in any line.

Keep `$IVALUES/grafana-token` until 7.2, which puts the token into the Secret and deletes the file.

### 1.9 This first deploy uses the integration Grafana, not production

For this first deploy, `GRAFANA_URL` (I4) is the **integration** Grafana. It has no default to
fall back on:

- the Template marks it `required` (backend: `deploy/openshift/icecream.yaml`, parameter `GRAFANA_URL`);
- `values.example.env` holds only a placeholder.

The code's own default, `http://localhost:3000` (`icecream/config.py`), never applies, because
the ConfigMap always sets the value.

**D5 must be `no`.** The cutover (section 10) is for production only:

- the old hosts are the ones people use today;
- the old registry names the rules of the Grafana the old tool works in (1.8 a);
- importing that registry into an Icecream that reads another Grafana would mark the wrong rules.

**Verify that this is the integration Grafana** (on G1; `/api/health` needs no token and is the
health check of the local stack, backend: `local/docker-compose.yml`):

```bash
GRAFANA_URL=<INPUT:GRAFANA_URL>
CACERT=<INPUT:CA bundle file or empty>
python3 - "$GRAFANA_URL" "$CACERT" <<'PY'
import json, ssl, sys, urllib.parse, urllib.request
url, ca = sys.argv[1].rstrip("/"), sys.argv[2]
parts = urllib.parse.urlsplit(url)
ctx = ssl.create_default_context(cafile=ca or None)
with urllib.request.urlopen(url + "/api/health", timeout=15, context=ctx) as answer:
    health = json.load(answer)
print("Grafana host:", parts.hostname, "port:", parts.port or "default", "path:", parts.path or "/")
print("Grafana version:", health.get("version"), "database:", health.get("database"))
PY
```

**Expect** the host, a version and `database: ok`. Then ask the operator, in these words:
"Is `<host>` the **integration** Grafana, not production? Answer yes or no." Record the answer
with the host and the version.

**STOP** in any of these cases:

- the answer is not a written yes;
- the version is empty;
- the call fails.

Use the same `GRAFANA_URL` everywhere below.

#### Every place the Grafana URL appears

All of them must name the same integration Grafana:

| Place | What it holds | For this deploy |
|---|---|---|
| Icecream `values.env` `GRAFANA_URL`, which goes into the ConfigMap `icecream-config` (7.2, 7.3) | The base URL | The integration URL confirmed above |
| Icecream Secret `icecream-secrets`, key `GRAFANA_ADMIN_TOKEN` | The token of 1.8 | Made in the integration Grafana (1.8 c) |
| The compliance service | It is given the Grafana on each call: Icecream sends `X-Grafana-Url` = `GRAFANA_URL` (backend: `icecream/compliance/client.py`). Its own `COMPLIANCE_GRAFANA_URL` is not read by any route (1.8 a) | Nothing to set. If its Deployment sets `COMPLIANCE_GRAFANA_URL`, its owner sets the same URL there, so that nobody is misled |
| Team folder links, added in each team window (8.3) | Stored as the folder uid. The link is rebuilt from `GRAFANA_URL` on every read (backend: `icecream/teams.py` `_read`, `icecream/urls.py` `folder_url`). A link of another Grafana is refused: "That isn't a Grafana folder URL. Copy it from the folder's page; it contains /dashboards/f/." (`icecream/urls.py` `parse_folder_url`; `icecream/teams.py`) | Integration folder links only (I9, I10) |
| The folder link that Migrate and the assistant accept | The same `parse_folder_url` (`icecream/actions/migrate.py`; `icecream/assistant/backend.py`) | Integration folder links only |
| Rule links that Icecream shows | Built from `GRAFANA_URL` (`icecream/assistant/backend.py`, `icecream/assistant/routes.py`) | Follows by itself |
| The CA bundle (`SSL_CERT_FILE`, ConfigMap `alerts-bi-ca-bundle`, C10) | The CAs the backend trusts for Grafana and the compliance service (`deploy/openshift/icecream.yaml`) | Must trust the integration Grafana's certificate |
| `ORIGIN` (the backend's `CORS_ORIGIN`) | **Not a Grafana URL.** It is Icecream's own `https://<HOST>` (`deploy/openshift/icecream.yaml`) | Unchanged by the choice of Grafana |
| The frontend | **No Grafana URL.** Its CSP is `default-src 'self'` (frontend: `deploy/nginx.conf.template`), and the browser talks only to Icecream | Nothing |
| alerts-bi-admin | **No Grafana URL** (1.8 a). It reads Elasticsearch (`ES_URL`, A4) | See the data consequences below |
| `LEGACY_HOSTS` and section 10 | The old hosts. Only section 10 reads them | D5 = `no`. Leave `LEGACY_HOSTS` empty in `values.env`. The Template does not read it (`deploy/openshift/icecream.yaml` has no such parameter) |

#### What the data will look like

| # | Input | Used in | Secret |
|---|---|---|---|
| G6 | Which Elasticsearch, and which indexes, admin reads (A4): integration's or production's? **OPERATOR INPUT** | 1.9 | no |
| G7 | Do the integration Grafana's rules have the same uids as production's (for example, a copy made from production)? **OPEN ITEM**, for the Grafana administrator | 1.9 | no |

- **Rules.** The rules Icecream lists, opens and migrates are the integration Grafana's: the
  team folders (8.3) and every call go there (1.8 b).
- **Writes.** The test migration of 8.4 and any later one write only to integration. Their
  records are in the shared database (S3): `rule_migrations` rows with `source = 'icecream'`,
  and `rule_changes` rows. `rule_changes` refuses UPDATE and DELETE (8.4).
- **Alerts.** The weekly run's alerts come from admin's Elasticsearch (G6). Each alert is given
  to a team by its operator (`team_operators`, 3.6), not by Grafana. It is linked to a rule only
  by the uid in its `alert_rule_url` (1.8 a). Two cases:
  - If G6 is production, the alerts carry production's rule uids. They match integration's rules
    only when G7 is yes.
  - If G6 is integration, they match integration's rules, but there may be few alerts or none.

When the uids differ, this is what the code leads to. It is an **OPEN ITEM** to confirm on the
first deploy (write down what you see in 8.3):

- **Rules page.** A rule that fired in the alerts but that the team's integration folders do not
  hold is listed under **"Not in your folders"**, named by its alert's message. Sources:
  - backend `icecream/rules.py` (`team_uids`, and `load_team_rules`: "Only a fired rule the
    snapshot doesn't hold is named from its alerts");
  - frontend `src/components/rules/FolderSection.tsx`.
- **Opening or migrating that rule.** Grafana answers 404, so Icecream answers **"This rule was
  deleted."** (backend: `icecream/actions/reads.py` `open_rule`, `icecream/actions/write.py`
  `fresh_rule`, `icecream/rules.py` `RULE_DELETED`).
- **Integration rules that fire in none of the alerts.** They are listed in their folder, quiet,
  with no alerts.
- **Overview and Action plan.** They count the alerts and these "Not in your folders" rules.
- **When G7 is yes.** The uids match, and Icecream shows the integration copy of each rule (its
  title and folder) beside the alerts. A Migrate then changes the **integration** copy only.

#### Switching from integration to production later

Do this only after Yarin's written go. Each step reuses a section of this runbook:

1. **Grafana prerequisites again, on production.** Run section 5 on the production Grafana. The
   Grafana administrator confirms it in writing.
2. **A new service account and token in production.** Run 1.8 c against the production URL,
   with every Verify. The integration token does not work there. After the switch, the Grafana
   administrator revokes the integration token.
3. **The values.** In `values.env`:
   - set `GRAFANA_URL` to production;
   - change the CA bundle (C10) if production's certificate has another CA.

   Run the 1.9 Verify, and this time the operator answers "production". Keep `values.previous.env` for rollback (11.1).
4. **The Secret.** Make a new `secrets.env` with the production `GRAFANA_ADMIN_TOKEN` and a newly
   generated `SESSION_SECRET` (7.2). Every cookie is signed with `SESSION_SECRET`, so changing it
   signs everyone out (backend: `deploy/openshift/README.md`, "Install"; `icecream/session/middleware.py`).
   Everyone then signs in again against production.
5. **Apply and restart.** Render and apply as in 7.3. Then
   `oc rollout restart deployment/icecream-backend -n "$NS"`: a changed Secret or ConfigMap is
   read only when a pod starts (backend: `deploy/openshift/README.md`). Run 7.5.
6. **The team folders, entered again.** Each team's `team_folders` rows hold integration's folder
   uids, and the links are rebuilt with the new host (1.9, "Every place"). In each team window,
   remove every folder and add the production folder links (8.3). List them before and after:

   ```bash
   sql_query "SELECT team_id, folder_uid FROM team_folders ORDER BY team_id, position"
   ```

   **Expect** after the switch only production folder uids, each opening in production Grafana.
7. **The integration test records.** The `rule_migrations` rows with `source = 'icecream'` made
   on integration name integration rules. List them:

   ```bash
   sql_query "SELECT original_title, created_title, folder_uid, migrated_at FROM rule_migrations WHERE source = N'icecream' ORDER BY migrated_at"
   ```

   **OPEN ITEM, for Yarin:** whether the database owner removes these rows before production. This
   runbook never deletes data. The `rule_changes` rows stay, because the table refuses deletes.
8. **Elasticsearch.** If G6 was integration, admin's `ES_URL` and indexes move to production
   (admin `config.env`, A4, and its README).
9. **The compliance service.** Nothing to change: it gets the URL and token on each call. If its
   Deployment sets `COMPLIANCE_GRAFANA_URL`, or trusts Grafana's CA, its owner updates them.
10. **Hosts and Routes.** `HOST` and `ORIGIN` stay, unless production uses another host (then
    7.2 and 7.3). Only now may D5 be `yes`: fill `LEGACY_HOSTS` and run section 10.
11. **Smoke test.** Run section 8 again in production, with a production test team, folder and
    throwaway rule (I10).

**Verify (section 1):** every row above has a value, or is marked "not used" with a reason.
D1 is recorded in writing. When D5 = yes, the rows of 1.7 that are not found later have a value too.
The rows G1 to G7 have a value, 1.8 c passed, and the operator confirmed in writing that I4 is the
integration Grafana (1.9). **Expect:** no empty row. **STOP** if D1 or the integration confirmation is missing.

---

## 2. Get the code

The zip `icecream-onprem-2026-12-06.zip` holds one folder, `icecream-onprem-2026-12-06/`, with:

- `source/<repo>/`: the tracked files at each commit;
- `bundles/<repo>.bundle`: the same commits with full git history;
- `README.txt` and `VERSIONS.txt`.

Use the bundles. git checks them, and the commit can be proven.

### 2.1 Unpack and check the bundles

```bash
PKG=<INPUT:PKG>            # the folder where the zip is unpacked
cd "$PKG"
unzip -q icecream-onprem-2026-12-06.zip
cd icecream-onprem-2026-12-06
cat VERSIONS.txt
VERIFY_REPO=$(mktemp -d) && git init -q "$VERIFY_REPO"     # git bundle verify needs a repository
for b in bundles/*.bundle; do git -C "$VERIFY_REPO" bundle verify "$PWD/$b" >/dev/null && echo "ok $b"; git bundle list-heads "$b"; done
rm -rf "$VERIFY_REPO"
```

**Expect** these three heads, and `ok` for each bundle:

```text
c4549ca513965c46cac368b7e982e1514b4a1304 refs/heads/feat/icecream   (alerts-bi-admin)
15781a15bc44bd6ef0c1fd9d4be62c048ad9e09b refs/heads/main            (icecream-backend)
60b09c9c058a5bdc647a1c17e68143bc29b0fedc refs/heads/main            (icecream-frontend)
```

**STOP** if a hash differs.

### 2.2 Clone from the bundles

```bash
WORK=<INPUT:WORK_DIR>      # an empty folder for the three checkouts
mkdir -p "$WORK" && cd "$WORK"
git clone "$PKG/icecream-onprem-2026-12-06/bundles/alerts-bi-admin.bundle"   -b feat/icecream alerts-bi-admin
git clone "$PKG/icecream-onprem-2026-12-06/bundles/icecream-backend.bundle"  -b main icecream-backend
git clone "$PKG/icecream-onprem-2026-12-06/bundles/icecream-frontend.bundle" -b main icecream-frontend
ADMIN_REPO=$WORK/alerts-bi-admin
BACKEND_REPO=$WORK/icecream-backend
FRONTEND_REPO=$WORK/icecream-frontend
for r in "$ADMIN_REPO" "$BACKEND_REPO" "$FRONTEND_REPO"; do git -C "$r" rev-parse HEAD; git -C "$r" status --short | wc -l; done
```

**Expect** the three hashes of 2.1 in the order admin, backend, frontend, each followed by `0`
(a clean tree).

**Verify** that the bundle matches `source/` (optional, but it shows the zip is whole):

```bash
for r in alerts-bi-admin icecream-backend icecream-frontend; do
  diff -rq --exclude=.git "$WORK/$r" "$PKG/icecream-onprem-2026-12-06/source/$r" && echo "same $r"
done
```

**Expect** `same` three times. **STOP** on any difference.

If git is not available, use `source/<repo>/` directly. You then cannot prove the commit, so say
so in the deployment record.

---

## 3. Database (SQL Server): admin migrations 023 to 030, then the teams import

Admin owns every migration. Icecream holds none. The backend's `/healthz` needs the tables of
migrations 020 and 023 to 030 (backend: `icecream/health.py`).

| Migration | Creates (from admin: `src/engine/db/migrations/`) |
|---|---|
| `023_teams` | tables `teams`, `team_operators`, `team_folders`, `team_changes`; view `icecream_team_operators` |
| `024_icecream_alerts` | table `run_icecream_alerts`; views `icecream_alerts` and `icecream_weeks` (published, not withdrawn, completed runs only) |
| `025_web_sessions` | table `web_sessions` |
| `026_rule_migrations` | tables `rule_migrations` and `rule_migration_seed_scans` |
| `027_rule_changes` | table `rule_changes` (append only: a trigger refuses UPDATE and DELETE) |
| `028_team_links_requests` | column `teams.team_level`; tables `team_links`, `team_link_applications` and `migration_requests` |
| `029_team_department_group` | columns `teams.department` and `teams.team_group` |
| `030_deleted_rule_backups` | table `deleted_rule_backups`, a backup of each rule Icecream deletes |

Migrations run as `alerts-bi-admin db setup`. It creates `SQL_DATABASE` if it is missing,
applies only the missing migrations and refuses checksum drift (admin: README section 5;
`deploy/openshift/admin.yaml`, init container `migrate`). They only go forward. Once a migration
is applied, only a database restore goes back.

### 3.1 Build the admin image (skip if C9 says GitLab builds it)

From admin: `deploy/openshift/README.md` section 2 and `Dockerfile`:

```bash
cd "$ADMIN_REPO"
podman login <INPUT:REGISTRY>          # the operator types the password
podman build -t <INPUT:ADMIN_REPOSITORY>:c4549ca .
podman push <INPUT:ADMIN_REPOSITORY>:c4549ca
oc image info <INPUT:ADMIN_REPOSITORY>:c4549ca
```

**Expect** a `Digest: sha256:<64 hex>` line. Then
`ADMIN_IMAGE=<INPUT:ADMIN_REPOSITORY>@sha256:<64 hex>`. If the output lists several platforms,
add `--filter-by-os=linux/amd64` and use that digest. If the registry needs credentials, add
`--registry-config=<auth.json>` (admin: README, "Image references").

**STOP** if the build fails on a missing package. That is the mirror (C8), which is Yarin's concern.

### 3.2 Shell setup, and fresh install or upgrade

```bash
NS=<INPUT:NS>
VALUES_DIR=<INPUT:ADMIN_VALUES_DIR>
cd "$ADMIN_REPO/deploy/openshift"
oc whoami
oc get project "$NS"
oc get deployment,cronjob,configmap,secret,route,service -n "$NS" -o name
oc get cronjob -n "$NS" -o custom-columns='NAME:.metadata.name,SUSPEND:.spec.suspend,IMAGE:.spec.jobTemplate.spec.template.spec.containers[0].image,COMMAND:.spec.jobTemplate.spec.template.spec.containers[0].command,ARGS:.spec.jobTemplate.spec.template.spec.containers[0].args'
```

**Expect:** `oc whoami` prints a user who has `edit` or `admin` in `$NS`, and the project is listed.

- Neither `deployment.apps/alerts-bi-admin` nor any CronJob running `weekly` exists: this is a
  **fresh install**.
- Otherwise it is an **upgrade**. Note every CronJob that runs `weekly`.

(The rule is from admin: README section 4.)

Define the Job helper in the same shell. It is copied from admin: README section 2.

```bash
admin_job() {  # usage: admin_job <job-name> <alerts-bi-admin arguments...>
  local name="$1"; shift
  oc process --local -f "$ADMIN_REPO/deploy/openshift/admin-job.yaml" \
    --param-file "$VALUES_DIR/values.env" --ignore-unknown-parameters \
    -p "JOB_NAME=$name" -p "JOB_COMMAND=$*" -o yaml | oc create -n "$NS" -f - || return 1
  oc logs -n "$NS" -f "job/$name" --pod-running-timeout=10m
  local i; for i in 1 2 3 4 5 6; do  # the Job status follows the pod by a few seconds
    [ -n "$(oc get job "$name" -n "$NS" -o jsonpath='{.status.succeeded}{.status.failed}')" ] && break
    sleep 5
  done
  if [ "$(oc get job "$name" -n "$NS" -o jsonpath='{.status.succeeded}')" = "1" ]; then
    echo "succeeded=1"; oc delete job "$name" -n "$NS" --wait=false
  else
    echo "FAILED: job/$name kept for inspection"; return 1
  fi
}
```

### 3.3 Admin value files, configuration and Secret

**Fresh install:**

```bash
mkdir -p "$VALUES_DIR"
cp values.env.example  "$VALUES_DIR/values.env"
cp config.env.example  "$VALUES_DIR/config.env"
cp secrets.env.example "$VALUES_DIR/secrets.env"
chmod 600 "$VALUES_DIR/secrets.env"
```

**Upgrade:** run admin: `deploy/openshift/README.md` section **7.1** exactly. It exports the live
`config.env`, `secrets.env` and `teams.json` and compares them with the examples. Then come back here.

The operator now fills the files in an editor. The format is `KEY=value`, with no quotes and no
comment after a value.

- `values.env`: `ADMIN_IMAGE` (A1), `ADMIN_ROUTE_HOST` (A2), `WEEKLY_SCHEDULE` (A3). Keep
  `WEEKLY_SUSPEND=true` for now.
- `config.env`: `SQL_HOST`, `SQL_PORT`, `SQL_DATABASE`, `SQL_ENCRYPT` (S1 to S4),
  `SQL_TRUST_SERVER_CERTIFICATE=true`, the `ES_*` values (A4), and the `LLM_*` values (A6).
  If a private CA serves the model, uncomment `SSL_CERT_FILE=/etc/alerts-bi-ca/ca-bundle.crt`.
- `secrets.env` (the operator only): `SQL_USER`, `SQL_PASSWORD` (S5), `ES_USERNAME`,
  `ES_PASSWORD` (A5), `LLM_API_KEY` (A7).
- `teams.json`: copy the registry file (A8) to `$VALUES_DIR/teams.json`.

**Verify** the files without printing a value:

```bash
grep -E '^(ADMIN_IMAGE|WEEKLY_SUSPEND)=' "$VALUES_DIR/values.env"
grep -E '^(SQL_HOST|SQL_PORT|SQL_DATABASE|SQL_ENCRYPT|ES_URL|LLM_ENABLED|LLM_PROVIDER|LLM_BASE_URL|LLM_MODEL)=' "$VALUES_DIR/config.env"
grep -oE '^[A-Z_]+=.' "$VALUES_DIR/secrets.env" | cut -d= -f1      # key names that have a value
python3 -c "import json,sys; print(len(json.load(open(sys.argv[1]))['teams']), 'teams in the file')" "$VALUES_DIR/teams.json"
oc process --local -f admin.yaml --param-file "$VALUES_DIR/values.env" --ignore-unknown-parameters -o yaml > "$VALUES_DIR/admin.rendered.yaml"
grep 'image:' "$VALUES_DIR/admin.rendered.yaml" | grep -vc '@sha256:'
```

**Expect:**

- `ADMIN_IMAGE` ends in `@sha256:` and 64 hex characters, and `WEEKLY_SUSPEND=true`.
- `SQL_ENCRYPT` is exactly `true` or `false`.
- `SQL_USER` and `SQL_PASSWORD` are among the key names.
- The team count is the number the registry owner gave you.
- `oc process` prints nothing, and the last command prints `0`.

Create the objects (admin: README 6.2, 6.3 and 6.4). The first command is only for a private CA:

```bash
oc create configmap alerts-bi-ca-bundle -n "$NS" --from-file=ca-bundle.crt="$VALUES_DIR/ca-bundle.crt" --dry-run=client -o yaml | oc apply -n "$NS" -f -   # only with a private CA
oc create configmap alerts-bi-config   -n "$NS" --from-env-file="$VALUES_DIR/config.env"  --dry-run=client -o yaml | oc apply -n "$NS" -f -
oc create secret generic alerts-bi-secrets -n "$NS" --from-env-file="$VALUES_DIR/secrets.env" --dry-run=client -o yaml | oc apply -n "$NS" -f -
oc create configmap alerts-bi-registry -n "$NS" --from-file=teams.json="$VALUES_DIR/teams.json" --dry-run=client -o yaml | oc apply -n "$NS" -f -
oc get secret alerts-bi-admin-secrets -n "$NS" -o name 2>/dev/null || oc create secret generic alerts-bi-admin-secrets -n "$NS" --from-literal=ADMIN_SECRET="$(openssl rand -hex 32)"
rm "$VALUES_DIR/secrets.env"
```

**Expect** `created`, `configured` or `unchanged` for each object. Add the CA to the bundle file;
never replace CAs that are already in it.

### 3.4 List the pending migrations, then the migration gate

```bash
admin_job alerts-bi-db-status db status
```

**Expect** `database: <SQL_DATABASE>`, every line `applied` or `pending`, and `succeeded=1`.
`023_teams` to `029_team_department_group` are `pending`, unless an earlier deploy applied them.

- `APPLIED BUT FILE CHANGED`: **STOP.** Never stamp or edit.
- `revision:` names a migration that is not listed: **STOP.** The database is newer than this image.
- `Cannot open database` on a fresh install: the database does not exist yet. `db setup` creates
  it if the login has `dbcreator`. Any other error (login failed, timeout, host not found): **STOP**.

(The rules are from admin: README 6.5 and 7.3.)

**Gate.** Before any pending migration is applied:

- **D1** must be recorded, on every install.
- On an **upgrade**, also the four written confirmations of the database owner (**D3**, admin:
  README 7.4).

**STOP** without them. 015, 016, 017, 018 and 022 rebuild large tables, and 019 erases operator
names for good. Write down which migrations were pending.

### 3.5 Stop every writer, then apply the migrations

**Upgrade only.** Run admin: README **7.2** (drain the run worker), then the scheduler part and
the console part of **7.5**:

```bash
oc patch cronjob <each weekly CronJob from 3.2> -n "$NS" --type merge -p '{"spec":{"suspend":true}}'
oc get cronjob <each weekly CronJob from 3.2> -n "$NS" -o jsonpath='{.status.active}{"\n"}'   # repeat until it prints an empty line
oc scale deployment/alerts-bi-admin -n "$NS" --replicas=0
oc get pods -n "$NS" -l app=alerts-bi-admin -o name                                          # repeat until it prints nothing
```

Then the database owner takes the backup and confirms in writing that it restores. **STOP**
until they confirm.

Now apply the migrations, on both a fresh install and an upgrade (admin: README, "Maintenance migration"):

```bash
admin_job alerts-bi-migrate db setup
admin_job alerts-bi-db-status-after db status
```

**Expect** one `applied <revision>` line for each pending migration and `succeeded=1`, then
every migration `applied`, the last one `029_team_department_group`. Never interrupt `db setup`, and never
add a time limit. If the stream stops with `FAILED` while the Job still runs, follow it with
`oc logs -n "$NS" -f job/alerts-bi-migrate`. If it really failed, **STOP**. Do not start the console.

### 3.6 Import the teams (once)

`teams import` copies the registry file into `teams` and `team_operators` (admin: README 6.7;
`src/cli.py`). It is refused, and writes nothing, when SQL already holds a team. Skip it if
`registry check` in the pod already shows teams (the earlier deploy imported them).

```bash
admin_job alerts-bi-teams-import teams import --registry /etc/alerts-bi/teams.json
```

**Expect** `imported <n> teams` and `succeeded=1`, where `<n>` is the count from 3.3. On a
refusal that names a team, fix `teams.json`, re-create `alerts-bi-registry` (3.3) and run it again
under a new job name.

**Verify** that the file and SQL agree. SQL is checked from the pod in 4.2:

```bash
admin_job alerts-bi-registry-check registry check --registry /etc/alerts-bi/teams.json
```

**Expect** `registry <version> is valid: <n> teams` and one line per team ending
`version <v>, sha256 <hash>`. Keep this output for 4.2.

Note: `teams.json` has no Grafana folders (admin: `docs/upstream/contracts/teams.schema.json`).
After the import, `team_folders` is empty. The teams' folders are added in Icecream (8.3).

---

## 4. Deploy admin, and the weekly run

### 4.1 Deploy

(admin: README 6.6 for a fresh install, 7.6 for an upgrade.) **Upgrade:** first read 7.6,
"Remove the login proxy". Do it only if 7.1 found `oauth-proxy` or the access Role.

```bash
cd "$ADMIN_REPO/deploy/openshift"
oc process --local -f admin.yaml --param-file "$VALUES_DIR/values.env" --ignore-unknown-parameters -o yaml > "$VALUES_DIR/admin.rendered.yaml"
oc apply -n "$NS" --dry-run=server -f "$VALUES_DIR/admin.rendered.yaml"
oc apply -n "$NS" -f "$VALUES_DIR/admin.rendered.yaml"
oc rollout status deployment/alerts-bi-admin -n "$NS" --timeout=60m
oc logs -n "$NS" deploy/alerts-bi-admin -c migrate
```

**Expect:**

- the dry run lists five objects ending in `(server dry run)`;
- `deployment "alerts-bi-admin" successfully rolled out`;
- the migrate log says `database is up to date`, because 3.5 applied everything.

### 4.2 Verify admin

```bash
ROUTE_HOST=$(oc get route alerts-bi-admin -n "$NS" -o jsonpath='{.spec.host}')
curl -sk -w '\n%{http_code}\n' "https://$ROUTE_HOST/healthz"
oc exec -n "$NS" deploy/alerts-bi-admin -c admin -- alerts-bi-admin db status
oc exec -n "$NS" deploy/alerts-bi-admin -c admin -- alerts-bi-admin registry check
oc exec -n "$NS" deploy/alerts-bi-admin -c admin -- alerts-bi-admin weekly --dry-run
oc exec -n "$NS" deploy/alerts-bi-admin -c admin -- alerts-bi-admin weekly-status
```

**Expect** (admin: README section 8):

- `/healthz` returns JSON starting `{"ok":true`, with `elasticsearch` and `sql_server` each
  `"ok":true`, then `200`. Run `curl` from a machine that can reach the router.
- Every migration is `applied`, the last one `029_team_department_group`.
- `registry db is valid: <n> teams`, with the same `<n>`, and each team with the same `sha256`,
  as the file in 3.6. **STOP** on any difference.
- The due weeks are listed, and nothing runs.
- Each enrolled team's latest published week.

Define a read-only SQL helper. It runs in the admin pod with admin's own settings (the pattern is
from admin: README 7.2):

```bash
sql_query() {  # usage: sql_query "<one SELECT>"   read-only; prints rows, never a credential
  oc exec -n "$NS" deploy/alerts-bi-admin -c run-worker -- python -c '
import sys
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import connect
with connect(load_sql_config()) as db:
    for row in db.query(sys.argv[1]):
        print(row)
' "$1"
}
sql_query "SELECT (SELECT COUNT(*) FROM teams) AS teams, (SELECT COUNT(*) FROM team_operators) AS operators, (SELECT COUNT(*) FROM team_folders) AS folders"
```

**Expect** `teams` = `<n>`, `operators` greater than 0, and `folders` = 0 on a first import.

Then check the schema record and the database level:

```bash
sql_query "SELECT version_num FROM alembic_version"
sql_query "SELECT compatibility_level FROM sys.databases WHERE name = DB_NAME()"
```

**Expect** `029_team_department_group`, and a level of `130` or more. Icecream's registry queries use
`OPENJSON`, which needs level 130 (backend: `icecream/registry/store.py`). **STOP** on a lower
level: the database owner must raise it.

### 4.3 How the weekly run fills Icecream's data

- The CronJob `alerts-bi-weekly` runs `alerts-bi-admin weekly` on `WEEKLY_SCHEDULE`, in UTC
  (default `30 2 * * *`). It runs every day and does only the Monday-to-Monday UTC weeks that are
  due, for teams whose `weekly_review` is enabled. Then it publishes them (admin:
  `deploy/openshift/admin.yaml`; `src/engine/cli.py`).
- Each run writes its `run_icecream_alerts` rows in the same transaction as the run (admin:
  `024_icecream_alerts.sql`).
- Icecream reads the views `icecream_alerts` and `icecream_weeks`. They show only weeks that are
  **published, not withdrawn, and completed**. So a run that is held or not published shows nothing.
- With `LLM_ENABLED` false, every week is held, and is published three days later with a reader
  note (admin: README section 9).
- Runs stored before migration 024 have no rows until `icecream backfill` fills them (admin:
  README, "Fill Icecream's past weeks").

### 4.4 Fill the past weeks, and enable the scheduler

**Upgrade with stored runs** (024 was pending in 3.4):

```bash
admin_job alerts-bi-icecream-backfill icecream backfill
```

**Expect** one `Filled <n> Icecream rows of run <id>` line for each run, then
`filled <runs> runs with <rows> rows in <seconds> seconds` and `succeeded=1`. It is safe to repeat:
a second pass prints `filled 0 runs with 0 rows`.

**Scheduler (D6).** Make sure no other scheduler is active:

```bash
oc get cronjob -n "$NS" -o custom-columns='NAME:.metadata.name,SUSPEND:.spec.suspend,ACTIVE:.status.active'
```

**Expect** every CronJob that runs `weekly` to show `true`, and no active Job. Then set
`WEEKLY_SUSPEND=false` in `$VALUES_DIR/values.env` and apply (admin: README section 9):

```bash
oc process --local -f admin.yaml --param-file "$VALUES_DIR/values.env" --ignore-unknown-parameters -o yaml > "$VALUES_DIR/admin.rendered.yaml"
oc apply -n "$NS" -f "$VALUES_DIR/admin.rendered.yaml"
oc get cronjob alerts-bi-weekly -n "$NS" -o jsonpath='{.spec.suspend}{"\n"}'
```

**Expect** `false`. From now on, keep `WEEKLY_SUSPEND=false` in `values.env`.

To run it once now, outside the hours of manual runs for the same teams:

```bash
oc create job -n "$NS" --from=cronjob/alerts-bi-weekly alerts-bi-weekly-check
oc logs -n "$NS" -f job/alerts-bi-weekly-check --pod-running-timeout=10m
oc delete job alerts-bi-weekly-check -n "$NS"
```

The Job succeeds when every due week ran and was published. A held or failed week fails it on
purpose. Then check with `weekly-status` (4.2).

### 4.5 Verify that Icecream has data

```bash
sql_query "SELECT team_id, COUNT(*) AS weeks, MAX(window_end) AS latest FROM icecream_weeks GROUP BY team_id"
sql_query "SELECT TOP 1 1 AS has_rows FROM icecream_alerts"
sql_query "SELECT COUNT_BIG(*) AS run_rows FROM run_icecream_alerts"
```

**Expect** at least one team with one or more weeks, and `has_rows` = 1.

If there are no rows, no week has been published yet: on a fresh install, before the first
published week, or with every week held. Icecream still deploys, and its team pages show no week.
**Report it.** Do not run or publish weeks by hand to fill it, unless the service owner says so.

---

## 5. Grafana prerequisites (done by the Grafana administrator)

Icecream checks no team membership. A write is allowed when Grafana says the person has
**Edit** on the folder, by role, team or user grant, set on the folder or inherited (backend:
`icecream/permissions.py`, `check_folder_permission`). Team isolation therefore lives entirely in
Grafana's folder permissions.

Two facts from the code:

- An org **Admin** passes every check in every folder (`is_org_admin`).
- A built-in role grant means "this role or higher". So the default "Viewer: View" lets every
  user see a folder, and the default "Editor: Edit" lets every Editor change it.

The Grafana administrator does these steps. Icecream and the AI assistant change nothing in Grafana.

### 5.1 Users get org role Viewer

Every Icecream user has org role **Viewer**, in the org the service account (5.5) belongs to.
Sign-in takes the role from that org. A user who is not in that org is refused (backend:
`icecream/routes/auth.py`). Org Admins are allowed everything (above), so keep that list short and known.

### 5.2 Drop the default grants on each team folder

On each team folder (Folder, then Manage permissions), remove the built-in **Viewer: View** and
**Editor: Edit** grants. Grants are inherited, so check the parent folders too. A grant on a
parent cannot be removed on the child.

### 5.3 Give Edit only to the folder's own team

Grant **Edit** to the folder's own Grafana team, and to no other team or role. The team members
are the people who may change rules in that folder.

### 5.4 Icecream never creates folders

Pandora creates and owns the folders. Icecream only uses folders that already exist (I9, I10).

### 5.5 The service account Icecream uses

Icecream calls Grafana with one service-account token, `GRAFANA_ADMIN_TOKEN`, for every call
after sign-in (backend: `icecream/config.py`, `icecream/grafana/client.py`). Every call it makes, what
each is for, what a person needs, how the token is made and how it is proven are in **1.8**. In short:
reads of folders, permissions and rules (the ruler API only reads), writes through the provisioning
API (`POST` and `PUT` with `X-Disable-Provenance: true`, `DELETE` without it), the daily session
re-check, and the assistant's calls. The token is also sent to the compliance service as
`X-Grafana-Token` (backend: `icecream/compliance/client.py`).

**OPEN ITEM:** the deploy files name no role for this service account. The local stack creates it
with org role **Admin**, not a server admin (backend: `local/seed_grafana.py`; handoff
`docs/superpowers/handoffs/2026-12-02-icecream-handoff.md`). Yarin and the Grafana administrator
confirm the role for production. The service account must be in the same org as the team folders.

**Verify (section 5):** the Grafana administrator confirms in writing, for each team folder:

- no "Viewer" and no "Editor" built-in grant on the folder or on its parents;
- Edit for the own team only.

They also confirm that the service account exists and its token is in the operator's hands for
7.2. The same checks run from the backend pod in 7.5, without printing the token.
**STOP** if the administrator cannot confirm.

---

## 6. Build the Icecream images

Build both images from the checkouts of 2.2. The Templates must come from the same commit as the
images (backend: `deploy/openshift/README.md`, "Install").

### 6.1 Backend

The backend Dockerfile exports the runtime dependencies from `poetry.lock` (with its hashes) and
installs them with pip. `PIP_INDEX_URL` points pip at a mirror, which must serve PyPI's files
byte for byte. The shared library is the wheel in `vendor/` (backend: `Dockerfile`).

```bash
cd "$BACKEND_REPO"
sha256sum -c vendor/SHA256SUMS
podman build --build-arg PIP_INDEX_URL=<INPUT:PIP_INDEX_URL_or_empty> -t <INPUT:BACKEND_REPOSITORY>:15781a1 .
podman run --rm --entrypoint python <INPUT:BACKEND_REPOSITORY>:15781a1 -c "import icecream.main, icecream.assistant.config, openai; print('ok')"
podman push <INPUT:BACKEND_REPOSITORY>:15781a1
oc image info <INPUT:BACKEND_REPOSITORY>:15781a1
```

**Expect:**

- `vendor/alerts_bi_shared-0.1.11-py3-none-any.whl: OK`;
- the build ends with no error;
- the import check prints `ok`;
- `oc image info` prints `Digest: sha256:<64 hex>`.

Write down `BACKEND_IMAGE=<INPUT:BACKEND_REPOSITORY>@sha256:<64 hex>`.

### 6.2 Frontend, assistant off (D4 = no)

```bash
cd "$FRONTEND_REPO"
podman build -t <INPUT:FRONTEND_REPOSITORY>:60b09c9 .
```

### 6.3 Frontend, assistant on (D4 = yes)

The assistant is built into the frontend only when the build has `ASSISTANT_ENABLED=true`. It is
a build argument, not a runtime setting (frontend: `Dockerfile`, `vite.config.ts`, `README.md`).
The backend also needs `ASSISTANT_ENABLED=true` (7.4).

```bash
cd "$FRONTEND_REPO"
podman build --build-arg ASSISTANT_ENABLED=true -t <INPUT:FRONTEND_REPOSITORY>:60b09c9-assistant .
```

Leave `VITE_API_BASE_URL` unset. Empty calls the API on the same origin, through nginx
(frontend: `.env.example`).

### 6.4 Verify and push the frontend image

```bash
FRONTEND_TAG=<INPUT:FRONTEND_REPOSITORY>:<60b09c9 or 60b09c9-assistant>
podman run --rm --entrypoint sh "$FRONTEND_TAG" -c 'grep -rl "/api/assistant/status" /usr/share/nginx/html/assets | wc -l'
podman push "$FRONTEND_TAG"
oc image info "$FRONTEND_TAG"
```

**Expect:**

- `0` for the assistant-off build, and `1` or more for the assistant-on build. Only the
  assistant's chunk names that path (frontend: `src/assistant/api.ts`).
- `oc image info` prints a `Digest: sha256:<64 hex>` line.

Write down `FRONTEND_IMAGE=<INPUT:FRONTEND_REPOSITORY>@sha256:<64 hex>`.

**STOP** if `npm ci` fails. That is the npm mirror, which the Dockerfile has no argument for
(C8, Yarin's concern).

### 6.5 The nginx exporter image: find it in the air-gapped mirror

This image is not built. It is the official `nginx/nginx-prometheus-exporter`, version `1.4.2`
(on Docker Hub its multi-platform digest is
`sha256:6edfb73afd11f2d83ea4e8007f5068c3ffaa38078a6b0ad1339e5bd2f637aacd`; a mirror that
repacks images shows another digest). The network has no internet: **never** pull from
`docker.io`, and never build a replacement. Look for the mirrored copy:

```bash
MIRROR=<INPUT:IMAGE_MIRROR>
oc image info --filter-by-os=linux/amd64 "$MIRROR/nginx/nginx-prometheus-exporter:1.4.2"
```

**Expect:** a `Digest: sha256:<64 hex>` line. Then go to "Verify" below.

**If the image is not found**, look for what the mirror does hold, in this order:

1. The same name under another path of the mirror. Ask the operator how the mirror names Docker
   Hub images (for example with a `docker.io/` or `dockerhub/` prefix), and try again.
2. Another version. List the tags and take the newest `1.x`:

   ```bash
   podman search --list-tags --limit 100 "$MIRROR/nginx/nginx-prometheus-exporter"
   ```

   Use a `1.x` tag only. Tell the operator which tag you took, and write it down.
3. **STOP** when the mirror has no `1.x` version. Report to Yarin that
   `nginx/nginx-prometheus-exporter:1.4.2` must be added to the mirror (the mirror is his
   concern, as in C8). Do not remove the `nginx-exporter` container from the Template, and do
   not continue to section 7: `oc process` fails without `NGINX_EXPORTER_IMAGE`.

**Verify** the image that was found:

```bash
EXPORTER_TAG="$MIRROR/nginx/nginx-prometheus-exporter:<the tag found>"
podman pull "$EXPORTER_TAG"
podman run --rm "$EXPORTER_TAG" --version
```

**Expect:** a first line that starts `nginx_exporter, version 1.`.

Then, by what C11 says:

- **Pods can pull from the mirror:** write down
  `NGINX_EXPORTER_IMAGE=<the mirror's image name>@sha256:<64 hex>`, with the digest that
  `oc image info` printed.
- **Pods cannot pull from the mirror:** copy the image to the registry of C5, unchanged, and
  take the digest there:

  ```bash
  EXPORTER_COPY=<INPUT:REGISTRY>/<the repository C5 gives>/nginx-prometheus-exporter:<the tag found>
  podman tag "$EXPORTER_TAG" "$EXPORTER_COPY"
  podman push "$EXPORTER_COPY"
  oc image info "$EXPORTER_COPY"
  ```

  Write down `NGINX_EXPORTER_IMAGE=<that repository>@sha256:<64 hex>`.

---

## 7. Deploy Icecream on OpenShift

This follows backend: `deploy/openshift/README.md`, "Install", steps 1 to 4. Step 5 (old hosts)
is cutover only (section 10). The Template creates the ConfigMap `icecream-config`, Deployments
`icecream-backend` (port 3000) and `icecream-frontend` (port 8080), their Services, and the Route
for `HOST` with edge TLS.

### 7.1 What the Icecream SQL login needs

These are the tables `/healthz` probes (backend: `icecream/health.py`):

- `web_sessions`;
- `rule_migrations` and `rule_migration_seed_scans`;
- `teams` (with `team_level`, `department` and `team_group`), `team_operators` and `team_folders`;
- `team_links`, `team_link_applications` and `migration_requests`;
- the views `icecream_alerts` and `icecream_weeks`;
- the view `portal_reviews`;
- `rule_changes`;
- `deleted_rule_backups` (admin's migration 030).

The code also reads `run_icecream_alerts` (`icecream/weekly.py`) and inserts into `team_changes`
(`icecream/teams.py`), although `/healthz` does not probe them.

The rights the code needs:

- **Writes:** `web_sessions` (INSERT, UPDATE, DELETE), `rule_migrations` (INSERT, UPDATE),
  `rule_changes` (INSERT), `teams` (INSERT, UPDATE), `team_operators` and `team_folders` (INSERT,
  DELETE), `team_changes` (INSERT), `team_links` (INSERT, DELETE), `team_link_applications`
  (INSERT; its rows go with their link, ON DELETE CASCADE), `migration_requests` (INSERT, UPDATE),
  `deleted_rule_backups` (INSERT; a rule is deleted only after its backup is written).
- **Reads:** SELECT on all of the above. `rule_migration_seed_scans` needs SELECT only: `/healthz`
  probes it, and nothing else reads or writes it now (`icecream/registry/store.py`).

The database owner grants these, or Icecream uses the admin login (S6).

**Verify:** the database owner confirms in writing. 7.3 proves it: `/healthz` answers 503 when
the login cannot SELECT one of the probed tables.

### 7.2 Value files and the Secret

```bash
NS=<INPUT:NS>
IVALUES=<INPUT:ICECREAM_VALUES_DIR>
cd "$BACKEND_REPO/deploy/openshift"
mkdir -p "$IVALUES"
cp values.example.env  "$IVALUES/values.env"
cp secrets.example.env "$IVALUES/secrets.env"
chmod 600 "$IVALUES/secrets.env"
```

The operator fills `values.env` in an editor. Replace every `example.internal` value:

```text
BACKEND_IMAGE=<from 6.1>
FRONTEND_IMAGE=<from 6.4>
NGINX_EXPORTER_IMAGE=<from 6.5>
HOST=<I1>
LEGACY_HOSTS=                  # I3: empty for this first deploy (D5 = no, 1.9); only section 10 reads it
GRAFANA_URL=<I4>               # the integration Grafana confirmed in 1.9, exactly as used there
COMPLIANCE_URL=<I5>            # the backend reads it as COMPLIANCE_SERVICE_URL
ORIGIN=https://<I1>            # the backend reads it as CORS_ORIGIN
SQL_SERVER=<S1>                # the backend reads it as SQL_HOST
SQL_PORT=<S2>
SQL_DATABASE=<S3>              # the same as admin's
SQL_ENCRYPT=<S4>               # the same as admin's
SSL_CERT_FILE=<I8>             # empty, or /etc/alerts-bi-ca/ca-bundle.crt
ROUTE_TIMEOUT=30m
LOG_LEVEL=info
```

The operator fills `secrets.env`: `GRAFANA_ADMIN_TOKEN` (I6, the token proven in 1.8 c, copied from
`$IVALUES/grafana-token` in the editor), `SQL_USER` and `SQL_PASSWORD` (S6).
When D4 = yes, they add one line `LLM_API_KEY=<L3>`. It may stay empty when the gateway needs no
key. Then generate `SESSION_SECRET` into the file without printing it (16 or more characters;
backend: `icecream/config.py`):

```bash
python3 - "$IVALUES/secrets.env" <<'PY'
import pathlib, secrets, sys
path = pathlib.Path(sys.argv[1])
lines = path.read_text().splitlines()
lines = [f"SESSION_SECRET={secrets.token_urlsafe(32)}" if l == "SESSION_SECRET=" else l for l in lines]
path.write_text("\n".join(lines) + "\n")
PY
```

**Verify** without printing a value:

```bash
grep -oE '^[A-Z_]+=.' "$IVALUES/secrets.env" | cut -d= -f1
grep -c 'example.internal' "$IVALUES/values.env"
grep -E '^(HOST|ORIGIN|GRAFANA_URL|LEGACY_HOSTS|SQL_ENCRYPT|SSL_CERT_FILE)=' "$IVALUES/values.env"
```

**Expect:**

- the key names include `GRAFANA_ADMIN_TOKEN`, `SESSION_SECRET`, `SQL_USER` and `SQL_PASSWORD`;
- `0` lines with `example.internal`;
- `ORIGIN` is exactly `https://` plus `HOST`, with no trailing `/`;
- `GRAFANA_URL` is exactly the integration URL confirmed in 1.9, and `LEGACY_HOSTS=` is empty;
- `SQL_ENCRYPT` equals admin's.

If `SSL_CERT_FILE` is set, the ConfigMap `alerts-bi-ca-bundle` must exist first and hold every CA
for Grafana, the compliance service and (D4) the model gateway. With a public CA, the bundle must
hold the public CAs too. Otherwise the backend stops with `FileNotFoundError` (backend: README,
"Install" step 1).

```bash
oc get configmap alerts-bi-ca-bundle -n "$NS" -o name    # only when SSL_CERT_FILE is set
```

Create the Secret, then delete the filled file (backend: README, "Install" step 2):

```bash
oc create secret generic icecream-secrets -n "$NS" --from-env-file="$IVALUES/secrets.env" \
  --dry-run=client -o yaml | oc apply -n "$NS" -f -
rm "$IVALUES/secrets.env" "$IVALUES/grafana-token"
oc get secret icecream-secrets -n "$NS" -o go-template='{{range $k, $v := .data}}{{$k}}{{"\n"}}{{end}}'
```

**Expect** `secret/icecream-secrets created`. The last command prints key names only.

### 7.3 Render and apply

```bash
oc process --local -f icecream.yaml --param-file "$IVALUES/values.env" --ignore-unknown-parameters -o yaml > "$IVALUES/icecream.rendered.yaml"
grep -c '@sha256:' "$IVALUES/icecream.rendered.yaml"
oc apply -n "$NS" -f "$IVALUES/icecream.rendered.yaml"
oc rollout status deployment/icecream-backend -n "$NS" --timeout=5m
oc rollout status deployment/icecream-frontend -n "$NS" --timeout=5m
oc exec -n "$NS" deploy/icecream-backend -- python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:3000/healthz').read().decode())"
```

**Expect:**

- `3` from `grep`: the backend, frontend and exporter images are pinned by digest;
- `successfully rolled out` twice;
- `{"status":"ok"}` from `/healthz`.

A backend pod that stays `0/1` is not ready because `/healthz` answers 503: go to 12.1. Keep
`values.env` and `icecream.rendered.yaml`, because the rollback needs them.

### 7.4 Turn on the assistant (only when D4 = yes)

`icecream.yaml` has **no** assistant settings. The backend reads them from the environment of the
container `icecream-backend` only (backend: `icecream/config.py`, `icecream/assistant/config.py`,
`README.md`, "The Alert Standard assistant"). There is **no provider switch**: the assistant always
uses the official `openai` SDK against any OpenAI-compatible `/v1/chat/completions` endpoint with
tool calling (backend: `icecream/assistant/llm.py`). `LLM_PROVIDER` is admin's setting, not Icecream's.

| Variable | Where | Value |
|---|---|---|
| `ASSISTANT_ENABLED` | container env | `true` (exactly; any other value is off) |
| `LLM_BASE_URL` | container env | L1, the gateway's `/v1` base |
| `LLM_MODEL` | container env | L2 |
| `LLM_API_KEY` | Secret `icecream-secrets`, key `LLM_API_KEY` | L3 (empty or missing: the SDK sends `not-used`) |
| `LLM_MAX_TOKENS_FIELD` | container env, optional | `max_tokens` (default) or `max_completion_tokens` |
| `LLM_MAX_COMPLETION_TOKENS`, `LLM_TIMEOUT_MS`, `ASSISTANT_MAX_TOOL_STEPS`, `ASSISTANT_MAX_TOOL_CALLS`, `ASSISTANT_MAX_CONCURRENCY`, `ASSISTANT_TURN_DEADLINE_MS`, `ASSISTANT_DRY_RUN_ENABLED` | optional | keep the defaults (16384, 120000, 6, 16, 4, 240000, false). `ASSISTANT_TURN_DEADLINE_MS` must stay under nginx's `proxy_read_timeout 300s` (frontend: `deploy/nginx.conf.template`) and the Route's `30m` |

The frontend needs nothing at runtime. Its switch is the build argument of 6.3.

Write the patch file. Fill the two `<...>` values; they are not secret:

```bash
cat > "$IVALUES/assistant-patch.yaml" <<'YAML'
spec:
  template:
    spec:
      containers:
        - name: icecream-backend
          env:
            - {name: ASSISTANT_ENABLED, value: "true"}
            - {name: LLM_BASE_URL, value: "<INPUT:L1 LLM_BASE_URL>"}
            - {name: LLM_MODEL, value: "<INPUT:L2 LLM_MODEL>"}
            - {name: LLM_MAX_TOKENS_FIELD, value: "max_tokens"}
            - name: LLM_API_KEY
              valueFrom: {secretKeyRef: {name: icecream-secrets, key: LLM_API_KEY, optional: true}}
YAML
oc patch deployment/icecream-backend -n "$NS" --type strategic --patch-file "$IVALUES/assistant-patch.yaml"
oc rollout status deployment/icecream-backend -n "$NS" --timeout=5m
oc set env deployment/icecream-backend -c icecream-backend -n "$NS" --list | grep -E '^(# )?(ASSISTANT_ENABLED|LLM_)'
oc logs -n "$NS" deploy/icecream-backend | grep -c 'Assistant on: model'
```

**Expect:**

- `deployment.apps/icecream-backend patched` and `successfully rolled out`;
- `ASSISTANT_ENABLED=true`, `LLM_BASE_URL=...`, `LLM_MODEL=...`, `LLM_MAX_TOKENS_FIELD=...`, and a
  comment line saying `LLM_API_KEY` comes from secret `icecream-secrets` (no value is printed);
- `1` from the log count.

A pod that crashes with `Invalid assistant configuration: ...` names the wrong setting, but never
a value (backend: `icecream/assistant/config.py`). Fix the patch file and repeat.

**Important:** the patch is not in the Template. **After every `oc apply` of
`icecream.rendered.yaml`** (upgrade, rollback, config change), run this 7.4 block again and check
its Verify. A later apply may not keep these variables.

### 7.5 Check Grafana and the compliance service from the backend pod

These checks use the pod's own settings, so no token is printed.

```bash
oc exec -n "$NS" deploy/icecream-backend -- python -c 'import os,urllib.request as u; r=u.Request(os.environ["GRAFANA_URL"].rstrip("/")+"/api/org", headers={"Authorization":"Bearer "+os.environ["GRAFANA_ADMIN_TOKEN"],"Accept":"application/json"}); print("grafana", u.urlopen(r, timeout=15).status)'
oc exec -n "$NS" deploy/icecream-backend -- python -c 'import os,urllib.request as u; r=u.Request(os.environ["COMPLIANCE_SERVICE_URL"].rstrip("/")+"/api/v1/standard/schema", headers={"Accept":"application/json","X-Grafana-Url":os.environ["GRAFANA_URL"],"X-Grafana-Token":os.environ["GRAFANA_ADMIN_TOKEN"]}); print("compliance", u.urlopen(r, timeout=15).status)'
```

**Expect** `grafana 200` and `compliance 200`. An `SSL` or certificate error means the CA bundle
(7.2). A 401 means a wrong token.

The Grafana host the pod uses, and the compliance service with the token (1.8 a):

```bash
oc exec -n "$NS" deploy/icecream-backend -- python -c 'import os,urllib.parse as p; print("grafana host", p.urlsplit(os.environ["GRAFANA_URL"]).hostname)'
oc exec -n "$NS" deploy/icecream-backend -- python -c 'import os,urllib.request as u, urllib.error as e; r=u.Request(os.environ["COMPLIANCE_SERVICE_URL"].rstrip("/")+"/api/v1/notification-policies?prefix=x", headers={"Accept":"application/json","X-Grafana-Url":os.environ["GRAFANA_URL"],"X-Grafana-Token":os.environ["GRAFANA_ADMIN_TOKEN"]})
try: print("policies", u.urlopen(r, timeout=15).status)
except e.HTTPError as x: print("policies", x.code)'
```

**Expect** the integration host confirmed in 1.9, and `policies 200`. **STOP** on another host.
`policies 422` means a `main` build of the compliance service (9.1): **STOP** and ask for the
`feat/folder-uid-token-auth` build.

Folder grants for one team folder (5.2 and 5.3). Run it for each team folder, or at least the test folder:

```bash
FOLDER_UID=<INPUT:FOLDER_UID>
oc exec -n "$NS" deploy/icecream-backend -- python -c 'import json,os,sys,urllib.request as u; r=u.Request(os.environ["GRAFANA_URL"].rstrip("/")+"/api/access-control/folders/"+sys.argv[1], headers={"Authorization":"Bearer "+os.environ["GRAFANA_ADMIN_TOKEN"],"Accept":"application/json"})
for g in json.load(u.urlopen(r, timeout=15)):
    who = ("role:"+g["builtInRole"]) if g.get("builtInRole") else ("team:"+str(g.get("team"))) if g.get("teamId") else ("user:"+str(g.get("userLogin")))
    print(who, g.get("permission"), "inherited" if g.get("isInherited") else "", "service-account" if g.get("isServiceAccount") else "")' "$FOLDER_UID"
```

**Expect:**

- no line `role:Viewer View` and no line `role:Editor Edit`;
- `team:<own team> Edit`;
- `role:Admin Admin` may be listed;
- no other team with `Edit` or `Admin`.

**STOP** and send the output to the Grafana administrator if it differs.

Org roles of the users (5.1):

```bash
oc exec -n "$NS" deploy/icecream-backend -- python -c 'import json,os,urllib.request as u, collections as c; r=u.Request(os.environ["GRAFANA_URL"].rstrip("/")+"/api/org/users/search?perpage=1000&page=1", headers={"Authorization":"Bearer "+os.environ["GRAFANA_ADMIN_TOKEN"],"Accept":"application/json"}); d=json.load(u.urlopen(r, timeout=15)); us=d.get("orgUsers") or []; print(dict(c.Counter(x.get("role") for x in us)), "of", d.get("totalCount")); [print("not Viewer:", x.get("login"), x.get("role")) for x in us if x.get("role")!="Viewer"]'
```

**Expect:** the only users who are not Viewer are the ones the Grafana administrator expects
(org Admins). If `totalCount` is above 1000, this command shows only the first page. Ask the
Grafana administrator to confirm the rest.

### 7.6 Old hosts and the old registry

These are not part of this step. Section 10 does the cutover, only when D5 = yes and after
section 8 passed. Never create the legacy Routes before section 10. The old Routes still hold
those hosts, so the new ones would not be admitted (`HostAlreadyClaimed`).

---

## 8. Smoke test (checklist)

A person does the browser steps with their own Grafana account. The AI assistant never asks for
the password. Write down each result.

### 8.1 Health

```bash
oc get pods -n "$NS" -l app.kubernetes.io/part-of=icecream
oc get route -n "$NS" -l app.kubernetes.io/part-of=icecream -o custom-columns=NAME:.metadata.name,HOST:.spec.host,ADMITTED:.status.ingress[0].conditions[0].status
oc exec -n "$NS" deploy/icecream-backend -- python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:3000/healthz').read().decode())"
curl -sk -o /dev/null -w '%{http_code}\n' "https://<INPUT:HOST>/"
curl -sk -w '\n%{http_code}\n' "https://<INPUT:HOST>/api/auth/me"
```

- [ ] `icecream-backend-...` is `1/1 Running` and `icecream-frontend-...` is `2/2 Running` (nginx and
  `nginx-exporter`).
- [ ] Every Route shows `True`.
- [ ] `/healthz` returns `{"status":"ok"}`. Note that `https://<HOST>/healthz` is the app's page,
  not this check (backend: README, "Check" step 2).
- [ ] `https://<HOST>/` returns `200`.
- [ ] `/api/auth/me` with no session returns `401`. This proves nginx reaches the backend.

### 8.2 Sign in

- [ ] Open `https://<HOST>/`, sign in with a Grafana account (org role Viewer), and expect the
  Teams page.
- [ ] A Grafana error on the sign-in page means `GRAFANA_URL` or the token is wrong:
  `oc logs -n "$NS" deploy/icecream-backend` names the failed call.
- [ ] Sign-in sends the person's username and password to the integration Grafana (1.8 a).
  "The username or password is not valid." for a correct password means the account is not in
  the service account's org, or Grafana does not accept a password for it (G4).
- [ ] After sign-in, a page that answers "Grafana rejected the alerts-migration admin account
  (HTTP 401)" or "(HTTP 403)" means the token (1.8 c). **STOP.**

### 8.3 Team pages load, and the team folders are added

- [ ] The Teams page lists the imported teams.
- [ ] Open the test team (I10). On its Overview, open the team window ("Edit <team>") and add the
  team's Grafana folder links (I9). The person needs View on each folder, or the save is refused
  (backend: `icecream/routes/teams.py`). The links must be of the integration Grafana. A link of
  another Grafana is refused with "That isn't a Grafana folder URL." (1.9).
- [ ] **OPEN ITEM (1.9, "What the data will look like"):** on the Rules page, write down how many
  rules are under "Not in your folders", and what opening one of them answers. Report it to Yarin
  with the answers to G6 and G7.
- [ ] Open Overview, Action plan, Alerts, Rules and History. Each loads with no error. Write down
  how long each one takes (see 13).
- [ ] Reload a page, and open a rule's address in a new tab. Both show the app, not an nginx error.

**Verify:** `sql_query "SELECT team_id, COUNT(*) AS folders FROM team_folders GROUP BY team_id"`
shows the test team with its folders.

### 8.4 Migrate one throwaway rule, then delete it

Use only the test folder of the test team (I10). It must be one of the team's own folders.

- [ ] The Grafana administrator (not Icecream) creates the throwaway v1 rule, for example
  `orders-consumer lag high (runbook test)`, in folder `kafka-consumers`.
- [ ] In Icecream, open the team's Rules and the rule, then **Migrate**. Fill the required fields,
  keep the original, and save it into the same team folder. Expect a new v2 copy.
- [ ] Open the copy and **Delete rule**. Then delete the original the same way.
- [ ] If a save answers 409 (the rule changed), **reload the page** before retrying (see 13).

**Verify:**

```bash
sql_query "SELECT TOP 3 original_title, created_title, folder_uid, created_via, migrated_at FROM rule_migrations ORDER BY migrated_at DESC"
sql_query "SELECT TOP 3 rule_title, action, changed_at FROM rule_changes ORDER BY changed_at DESC"
```

**Expect:**

- the newest `rule_migrations` row names the test rule;
- `rule_changes` has `delete` rows for both rules;
- in Grafana, both rules are gone.

`rule_changes` refuses UPDATE and DELETE, so these rows stay for good. That is expected.

### 8.5 A person outside the team cannot write

- [ ] Sign in as a Viewer who is **not** in the test team. Opening or editing a rule in the test
  folder is refused.

### 8.6 The assistant answers (only when D4 = yes)

First, one tool-call round trip to the gateway from the backend pod. It uses the pod's own
`LLM_*` settings (backend: `evals/assistant/check_openai_endpoint.py`; the image holds only
`icecream/`, so the script is copied into `/tmp`). The script prints the endpoint URL and the
model, never the key.

```bash
oc exec -i -n "$NS" deploy/icecream-backend -- sh -c 'mkdir -p /tmp/evals/assistant && cat > /tmp/evals/assistant/check_openai_endpoint.py' < "$BACKEND_REPO/evals/assistant/check_openai_endpoint.py"
oc exec -n "$NS" deploy/icecream-backend -- sh -c 'cd /app && PYTHONPATH=/app python /tmp/evals/assistant/check_openai_endpoint.py'
oc exec -n "$NS" deploy/icecream-backend -- rm -rf /tmp/evals
```

- [ ] Four `PASS` steps, then `PASS`. On a `FAIL`:
  - step 1 means the gateway does not call tools (on vLLM: `--enable-auto-tool-choice` and a
    `--tool-call-parser`);
  - a refused token field means `LLM_MAX_TOKENS_FIELD` (backend: README, "The model server").

Then in the browser:

- [ ] On a team page, the top bar has an **Assistant** button. The panel opens with no
  "The assistant is not enabled on this server." note.
- [ ] Ask: "Which fields does the Alert Standard require?" Expect an answer that names the
  standard's fields within a few minutes. The turn limit is 240 s.
- [ ] Do not let the assistant migrate anything during the smoke test.

---

### 8.7 Metrics

The first two commands run inside the cluster: neither path is reachable through the Route.

```bash
oc exec -n "$NS" deploy/icecream-backend -- python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:3000/metrics').read().decode())" | grep -c '^http_requests_total'
oc exec -n "$NS" deploy/icecream-backend -- python -c "import urllib.request as u; print(u.urlopen('http://icecream-frontend:9113/metrics').read().decode())" | grep -E '^nginx_(up|http_requests_total) '
curl -sk "https://<INPUT:HOST>/metrics" | grep -cE '^(nginx_|http_requests_total)'
```

- [ ] The first prints `1` or more.
- [ ] The second prints `nginx_up 1` and a `nginx_http_requests_total` line. `nginx_up 0`: go to 12.5.
- [ ] The third prints `0`: through the Route, `/metrics` is the app's page, not the metrics.
- [ ] With the assistant on (D4 = yes), the first command's output also has `assistant_turns_total`.

Pointing Prometheus at the two Services is not done here (section 13).

---

## 9. Where we stand: the old services

The sources are each repository's default branch, read with `git show` and nothing checked out:

- `alerts-bi-portal` and `migration-ui-backend` use `origin/HEAD`, which is `main`.
- `migration-frontend` has no remote. Its local `main` and `dev` are the same commit, and `main` is used here.
- `migration-compliance` is on GitHub since 2026-12-06: `venaTeam/migration-compliance` (private), branches `main`
  `7fc54d2` and `feat/folder-uid-token-auth` `369f814`. **Build and deploy it from `feat/folder-uid-token-auth`** (see below).

Icecream replaces both the portal and the migration tool (backend: `README.md`, first paragraph).

### 9.1 Inventory

| Service | What it is | Code (default branch) | How it is deployed today, from its own files | With Icecream |
|---|---|---|---|---|
| **alerts-bi-portal** | The read-only weekly review portal over the `portal_*` SQL views. Python, port 8100. It has no login: two IP allowlists keep it on the company network | `venaTeam/alerts-bi-portal`, `main` `3cffb5c` (`dev` is `446cd84`; they differ by 7 and 8 commits) | `deploy/openshift/portal.yaml` (portal: `deploy/openshift/README.md`). It deploys into **the admin project**. ServiceAccount, Deployment, Service and Route are all named `alerts-bi-portal`. The Route host is `PORTAL_ROUTE_HOST`, with edge TLS and the IP allowlist `PORTAL_ROUTE_ALLOWLIST`. It reads `alerts-bi-config` and `alerts-bi-secrets` from admin | **Replaced.** At cutover its host becomes a `LEGACY_HOSTS` Route to Icecream. The Deployment is scaled to 0 and kept for rollback (10.9) |
| **Migration tool backend** (`migration-ui-backend`) | The API that copies v1 rules to v2 in Grafana, with its registry in a SQLite file `migrations.db` | `venaTeam/migration-ui-backend`, `main` `69a482c` (= `dev`). On `main` it is the **TypeScript/Express** app (`src/`, `npm start`; the registry uses `sql.js`). The Python app under `app/` is only on `feat/python-backend` (`2199129`) and `feat/alert-assistant` (`5f9ea5c`). Icecream's backend began as a snapshot of `feat/python-backend` `0a77493` (backend: `README.md`) | **Not in the repository.** `main` has no Dockerfile and no deploy files. The plan says the registry is on "a PVC attached to the ui-backend pod", in the folder `REGISTRY_DATA_DIR`, default `./data` (`docs/PLAN-v1-migrated-flag.md` 4.2; `src/config.ts`). **OPEN ITEM:** the Deployment, project, image and PVC are found in the cluster (10.2) | **Replaced.** Its registry is imported once into `rule_migrations` (10.6). The Deployment is scaled to 0. The PVC and the file are kept |
| **Migration tool frontend** (`migration-frontend`) | The React app of the migration tool, served by nginx | local repository only (no remote), `main` `54fdb54` (= `dev`) | `Dockerfile` and `nginx.conf.template` only: `nginx:1.27-alpine` on **port 80**, sending `/api/` to `BACKEND_URL`, default `http://migration-backend:8000` (`README.md`, "Docker"). **No OpenShift files. OPEN ITEM:** the Deployment, Route and project are found in the cluster (10.2) | **Replaced.** At cutover its host becomes a `LEGACY_HOSTS` Route to Icecream. The Deployment is scaled to 0 |
| **migration-compliance** | The Alert Standard Compliance Engine (FastAPI). Its routes under `/api/v1`: `health`, `standard/schema`, `notification-policies`, `evaluate` and `backtest` (`src/main.py`). Its settings use the prefix `COMPLIANCE_` (`src/config.py`); port 8000 | `venaTeam/migration-compliance` (private), `main` `7fc54d2` (= `dev`). The branch `feat/folder-uid-token-auth` (`369f814`) adds `X-Grafana-Token` and a `Dockerfile` (`COMPLIANCE_PORT`, default 8000) | **Not on `main`:** no Dockerfile and no deploy files. **OPEN ITEM:** how it runs today, and its Service name | **Kept for now**, as its own service. Icecream's `COMPLIANCE_URL` points at it. Merging it into Icecream is planned after the MVP |
| **alerts-bi-admin** | The console, run worker, weekly job and every SQL migration | section 0 | sections 3 and 4 | **Kept.** Icecream depends on it |

**The compliance version matters.** Icecream sends only `X-Grafana-Url` and `X-Grafana-Token` (the
service-account token) (backend: `icecream/compliance/client.py`). On `main`, the compliance
service's `evaluate`, `backtest` and `notification-policies` require `X-Grafana-Username` and
`X-Grafana-Password` (`src/api/evaluate.py`, `src/api/backtest.py`, `src/api/policies.py`). Only
`feat/folder-uid-token-auth` accepts a token (`src/api/grafana_credentials.py`). With a `main`
build, `GET /api/v1/standard/schema` works, which is the check of 7.5, but these break:

- the team policy list (`icecream/routes/teams.py`, `icecream/routes/policies.py`);
- backtest (`icecream/routes/backtest.py`);
- the assistant's evaluate (`icecream/assistant/backend.py`).

**OPEN ITEM, for Yarin:** which compliance build runs on-prem. The check is in 10.2.

### 9.2 Hosts and routes, before and after cutover

| Host | Before cutover | After cutover |
|---|---|---|
| `<HOST>` (I1) | Route `icecream` in `$NS`, to Service `icecream-frontend:8080`. nginx sends `/api/` to `icecream-backend:3000` | unchanged |
| the portal host | Route `alerts-bi-portal` in its project (the portal's files put it in the admin project), with the IP allowlist, to Service `alerts-bi-portal:8100` | Route `icecream-legacy-<host, dots as dashes>` in `$NS`, to `icecream-frontend:8080`. **No IP allowlist** (`legacy-route.yaml`). The app sends the old portal addresses to their Icecream pages (frontend: `src/legacy/redirects.ts`) |
| the migration tool host | the old Route (name and project from 10.2), to the old nginx on port 80. nginx sends `/api/` to the old backend | Route `icecream-legacy-<host, dots as dashes>` in `$NS`, to `icecream-frontend:8080`. The old `/?rule_url=` and `/?folder_url=` addresses open `/teams` (frontend: `src/legacy/redirects.ts`) |
| the admin console host | Route `alerts-bi-admin`, to `:8200` | unchanged |
| the compliance service | in-cluster, used by the old backend (`COMPLIANCE_SERVICE_URL`) and by Icecream | unchanged, used by Icecream only |

After cutover:

- The old Deployments (portal, migration frontend, migration backend) run 0 replicas.
- Their Routes are deleted. A saved copy of each is kept for rollback.
- Their Services, Secrets, ConfigMaps and the registry PVC stay.

---

## 10. Cutover: the portal and migration-tool hosts move to Icecream

This section is the backend's `deploy/openshift/README.md`, "Install" step 5 and "Import the old
registry at cutover", written out with the checks this runbook adds. Run it only when D5 = yes,
after section 8 passed on `HOST`.

**STOP** if `GRAFANA_URL` is the integration Grafana. The cutover is for production only (1.9),
after "Switching from integration to production later" is done.

During 10.8 the old hosts answer 503, from the moment the old Routes are deleted until the new
ones are admitted. Run 10.8 as one block.

### 10.1 Shell setup

Use bash. If this is a new shell, define these again, along with `sql_query` from 4.2:

```bash
NS=<INPUT:NS>
IVALUES=<INPUT:ICECREAM_VALUES_DIR>      # holds values.env, with LEGACY_HOSTS (7.2)
BACKEND_REPO=<INPUT:BACKEND_REPO>
CUT=<INPUT:CUT_DIR>                      # a new private folder outside every repository
umask 077; mkdir -p "$CUT"
LEGACY_HOSTS=$(sed -n 's/^LEGACY_HOSTS=//p' "$IVALUES/values.env"); echo "$LEGACY_HOSTS"
```

**Expect** the old hosts, comma separated, with no `example.internal` in them. **STOP** if not.

### 10.2 Pre-checks

Each check must pass before 10.3.

**a. Icecream is healthy on `HOST`.** Run the commands of 8.1. **Expect** what 8.1 expects.

**b. The database is ready for the import.**

```bash
sql_query "SELECT version_num FROM alembic_version"
sql_query "SELECT compatibility_level FROM sys.databases WHERE name = DB_NAME()"
sql_query "SELECT source, COUNT(*) AS n FROM rule_migrations GROUP BY source"
```

**Expect:**

- `029_team_department_group`.
- A level of `130` or more: the registry queries use `OPENJSON` (backend: `icecream/registry/store.py`).
- Either no row with `source` `old tool`, or a count you write down (an earlier import).

**STOP** on a level below 130. The database owner must raise it.

**c. Who holds each old host.** This is the command from the backend README, cutover step 5. `-A`
needs the right to list Routes in every project. Without it, ask each project's owner (X3).

```bash
for host in ${LEGACY_HOSTS//,/ }; do
  oc get route -A -o custom-columns=PROJECT:.metadata.namespace,NAME:.metadata.name,HOST:.spec.host,SERVICE:.spec.to.name | grep -F "$host"
done
```

**Expect** exactly one Route for each host. Write down its project, name and Service (X3).
**STOP** if a host has none or more than one.

**d. Which Deployments are behind them.** For each Route of c, and for the old backend:

```bash
OLD_PROJECT=<INPUT:project of the migration tool route>
OLD_FRONTEND_SVC=<INPUT:its SERVICE from c>
oc get service "$OLD_FRONTEND_SVC" -n "$OLD_PROJECT" -o jsonpath='{.spec.selector}{"\n"}'
oc get deployment -n "$OLD_PROJECT" -o custom-columns=NAME:.metadata.name,REPLICAS:.spec.replicas,IMAGE:.spec.template.spec.containers[0].image
OLD_FRONTEND=<INPUT:the Deployment whose labels match the selector>
oc set env deployment/"$OLD_FRONTEND" -n "$OLD_PROJECT" --list | grep -E '^BACKEND_URL='
```

**Expect** `BACKEND_URL=http://<service>:<port>`. That Service is the old backend's
(migration-frontend: `Dockerfile`, `nginx.conf.template`). Find its Deployment the same way, as
`OLD_BACKEND`. Write down every Deployment's replica count: the rollback needs them.

```bash
OLD_BACKEND=<INPUT:the old backend Deployment>
PORTAL_PROJECT=<INPUT:project of the portal route from c>
PORTAL_DEPLOY=<INPUT:the portal Deployment; portal.yaml names it alerts-bi-portal>
for d in "$OLD_BACKEND" "$OLD_FRONTEND"; do
  oc get deployment "$d" -n "$OLD_PROJECT" -o yaml > "$CUT/old-deployment-$d.yaml"
  echo "$d replicas $(oc get deployment "$d" -n "$OLD_PROJECT" -o jsonpath='{.spec.replicas}')"
done
oc get deployment "$PORTAL_DEPLOY" -n "$PORTAL_PROJECT" -o yaml > "$CUT/old-deployment-$PORTAL_DEPLOY.yaml"
echo "$PORTAL_DEPLOY replicas $(oc get deployment "$PORTAL_DEPLOY" -n "$PORTAL_PROJECT" -o jsonpath='{.spec.replicas}')"
```

The saved files may hold plain env values. Never `cat` them.

**e. Where the old registry is.** The old backend keeps `migrations.db` in `REGISTRY_DATA_DIR`,
default `./data` relative to its working folder. The Python image's working folder is `/app`
(migration-ui-backend: `src/config.ts`; `feat/python-backend:Dockerfile`). The `grep` prints only that one line:

```bash
oc set env deployment/"$OLD_BACKEND" -n "$OLD_PROJECT" --list | grep -E '^REGISTRY_DATA_DIR='
oc get deployment "$OLD_BACKEND" -n "$OLD_PROJECT" -o jsonpath='{range .spec.template.spec.containers[0].volumeMounts[*]}{.name}{" "}{.mountPath}{"\n"}{end}'
oc get deployment "$OLD_BACKEND" -n "$OLD_PROJECT" -o jsonpath='{range .spec.template.spec.volumes[*]}{.name}{" pvc="}{.persistentVolumeClaim.claimName}{"\n"}{end}'
REG_DIR=<INPUT:the folder that holds migrations.db>
```

**Expect** `REG_DIR` inside a mount whose volume has a `pvc=` name.

**STOP** if the folder is not on a PVC (an `emptyDir`, or no volume). Then the file is lost when the
pod stops, and 10.3 would destroy it. Escalate to Yarin.

**f. The portal's migration settings** (10.11):

```bash
oc set env deployment/"$PORTAL_DEPLOY" -n "$PORTAL_PROJECT" --list | grep -E '^(# )?PORTAL_MIGRATION'
```

**Expect** no lines, which is the `main` portal. Lines mean a build of `feat/migrate-button`. Then
read 10.11 before you continue. A `PORTAL_MIGRATION_STATUS_TOKEN` comes from a Secret and
prints only as a reference.

**g. The compliance build (9.1).** The check runs from the backend pod and prints only a status code:

```bash
oc exec -n "$NS" deploy/icecream-backend -- python -c 'import os,urllib.request as u, urllib.error as e; r=u.Request(os.environ["COMPLIANCE_SERVICE_URL"].rstrip("/")+"/api/v1/notification-policies?prefix=x", headers={"Accept":"application/json","X-Grafana-Url":os.environ["GRAFANA_URL"],"X-Grafana-Token":os.environ["GRAFANA_ADMIN_TOKEN"]})
try: print("compliance policies", u.urlopen(r, timeout=15).status)
except e.HTTPError as x: print("compliance policies", x.code)'
```

**Expect** `200`. A `422` means the build is `main`, which needs a username and password: report
it to Yarin (OPEN ITEM). It does not block the cutover, but the policy list, backtest and the
assistant's evaluate fail until a token-capable build runs.

**h. The window and the go.** The service owner confirms in writing the cutover time, and that
the old hosts may answer 503 for the minutes of 10.8 (X1). **STOP** without it.

### 10.3 Freeze writes on the old tool

The old backend is the only writer of `migrations.db`. Stop it first, as the backend README's
cutover step 1 says:

```bash
oc scale deployment/"$OLD_BACKEND" -n "$OLD_PROJECT" --replicas=0
oc get pods -n "$OLD_PROJECT" -l <INPUT:the old backend's selector from 10.2 d> -o name   # repeat until it prints nothing
```

**Expect** no pod. From now on the old tool's pages show errors for anything that calls `/api/`.
That is the freeze.

**Rollback:**

```bash
oc scale deployment/"$OLD_BACKEND" -n "$OLD_PROJECT" --replicas=<recorded count>
```

### 10.4 Copy the old registry out

A temporary copy of the stopped Deployment, with the same image and volumes, reads the file.
`oc debug` with a command runs it and exits. **OPERATOR INPUT (X7):** if the old project forbids
`oc debug`, its owner copies `migrations.db` out of the PVC instead.

```bash
oc debug deployment/"$OLD_BACKEND" -n "$OLD_PROJECT" -- sh -c "ls -la '$REG_DIR'"
```

**Expect** `migrations.db`.

- `migrations.db-wal` beside it means the Python build did not stop cleanly. Its last writes may
  still be in the `-wal` file. **STOP.** Scale it back to 1, wait until it is ready, and repeat
  10.3. A clean stop leaves no `-wal` file (migration-ui-backend: `feat/python-backend:app/db.py`, `close`).
- The TypeScript build never makes a `-wal` file. It writes the whole file and renames it, and a
  `migrations.db.tmp` left over is an interrupted write that can be ignored
  (`src/registry/store.ts`).

```bash
oc debug deployment/"$OLD_BACKEND" -n "$OLD_PROJECT" -- sh -c "sha256sum '$REG_DIR/migrations.db'"
oc debug deployment/"$OLD_BACKEND" -n "$OLD_PROJECT" -- sh -c "base64 '$REG_DIR/migrations.db'" | tr -d '\r' > "$CUT/migrations.db.b64"
base64 -d < "$CUT/migrations.db.b64" > "$CUT/migrations.db" && rm "$CUT/migrations.db.b64"
sha256sum "$CUT/migrations.db"
```

**Expect** the same SHA-256 from the pod and from the local copy. On macOS, use
`shasum -a 256` for the local copy. **STOP** if they differ.

The file holds Grafana logins and rule titles. Keep it private, never print its rows, and delete
it at the end of 10.10.

**Rollback:** nothing to undo. This step only reads.

### 10.5 Read the old registry: counts and limits

This opens the local copy read-only, with Python's standard library:

```bash
python3 - "$CUT/migrations.db" <<'PY'
import pathlib, sqlite3, sys
db = sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True)
one = lambda sql: db.execute(sql).fetchone()
print("integrity", one("PRAGMA integrity_check")[0])
print("rows", one("SELECT COUNT(*) FROM migrations")[0], "max_id", one("SELECT MAX(id) FROM migrations")[0])
for via, n in db.execute("SELECT created_via, COUNT(*) FROM migrations GROUP BY created_via ORDER BY created_via"):
    print("via", via, n)
print("longest uid", one("SELECT MAX(MAX(LENGTH(original_uid)), MAX(LENGTH(created_uid)), MAX(LENGTH(folder_uid))) FROM migrations")[0])
print("longest title", one("SELECT MAX(MAX(LENGTH(original_title)), MAX(LENGTH(created_title))) FROM migrations")[0])
print("longest login", one("SELECT MAX(LENGTH(migrated_by)) FROM migrations")[0])
print("seed_scan folders (not imported)", one("SELECT COUNT(*) FROM seed_scan")[0])
PY
```

**Expect:**

- `integrity ok`;
- the `via` values among `clone`, `clone-and-delete`, `create`, `seed` and `view-delete` (the old
  tool's values: `src/registry/store.ts`, `src/routes/rules.ts`);
- the longest uid 64 or less, title 512 or less, and login 256 or less. These are the column sizes
  of migration 026 (admin: `026_rule_migrations.sql`).

Write down `rows`, `max_id` and each `via` count.

**STOP** if a length is over its limit. The import writes all rows or none, and a value too long
fails it with `The import failed. Nothing was imported.` (backend: `icecream/__main__.py`,
`icecream/registry/old_import.py`). Report the field to Yarin.

### 10.6 Import the old registry into Icecream

`python -m icecream import-registry <path>` (backend: `icecream/__main__.py`):

- It reads the table `migrations` of the SQLite file, read-only: `id`, `original_uid`,
  `original_title`, `created_uid`, `created_title`, `folder_uid`, `deleted_original`,
  `created_via`, `migrated_by` and `migrated_at`.
- It does not read `seed_scan`.
- It inserts each row that is not there yet into `rule_migrations`, with `source = 'old tool'`,
  `source_id` = the old `id`, and `team_id` NULL, all in one transaction.
- It changes and deletes nothing.
- It runs in the backend pod, with the pod's settings, and prints counts only.

(backend: `icecream/registry/old_import.py`.)

```bash
oc exec -i -n "$NS" deploy/icecream-backend -- sh -c 'cat > /tmp/migrations.db' < "$CUT/migrations.db"
oc exec -n "$NS" deploy/icecream-backend -- python -m icecream import-registry /tmp/migrations.db
```

**Expect** `read <rows>, inserted <rows>, already there 0` on the first import, where `<rows>` is
the count of 10.5. On a repeat, `inserted 0, already there <rows>`. An earlier import of an older
copy shows the difference as `already there`.

- `The old registry file can't be read. Nothing was imported.`: the copy is not the old registry,
  or holds a date that cannot be read. **STOP.**
- `The import failed. Nothing was imported.`: SQL refused a row (10.5 limits), or the database
  cannot be reached. **STOP.** `oc logs` adds nothing, on purpose.

Run it a second time to prove that it adds nothing, then remove the copy:

```bash
oc exec -n "$NS" deploy/icecream-backend -- python -m icecream import-registry /tmp/migrations.db
oc exec -n "$NS" deploy/icecream-backend -- rm /tmp/migrations.db
```

**Expect** `inserted 0`.

**Rollback:** none is needed. The rows are additive, and the old tool never reads them. Never
delete them without Yarin's written decision.

### 10.7 Verify the counts against the old registry

```bash
sql_query "SELECT COUNT(*) AS n, MAX(CAST(source_id AS BIGINT)) AS max_id FROM rule_migrations WHERE source = N'old tool'"
sql_query "SELECT created_via, COUNT(*) AS n FROM rule_migrations WHERE source = N'old tool' GROUP BY created_via ORDER BY created_via"
```

**Expect** `n` = `rows` and `max_id` = `max_id` from 10.5, and the same count for each
`created_via` as 10.5. **STOP** on any difference.

### 10.8 Move the routes (`LEGACY_HOSTS`, `legacy-route.yaml`)

A Route whose host another Route already holds is not admitted (`HostAlreadyClaimed`) and serves
nothing (backend: `deploy/openshift/README.md`, "Install" step 5). So:

1. save the old Route;
2. delete it;
3. then create the new one.

Do it for every host in one go.

**a. Save each old Route (X3), and look for its own certificate without printing it:**

```bash
oc get route <INPUT:old route name> -n <INPUT:its project> -o yaml > "$CUT/old-route-<INPUT:old route name>.yaml"
grep -c '^ *key:' "$CUT/old-route-<INPUT:old route name>.yaml"
```

**Expect** `0` (it uses the router's certificate) or `1` (it has its own, and needs d). Never
`cat` the file: it may hold a private key.

**b. Delete the old Routes:**

```bash
oc delete route <INPUT:old route name> -n <INPUT:its project>
```

**c. Create one Route for each old host** (backend: `deploy/openshift/README.md`, "Install"
step 5; `legacy-route.yaml`):

```bash
cd "$BACKEND_REPO/deploy/openshift"
for host in ${LEGACY_HOSTS//,/ }; do
  oc process --local -f legacy-route.yaml --param-file "$IVALUES/values.env" --ignore-unknown-parameters -p "LEGACY_HOST=$host" -p "ROUTE_NAME=icecream-legacy-${host//./-}" -o yaml | oc apply -n "$NS" -f -
done
```

**Expect** one `route.route.openshift.io/icecream-legacy-<host> created` line for each host.

**d. Only for a saved Route with `key:` (a = 1).** Move its certificate onto the new Route
without printing it (backend: README, cutover step 5):

```bash
umask 077
printf '{"spec":{"tls":%s}}' "$(oc patch --local --type merge -f "$CUT/old-route-<INPUT:old route name>.yaml" -p '{}' -o jsonpath='{.spec.tls}')" > "$CUT/tls-patch.json"
oc patch route icecream-legacy-<INPUT:host, dots as dashes> -n "$NS" --type merge --patch-file "$CUT/tls-patch.json"
rm -f "$CUT/tls-patch.json"
```

**Expect** `route.route.openshift.io/icecream-legacy-<host> patched`, and nothing else.

**Verify:**

```bash
oc get route -n "$NS" -l app.kubernetes.io/part-of=icecream -o custom-columns=NAME:.metadata.name,HOST:.spec.host,ADMITTED:.status.ingress[0].conditions[0].status,REASON:.status.ingress[0].conditions[0].reason
for host in ${LEGACY_HOSTS//,/ }; do
  echo "$host $(curl -sk -o /dev/null -w '%{http_code}' "https://$host/") csp=$(curl -skI "https://$host/" | grep -ci '^content-security-policy: default-src')"
  curl -sk -w ' %{http_code}\n' "https://$host/api/auth/me"
done
```

**Expect:**

- `True` under `ADMITTED` for every Route;
- each host answers `200` with `csp=1` (Icecream's nginx sets that header; the old nginx does not:
  frontend `deploy/nginx.conf.template`, migration-frontend `nginx.conf.template`);
- `/api/auth/me` answers `401`.

`False` with `HostAlreadyClaimed` means another Route still holds the host. Find it with 10.2 c,
then save and delete it as in a and b.

**Rollback** (backend: README, cutover step 5, "To undo it"), for each host:

```bash
oc delete route icecream-legacy-<INPUT:host, dots as dashes> -n "$NS"
oc patch --local -f "$CUT/old-route-<INPUT:old route name>.yaml" --type merge -p '{"metadata":{"resourceVersion":null,"uid":null,"managedFields":null,"creationTimestamp":null},"status":null}' -o yaml | oc apply -n <INPUT:its project> -f -
```

Then scale the old Deployments back (10.9 rollback, then 10.3 rollback). **Expect** the old
Route `True` under `ADMITTED`, and the old page on the host.

### 10.9 The old Deployments: scale to 0, do not delete

Do this only after 10.8's Verify passed. The old frontend and the portal have no Route left. Scale
them to 0, and keep every object: the Deployments, Services, Secrets, ConfigMaps, the registry PVC
and the files in `$CUT`.

```bash
oc scale deployment/"$OLD_FRONTEND" -n "$OLD_PROJECT" --replicas=0
oc scale deployment/"$PORTAL_DEPLOY" -n "$PORTAL_PROJECT" --replicas=0
oc get deployment "$OLD_BACKEND" "$OLD_FRONTEND" -n "$OLD_PROJECT" -o custom-columns=NAME:.metadata.name,REPLICAS:.spec.replicas
oc get deployment "$PORTAL_DEPLOY" -n "$PORTAL_PROJECT" -o custom-columns=NAME:.metadata.name,REPLICAS:.spec.replicas
```

**Expect** `0` for all three. Never `oc delete` them.

Do not apply the portal's `portal.yaml` again while its `PORTAL_ROUTE_HOST` is a legacy host. It
would make a second Route for that host and take the host back, or not be admitted (portal:
`deploy/openshift/portal.yaml`).

**Rollback:**

```bash
oc scale deployment/<name> -n <project> --replicas=<recorded count>
```

Run it for each Deployment, with the counts from 10.2 d.

### 10.10 After the cutover

- [ ] Open each old host. **Expect** Icecream's sign-in page (backend: README, "Check" step 5).
- [ ] An old portal address opens its Icecream page. For example,
  `https://<portal host>/teams/<team>/weeks/<YYYY-MM-DD>/fix` opens the team's Alerts (frontend:
  `src/legacy/redirects.ts`).
- [ ] An old migration-tool address `https://<migration host>/?rule_url=<a rule link>` opens `/teams`.
- [ ] Open a team whose rules the old tool migrated. Its Rules page shows those v1 rules as
  migrated, with their v2 copies.
- [ ] The rule-migration numbers (section 0, "Two meanings of migrations", part 2):

```bash
sql_query "SELECT source, created_via, COUNT(*) AS n FROM rule_migrations GROUP BY source, created_via ORDER BY source, created_via"
```

**Expect** the `old tool` counts of 10.7, unchanged, and the `icecream` rows from section 8 and
later.

Then delete the local copy: `rm "$CUT/migrations.db"`. Keep the saved Route and Deployment files
for the agreed rollback period.

### 10.11 Does the portal need a change?

**No, not on its default branch.** Portal `main` has no migration-status call: no
`PORTAL_MIGRATION_*` setting and no `/api/rules/migration-status` in `src/` or
`deploy/openshift/`.

The call exists only on the portal branch `feat/migrate-button` (`91232dc`, pushed, not merged):

- `src/migration.py` sends `POST <PORTAL_MIGRATION_API_URL>/api/rules/migration-status` with
  the bearer token `PORTAL_MIGRATION_STATUS_TOKEN`.
- The route it calls exists only on the old tool's `feat/python-backend` and
  `feat/alert-assistant` branches (`app/routes/status.py`), not on its `main`.
- Icecream removed it in the thin MVP (backend: `docs/superpowers/handoffs/2026-12-05-thin-mvp-handoff.md`;
  `tests/test_no_big_reads.py` checks that it is gone).

If 10.2 f found `PORTAL_MIGRATION_*` settings, a `feat/migrate-button` portal is running. After
10.9 it serves nobody, because its host now goes to Icecream, so nothing breaks for readers.

If it is ever started again on another host:

- the status call fails;
- the pod logs `portal.migration_status_unavailable`;
- the pages show Migrate links but no "Migrated" mark (portal `feat/migrate-button`:
  `deploy/openshift/README.md`, "alerts-migration hand-off").
- The Migrate links go to `<PORTAL_MIGRATION_URL>/?rule_url=...`. That is now Icecream, which
  opens `/teams`.

### 10.12 Rollback of the whole cutover

Undo in reverse order. Each step's own rollback is above:

1. 10.9: scale the portal and the old frontend back up.
2. 10.8: delete the legacy Routes and re-apply the saved old Routes.
3. 10.3: scale the old backend back up.
4. The import of 10.6 stays.

Migrations made in Icecream after the cutover are not in the old `migrations.db`. Report every
`source = 'icecream'` row made since the cutover to the teams, so nobody migrates those rules a second time.

```bash
sql_query "SELECT original_title, created_title, migrated_by, migrated_at FROM rule_migrations WHERE source = N'icecream' AND migrated_at >= '<INPUT:cutover time, UTC>' ORDER BY migrated_at"
```

**Verify:** each old host shows the old page again, and the old backend pod is `Running`.

---

## 11. Rollback

### 11.1 Icecream

Icecream owns no schema. A rollback leaves every table and row as it is (backend: README, "Rollback").

- **There was a previous Icecream version:** copy `values.previous.env` back to `values.env`,
  render and apply as in 7.3, then repeat 7.4 when the assistant was on.
- **First install:** remove what 7.2 to 7.4 created. Nothing else uses these objects:

```bash
oc delete -n "$NS" route/icecream deployment/icecream-backend deployment/icecream-frontend \
  service/icecream-backend service/icecream-frontend configmap/icecream-config secret/icecream-secrets
```

- **Assistant only:** remove the variables. The panel of an assistant-on frontend then shows
  "The assistant is not enabled on this server." To remove the button too, deploy the 6.2 image.

```bash
oc set env deployment/icecream-backend -c icecream-backend -n "$NS" ASSISTANT_ENABLED- LLM_BASE_URL- LLM_MODEL- LLM_MAX_TOKENS_FIELD- LLM_API_KEY-
```

- **Cutover (D5):** 10.12 undoes it, in reverse order of its steps.

### 11.2 alerts-bi-admin

- **No migration was applied** in 3.5: redeploy the previous release with its own files and
  digests (admin: README section 12).
- **Migrations 023 to 030, or others, were applied:** an older admin image stops in its init
  container with `Can't locate revision identified by '<revision>'`. There are two ways back:
  1. keep this admin image (the new tables do not change older tables);
  2. the database owner restores the backup from 3.5, with the previous image, files and registry.

  A restore loses every write since the backup. It needs the service owner's explicit authorization.
- **Never** downgrade, stamp, edit or reset migrations, and never drop the team tables (admin:
  README sections 6.7 and 12).
- **Scheduler:** suspend `alerts-bi-weekly` before you re-enable any old scheduler.

### 11.3 Grafana

Folder permission changes are the Grafana administrator's to undo. Undoing them brings back the
cross-team Edit that section 5 removed.

**Verify (after any rollback):** run admin: README section 8 and the checks of 8.1.

---

## 12. Troubleshooting

### 12.1 `/healthz` answers 503, or the logs name a missing table

`/healthz` returns `{"error":"schema_missing",...}` when SQL Server cannot be reached, or when a
probed table or column cannot be selected (backend: `icecream/health.py`).

```bash
oc logs -n "$NS" deploy/icecream-backend | grep -E 'health\.(schema|sql)|Missing or incomplete|could not query SQL Server'
```

- `Missing or incomplete: [<tables>]`: either a migration is missing (run
  `alerts-bi-admin db status`, 4.2), or the Icecream SQL login has no SELECT on those tables
  (7.1). Both look the same.
- `The health check could not query SQL Server`: check host, port, login and TLS (12.4).

### 12.2 Sign-in or a save answers 403 "Requests from this origin are not allowed."

The backend refuses a POST, PUT or DELETE whose `Origin` is neither in `CORS_ORIGIN` nor its own
host (backend: `icecream/cors.py`).

- Check that `ORIGIN` in `values.env` is exactly `https://<HOST>`, with no trailing `/` and no path.
- Check that people use `https://<HOST>`, or an old host through its legacy Route (section 10).
- Check that nothing in front of the Route rewrites `Host`. nginx passes `Host $host` on
  (frontend: `deploy/nginx.conf.template`).
- Fix `values.env`, render and apply (7.3), then `oc rollout restart deployment/icecream-backend -n "$NS"`.

A 401 "wrong account" can also mean the user is not in the service account's org (5.1).

### 12.3 The assistant is off

| Symptom | Cause |
|---|---|
| No Assistant button in the top bar | The frontend was built without `ASSISTANT_ENABLED=true` (6.3, 6.4 check) |
| The panel says "The assistant is not enabled on this server." | `/api/assistant/status` answers 404: the backend lacks `ASSISTANT_ENABLED=true`. A later `oc apply` may have dropped the patch: run 7.4 again |
| The panel says "Could not reach the assistant." | The status call failed for another reason. Check `oc logs`. |
| The backend pod crashes: `Invalid assistant configuration: ...` | A setting is wrong. The message names it (7.4) |
| Answers fail or time out | Run 8.6's endpoint check, and check the gateway's CA in `SSL_CERT_FILE` (L5) |
| 502 `compliance_error` on chat | The compliance service cannot be reached (7.5) |

### 12.4 SQL TLS

- `SQL_ENCRYPT` must be exactly `true` or `false` in both admin and Icecream, and the two must be
  equal. Another spelling stops startup.
- `SQL_TRUST_SERVER_CERTIFICATE=false` is refused, because the driver cannot validate
  certificates. Keep the default `true`. TLS then stops passive reading, but not an active
  interceptor (admin: `deploy/openshift/README.md` section 11; shared `config/sql.py`).
- If SQL Server does not accept encrypted connections, then with `SQL_ENCRYPT=true`:
  - admin's init container, console and jobs stop;
  - `icecream-backend` stays out of its Service (`/healthz` 503).
- To turn TLS on later, follow admin: README section 11. It changes admin and Icecream together.
  For Icecream: set `SQL_ENCRYPT=true` in its `values.env`, render, apply, and restart the backend.

### 12.5 Other

| Symptom | Fix |
|---|---|
| `CreateContainerConfigError`, or "couldn't find key" | A Secret key is missing from `icecream-secrets` (7.2) |
| `oc process` answers that `NGINX_EXPORTER_IMAGE` is required | The line is missing from `values.env`. Do 6.5, then 7.2 |
| The frontend pod stays `1/2`, and `nginx-exporter` shows `ImagePullBackOff` | The cluster cannot pull `NGINX_EXPORTER_IMAGE`. Use the "pods cannot pull from the mirror" branch of 6.5 |
| The frontend's `/metrics` shows `nginx_up 0` | The frontend image is older than commit `7a75332`, so nginx has no status listener on `127.0.0.1:8081`. Build the frontend from the right commit (6.2 to 6.4). The site itself is not affected |
| Every page after sign-in answers "Grafana rejected the alerts-migration admin account (HTTP 401)" or "(HTTP 403)" | The token is wrong, expired, made in another Grafana, or its role is too weak. Run 1.8 c with a new token file, then remake the Secret (7.2) and restart the backend |
| "That isn't a Grafana folder URL." for a link that opens in the browser | The link is of another Grafana than `GRAFANA_URL`, for example production while Icecream reads integration (1.9) |
| Rules under "Not in your folders" answer "This rule was deleted." | The alerts name rules that this Grafana does not have, for example production alerts on the integration Grafana (1.9, G6, G7) |
| The assistant says backtest is off | Grafana's feature toggle `alertingBacktesting` is off (1.8 c) |
| A legacy Route shows `False` / `HostAlreadyClaimed` | An old Route still holds the host. Find it (10.2 c), save it and delete it (10.8 a, b) |
| `import-registry` prints `The old registry file can't be read. Nothing was imported.` or `The import failed. Nothing was imported.` | See 10.6. Check 10.5's limits and the copy's SHA-256 (10.4) |
| The team policy list, backtest or the assistant's evaluate fail, while `/api/v1/standard/schema` works | The compliance service is a `main` build that needs a username and password (9.1, 10.2 g) |
| An old host still shows the old page after 10.8 | The old Route was not deleted, or a browser cache. Check 10.8's `csp=1` with `curl` |
| Backend stops with `FileNotFoundError` | `SSL_CERT_FILE` names a file, but `alerts-bi-ca-bundle` is missing (7.2) |
| `log.forward_failed` in the Icecream log | The collector `alerts-bi-logs` is not deployed, or Icecream is in another project. It does no harm (admin: README section 15) |
| A Viewer who was just added to a Grafana team still cannot write | Sign-in stores the person's teams. They are refreshed every 24 h (`SESSION_RECHECK_HOURS`). Sign out and in again |
| Team pages show "No folders yet" | Add the folders in the team window (8.3) |
| Team pages show no week | No published week yet (4.5) |
| Admin troubleshooting | admin: `deploy/openshift/README.md` section 13 |

---

## 13. Known limits

- **Prometheus is not configured by this runbook.** The metrics are served (8.7), but nothing
  scrapes them until the cluster's Prometheus is pointed at `icecream-backend:3000/metrics` and
  `icecream-frontend:9113/metrics`. **OPEN ITEM**, for Yarin: which mechanism the cluster uses.
- The speed targets are not yet measured on a production SQL host. Watch **Overview**, **Action
  plan** and **Alerts** and report slow pages.
- A clone-and-delete into a folder outside the team's folders shows the copy as **Deleted**.
- A retry after a **409** needs a page reload.
- **"Hidden in panel"** shows, but **"Check fixed"** is not built.
- **"Migrated this week"** is the 4-week average.
- The old portal's **migration-status route was removed**.
- **This first deploy reads the integration Grafana.** Its rules may not match the rule uids in the
  weekly alerts (1.9). Switching to production needs new tokens, the team folders entered again and
  a new smoke test (1.9, "Switching from integration to production later").
