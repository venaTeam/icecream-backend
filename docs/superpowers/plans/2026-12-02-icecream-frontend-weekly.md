# Icecream frontend: the weekly screens, and stages 2 and 3 on the real backend Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build ICE-15 and the frontend half of ICE-16.
- ICE-15: Overview with its filters, Problems this week, the Action plan, Alerts with selection and same-rule marking, the alert page, and History.
- ICE-16, frontend half: the screens of stages 2 and 3 tested in a browser on the real local stack.

**Architecture:**
- Each tab is one page component that reads one route (backend weekly plan) with `useGet`, keyed by the address's query, and draws it.
- Week and application live in the address (`?week=&app=`), and so do the Alerts filters (`fix`, `schema`, `bucket`, `problem`, `rule`, `q`, `page`) (FR-6).
- The Alerts selection is page state, not address state, kept in `TeamLayout` so moving between pages keeps it.
- Buttons that start actions (**Migrate**, **Migrate N rules**, **Edit**, **Delete rule**, ⋯) link to the addresses of `2026-12-02-icecream-frontend-actions.md`. Until that plan runs, those addresses show the frame's `NotBuilt` page. **Check fixed** is absent (ICE-20).

**Tech Stack:** React 18, TypeScript, Vite, React Router 6, openapi-fetch, Vitest with jsdom, Testing Library, Playwright with `page.route` mocks, `@axe-core/playwright`.

**Spec:** alerts-bi-design branch `backup/icecream-spec`:
- `docs/icecream-spec.md`: OV-1 to OV-6, AP-1 to AP-5, AL-1 to AL-6, PG-1 to PG-4, HI-1, HI-3, WK-3, WK-4, WK-10, FR-5, FR-6, FR-8, FR-10, NF-1, NF-2, NF-4, NF-5, LM-3, RS-6.
- `docs/icecream-jira-tasks.md`: ICE-15 and ICE-16.
- The mock: `app.js` (`scopeControls` `:636`, `overviewPage`, `planPage`, `alertsPage`, `alertPage` `:967`, `historyPage`, `fieldState` `:514`, `CYCLES_HELP`, `EVENTS_HELP`, `PHASES`) and `index.html` (their CSS).

**Depends on:**
- Frame plan, all tasks.
- Frontend teams-rules plan: Tasks 1 (`useGet`, `format.ts`), 3 (`texts.ts` additions, `RuleRowStrip`) and 4 (`backTo.ts`, the address change).
- Backend weekly plan, Task 1 (the models; run `npm run contract:pull && npm run gen:api` first).
- For Task 7: the local stack plan's Task 4, and every backend task of the rules and weekly plans.

## Global Constraints

