# Icecream on-prem upgrade: a team's department and group

Date written: 2026-12-09. For upgrading an on-prem Icecream that already went through
`deploy/UPGRADE-2026-12-08-lvl2-lvl3.md` (same folder): its database is at
`028_team_links_requests`. It applies **one** SQL schema migration, admin's
`029_team_department_group`, and rolls out three new images.

This document is short on purpose. Each step is the same step of the 2026-12-08 note ("12-08 n.n"
below) with the names given here; where this document gives no command, run that step's commands
with these names. "RUNBOOK n.n" means `deploy/RUNBOOK.md`; "admin README n.n" means
admin: `deploy/openshift/README.md`. Where the repositories do not give a value, this document
says **OPERATOR INPUT** or **OPEN ITEM** and does not guess.

The rules of 12-08 "How an AI assistant must use this document" apply unchanged.

---

## 0. What this upgrade is

### Versions

**OPEN ITEM, for Yarin:** when this was written the three changes were on unmerged branches
(admin `feat/compass`, backend and frontend `feat/team-department-group`) and no on-prem package
existed. The package's `VERSIONS.txt` gives the three commits; this document calls them
`<ADMIN_COMMIT>`, `<BACKEND_COMMIT>` and `<FRONTEND_COMMIT>` (short form for image tags, as in
12-08). Do not start without them.

Deployed before: the versions of 12-08 section 0 (admin `f6c945f`, backend `ccef496`, frontend
`6356a48`), or later ones on a database at 028.

### What changes

- **Database.** One new migration, `029_team_department_group` (admin:
  `src/engine/db/migrations/029_team_department_group.sql`). It adds two nullable columns to
  `teams`, `department` and `team_group` (NVARCHAR(128), each with a check constraint that
  refuses an empty value). It creates no table and changes no existing row: every team starts
  with neither. Migrations `001` to `028` are byte for byte the files already applied.
- **Admin.** The migration, and the console's migration compass, which reads the two columns
  (admin: `src/compass.py`).
- **Icecream backend.** The team window's API reads and writes `department` and `group`. Its
  `/healthz` now also needs `teams.department` and `teams.team_group` (backend:
  `icecream/health.py`), so **the new backend answers 503 until 029 is applied. Apply the
  migration first.**
- **Icecream frontend.** Two text fields in the team window, "Department" and "Group". No new
  build argument.
- **No new setting, Secret, Route, Service, table or Grafana permission.** The Icecream SQL login
  already reads and writes `teams`. **OPEN ITEM, for the database owner:** only if that login was
  granted rights column by column on `teams`, it also needs SELECT and UPDATE on the two new
  columns (step 5 shows it: the backend stays `0/1`).

### What people see afterwards

Nothing, until a Grafana **org Admin** types a department or a group in a team's window. Anyone
else sees the two fields disabled, with the line "Only admins can change the department and the
group."

### The order of the work

1. Inputs, and get the code (sections 1 and 2).
2. Database: apply 029 with every writer stopped (section 3).
3. Deploy admin (section 4).
4. Build and deploy Icecream: backend and frontend (section 5).
5. Smoke test (section 6).
6. Rollback, only if needed (section 7).

---

## 1. Inputs

The inputs U1 to U11 of 12-08 section 1, with these differences:

- U1: the folder of **this** upgrade's package. **OPERATOR INPUT:** the package's file name.
- U2: again a new, empty folder.
- U9: a backup taken in step 3 of this document.
- U10: Yarin's written approval to apply `029_team_department_group` to this database.

## 2. Get the code

12-08 2.1 and 2.2 with this package's name. **Expect** the three hashes of `VERSIONS.txt`, each
with a clean tree. Then prove that the applied migrations did not change:

```bash
cd "$ADMIN_REPO"
git diff --stat f6c945f9989898fd3b7799a034cc5b6945626043 HEAD -- src/engine/db/migrations
```

**Expect** exactly two files, both new: `029_team_department_group.sql` and
`versions/029_team_department_group.py`. **STOP** if any other migration file is listed: the
database would refuse it with `APPLIED BUT FILE CHANGED`.

---

## 3. Database: apply migration 029

Migrations only go forward. Once 029 is applied, only a database restore goes back, and the file
must never be edited again.

1. **Admin image.** 12-08 3.1, with the tag `<ADMIN_COMMIT>`.
2. **Record the running state, set the new image, list the pending migrations.** 12-08 3.2, then:

   ```bash
   admin_job alerts-bi-db-status-029 db status
   ```

   **Expect** `succeeded=1`, every line `applied` except one: `029_team_department_group` is
   `pending`.

   - 029 is already `applied`: an earlier attempt applied it. Skip step 3.
   - `028_team_links_requests` or an older one is `pending`: **STOP.** Do
     `UPGRADE-2026-12-08-lvl2-lvl3.md` first.
   - `APPLIED BUT FILE CHANGED`, or `revision:` names a migration that is not listed: **STOP**,
     as in 12-08 3.2.

   **Gate. STOP** until both are recorded in writing: Yarin's approval (U10), and the database
   owner's agreement to take a backup in step 3 and to a window outside `WEEKLY_SCHEDULE`. 029
   adds two nullable columns to one table, so it needs seconds, not a long window.
