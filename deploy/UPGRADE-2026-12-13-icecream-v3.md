# Icecream on-prem upgrade: v3 (Next step, group actions, replay, deleted-rule backups)

Date written: 2026-12-13. For upgrading an on-prem Icecream that already went through
`deploy/UPGRADE-2026-12-09-department-group.md` (same folder): its database is at
`029_team_department_group`. It applies **one** SQL schema migration, admin's
`030_deleted_rule_backups`, and rolls out three new images. A database still at `028` takes 029
and 030 together (section 3).

This document is short on purpose. Each step is the same step of the 2026-12-08 note ("12-08 n.n")
or the 2026-12-09 note ("12-09 n.n") with the names given here; where this document gives no
command, run that step's commands with these names. "RUNBOOK n.n" means `deploy/RUNBOOK.md`;
"admin README n.n" means admin: `deploy/openshift/README.md`. Where the repositories do not give a
value, this document says **OPERATOR INPUT** or **OPEN ITEM** and does not guess.

The rules of 12-08 "How an AI assistant must use this document" apply unchanged.

---

## 0. What this upgrade is

### Versions

All three repositories, branch `integration/icecream-v3` (a test build; it is not on `dev` or
`main`):

| Repo | Commit |
|---|---|
| `venaTeam/alerts-bi-admin` | **OPERATOR INPUT:** the branch head when you fetch it (`8c01f15` or later) |
| `venaTeam/icecream-backend` | **OPERATOR INPUT:** the branch head when you fetch it (this document's commit or later) |
| `venaTeam/icecream-frontend` | **OPERATOR INPUT:** the branch head when you fetch it (`c15d733` or later) |

This document calls them `<ADMIN_COMMIT>`, `<BACKEND_COMMIT>` and `<FRONTEND_COMMIT>` (short form
for image tags, as in 12-08). Do not start without them.

### What changes

- **Database.** One new migration, `030_deleted_rule_backups` (admin:
  `src/engine/db/migrations/030_deleted_rule_backups.sql`). It creates one new, empty table,
  `deleted_rule_backups`, with an index and a trigger that refuses UPDATE and DELETE, and DENYs the
  table to `alerts_bi_reader`. It changes no existing table or row. Migrations `001` to `029` are
  byte for byte the files already applied.
- **Admin.** The migration, and `docs/deleted-rule-backups.md`: how an org admin recreates a rule
  Icecream deleted.
- **Icecream backend.**
  - Before deleting a rule from Grafana, it stores the rule's whole definition in
    `deleted_rule_backups`. **No backup, no delete:** if the insert fails, the delete is refused.
  - `/healthz` now also probes `deleted_rule_backups`, so **the new backend answers 503 until 030
    is applied and its SQL login can read the table. Apply the migration first.**
  - Replay ("what would last week look like with this pending period") calls Grafana's backtest
    API, one backtest per pending period, at most 2 at a time, 30 an hour per team and per person.
  - New V2 rule writes the Prometheus query and tests it with Grafana's rule preview, as the
    signed-in person.
- **Icecream frontend.** Next step replaces Overview and Action plan; the old addresses redirect.
  Group delete, the review table (migrate, message, runbook, noise), Rules as one table, the rule
  page's ⋯ menu. No new build argument.
- **No new setting, Secret, Route or Service.**

### What it needs outside the repositories

- **SQL rights for the Icecream SQL login (RUNBOOK 7.1):** SELECT and INSERT on
  `deleted_rule_backups`. A login that is `db_owner`, or that has rights on the whole schema, has
  them already. **OPEN ITEM, for the database owner:** if rights are granted table by table, add
  these two; without them the backend stays `0/1` (section 5).
- **Grafana feature toggle `alertingBacktesting`,** for replay only. **OPERATOR INPUT, for the
  Grafana admin** (this document changes nothing in Grafana): either `[feature_toggles]`
  `enable = alertingBacktesting` in `grafana.ini`, or the environment variable
  `GF_FEATURE_TOGGLES_ENABLE=alertingBacktesting`, then a Grafana restart. Without it, everything
  else works and replay says it is unavailable.

### The order of the work

1. Inputs, and get the code (sections 1 and 2).
2. Database: apply 030 with every writer stopped (section 3).
3. Deploy admin (section 4).
4. Build and deploy Icecream: backend and frontend (section 5).
5. Smoke test (section 6).
6. Rollback, only if needed (section 7).

---

## 1. Inputs

The inputs of 12-09 section 1, with these differences:

- U1: the three commits of section 0.
- U2: again a new, empty folder.
- U9: a backup taken in step 3 of this document.
- U10: Yarin's written approval to apply `030_deleted_rule_backups` (and `029` if pending) to this
  database.

## 2. Get the code

Clone or fetch the three repositories at branch `integration/icecream-v3` and check out the three
commits of section 0. **Expect** a clean tree in each. Then prove that the applied migrations did
not change:

```bash
cd "$ADMIN_REPO"
git diff --stat cc0dbd7 HEAD -- src/engine/db/migrations
```

**Expect** exactly two files, both new: `030_deleted_rule_backups.sql` and
`versions/030_deleted_rule_backups.py`. **STOP** if any other migration file is listed: the
database would refuse it with `APPLIED BUT FILE CHANGED`.

---

## 3. Database: apply migration 030

Migrations only go forward. Once 030 is applied, only a database restore goes back, and the file
must never be edited again.

1. **Admin image.** 12-08 3.1, with the tag `<ADMIN_COMMIT>`.
2. **Record the running state, set the new image, list the pending migrations.** 12-08 3.2, then:

   ```bash
   admin_job alerts-bi-db-status-030 db status
   ```

   **Expect** `succeeded=1`, every line `applied` except one: `030_deleted_rule_backups` is
   `pending`.

   - 030 is already `applied`: an earlier attempt applied it. Skip step 3.
   - `029_team_department_group` is also `pending`: the 12-09 upgrade was never applied. That is
     fine: step 3 applies both, and 12-09 section 6's checks apply too.
   - `028_team_links_requests` or an older one is `pending`: **STOP.** Do
     `UPGRADE-2026-12-08-lvl2-lvl3.md` first.
   - `APPLIED BUT FILE CHANGED`, or `revision:` names a migration that is not listed: **STOP**,
     as in 12-08 3.2.

   **Gate. STOP** until both are recorded in writing: Yarin's approval (U10), and the database
   owner's agreement to take a backup in step 3 and to a window outside `WEEKLY_SCHEDULE`. 030
   creates one empty table (029 adds two nullable columns), so it needs seconds, not a long window.
3. **Stop every writer, back up, apply.** The first block of 12-08 3.3 unchanged (it stops the
   weekly CronJobs, admin and the Icecream backend; Icecream shows an error page until section
   5). The database owner takes the backup and confirms in writing that it restores (U9).
   **STOP** until they confirm. Then:

   ```bash
   admin_job alerts-bi-migrate-030 db setup
   admin_job alerts-bi-db-status-030-after db status
   ```

   **Expect** one line `applied 030_deleted_rule_backups` (and `applied 029_team_department_group`
   before it, if it was pending) and `succeeded=1`, then every migration `applied`, the last one
   `030_deleted_rule_backups`. Never interrupt `db setup`. If it really failed, **STOP**: do not
   start admin or Icecream, and report the Job's log.

The admin Deployment's `migrate` init container runs the same `db setup` on every start, so it
would also apply 030 by itself. Run it as above anyway: the backup must come first.

## 4. Deploy admin

12-08 4.1 unchanged. **Expect** the migrate log `database is up to date`, because step 3 applied
030. Then, with `sql_query` defined exactly as in RUNBOOK 4.2:

```bash
sql_query "SELECT version_num FROM alembic_version"
sql_query "SELECT COUNT(*) AS backups FROM deleted_rule_backups"
```

**Expect** `030_deleted_rule_backups`; then `backups` = `0`.

Then 12-08 4.2 (the last migration is now `030_deleted_rule_backups`) and 12-08 4.3 (put the
scheduler back).

---

## 5. Build and deploy Icecream

12-08 5.1 to 5.4, backend before frontend, with these differences:

- **5.1, backend image.** The tag is `<BACKEND_COMMIT>`, and the import check is:

  ```bash
  podman run --rm --entrypoint python <INPUT:BACKEND_REPOSITORY>:<BACKEND_COMMIT> -c "import icecream.main; from icecream.replay import REPLAY_DAYS; print('ok')"
  ```

  **Expect** `ok`. An image without this change fails with `ModuleNotFoundError`.
- **5.2, frontend image.** The tag is `<FRONTEND_COMMIT>` (or `<FRONTEND_COMMIT>-assistant`),
  and the second `grep`, which proves this is the new build, is:

  ```bash
  podman run --rm --entrypoint sh "$FRONTEND_TAG" -c 'grep -rl "migrated or deleted" /usr/share/nginx/html/assets | wc -l'
  ```

  **Expect** `1` or more.
- **5.3.** No change to `values.env` but the two image lines.
- **5.4.** If the backend pod stays `0/1`, `/healthz` answers 503: go to RUNBOOK 12.1. The
  backend's log line `Missing or incomplete:` then names `deleted_rule_backups`. Migration 030 is
  not applied in the database this backend uses, or the Icecream SQL login may not read the table
  (the OPEN ITEM of section 0). **STOP** and report the log line.

---

## 6. Smoke test (checklist)

- [ ] RUNBOOK 8.1 passes (12-08 6.1).
- [ ] Signed in with a normal Grafana account: the landing page is the team's **Next step**, with
  a "Do this now" card. The old Overview and Action plan addresses open Next step.
- [ ] Rules, Alerts, History and Requests open for the test team of the first install (RUNBOOK
  input I10) and show the same rules and numbers as before the upgrade.
- [ ] **Delete keeps a backup.** On the test team only, create a throwaway V1 rule in Grafana in
  one of its folders, then delete it from its rule page in Icecream ("Delete 1 rule", confirm).

  ```bash
  sql_query "SELECT COUNT(*) AS backups FROM deleted_rule_backups"
  ```

  **Expect** `1`. The row stays: the table refuses deletes. Do not delete a real rule for this
  check.
- [ ] **Replay,** only if the Grafana admin turned on `alertingBacktesting`: on a noisy rule's
  page, pick a pending period and replay. **Expect** a line with last week's alerts at that
  period. Without the toggle, **expect** the message that replay is unavailable, and nothing else
  broken.
- [ ] **The assistant** (only when the assistant is on): 12-08 6.4, and on the migrate review
  table "Draft the empty fields with the assistant" fills empty application and message fields.

---

## 7. Rollback

### 7.1 Icecream only (the usual case)

The previous backend and frontend (those of 12-09) work with migration 030 applied: the new table
is not named by the previous backend's `/healthz` or code. Roll back the images as in 12-08 7.1
and leave the database as it is. Backups already stored stay in the table, unseen. The previous
backend deletes rules **without** a backup.

One image alone should not go back: the previous frontend against the new backend lacks Next step
and group actions; the new frontend against the previous backend fails on the new endpoints
(replay, draft, deleted count). Roll back both together.

This rollback was reasoned from the code, not rehearsed.

### 7.2 alerts-bi-admin

- **030 was not applied** (stopped before step 3's `db setup`): as the first case of 12-08 7.2.
- **030 was applied:** keep this admin image. An older admin image stops in its init container
  with `Can't locate revision identified by '030_deleted_rule_backups'`. Migration 030 has no
  downgrade: the only way to remove it is the database owner restoring the backup of step 3,
  with the previous image and files. A restore loses every write since the backup and needs the
  service owner's explicit authorization.
- **Never** downgrade, stamp, edit or reset migrations, and never drop the new table.

**Verify after any rollback:** admin README section 8, and RUNBOOK 8.1.

---

## 8. Known limits of this release

- A backup holds the rule's query and annotation text. Only an admin reads it
  (admin: `docs/deleted-rule-backups.md`); nothing in Icecream restores it with one click.
- Replay needs `alertingBacktesting` and costs Grafana one backtest per pending period over 7
  days of data.
- Migration 030 has a SQL Server file only. **OPEN ITEM, for Yarin:** as for 028 and 029,
  whether it needs a Postgres twin.
