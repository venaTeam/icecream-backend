# Icecream MVP plans, ICE-7 to ICE-18: index

These plans take Icecream from the plans written before (foundation, admin data, backend contract and sign-in, frontend frame) through ICE-18, the MVP. Check fixed (ICE-19 and later) is out of scope: its routes stay 501 stubs, and its buttons are absent. **Nothing is pushed** to any origin until Yarin approves after the MVP works (the last step of the frontend-actions plan, Task 8).

## Plans in execution order

| # | Plan | Jira | Tasks | Needs first (plan: tasks) |
|---|---|---|---|---|
| 0 | `2026-12-02-icecream-foundation.md`, `-admin-data.md`, `-backend-contract-signin.md`, `-frontend-frame.md` | ICE-3 to ICE-6, ICE-10 | (existing) | |
| 1 | `2026-12-02-icecream-backend-rules-teams.md` | ICE-7, ICE-8, ICE-9 | 9 | contract-signin 1–6; admin-data 2, 3, 7, 10 |
| 2 | `2026-12-02-icecream-frontend-teams-rules.md` | ICE-11 | 5 | frame 1–6; plan 1: 1 (models); plan 1: 6–8 for local checks only |
| 3 | `2026-12-02-icecream-local-stack-deploy.md` | ICE-12, ICE-13 | 6 | admin-data 3, 7, 10; contract-signin 1; frame 4; plan 1: 6 for the stack check |
| 4 | `2026-12-02-icecream-backend-weekly.md` | ICE-14, ICE-16 (backend) | 9 | plan 1: 2–5, 7; admin-data 7; plan 3: 2 (sample in SQL) |
| 5 | `2026-12-02-icecream-frontend-weekly.md` | ICE-15, ICE-16 (frontend) | 7 | frame; plan 2: 1, 3, 4; plan 4: 1; Task 7 needs plans 1, 3: 4, and 4 done |
| 6 | `2026-12-02-icecream-backend-actions.md` | ICE-17 (027 is its Task 1, in the admin worktree) | 8 | plan 1: 1–7; contract-signin 5, 6; admin-data 10; plan 4: 1 |
| 7 | `2026-12-02-icecream-frontend-actions.md` | ICE-18 | 8 | frame; plan 2; plan 5: 3–5; plan 6: 2 (models), 3–8 for local checks |

52 tasks in all. Plans 1 and 2 can run side by side once plan 1's Task 1 is in. Plans 4 and 6 can run side by side after plan 1, and so can plans 5 and 7 after their backends' first task.

## Requirement IDs covered

- **Plan 1:** ST-1, RS-1 to RS-4, RS-6, LM-1 to LM-3, TM-1 to TM-5, RU-1 to RU-4, RP-1 to RP-4, WK-7, WK-10, WK-11, GR-2, MG-6, NF-2; FR-5, AP-1 and AL-4 as pure functions; GR-1 for the ICE-9 import.
- **Plan 2:** TM-1 to TM-3, RU-1 to RU-4, RU-7, RP-1 to RP-4, LM-2, LM-3, WK-3, WK-10, FR-6, NF-4, NF-5.
- **Plan 3:** NF-3, NF-5 to NF-9, FR-6; LM-3 and GR-6 on the local stack.
- **Plan 4:** OV-1, OV-2, OV-4 to OV-6, AP-1 to AP-5, AL-1 to AL-4, PG-1 to PG-4, HI-1, HI-2, WK-1, WK-3 to WK-5, WK-10, WK-11, FR-5, GR-2, RS-1, RS-4, RS-6, NF-1, NF-3.
- **Plan 5:** OV-1 to OV-6, AP-1 to AP-5, AL-1 to AL-6, PG-1 to PG-4, HI-1, HI-3, WK-3, WK-4, WK-10, FR-5, FR-6, FR-8, FR-10, NF-1, NF-2, NF-4, NF-5, LM-3, RS-6, SI-1, TM-1, RU-1, RP-1.
- **Plan 6:** GR-1 to GR-6, MG-2, MG-3, MG-6, MG-9, NW-1, ED-1 to ED-3, ED-7, LM-1, LM-2, RS-3, RU-2, RP-3, WK-10, NF-6.
- **Plan 7:** MG-1 to MG-9, NW-1, ED-1 to ED-4, ED-7, FR-3, FR-4, FR-9, FR-10, GR-3 to GR-6, AL-3, AL-6, RU-2, RU-6.