- Repository `icecream-frontend`, local branch `main`. **Push nothing to any origin** until Yarin approves after the MVP (through ICE-18).
- **Every screen text is the spec's or the mock's; the mock wins where they differ.** Copy them character for character. Texts neither gives go under "Texts to approve".
- No page computes a state, lane, count, letter or To do. It shows the backend's. The only browser logic is `fieldState` (Task 5), pinned to the backend by `contract/field-cases.json`.
- No `dangerouslySetInnerHTML`. Colour is never the only signal. Keyboard for everything; 390 px with no sideways page scroll (NF-4).
- UI/UX improvements beyond the mock are suggestions for Yarin, not applied.
- Commands: `npm run typecheck`, `npm test`, `npm run e2e`, `npm run build`, `npm run check:addresses`. Task 7 adds `npm run e2e:live`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` only.

## Review Focus

1. **A state with a tiny share beside a huge one** (1 alert of 50,000). Its rectangle is still 4 px wide and reachable by keyboard; the shares add up to 100% and the panel never overflows (OV-2). Task 2: `tiny share keeps 4px` (component) and `overview widths` (Playwright at 1280 and 390).
2. **Choosing a lane, category or problem on Alerts while on To fix.** The filter switches to All and page 1, and the address says so, so reload gives the same rows (AL-2, FR-6). Task 3: `bucket switches to All and page 1`.
3. **Selecting an alert whose siblings are on another page, then changing a filter.** The selection stays, the bar still counts both rules, and the siblings on the new page are marked (AL-5, AL-6). Task 4: `selection survives filter and paging`.
4. **A week before cycles were measured.** Every Cycles cell and the active time show `–`, never 0, and the Cycles header keeps its explanation (WK-3, WK-4). Tasks 3 and 5: `null cycles show dash`.
5. **The week select on an older week, then Back.** The address restores the week and the page's filters; tab links keep `week` and `app` (FR-5, FR-6). Task 1: `week and app kept across tabs and Back`.

---

### Task 1: The week and application filters, and the tab numbers

**Files:**
- Create: `src/frame/WeekAppFilter.tsx`, `src/frame/WeekAppFilter.test.tsx`, `src/frame/useWeekParams.ts`
- Modify: `src/frame/TeamHeader.tsx` (renders `WeekAppFilter` on the three weekly tabs; reads `GET /api/teams/{team_id}/tabs?week=` for the Alerts and Rules numbers), `src/frame/TeamHeader.test.tsx`

**Interfaces:**
- Produces:
  - `useWeekParams() -> { week?: string, app?: string, set(next: { week?: string | null, app?: string | null }): void }`. Setting a value keeps every other query parameter except `page`, which it drops.
  - **`WeekAppFilter`** (mock `scopeControls`):
    - a `select` labelled "Week" whose options are `Week of <weekLabel>` for each week of `GET /api/teams/{team_id}/weeks`, newest first; no `week` means the newest;
    - a `select` labelled "Applications" with "All applications" and the chosen week's `applications`.
  - Tab links carry the current `week` and `app` to the other weekly tabs, and drop them for Rules and History.

- [ ] **Step 1: Write the failing tests.**
  - The week labels "Week of Nov 16 to 22", "Week of Oct 26 to Nov 1".
  - Choosing "Week of Nov 9 to 15" writes `?week=2026-11-16` (the key is the end date) and drops `page`.
  - "All applications" removes `app`.
  - The tab numbers come from `tabs`.
  - Playwright `week and app kept across tabs and Back`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test && npm run e2e`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the week and application filters and the tab numbers`.

### Task 2: Overview

**Files:**
- Create in `src/components/overview/`:
  - `Headline.tsx`, `StatePanel.tsx`, `ProblemsThisWeek.tsx`, `SideColumn.tsx`
  - their `.css` (`.panel`, `.boxes`, `.box`, `.side`, `.ptable` from `index.html`)
  - their tests
- Create: `src/pages/Overview.tsx`, `src/pages/Overview.test.tsx`
- Modify: `src/components/common/texts.ts` (add `PHASES`, `BOX_LABEL` with "Already migrated" and "Rule deleted", `CYCLES_HELP` and `EVENTS_HELP`, verbatim)

**Interfaces:**
- Consumes: `GET /api/teams/{team_id}/overview?week=&app=` → `Overview`.
- Produces:
  - **`Headline`** (OV-1):
    - `<n> Appchi alerts fired this week`;
    - `1 Appchi alert fired this week`;
    - `No Appchi alerts fired this week`;
    - an older week: `… fired in the week of <weekLabel>`.
  - **`StatePanel`** (OV-2), titled "Appchi, the old format" or "Appchi V2, the standard". The V2 title adds `· <meeting> of <alerts> meet the phase 1 standard`. Its boxes:
    - each box's `flex: <alerts> 1 4px` (width in proportion, 4 px minimum);
    - count and name under the box;
    - a `Tooltip` with `<label>: <n> of <N> alerts (<pct>)` and `<rules_now> rules in this state now`, shown on hover and focus;
    - a link to `/teams/:id/rules?state=<key>`, or for Rule deleted to `/teams/:id/alerts?week=&app=&bucket=deleted&fix=false` (OV-3).
  - **`ProblemsThisWeek`** (OV-4):
    - columns Problem, Alerts (with a bar), Rules;
    - "Show alerts" → `/teams/:id/alerts?week=&app=&problem=<p>&fix=false`.
  - **`SideColumn`** (OV-5):
    - "Phase" with its `PHASES` name;
    - "v1 rules left" and "Migrated, all time";
    - "Operators", v1 and v2, with "None" and "None yet" as the mock;
    - "Loudest alert": `<app>, <comp>, <n> events`, linking to the alert page.
  - With `has_rules` false: "No rules yet", "Add the team's Grafana folders and its rules appear here." and an "Add folders" button opening the team window (OV-6).

- [ ] **Step 1: Write the failing tests.**
  - The four headline forms.
  - `tiny share keeps 4px`: shares 1 and 49,999 give `flex-basis: 4px` and grow factors 1 and 49,999.
  - The tooltip text on focus.
  - The Rule deleted link.
  - "Show alerts" carries `problem` and `fix=false`.
  - An empty panel is absent.
  - "No rules yet" opens the team window.
  - Values with HTML show as text.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; add Playwright `overview widths`.** At 1280 and 390 px, each box's rendered width ratio is within 1 px of its share, or 4 px; nothing overflows. Expected: PASS.
- [ ] **Step 5: Commit.** `Add the Overview`.

### Task 3: Action plan and Alerts

**Files:**
- Create:
  - `src/pages/ActionPlan.tsx`, `src/pages/ActionPlan.test.tsx`
  - `src/components/plan/StartHere.tsx`, `src/components/plan/LaneColumn.tsx`, `src/components/plan/V2List.tsx`, and their tests
  - `src/pages/Alerts.tsx`, `src/pages/Alerts.test.tsx`
  - `src/components/alerts/AlertFilters.tsx`, `src/components/alerts/AlertTable.tsx`, `src/components/alerts/Pager.tsx`, and their tests
- Modify: `src/components/common/texts.ts` (`TODO_TEXT` from the mock's `todo`)

**Interfaces:**
- **Action plan** (`GET /plan`):
  - **`StartHere`** (AP-1):
    - columns Order, Rule, To do, Problems, Alerts, Cycles, Events, and the actions;
    - the Cycles and Events headers carry `Help`;
    - To do is a link by `todo`: "Delete the rule" opens the delete confirmation (actions plan), "Fix the noise" opens the rule in Grafana in a new tab, the three message and runbook texts open `/teams/:id/edit/:uid`, and `migrate` reads "Migrate" with no link.
  - **`LaneColumn`** (AP-2):
    - the rule cards as `RuleStrip variant="lane"`, with "N alerts, N cycles, N events";
    - "Show all <total> in Rules" when `total > 8`, linking to `/teams/:id/rules?state=<lane>`;
    - "Nothing here this week." when empty.
  - **`V2List`** (AP-4): the rules with their action, or "Nothing to fix on the v2 rules this week."; its heading is `Appchi V2` and `<meeting> of <alerts> alerts meet the standard`.
  - **Other parts:**
    - AP-3 tags as on Rules (`RuleRowStrip` marks);
    - "No alerts this week" when `alerts == 0` (AP-5);
    - every v1 rule left has **Migrate** (`btn primary`) to `/teams/:id/migrate/rule/:uid` (FR-10).
- **Alerts** (`GET /alerts`):
  - **`AlertFilters`** (AL-2):
    - a segmented "To fix"/"All" and "v1 and v2"/"v1"/"v2";
    - the search box, placeholder "Search alerts, rules or problems";
    - "Any lane or category", with the optgroups "v1 lanes" (including "From rules already migrated" and "From rules deleted") and "V2";
    - "Any problem";
    - "Any rule", whose options are `<title> (<schema>)`;
    - "Clear filters", which clears search, bucket, problem and rule.
    - Choosing a bucket or problem sets `fix=false`. Every change drops `page`. Search writes to the address 300 ms after typing stops.
  - **The count line:** `<n> alerts, <n> cycles, <n> events` from `found` (cycles omitted when null).
  - **`AlertTable`** (AL-1, AL-3, AL-4):
    - columns Alert, Rule, Problems, Cycles, Events and the action;
    - the rule cell is the letter and the title linking to the rule page, `–` when `rule_deleted`, or "No rule found" when `no_rule`;
    - tags "Migrated", "Rule deleted" and "Not checked by the model";
    - `migratable` rows have the checkbox and **Migrate** (`btn primary`); v2 rows with a rule have **Edit**.
  - **`Pager`:** `<from> to <to> of <visible> alerts` with "Previous" and "Next".
  - **Other texts:**
    - "No alerts match these filters. Try All, or clear the filters." when empty;
    - "Some details require Grafana folder access." when `omitted_folders > 0`.
  - Opening an alert passes `linkState("All alerts", <current address>)`.

- [ ] **Step 1: Write the failing tests.**
  - Plan:
    - 0, 1, 8 and 9 cards;
    - each To do;
    - "Nothing here this week.";
    - "No alerts this week";
    - Migrate is `btn primary` on a Delete-lane rule.
  - Alerts:
    - opens with `fix` absent, meaning To fix;
    - `bucket switches to All and page 1`;
    - "Clear filters" keeps To fix/All and the schema;
    - the pager text "1 to 25 of 220 alerts";
    - `null cycles show dash`;
    - the deleted-rule row has `–` and no letter;
    - the no-rule row;
    - the access note;
    - search waits 300 ms.
  - Playwright:
    - filter, page, reload, Back: the rows match each address;
    - the plan at 390 and 1280 px.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all five commands.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the Action plan and Alerts`.