3. **Stop every writer, back up, apply.** The first block of 12-08 3.3 unchanged (it stops the
   weekly CronJobs, admin and the Icecream backend; Icecream shows an error page until section
   5). The database owner takes the backup and confirms in writing that it restores (U9).
   **STOP** until they confirm. Then:

   ```bash
   admin_job alerts-bi-migrate-029 db setup
   admin_job alerts-bi-db-status-029-after db status
   ```

   **Expect** exactly one line `applied 029_team_department_group` and `succeeded=1`, then every
   migration `applied`, the last one `029_team_department_group`. Never interrupt `db setup`. If
   it really failed, **STOP**: do not start admin or Icecream, and report the Job's log.

## 4. Deploy admin

12-08 4.1 unchanged. **Expect** the migrate log `database is up to date`, because step 3 applied
029. Then, with `sql_query` defined exactly as in RUNBOOK 4.2:

```bash
sql_query "SELECT version_num FROM alembic_version"
sql_query "SELECT (SELECT COUNT(*) FROM teams WHERE department IS NOT NULL OR team_group IS NOT NULL) AS teams_with_department_or_group, (SELECT COUNT(*) FROM teams) AS teams"
```

**Expect** `029_team_department_group`; then `teams_with_department_or_group` = `0`, and `teams`
the same count as before the upgrade.

Then 12-08 4.2 (the last migration is now `029_team_department_group`) and 12-08 4.3 (put the
scheduler back).

---

## 5. Build and deploy Icecream

12-08 5.1 to 5.4, backend before frontend, with these differences:

- **5.1, backend image.** The tag is `<BACKEND_COMMIT>`, and the import check is:

  ```bash
  podman run --rm --entrypoint python <INPUT:BACKEND_REPOSITORY>:<BACKEND_COMMIT> -c "import icecream.main; from icecream.teams import DEPARTMENT_MAX; print('ok')"
  ```

  **Expect** `ok`. An image without this change fails with `ImportError`.
- **5.2, frontend image.** The tag is `<FRONTEND_COMMIT>` (or `<FRONTEND_COMMIT>-assistant`),
  and the second `grep`, which proves this is the new build, is:

  ```bash
  podman run --rm --entrypoint sh "$FRONTEND_TAG" -c 'grep -rl "Only admins can change the department and the group" /usr/share/nginx/html/assets | wc -l'
  ```

  **Expect** `1` or more.
- **5.3.** `NGINX_EXPORTER_IMAGE` is already in `values.env` after 12-08: expect `1`.
- **5.4.** If the backend pod stays `0/1`, `/healthz` answers 503: go to RUNBOOK 12.1. The
  backend's log line `Missing or incomplete:` then names `teams` (the table, not the column).
  Migration 029 is not applied in the database this backend uses, or the Icecream SQL login may
  not read the new columns (the OPEN ITEM of section 0). **STOP** and report the log line.

---

## 6. Smoke test (checklist)

- [ ] RUNBOOK 8.1 passes (12-08 6.1).
- [ ] Signed in with a normal Grafana account (org role Viewer): the Teams page lists the same
  teams as before. In a team's window ("Edit <team>"), Department and Group are empty and
  disabled, with the line "Only admins can change the department and the group."
- [ ] As a Grafana org Admin, on the test team of the first install (RUNBOOK input I10): type a
  department and a group, save, open the window again. Both show as typed.

  ```bash
  sql_query "SELECT COUNT(*) AS teams_with_department_or_group FROM teams WHERE department IS NOT NULL OR team_group IS NOT NULL"
  ```

  **Expect** `1`.
- [ ] Clean up: empty both fields on the test team and save. The same query answers `0`.
- [ ] **OPEN ITEM, for Yarin:** the admin console's compass with a department set. This document
  gives no check for it: its author did not run the compass page.

After the smoke test, the real departments and groups are typed by a Grafana org Admin, team by
team. Both are free text: two spellings are two departments. **OPERATOR INPUT, from Yarin:** each
team's department and group.

---

## 7. Rollback

### 7.1 Icecream only (the usual case)

The previous backend and frontend (those of 12-08) work with migration 029 applied: it only added
two nullable columns, the previous backend's `/healthz` does not look at them, and its writes to
`teams` name their own columns. Roll back the images as in 12-08 7.1 and leave the database as
it is. A department or group already typed stays in the database, unseen and unchanged by the
previous backend.

One image alone can also go back: the new frontend against the previous backend shows both fields
empty and what is typed in them is not saved (no error); the previous frontend against the new
backend keeps what is stored.

This rollback was reasoned from the code, not rehearsed.

### 7.2 alerts-bi-admin

- **029 was not applied** (stopped before step 3's `db setup`): as the first case of 12-08 7.2.
- **029 was applied:** keep this admin image. An older admin image stops in its init container
  with `Can't locate revision identified by '029_team_department_group'`. Migration 029 has no
  downgrade: the only way to remove it is the database owner restoring the backup of step 3,
  with the previous image and files. A restore loses every write since the backup and needs the
  service owner's explicit authorization.
- **Never** downgrade, stamp, edit or reset migrations, and never drop the new columns.

**Verify after any rollback:** admin README section 8, and RUNBOOK 8.1.

---

## 8. Known limits of this release

- A department and a group are free text, set one team at a time by a Grafana org Admin. There
  is no list to choose from and no bulk import.
- They show only in the team window and in admin's compass, not on the Teams page.
- Migration 029 has a SQL Server file only. **OPEN ITEM, for Yarin:** as for 028, whether it
  needs a Postgres twin.