Left for ICE-19 and later: CS-1 to CS-4, WK-8, WK-9, ED-5, ED-6, RU-5, AL-7, and the Check fixed parts of AP-1, AP-2, MG-3 and OV-4.

## Open questions for Yarin

1. **Sample data.** The local stack loads the mock's six invented teams, as exported from `seedTeams()`: Checkout Platform, Payments Core, Legacy Batch Jobs, Data Pipelines, Identity & Access and Mobile Apps, with their Kafka, PostgreSQL and Redis rules. Approve the list. (This replaces the handoff's open item on seed titles.)
2. **Addresses.** The rule, alert and edit pages move under `/teams/:teamId/…`, because states are a team's (RS-6) and the team header must show. This changes the frame plan's top-level `/rules/:uid`.
3. **API changes against the technical plan:**
   - `GET /api/team-names` is dropped (OQ-16);
   - `GET /api/teams/{id}/tabs` is added for the tab numbers;
   - `WeekRef.applications` carries the application filter's values.
4. **A CI job with SQL Server** (`plan-check.yml`) for ICE-16's "small version in CI" plan check. Today CI runs only `-m "not integration"`. Allow it, or keep the check local.
5. **History, Rules migrated:** the old tool's `seed` rows (copies found later, dated by the scan) are not counted, so cutover week doesn't spike. Confirm.
6. **Old migration-tool links** `/?rule_url=` and `/?folder_url=` carry no team, so they land on Teams. Acceptable, or should they open the rule under the first team that owns its folder?
7. **Still open from earlier plans:**
   - the contract plan's deviation (the stage 3 to 5 success models are added by their tasks);
   - the compliance token merge;
   - the v1 rule shape placeholder, until ICE-2;
   - V2 decided from the `Appchi - …` label (`shortcut:` comment), until ICE-2 confirms.

## Texts to approve

From plans 1, 2, 6 and 7. Each is used only after approval.

- "Someone else changed this team. Reload it to see their changes." (team save conflict)
- "Grafana can't be reached. These are the rules as of <stamp>." (stale list, LM-3)
- "Someone is migrating this rule right now. Try again in a moment."
- "This rule changed in Grafana after you opened it. Load it again to see the changes." (GR-6), with a "Load again" button and "Now in Grafana: <value>" under a changed field
- "The v2 rule “<title>” was created in Grafana but could not be recorded or removed. Delete it in Grafana, then try again." (GR-5)
- "This edit would send the rule to Appchi V2. Migrate the rule instead." (ED-3)
- "Saved in Grafana, but the change was not recorded."
- "Grafana did not delete the rule. Nothing changed."

## Contradictions found in the sources

1. **GR-5's delete failure text.** The spec and Jira have "The v2 rule was created; the original was not deleted."; the mock has a period. The plans use the mock's.
2. **History's "Appchi alerts" and "Appchi alert cycles".** HI-1 reads as all Appchi alerts, but the mock's numbers are v1 only. The plans follow the mock.
3. **`GET /api/team-names`.** The technical plan lists it; OQ-16 says nothing is suggested. It is dropped.
4. **`rule_migrations.original_uid` in admin-data Task 10** has no `NULL`, but New v2 rules and the old tool's `create` rows have no original. 027 makes it NULL-able if needed.
5. **SQLite.** The contract plan requires `grep -rn sqlite` to find nothing, but ICE-9 imports the old tool's SQLite file. The importer is excluded.
6. **Fake or real Grafana.** ICE-16 says "a change in the fake Grafana"; the plan-changes doc says a real Grafana container. The plans use the real one, with `grafana_ctl.py`; slowness is tested with respx only.
7. **Commit trailers.** The admin-data plan says commits carry a Claude-Session line; the binding rule is the Co-Authored-By line only. These plans use the latter.
8. **ICE-18 depends on ICE-2,** which is skipped. The v1 rule shape and the V2 routing stay placeholders, marked as shortcuts.
9. **The frame plan's top-level rule and alert addresses** conflict with RS-6, which makes states team-scoped. See open question 2.
