# Icecream on-prem upgrade: team levels, LVL2 links and migration requests

Date written: 2026-12-08. For upgrading an on-prem Icecream that was installed with
`deploy/RUNBOOK.md` (same folder). It applies **one** SQL schema migration, admin's
`028_team_links_requests`, and rolls out three new images.

Every command, path and name below comes from the three repositories at the commits in section 0.
"RUNBOOK n.n" means that section of `deploy/RUNBOOK.md`; "admin README n.n" means
admin: `deploy/openshift/README.md`. When the repositories do not give a value, this document says
**OPERATOR INPUT** or **OPEN ITEM** and does not guess.

---

## 0. What this upgrade is

### Versions

| Component | Repo, branch, commit | Deployed before (either is fine) |
|---|---|---|
| alerts-bi-admin | `venaTeam/alerts-bi-admin`, `dev`, `f6c945f9989898fd3b7799a034cc5b6945626043` | `c4549ca` (`feat/icecream`) or `27d4077` |
| Icecream backend | `venaTeam/icecream-backend`, `dev`, code at `ccef496b19ea4efdab7d9ff30535cba4c4464afa` (the bundle's head is one documentation commit later: it adds this file) | `15781a1` or `ee65e04` |
| Icecream frontend | `venaTeam/icecream-frontend`, `dev`, `6356a48a81a4fb250ca3af0e228b1bd86821e1a8` | `60b09c9` or `7a75332` |

### What changes

- **Database.** One new migration, `028_team_links_requests` (admin:
  `src/engine/db/migrations/028_team_links_requests.sql`). It adds the nullable column
  `teams.team_level` (with a check constraint) and creates three empty tables: `team_links`,
  `team_link_applications`, `migration_requests`. It rewrites no existing table and changes no
  existing row. Migrations `001` to `027` are byte for byte the files already applied.
- **Admin.** Only the migration, and the example value `LLM_TIMEOUT_MS=300000` in
  `config.env.example`. The live `config.env` is **not** changed by this upgrade.
- **Icecream backend.** New routes for team levels, links and migration requests. Its `/healthz`
  now also needs the three new tables and `teams.team_level` (backend: `icecream/health.py`), so
  **the new backend answers 503 until 028 is applied. Apply the migration first.**
- **Icecream frontend.** New screens. No new build argument.
- **No new setting, Secret, Route, Service or Grafana permission.** The Grafana token and the
  Icecream SQL login are used as they are. **OPEN ITEM, for the database owner:** if the Icecream
  SQL login (RUNBOOK input S6) was granted rights table by table instead of on the whole database,
  it also needs SELECT, INSERT, UPDATE and DELETE on `team_links`, `team_link_applications` and
  `migration_requests` (step 3.4 checks it).

### What people see afterwards

- Every existing team shows "Level not set". Nothing else changes for a team until a Grafana
  **org Admin** sets its level (LVL2 or LVL3) and links LVL3 teams to LVL2 teams in the team window.
- An LVL2 team then sees "Rules of your LVL3 teams" on its Rules page and can ask the owner to
  migrate a rule. The owner's team gets a Requests tab.

### The order of the work

1. Inputs (section 1).
2. Get the code (section 2).
3. Database: apply 028 with every writer stopped (section 3).
4. Deploy admin (section 4).
5. Build and deploy Icecream (section 5).
6. Smoke test (section 6).
7. Rollback, only if needed (section 7).

### How an AI assistant must use this document

The eight rules of RUNBOOK "How an AI assistant must use this runbook" apply unchanged. In short:

1. Follow the sections in order. Do not skip or reorder a step.
2. Ask the operator for every `<INPUT:NAME>` before section 2. Never invent a value.
3. Run the **Verify** after every step and compare with **Expect**. If they differ, **STOP** and
   report the command, its output and the step number. Try no fix this document does not give.
4. A line marked **STOP** is a hard stop until the person named there confirms in writing.
5. **Never print a secret.** No `cat`, `env`, `printenv`, `oc get secret -o yaml`,
   `oc set env --resolve` or `oc describe` on anything that holds a secret.
6. Run every command in **bash**.
7. Change nothing in Grafana yourself.
8. Stop only the processes and objects this document names. Never delete data.

---

## 1. Inputs to collect first

| # | Input | Used in | Secret |
|---|---|---|---|
| U1 | `PKG`: the folder where `icecream-onprem-2026-12-08.zip` is unpacked | 2 | no |
| U2 | `WORK`: a **new, empty** folder for the three checkouts (not the folder of the first install) | 2 | no |
| U3 | `NS`: the OpenShift project of the first install (RUNBOOK input C1) | everywhere | no |
| U4 | `ADMIN_VALUES_DIR` and `ICECREAM_VALUES_DIR`: the two private folders of the first install (RUNBOOK input C4). They must still hold `values.env` | 3, 4, 5 | no (they hold configuration) |
| U5 | The registry repositories for the three images (RUNBOOK input C5) and the registry login, typed by the operator (C6) | 3.1, 5 | login: **yes** |
| U6 | `PIP_INDEX_URL` for the backend build, or empty (RUNBOOK input C8) | 5.1 | no |
| U7 | Is the assistant on today? (`yes` or `no`; RUNBOOK decision D4). Keep what runs today | 5.2 | no |
| U8 | `HOST`: the Icecream host name (RUNBOOK input I1) | 6 | no |
| U9 | The database owner's written confirmation of a backup that restores, taken in step 3.3 | 3.3 | no |
| U10 | Yarin's written approval to apply `028_team_links_requests` to this database | 3.2 | no |
| U11 | Does the admin image come from the private GitLab pipeline, or is it built by hand? (RUNBOOK input C9) | 3.1 | no |

---

## 2. Get the code

The zip `icecream-onprem-2026-12-08.zip` holds one folder, `icecream-onprem-2026-12-08/`, with
`bundles/<repo>.bundle` (the commits with full git history), `source/<repo>/` (the tracked files),
`README.txt` and `VERSIONS.txt`. Use the bundles.

### 2.1 Unpack and check the bundles

```bash
PKG=<INPUT:PKG>
cd "$PKG"
unzip -q icecream-onprem-2026-12-08.zip
cd icecream-onprem-2026-12-08
cat VERSIONS.txt
VERIFY_REPO=$(mktemp -d) && git init -q "$VERIFY_REPO"     # git bundle verify needs a repository
for b in bundles/*.bundle; do git -C "$VERIFY_REPO" bundle verify "$PWD/$b" >/dev/null && echo "ok $b"; git bundle list-heads "$b"; done
rm -rf "$VERIFY_REPO"
```

**Expect** `ok` for each bundle and one head `refs/heads/dev` in each:

```text
f6c945f9989898fd3b7799a034cc5b6945626043 refs/heads/dev   (alerts-bi-admin)
<the backend hash printed in VERSIONS.txt> refs/heads/dev   (icecream-backend)
6356a48a81a4fb250ca3af0e228b1bd86821e1a8 refs/heads/dev   (icecream-frontend)
```

**STOP** if the admin or frontend hash differs, or the backend hash is not the one in `VERSIONS.txt`.

### 2.2 Clone from the bundles

```bash
WORK=<INPUT:WORK>
mkdir -p "$WORK" && cd "$WORK"
B="$PKG/icecream-onprem-2026-12-08/bundles"
git clone "$B/alerts-bi-admin.bundle"   -b dev alerts-bi-admin
git clone "$B/icecream-backend.bundle"  -b dev icecream-backend
git clone "$B/icecream-frontend.bundle" -b dev icecream-frontend
ADMIN_REPO=$WORK/alerts-bi-admin
BACKEND_REPO=$WORK/icecream-backend
FRONTEND_REPO=$WORK/icecream-frontend
for r in "$ADMIN_REPO" "$BACKEND_REPO" "$FRONTEND_REPO"; do git -C "$r" rev-parse HEAD; git -C "$r" status --short | wc -l; done
git -C "$BACKEND_REPO" merge-base --is-ancestor ccef496b19ea4efdab7d9ff30535cba4c4464afa HEAD && echo "backend code commit present"
git -C "$BACKEND_REPO" diff --name-only ccef496b19ea4efdab7d9ff30535cba4c4464afa HEAD
```

**Expect:**

- the three hashes of 2.1, each followed by `0` (a clean tree);
- `backend code commit present`;
- the last command prints only `deploy/UPGRADE-2026-12-08-lvl2-lvl3.md`. The backend's code is
  exactly `ccef496`. **STOP** if it lists any other file.

### 2.3 Prove that the applied migrations did not change

```bash
cd "$ADMIN_REPO"
git diff --stat c4549ca513965c46cac368b7e982e1514b4a1304 HEAD -- src/engine/db/migrations
```

**Expect** exactly two files, both new: `028_team_links_requests.sql` and
`versions/028_team_links_requests.py`. **STOP** if any other migration file is listed: the
database would refuse it with `APPLIED BUT FILE CHANGED`.

---

## 3. Database: apply migration 028

Migrations only go forward. Once 028 is applied, only a database restore goes back, and the file
must never be edited again.

### 3.1 Build the admin image (skip if U11 says GitLab builds it)

```bash
cd "$ADMIN_REPO"
podman login <INPUT:REGISTRY>          # the operator types the password
podman build -t <INPUT:ADMIN_REPOSITORY>:f6c945f .
podman push <INPUT:ADMIN_REPOSITORY>:f6c945f
oc image info <INPUT:ADMIN_REPOSITORY>:f6c945f
```

**Expect** a `Digest: sha256:<64 hex>` line. Then
`ADMIN_IMAGE=<INPUT:ADMIN_REPOSITORY>@sha256:<64 hex>`. If several platforms are listed, add
`--filter-by-os=linux/amd64` and use that digest.

**STOP** if the build fails on a missing package. That is the package mirror, which is Yarin's concern.

### 3.2 Record the running state, set the new image, list the pending migrations

```bash
NS=<INPUT:NS>
VALUES_DIR=<INPUT:ADMIN_VALUES_DIR>
IVALUES=<INPUT:ICECREAM_VALUES_DIR>
cd "$ADMIN_REPO/deploy/openshift"
oc whoami
oc get deployment -n "$NS" -o custom-columns='NAME:.metadata.name,READY:.status.readyReplicas,IMAGES:.spec.template.spec.containers[*].image'
oc get cronjob -n "$NS" -o custom-columns='NAME:.metadata.name,SUSPEND:.spec.suspend'
```

**Expect** `alerts-bi-admin`, `icecream-backend` and `icecream-frontend` listed and ready. Write
down the three image references and each CronJob's `SUSPEND` value: the rollback and step 4.3 need them.

Now run admin README **7.1** exactly (it saves the live objects, `config.env` and the registry
under `$VALUES_DIR/previous/` without printing a secret). Then keep the old values file and set
the new image:

```bash
cp "$VALUES_DIR/values.env" "$VALUES_DIR/previous/values.env"
```

The operator sets `ADMIN_IMAGE=<the digest reference from 3.1>` in `$VALUES_DIR/values.env` in an
editor, and changes nothing else.

```bash
grep -E '^(ADMIN_IMAGE|WEEKLY_SUSPEND)=' "$VALUES_DIR/values.env"
```

**Expect** `ADMIN_IMAGE` ending in `@sha256:` and 64 hex characters.

Define `admin_job` exactly as in RUNBOOK 3.2 (copy the function from there), then:

```bash
admin_job alerts-bi-db-status-028 db status
```

**Expect** `succeeded=1`, every line `applied` except one: `028_team_links_requests` is `pending`.

- 028 is already `applied`: an earlier attempt applied it. Skip 3.3, do 3.4.
- Any other migration is `pending`: **STOP.** This database is older than this document assumes;
  use RUNBOOK section 3 instead.
- `APPLIED BUT FILE CHANGED`: **STOP.** Never stamp or edit.
- `revision:` names a migration that is not listed: **STOP.** The database is newer than this image.

**Gate. STOP** until both are recorded in writing: Yarin's approval (U10), and the database
owner's agreement to take a backup in 3.3 and to a window outside `WEEKLY_SCHEDULE`. 028 adds one
nullable column and three empty tables, so it needs seconds, not a long window.

### 3.3 Stop every writer, back up, apply

```bash
# admin: drain the run worker first (admin README 7.2), then:
oc patch cronjob <each weekly CronJob that was not suspended in 3.2> -n "$NS" --type merge -p '{"spec":{"suspend":true}}'
oc get cronjob <each of them> -n "$NS" -o jsonpath='{.status.active}{"\n"}'     # repeat until it prints an empty line
oc scale deployment/alerts-bi-admin -n "$NS" --replicas=0
oc scale deployment/icecream-backend -n "$NS" --replicas=0
oc get pods -n "$NS" -l app=alerts-bi-admin -o name                             # repeat until it prints nothing
oc get pods -n "$NS" -o name | grep icecream-backend                            # repeat until it prints nothing
```

Icecream now shows an error page to its users until 5.4. Tell them before this step.

The database owner now takes the backup and confirms in writing that it restores (U9). **STOP**
until they confirm.

```bash
admin_job alerts-bi-migrate-028 db setup
admin_job alerts-bi-db-status-028-after db status
```

**Expect** exactly one line `applied 028_team_links_requests` and `succeeded=1`, then every
migration `applied`, the last one `028_team_links_requests`. Never interrupt `db setup`. If it
really failed, **STOP**: do not start admin or Icecream, and report the Job's log.

### 3.4 Verify the schema (after 4.1, when the admin pod runs)

This check needs the running admin pod, so run it right after 4.1. Define `sql_query` exactly as
in RUNBOOK 4.2, then:

```bash
sql_query "SELECT version_num FROM alembic_version"
sql_query "SELECT (SELECT COUNT(*) FROM team_links) AS links, (SELECT COUNT(*) FROM team_link_applications) AS applications, (SELECT COUNT(*) FROM migration_requests) AS requests, (SELECT COUNT(*) FROM teams WHERE team_level IS NOT NULL) AS teams_with_level, (SELECT COUNT(*) FROM teams) AS teams"
```

**Expect** `028_team_links_requests`; then `links`, `applications`, `requests` and
`teams_with_level` all `0`, and `teams` the same count as before the upgrade.

---

## 4. Deploy admin

### 4.1 Deploy

```bash
cd "$ADMIN_REPO/deploy/openshift"
oc process --local -f admin.yaml --param-file "$VALUES_DIR/values.env" --ignore-unknown-parameters -o yaml > "$VALUES_DIR/admin.rendered.yaml"
grep 'image:' "$VALUES_DIR/admin.rendered.yaml" | grep -vc '@sha256:'
oc apply -n "$NS" --dry-run=server -f "$VALUES_DIR/admin.rendered.yaml"
oc apply -n "$NS" -f "$VALUES_DIR/admin.rendered.yaml"
oc rollout status deployment/alerts-bi-admin -n "$NS" --timeout=60m
oc logs -n "$NS" deploy/alerts-bi-admin -c migrate
```

**Expect** `0` from the `grep`; `successfully rolled out`; and the migrate log says
`database is up to date`, because 3.3 applied 028. The apply sets the replicas back to 1.

Do **not** run "Remove the login proxy" (admin README 7.6) and do **not** import teams: both
belong to the first install only.

### 4.2 Verify admin

Run the first block of RUNBOOK 4.2 (`/healthz`, `db status`, `registry check`, `weekly --dry-run`,
`weekly-status`), then step 3.4 above.

**Expect** `/healthz` JSON starting `{"ok":true` then `200`; every migration `applied`, the last
one `028_team_links_requests`; `registry db is valid: <n> teams` with the same `<n>` as before.

### 4.3 Put the scheduler back

For each CronJob that 3.3 suspended (and only those: keep suspended what was suspended in 3.2):

```bash
oc patch cronjob <name> -n "$NS" --type merge -p '{"spec":{"suspend":false}}'
oc get cronjob -n "$NS" -o custom-columns='NAME:.metadata.name,SUSPEND:.spec.suspend'
```

**Expect** the same `SUSPEND` values as written down in 3.2. If the `oc apply` of 4.1 changed
`alerts-bi-weekly` to `WEEKLY_SUSPEND` from `values.env` and that differs from 3.2, set it back
with the patch above.

---

## 5. Build and deploy Icecream

The Templates must come from the same commit as the images (backend: `deploy/openshift/README.md`,
"Install").

### 5.1 Backend image

```bash
cd "$BACKEND_REPO"
sha256sum -c vendor/SHA256SUMS
podman build --build-arg PIP_INDEX_URL=<INPUT:PIP_INDEX_URL_or_empty> -t <INPUT:BACKEND_REPOSITORY>:ccef496 .
podman run --rm --entrypoint python <INPUT:BACKEND_REPOSITORY>:ccef496 -c "import icecream.main, icecream.links, icecream.requests, icecream.assistant.config, openai; print('ok')"
podman push <INPUT:BACKEND_REPOSITORY>:ccef496
oc image info <INPUT:BACKEND_REPOSITORY>:ccef496
```

**Expect** `vendor/alerts_bi_shared-0.1.11-py3-none-any.whl: OK`, a build with no error, `ok`,
and a `Digest: sha256:<64 hex>` line. Write down
`BACKEND_IMAGE=<INPUT:BACKEND_REPOSITORY>@sha256:<64 hex>`.

### 5.2 Frontend image

Build the same variant that runs today (U7). The assistant is a build argument, not a runtime setting.

```bash
cd "$FRONTEND_REPO"
# U7 = no:
podman build -t <INPUT:FRONTEND_REPOSITORY>:6356a48 .
# U7 = yes:
podman build --build-arg ASSISTANT_ENABLED=true -t <INPUT:FRONTEND_REPOSITORY>:6356a48-assistant .

FRONTEND_TAG=<INPUT:FRONTEND_REPOSITORY>:<6356a48 or 6356a48-assistant>
podman run --rm --entrypoint sh "$FRONTEND_TAG" -c 'grep -rl "/api/assistant/status" /usr/share/nginx/html/assets | wc -l'
podman run --rm --entrypoint sh "$FRONTEND_TAG" -c 'grep -rl "Rules of your LVL3 teams" /usr/share/nginx/html/assets | wc -l'
podman push "$FRONTEND_TAG"
oc image info "$FRONTEND_TAG"
```

**Expect** `0` (assistant off) or `1` or more (assistant on) from the first `grep`; `1` or more
from the second, which proves this is the new build; and a `Digest: sha256:<64 hex>` line. Write
down `FRONTEND_IMAGE=<INPUT:FRONTEND_REPOSITORY>@sha256:<64 hex>`.

**STOP** if `npm ci` fails. That is the npm mirror (Yarin's concern).

### 5.3 Values

```bash
cd "$BACKEND_REPO/deploy/openshift"
cp "$IVALUES/values.env" "$IVALUES/values.previous.env"
grep -c '^NGINX_EXPORTER_IMAGE=.' "$IVALUES/values.env"
```

- `1`: the first install already had the metrics exporter. Go on.
- `0`: the first install was older than the exporter. Do RUNBOOK **6.5** now to find the exporter
  image in the mirror, and add the line `NGINX_EXPORTER_IMAGE=<digest reference>` to
  `$IVALUES/values.env`.

The operator sets `BACKEND_IMAGE` (from 5.1) and `FRONTEND_IMAGE` (from 5.2) in
`$IVALUES/values.env` in an editor, and changes nothing else. No Secret changes: do **not**
re-create `icecream-secrets`.

```bash
diff <(grep -vE '^(BACKEND_IMAGE|FRONTEND_IMAGE|NGINX_EXPORTER_IMAGE)=' "$IVALUES/values.previous.env") <(grep -vE '^(BACKEND_IMAGE|FRONTEND_IMAGE|NGINX_EXPORTER_IMAGE)=' "$IVALUES/values.env") && echo "only the images changed"
grep -c 'example.internal' "$IVALUES/values.env"
```

**Expect** `only the images changed`, then `0`.

### 5.4 Render and apply

```bash
oc process --local -f icecream.yaml --param-file "$IVALUES/values.env" --ignore-unknown-parameters -o yaml > "$IVALUES/icecream.rendered.yaml"
grep -c '@sha256:' "$IVALUES/icecream.rendered.yaml"
oc apply -n "$NS" -f "$IVALUES/icecream.rendered.yaml"
oc rollout status deployment/icecream-backend -n "$NS" --timeout=5m
oc rollout status deployment/icecream-frontend -n "$NS" --timeout=5m
oc exec -n "$NS" deploy/icecream-backend -- python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:3000/healthz').read().decode())"
```

**Expect** `3` from `grep`; `successfully rolled out` twice (the apply sets the backend's
replicas back to 1); and `{"status":"ok"}`.

- The backend pod stays `0/1`: `/healthz` answers 503. Go to RUNBOOK 12.1. If the log names
  `team_links`, `team_link_applications`, `migration_requests` or `team_level`, migration 028 is
  not applied in the database this backend uses, or the Icecream SQL login may not read the new
  tables (the OPEN ITEM of section 0). **STOP** and report the log line.

**If the assistant is on (U7 = yes):** `oc apply` rendered the Deployment from the Template, so
the assistant's variables that RUNBOOK 7.4 patched into it may be gone. Check, and repeat
RUNBOOK 7.4 if the line count is 0:

```bash
oc set env deployment/icecream-backend -n "$NS" --list | grep -c '^ASSISTANT_ENABLED=true'
```

**Expect** `1`. (`--list` without `--resolve` prints no secret value.)

---

## 6. Smoke test (checklist)

### 6.1 Health (by command)

Run RUNBOOK 8.1.

- [ ] `icecream-backend-...` is `1/1 Running`, `icecream-frontend-...` is `2/2 Running`.
- [ ] `/healthz` returns `{"status":"ok"}`.
- [ ] `https://<INPUT:HOST>/` returns `200`, and `/api/auth/me` with no session returns `401`.

### 6.2 Nothing changed for the teams (done by the operator in a browser)

- [ ] Sign in with a normal Grafana account (org role Viewer). The Teams page lists the same teams
  as before, each with "Level not set".
- [ ] Open one team. Its Overview, Rules and History load as before. There is no Requests tab.
- [ ] Open the team window ("Edit <team>"). The Level choices are disabled, with the line
  "Only admins can change the level and the LVL2 teams."

### 6.3 The new feature, on the test team only (done by a Grafana org Admin in a browser)

Use the test team and its throwaway v1 rule from the first install (RUNBOOK input I10), and one
second team to act as its LVL2 team. **OPERATOR INPUT:** which second team. If there is none, an
org Admin creates a team named for the test (for example "Upgrade test OPs") with "New team".

- [ ] As an org Admin, edit the second team: Level **LVL2**. Save.
- [ ] Edit the test team: Level **LVL3**, tick the second team under "LVL2 teams". Save. Both
  cards on the Teams page now show each other as a badge.
- [ ] Open the second team, Rules. Under "Rules of your LVL3 teams", press "Show rules" for the
  test team. The throwaway rule is listed with "Ask the owner to migrate".
- [ ] Press it, fill every required field, add a note, press "Send request". The second team's
  Requests page shows the rule as "Requested".
- [ ] Open the test team, Requests. The tab shows the count 1. Press "Review", then
  "Approve and migrate", then "Create the V2 rule". The request shows "Approved", and Grafana has
  a rule "<title>-v2" in the test folder.
- [ ] Clean up: delete the "-v2" rule in Icecream (as in RUNBOOK 8.4), then set both teams' Level
  back to "Not set" (this removes the link). Icecream has no "delete team" button: if a team was
  created for this test, leave it in place and tell Yarin its name.

```bash
sql_query "SELECT state, COUNT(*) AS requests FROM migration_requests GROUP BY state"
sql_query "SELECT (SELECT COUNT(*) FROM team_links) AS links, (SELECT COUNT(*) FROM teams WHERE team_level IS NOT NULL) AS teams_with_level"
```

**Expect** one `approved` request (requests are a record and are never deleted), then `links` = 0
and `teams_with_level` = 0 after the clean-up.

### 6.4 The assistant (only when U7 = yes)

- [ ] RUNBOOK 8.6 passes as before.
- [ ] **OPEN ITEM, for Yarin:** the assistant beside the request form and the review screen
  ("Use in the draft") has not been run against the on-prem model. Do not treat it as verified.

### 6.5 After the smoke test

The real levels and links are set by a Grafana org Admin, team by team, in the team window. This
document does not set them. **OPERATOR INPUT, from Yarin:** which teams are LVL2, which are LVL3,
which LVL3 team is linked to which LVL2 team, and for which applications.

---

## 7. Rollback

### 7.1 Icecream only (the usual case)

The previous backend and frontend work with migration 028 applied: it only added a nullable
column and new tables, and the previous backend's `/healthz` does not look at them. Roll back
the images and leave the database as it is. Rows written to the new tables stay and are ignored.

```bash
cp "$IVALUES/values.previous.env" "$IVALUES/values.env"
cd "$BACKEND_REPO/deploy/openshift"
oc process --local -f icecream.yaml --param-file "$IVALUES/values.env" --ignore-unknown-parameters -o yaml > "$IVALUES/icecream.rendered.yaml"
oc apply -n "$NS" -f "$IVALUES/icecream.rendered.yaml"
oc rollout status deployment/icecream-backend -n "$NS" --timeout=5m
oc rollout status deployment/icecream-frontend -n "$NS" --timeout=5m
```

Then repeat RUNBOOK 7.4 when the assistant was on, and run RUNBOOK 8.1.

**Note:** if `values.previous.env` had no `NGINX_EXPORTER_IMAGE` (5.3 printed `0`), render it
with the **previous** checkout's `icecream.yaml`, not this one.

This rollback was reasoned from the code, not rehearsed.

### 7.2 alerts-bi-admin

- **028 was not applied** (stopped before 3.3's `db setup`): copy
  `$VALUES_DIR/previous/values.env` back, deploy as in 4.1, scale Icecream's backend back
  (`oc scale deployment/icecream-backend -n "$NS" --replicas=1`), and do 4.3.
- **028 was applied:** keep this admin image. An older admin image stops in its init container
  with `Can't locate revision identified by '028_team_links_requests'`. The only way to remove
  028 is the database owner restoring the backup of 3.3, with the previous image and files. A
  restore loses every write since the backup and needs the service owner's explicit authorization.
- **Never** downgrade, stamp, edit or reset migrations, and never drop the new tables.

**Verify after any rollback:** admin README section 8, and RUNBOOK 8.1.

---

## 8. Known limits of this release

- A team's level and links are set only by a Grafana org Admin. There is no bulk import.
- One open request per rule. A rule that was edited to V2 in place keeps its request waiting
  until someone declines or withdraws it.
- The sender of a request needs Grafana View on the owner's folder; the approver needs Edit.
  Icecream writes with the approver's own Grafana session, never with the service account.
- The assistant beside the request forms is untested on the on-prem model (6.4).
- Migration 028 has a SQL Server file only. **OPEN ITEM, for Yarin:** whether this database is
  part of the SQL Server retirement and 028 needs a Postgres twin.
