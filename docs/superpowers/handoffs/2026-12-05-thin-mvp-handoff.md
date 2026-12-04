# Handoff: Icecream thin MVP, 2026-12-05 → next session

**Next session's job:**
1. Get Yarin's answers to the three open confirmations below.
2. Get his review of the two plans and his go to build.
3. Build the thin MVP with subagent-driven development, in the lanes the plans set.

Nothing is merged yet. Nothing is pushed.

## What happened (2026-12-04)

- **The V2-acceleration improvements were built.** All 10, across three repos, reviewed with a final fix wave, but **not merged**.
  - Yarin then decided the work had grown past the MVP and rolled it back to a thin MVP.
  - Everything is backed up (see "Backups").
- **The rule-snapshot design was written, then shelved.** In it, admin would read rules from the integration Grafana.
- **Hidden in panel is parked** until Yarin's team decides. Decisions so far are in Claude's memory, `hidden-in-panel-parked`.
- **The thin MVP design was approved, then amended.** See "The thin MVP".

## Binding rules (Yarin; see also memory)

- **Grafana**
  - Prod Grafana is heavily loaded. **No big reads**: no full rule list (`/api/v1/provisioning/alert-rules`), no sweep beyond a team's own folders, no dashboard crawl, no "full list in pieces".
  - Allowed reads: the team's own folders when a person opens a team screen (one request per folder, cached per team for 60 s), one rule, or one folder.
  - Writes happen only on a person's click.
  - Login and identity calls are unchanged.
- **Admin**
  - Admin runs unchanged: its current Icecream branch, migrations up to 027.
  - Admin never calls Grafana. No changes to the weekly run.
- **Pushing**
  - No push to any origin until Yarin approves.
  - Local commits and local `--no-ff` merges into the icecream repos' main are fine.
  - Never touch dev/main of the existing repos, or Segev's branches.
- **Scale**
  - 12M alerts/day.
  - Set-based SQL with BIN2.
  - Index use proven by plan tests, and reads measured.
- **Product rules**
  - Ponytail mode.
  - The operator is forced from the team mapping and never sent in a body.
  - No "guess" in model text.
  - New texts need Yarin's approval.
  - Only Kafka-style examples.
- **Tests and processes**
  - Headless browser tests; frontend e2e runs with `CI=1`.
  - Never touch :3000/:5180/:8000/:8200, or the shared Grafana (:3400), SQL, ES or Prometheus containers, for writes.
  - Stop only your own processes, by PID.
- **Secrets**
  - Never print them.
  - The model key is the `KEY=` line of `alerts-bi-namespace/anthropic-key.env`.
  - The SQL password comes from `docker inspect alerts-bi-sqlserver`.
  - The demo backend's model settings are `LLM_BASE_URL=https://api.anthropic.com/v1/` and `LLM_MODEL=claude-opus-5-5`.
- **Commit trailer:** `Co-Authored-By:` naming the model, plus the session's `Claude-Session:` line.

## The thin MVP

**Spec:** `alerts-bi-design` worktree `worktrees/alerts-bi-design-assistant`, branch `feat/icecream-assistant-design` (e0a86bf). The file is `docs/superpowers/specs/2026-12-04-thin-mvp-design.md`. Read the **Amendment** at its end: it overrides the sections above it. The inventory of every Grafana call site, with file:line, is next to it as `2026-12-04-thin-mvp-inventory.md`.

**In short:**
- **Team screens read the team's folders on open.** That covers Overview, Rules, Action plan, Alerts, tab counts, folder pages and the assistant's team views. Each folder is one ruler GET plus one `get_folder`, cached per team for 60 s. There is no background refresh.
- **Removed:**
  - the 30 s full-list `RuleCache`;
  - `list_rules` and `list_folders`;
  - the legacy routes;
  - the portal's migration-status route;
  - `seed-registry`.
- **Rules that fired from other folders** are named from the BI output: the newest alert's message, with application and component.
- **The rule page and every action** work on one rule.
- **The thin V2 subset is ported** from the backup:
  - the forced operator (V2 Task 13);
  - one-click flapping and stuck fixes, with `Fix.updated` (Task 8);
  - pace and done-by (Task 9);
  - the assistant's weekly review and `team_progress` (Task 11).