### Task 4: The Alerts selection and same-rule marking

**Files:**
- Create: `src/components/alerts/selection.ts`, `src/components/alerts/selection.test.ts`, `src/components/alerts/SelectionBar.tsx`, `src/components/alerts/SelectionBar.test.tsx`
- Modify: `src/frame/TeamLayout.tsx` (holds the selection per team; switching team clears it), `src/components/alerts/AlertTable.tsx`

**Interfaces:**
- Produces:
  - `type Picked = { alertId: string; message: string; rule: RuleRef }`.
  - `useSelection() -> { picked: Picked[], toggle(row: AlertRow): void, clear(): void, rulesOf(): RuleRef[] }`, kept in `TeamLayout`'s context.
  - **Row marks** (AL-5):
    - a selected row whose rule has other selected rows shows a solid marker and `Same rule as <n> other selected alert(s)`;
    - an unselected row of a selected rule shows a dashed marker and "Changes too: same rule as a selected alert";
    - marks come from `rule.uid`, so rows on other pages and filters mark too.
  - **`SelectionBar`** (AL-6):
    - an `aria-live="polite"` line `<n> alerts selected, from <m> rules`;
    - grouped by rule, with `Also from this rule: “<message>” Select` for the rule's other alerts on the current page;
    - "Clear";
    - **Migrate <m> rules**, linking to `/teams/:id/migrate/queue?rules=<uid,uid>` (actions plan).

- [ ] **Step 1: Write the failing tests.**
  - One rule.
  - Two rules.
  - `selection survives filter and paging`.
  - "Select" adds the sibling.
  - Clear.
  - Switching team clears.
  - The live text changes.
  - Keyboard: Space toggles a checkbox and the bar announces it.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Mark alerts of the same rule and add the selection bar`.

### Task 5: The alert page, and field states shared with the backend

**Files:**
- Create:
  - `src/standard/fieldState.ts`, `src/standard/fieldState.test.ts` (reads `../icecream-backend/contract/field-cases.json`, copied to `src/standard/field-cases.json` by `npm run contract:pull`)
  - `src/components/standard/FieldCard.tsx`, `src/components/standard/FieldCard.test.tsx`
  - `src/pages/AlertPage.tsx`, `src/pages/AlertPage.test.tsx`
- Modify: `package.json` (`contract:pull` also copies `field-cases.json`), `src/routes.tsx` (`/teams/:teamId/alerts/:alertId`)

**Interfaces:**
- Produces:
  - `fieldState(field: StandardField, value: string | null) -> { kind: "carried" | "default" | "needs" | "empty" | "optional"; reason?: string }`, equal to the backend's `field_state` on every case of the shared file.
  - `constraintText(field) -> string`, as the mock: `min N chars, max N chars, allowed: …, default: …`.
  - **`FieldCard({ field, value, editable?: false })`** shows:
    - the name, with `*` when required, and its location;
    - the explanation and the constraint text;
    - the value, or "Not set";
    - a badge: "Carried over", `Default applied: <def>`, "Required", or "Needs input" with its reason.

    The actions plan reuses it with `editable`.
  - **The page** (`alertPage`, PG-1 to PG-4):
    - **Back:** a link to `from.label`, else "All alerts".
    - **Head:** an `h1` `“<message>”`, then a row with the schema, the lane label or V2 category, `<app>, <comp>`, cycles and events with `Help`, "Not checked by the model", `Active for <time>` (or `–`), and `Last seen <stamp>`.
    - **"Rule":** the rule strip with **Migrate the rule** (`btn primary`, when migratable) or **Edit v2 rule**, and `Same rule: “…”, “…”` linking to the siblings. The section is absent without a rule.
    - **What to fix:** absent when there are no problems.
    - **"Fields against the standard":** eight `FieldCard`s. An `optional` impact or Runbook_url shows as `needs` (mock `:975`).
    - **"Technical details":** a closed `<details>` with Provider `grafana`, First seen, Last seen, Key.

- [ ] **Step 1: Write the failing tests.**
  - `fieldState` on every shared case.
  - The page for v1, v2, no rule, and a deleted rule.
  - Missing values read "Not set".
  - Impact and Runbook_url show "Needs input".
  - HTML values are text.
  - `null cycles show dash`.
  - Technical details opens with Enter.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the alert page with the field cards`.