- **Not ported:** drafts, drift, the digest, parity and team defaults.

**Plans** (committed locally on `plan/thin-mvp` in fresh worktrees from main):

| | Plan | Tasks | Lanes |
|---|---|---|---|
| Backend | `worktrees/icecream-backend-thin/docs/superpowers/plans/2026-12-04-thin-mvp-icecream-backend.md`, 5652652 | 8 | 1 → 2 → (3 ∥ 4) → 5 → (6 ∥ 7) → 8 |
| Frontend | `worktrees/icecream-frontend-thin/docs/superpowers/plans/2026-12-04-thin-mvp-icecream-frontend.md`, 2b69c34 | 5 | 1, after backend Task 1 is committed, then 2–5 in parallel |

- Backend Task 2 holds the Grafana-count tests: exactly two requests per team folder on first open, and none within 60 s.
- Backend Task 5 deletes the list methods and asserts they are gone.
- `.env` is already copied into the backend thin worktree. The frontend thin worktree has no `node_modules` yet, so run `npm ci`.

**Open: Yarin must confirm these before building** (the planner's rulings):
1. **Screen lists drop the per-person folder View check.** Anyone signed in sees rule titles in a team's folders. Opened rules, the folder page and every action keep the check.
2. **The approved line "No alerts fired for this team this week." goes unused.** The existing "No rules yet / No folders yet" panels stay, because adding folders is the fix again.
3. **A rule that fired from a folder outside the team's** is never marked Deleted unless Icecream deleted it. It sits under "Not in your folders" until opened.

**Other planner rulings to mention:**
- The title check before a create reads the destination folder, which is one request.
- Folders are read one after another.
- A failed read serves the last snapshot marked stale, or answers 503 when there is none.
- The ruler answer format is from memory. Task 2 tests it against a recorded answer from the local Grafana 12.3.

## Backups (never delete without Yarin)

- **Git tag** `backup/2026-12-04-v2-acceleration` in icecream-backend (88901d1), icecream-frontend (f8483ff), alerts-bi-admin (f9e3289) and alerts-bi-design (f56c90c).
- **The folder** `alerts-bi-namespace/backups/2026-12-04-v2-acceleration/` holds:
  - bundles;
  - every SDD ledger with its rulings and deferred minors;
  - the partial Grafana measurement.
  - Its README explains how to restore.
- **The V2 branches** `plan/v2-acceleration` remain in the worktrees `icecream-backend-v2acc`, `icecream-frontend-v2acc` and `alerts-bi-admin-v2acc`.

## Running right now

- **Yarin's demo:** :5180 (frontend), :3000 (Icecream backend), :8200 (admin), :8000. It is unchanged since the 2026-12-04 walk-through.
- **The V2 demo**, started at Yarin's request:
  - frontend http://localhost:5181, PID 89892;
  - backend :8481, PID 89135, from `icecream-backend-v2acc`.
  - It runs on its own database, `icecream_v2demo`: a copy of `icecream_local` with admin 028 applied, and one follow-up run (28 drafts).
  - Stop it by PID when Yarin is done. Drop the `icecream_v2demo` database only if he says so.

## Measurement (partial, 2,000 rules, laptop, Postgres-backed Grafana 12.3)

| Read | Size | Time | Grafana CPU |
|---|---|---|---|
| Full list | 4.25 MB | 172/273 ms (p50/p95) | ~0.15 CPU-s |
| 300-folder sweep, 4 at a time | — | 4–7 s | ~5.3 CPU-s, about 18 ms per folder; user p95 spiked to 1.5–3 s right after |
| One rule | — | 8 ms | — |

- The full list every 30 s showed no user impact beyond noise.
- Grafana on SQLite could not hold 2,000 evaluating rules.
- The report is in the backup folder.

## Smaller open items

- **History page.** `test_query_plans` history:v1/v2 reads the whole `ix_run_icecream_alerts_rule` index on the test database. This happens on main too, and is flaky depending on the database's state. Check whether it holds at prod scale.
- **Integration environment** (for later, if lists ever move off prod Grafana):
  - The integration Grafana is a DB-level daily copy of prod, with identical uids and `updated`.
  - Its sync time is known Sunday.