### Task 6: History

**Files:**
- Create: `src/pages/History.tsx`, `src/pages/History.test.tsx`

**Interfaces:**
- Consumes: `GET /api/teams/{team_id}/weeks` → `Weeks`.
- Produces (`historyPage`, HI-1, HI-3):
  - the phase line with its `PHASES` name;
  - a table with columns Week, Phase (the mock's `PHASE_SHORT`), Appchi alerts, Appchi alert cycles, v1 rules that fired, Appchi V2 alerts, Meeting the standard, Rules migrated;
  - each numeric cell has a bar whose width is its value against the largest in its column;
  - "Meeting the standard" reads `<meeting> of <v2>`, or "None";
  - the latest week says "This week", and the week in the address says "Viewing"; other rows have "Open week", linking to `/teams/:id/overview?week=<key>`;
  - `–` for null cycles;
  - "No published weeks yet" when empty;
  - no arrows and no percentages.

- [ ] **Step 1: Write the failing tests.**
  - No week.
  - One week.
  - Bars at 0 and at the maximum.
  - A week without cycles.
  - "Viewing".
  - "Open week" link.
  - "None".
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add History`.

### Task 7: Stages 2 and 3 on the real local stack

**Files:**
- Create: `playwright.live.config.ts` (base URL of the local stack, no `page.route`), `e2e-live/stage2.spec.ts`, `e2e-live/stage3.spec.ts`, `e2e-live/helpers.ts`
- Modify: `package.json` (`e2e:live`), `README.md` (how to run it: `local/stack.py up`, the backend, `npm run dev`)

**Interfaces:**
- `e2e:live` runs only by hand against the local stack; CI keeps the mocked suite.
- `helpers.ts`: `signIn(page)` as admin/admin of the local Grafana, `grafanaCtl(args)` (calls the backend repository's `local/grafana_ctl.py`).

- [ ] **Step 1: Write the failing tests.**
  - **Stage 2:**
    - sign in, create a team with a folder by keyboard, see its rules, open one, sign out (SI-1, TM-1, RU-1, RP-1);
    - `grafanaCtl touch` and a rule deleted through Grafana's API both show on Rules within 60 s (NF-2);
    - `grafanaCtl stop`: Rules shows the last rules and their time; then `start` (LM-3);
    - two browser contexts signed in see the same state for the same rule (RS-6).
  - **Stage 3, for Checkout Platform and Data Pipelines, the latest week and an older one, with and without an application:**
    - every Overview box and **Show alerts** lands on Alerts with the same count (OV-3, OV-4);
    - lane totals equal **Show all N in Rules** (AP-2);
    - the Alerts tab number equals To fix;
    - a value with HTML and a `{{ $labels.x }}` message show as text on every screen (NF-5);
    - the main content is visible within 1.5 s (`performance.now()` from navigation to the `h1`) (NF-1).
  - Every page at 1280 and 390 px, with `@axe-core/playwright` and no serious violation.
- [ ] **Step 2: Run `npm run e2e:live` with the stack up.** Expected: FAIL where screens disagree.
- [ ] **Step 3: Fix the cause in the owning repository.** A count that disagrees is a backend bug: fix it in the backend weekly plan's code, not here.
- [ ] **Step 4: Run `npm run e2e:live` and the mocked suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `Test the stage 2 and 3 screens on the real local stack`.

## Requirement coverage

OV-1 to OV-6 (Task 2). AP-1 to AP-5, FR-10 (Task 3). AL-1 to AL-4, FR-8, WK-3 (Task 3). AL-5, AL-6 (Task 4). PG-1 to PG-4, WK-4, WK-10 (Task 5). HI-1, HI-3 (Task 6). FR-5, FR-6 (Tasks 1, 3). NF-1, NF-2, NF-4, NF-5, LM-3, RS-6, SI-1, TM-1, RU-1, RP-1 (Task 7).

## Texts to approve

None found: every text of these screens is in the mock.

## Not in this plan

- **Check fixed, Checking…, Fix verified, Issue still found, Couldn’t check, "N verified fixed", and the green To do:** ICE-20.
- **The migration queue, the forms, the delete confirmation and the ⋯ menu's actions:** `2026-12-02-icecream-frontend-actions.md`. This plan only links to their addresses.
- **The server's read speed:** the backend weekly plan, Task 8.
