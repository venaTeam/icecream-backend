# Icecream frontend: Teams, Rules and the rule page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build ICE-11: the Teams page and the team window, the Rules screen, and the rule page, on the frame of `2026-12-02-icecream-frontend-frame.md`.

**Architecture:**
- Pages read the backend through the typed `api` client (frame Task 2) and one small hook, `useGet`. There is no data library.
- Every state, count and section comes from the backend; the browser only draws it (RS-6).
- Where a page was opened from travels in `location.state.from`, so Back returns there with its label (RP-1).
- The team window is opened through a context, so Rules ("Add this folder to the team", "Add folders") and the Overview open the same dialog.
- The rule actions (Migrate, Edit, Delete, ⋯) come in `2026-12-02-icecream-frontend-actions.md`. **Check fixed** is ICE-20 and is absent here.

**Tech Stack:** React 18, TypeScript, Vite, React Router 6, openapi-fetch, Vitest with jsdom, Testing Library, Playwright with `page.route` mocks and `@axe-core/playwright`.

**Spec:** alerts-bi-design branch `backup/icecream-spec`:
- `docs/icecream-spec.md`: TM-1 to TM-3, RU-1 to RU-4, RU-7, RP-1 to RP-4, LM-2, LM-3, WK-3, WK-10, FR-6, FR-7, NF-4, NF-5.
- `docs/icecream-jira-tasks.md`: ICE-11.
- The mock: `index.html:450-479` (team window), `app.js`:
  - `teamsView` `:652`, `rulesPage` `:880`, `ruleMeta` `:873`, `rulePage` `:910`, `elsewhere` `:790`, `fixList` `:126`;
  - the team window logic `:1420-1470`, `STATE` `:32-43`, `V2CAT` `:47-52`.
- Amended by `docs/superpowers/specs/2026-12-02-icecream-plan-changes.md`.

**Depends on:**
- Frame plan: all six tasks.
- Backend plan `2026-12-02-icecream-backend-rules-teams.md`: Task 1 (the models; copy `contract/openapi.json` with `npm run contract:pull && npm run gen:api` before Task 1 here). Tasks 6 to 8 are needed only for the local check at the end of each task; tests mock the API.

## Global Constraints

- Repository `icecream-frontend`, local branch `main`. **Push nothing to any origin** until Yarin approves after the MVP (through ICE-18) is proven working.
- **Every screen text is the spec's or the mock's; the mock wins where they differ.** Copy texts character for character, curly quotes included. Texts neither gives are under "Texts to approve" and used only after approval.
- Approved texts: "The username or password is not valid."; "Grafana can't be reached. Try again.".
- No `dangerouslySetInnerHTML`; React renders every value as text (NF-5). Colour is never the only signal (RS-5).
- Works at 390 px with no sideways page scroll; only tables scroll (NF-4). Keyboard for everything, visible focus, reduced motion.
- No page computes a state or a count; it shows the backend's.
- **Addresses** (a change to the frame plan's routes, because the rule and alert pages need the team for RS-6 and the team header for FR-2):
  - `/teams/:teamId/rules/:uid` replaces `/rules/:uid`;
  - `/teams/:teamId/alerts/:alertId` replaces `/alerts/:alertId`;
  - `/teams/:teamId/edit/:uid` replaces `/edit/:uid`.

  Team ids are `encodeURIComponent`-ed.
- UI/UX improvements beyond the mock are suggestions for Yarin, not applied.
- Commands: `npm run typecheck`, `npm test`, `npm run e2e`, `npm run build`, `npm run check:addresses`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` only.

## Review Focus

1. **Pasting several operators, with case variants and a repeat.** `"Kafka-A, kafka-a\nKafka-A"` adds two chips, `Kafka-A` and `kafka-a`, and keeps their case (TM-3; the mock skips exact repeats). Task 2: `paste adds all, keeps case, skips exact repeat`.
2. **A save refused with 409 while the window is open.** What was typed stays, and the message shows (TM-2). Task 2: `409 keeps typed values`.
3. **Back from a rule page opened from Rules with a state filter.** It returns to `/teams/:id/rules?state=review_first` at the same scroll position, not to "All rules" (RP-1, FR-6). Task 5: Playwright `rule page back keeps filter`.
4. **Grafana down: the backend answers `stale: true`.** The page says from when the list is, still shows Migrated where it was, and the rule page still opens (LM-3). Task 3: `stale list says from when`.
5. **A rule title, folder URL or label value holding HTML or a Grafana template.** It shows as literal text on Rules and on the rule page (NF-5). Task 4: `values render as text`.

---

### Task 1: The Teams page

**Files:**
- Create:
  - `src/api/useGet.ts`
  - `src/format.ts`, `src/format.test.ts`
  - `src/pages/Teams.tsx`, `src/pages/Teams.test.tsx`
  - `src/components/common/Toast.tsx`, `src/components/common/Toast.test.tsx`
- Modify: `src/routes.tsx` (`/teams` renders `Teams`; move the rule, alert and edit routes under `/teams/:teamId/`, still `NotBuilt` where unbuilt), `src/frame/AppShell.tsx` (renders `Toast` once)

**Interfaces:**
- Produces:
  - `useGet<Path>(path, params) -> { data?, error?: ApiError, loading: boolean, reload(): void }` over `api.GET`. It refetches when `params` change by value.
  - In `format.ts`:
    - `day(iso: string) -> string`, as "12 Nov 2026" (UTC, mock `day`);
    - `stamp(iso) -> string`, as "12 Nov 2026, 14:05" in local time (mock `stamp`);
    - `plural(n, word, words?)`;
    - `weekLabel(windowStart, windowEnd) -> string`, as "Nov 16 to 22" or "Oct 26 to Nov 1" (the end is `windowEnd` minus one day).
  - `useToast() -> (message: string) => void`. One `role="status"` element shows for `min(7000, max(2800, length × 55))` ms (mock `toast`).
  - **Teams page** (`app.js:652`):
    - an `h1` "Teams";
    - a search input with placeholder and label "Search teams", which filters the backend's list (already alphabetical) by name, ignoring case;
    - a "New team" primary button;
    - each team a button with its name, which opens `/teams/:id/overview`, and an "Edit" button with `aria-label="Edit <name>"`;
    - no match: `No team matches “<q>”.` and a "Create it" link that opens the team window with that name.

- [ ] **Step 1: Write the failing tests.**
  - `format.test.ts`: `day("2026-11-12T09:00:00Z") === "12 Nov 2026"`; `weekLabel("2026-11-16T00:00:00Z", "2026-11-23T00:00:00Z") === "Nov 16 to 22"`; `weekLabel` across months gives "Oct 26 to Nov 1".
  - `Teams.test.tsx`:
    - six teams in the backend's order;
    - typing `pay` shows "Payments Core" only;
    - `PAY` gives the same;
    - `zzz` shows the no-match text, and "Create it" calls the window opener with `"zzz"`;
    - a team name opens its Overview address.
- [ ] **Step 2: Run them.** `npm test`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the Teams page`.

### Task 2: The team window

**Files:**
- Create in `src/components/teams/`:
  - `TeamWindow.tsx`, `TeamWindowContext.tsx`, `ChipInput.tsx`, `PolicyPicker.tsx`
  - their `.css`, from the mock's `#team-dialog`, `.chips-input`, `.op-chip`, `.ms-panel` and `.ms-opt` styles
  - `TeamWindow.test.tsx`, `ChipInput.test.tsx`, `PolicyPicker.test.tsx`
- Modify: `src/frame/AppShell.tsx` (wraps pages in `TeamWindowProvider`), `src/pages/Teams.tsx`

**Interfaces:**
- Produces:
  - `useTeamWindow().open({ name?: string, teamId?: string, addFolderUid?: string })`. With `addFolderUid` the window opens on that team with the URL `<GRAFANA_URL>/dashboards/f/<uid>/` already added. That URL comes from the `url` of the rule's `FolderRef`.
  - `ChipInput({ id, label, chips, onChange, placeholder, validate?: (part) => string | null, splitOn: RegExp })`:
    - Enter or a comma adds what was typed;
    - pasting text with a comma or a newline adds every part;
    - Backspace on an empty input removes the last chip;
    - blur adds what was typed;
    - each chip has a remove button labelled `Remove <value>`;
    - an exact repeat is not added again; a case variant is.
  - `PolicyPicker({ chosen, onChange })` (`index.html:464-470`, `app.js:1430-1437`):
    - a "Choose policies" button, "Add more" once one is chosen, `aria-expanded`, opening a panel with a "Filter policies" input;
    - one checkbox per policy from `GET /api/policies`, showing `Used by <names>`;
    - "No policy matches." when the filter leaves nothing;
    - Escape closes the panel before the dialog.
  - **`TeamWindow`** is a native `<dialog>` with the mock's text:
    - title "New team" or `Edit <name>`;
    - fields "Team name", "v1 operators" (placeholder "Type an operator and press Enter"), "v2 operators" and "Folders" (placeholder "Paste a Grafana folder URL and press Enter"), the last three marked "optional";
    - buttons "Cancel" and "Create team", or "Save team" when editing.
  - **On submit:**
    - an empty name shows "Enter a team name." under the name, with no request;
    - a folder part that is no folder URL shows the folder message under Folders, with no request;
    - then `POST /api/teams` or `PUT /api/teams/{team_id}` with the loaded `version`.
  - **The answer:**
    - 409 `name_taken` puts its `message` under the name;
    - 422 `fields` go under their fields;
    - 409 `version_changed` shows its `message` above the footer, keeps every typed value, and offers nothing else;
    - success closes the window, toasts `Created <name>.` or `Saved <name>.`, and refreshes the Teams list.
  - The folder check in the browser matches `parseFolder` of the mock (`/dashboards/f/<uid>` or `/folders/<uid>`).

- [ ] **Step 1: Write the failing tests.**
  - `ChipInput`:
    - `paste adds all, keeps case, skips exact repeat`;
    - Enter adds;
    - a comma adds;
    - Backspace removes the last chip;
    - the remove button removes its chip and returns focus to the input.
  - `PolicyPicker`: the filter narrows the list; `Used by Checkout Platform` shows; Escape closes the panel only.
  - `TeamWindow`:
    - the empty-name text with no `fetch`;
    - the bad-folder text with no `fetch`;
    - a second URL of the same folder adds no chip;
    - `409 keeps typed values`;
    - `name_taken` under the name;
    - PUT carries `version`;
    - `open({ teamId, addFolderUid: "shared-infra" })` shows that folder's chip;
    - the toast after a save.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the team window with operators, policies and folders`.

### Task 3: The Rules screen

**Files:**
- Create in `src/components/rules/`:
  - `StateFilter.tsx`, `FolderSection.tsx`, `RuleRowStrip.tsx`, `StaleNote.tsx`
  - their `.css` (`.rfilters`, `.lane-fix`, `.folder`, `.folder-h`, `.counts` from `index.html`)
  - their tests
- Create: `src/pages/Rules.tsx`, `src/pages/Rules.test.tsx`
- Modify: `src/components/common/texts.ts` (add `STATE_BAY`, `STATE_FIX` from `app.js:32-43`, and `CATEGORY_TEXT` from `:47-52`, verbatim), `src/routes.tsx`

**Interfaces:**
- Consumes: `GET /api/teams/{team_id}/rules?state=&week=` → `RulesPage`; `RuleStrip`, `Tag`, `Tooltip` (frame Task 3).
- Produces:
  - `/teams/:teamId/rules?state=<State|all>`. `state` lives in the address (FR-6).
  - **`StateFilter`** (`app.js:888`):
    - a group labelled "Show rules in a state";
    - "All rules" with its count, then one pressed-able button per state in `STATE_ORDER` with its `STATE_BAY` name and count;
    - a state with no rules has no button unless it is selected (RU-3).
  - **The selected state's fix line:** the state label and its `STATE_FIX` text.
  - **`FolderSection`:**
    - the section title is the folder URL as a link opening Grafana in a new tab (`rel="noopener noreferrer"`), or `Not in your folders <n>`;
    - under it `<b>n</b> v1 left`, `<b>n</b> migrated`, `<b>n</b> v2`.
  - **`RuleRowStrip`:** a `RuleStrip` row with:
    - the meta: the state label; the migrated date as `day()`, or `copy of <title>`, or `new` (`ruleMeta`);
    - outside sections add `in <folder title> · ` and an "Add this folder to the team" link that opens the team window (RU-2);
    - marks: one `Tag` per problem, then one tag per `elsewhere` entry reading `<n alert(s)> in <STATE_BAY>`, with tooltip `This rule also has <n alert(s)> in <STATE_BAY>, which need different work.` (AP-3);
    - the alerts count.
  - **Notes and empty states:**
    - `omitted_folders > 0` shows "Some details require Grafana folder access.";
    - `StaleNote` shows when `stale` is true (text to approve, below);
    - a team with no folders and no rules shows `h2` "No folders yet", "Add the team's Grafana folders and their rules are listed here." and an "Add folders" button (RU-7);
    - a filter that leaves nothing shows "Nothing left here.".
  - Clicking a rule title opens `/teams/:id/rules/:uid` with `state.from = { label: "All rules", href: <current address> }`.

- [ ] **Step 1: Write the failing tests** (fixtures from the mock's Checkout Platform, as `RulesPage` JSON in `src/test/fixtures/rules.ts`).
  - The sections in order, with **Not in your folders** first.
  - The counts line.
  - The filter hides zero states but keeps a selected zero state.
  - Selecting a state writes `?state=` and shows its fix line.
  - The migrated date reads "12 Nov 2026".
  - `copy of Payment error rate`.
  - The `1 alert in Review` tag has its tooltip on focus.
  - The empty team shows "No folders yet", and "Add folders" opens the window.
  - `stale list says from when`.
  - The access note.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Then, on the local stack with the backend running, open `/teams/<id>/rules`. Expected: tests PASS; the page lists the seeded folders.
- [ ] **Step 5: Commit.** `Add the Rules screen`.

### Task 4: The rule page

**Files:**
- Create: `src/pages/RulePage.tsx`, `src/pages/RulePage.test.tsx`, `src/frame/backTo.ts`, `src/frame/backTo.test.ts`
- Modify: `src/routes.tsx` (`/teams/:teamId/rules/:uid`; the router becomes `createBrowserRouter` with `<ScrollRestoration />` if the frame plan used `<BrowserRouter>`, so the place on the page is kept)

**Interfaces:**
- Consumes: `GET /api/rules/{uid}?team=&week=` → `RulePage`.
- Produces:
  - `type From = { label: string; href: string }`.
  - `linkState(label: string, href: string) -> { from: From }`.
  - `useFrom(fallback: From) -> From`.
  - **The page** (`rulePage` `:910`), under the team header (FR-2):
    - **Back:** a link `<from.label>`, falling back to "All rules" → `/teams/:id/rules`.
    - **Header:** a `hero` `RuleStrip` with the state label, the folder title, and an "Open in Grafana" link in a new tab.
    - **"This week":** a table with Alert, Lane, Cycles and Events. The Cycles and Events headers use `Help`. A v1 row shows its state label; a v2 row shows its `CATEGORY_TEXT`. `null` cycles show `–`. With no alerts: "This rule fired no alerts this week." (RP-2, WK-3).
    - **"What to fix":** one line per problem: its tag, the mock's first sentence, then the second in bold (`fixList`).
    - **"Migration"** (RP-3), the first that applies:
      - "Migrated on" and `day(migrated_at)`, then `V2 copy: <link>`;
      - `Created from <link> by migration.`;
      - "Written as a v2 rule." for v2 rules;
      - for v1 rules, the state label and its `STATE_FIX`.
    - **"Labels and annotations":** a `dl` of `labels`, shown only when there are any (RP-4).
  - **When the backend refuses:**
    - 404 `rule_deleted`: the Back link and a panel "This rule was deleted.";
    - 404 `not_found`: the error body's message;
    - 403: "Some details require Grafana folder access.".
  - Alert links open `/teams/:id/alerts/:alertId` with `linkState(<rule title>, <this address>)`.

- [ ] **Step 1: Write the failing tests.**
  - The three Migration forms.
  - v1 and v2 rows in "This week".
  - `–` for null cycles.
  - The no-alerts text.
  - The deleted-rule panel.
  - `values render as text`: a title `<img src=x onerror=alert(1)>` and a label value `{{ $labels.instance }}` appear literally, and no `img` element exists.
  - Back uses `state.from` when present, else "All rules".
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the rule page`.

### Task 5: Browser tests of the stage 2 screens

**Files:**
- Create: `e2e/teams.spec.ts`, `e2e/rules.spec.ts`
- Modify: `e2e/fixtures.ts` (the answers for `/api/teams*`, `/api/policies`, `/api/teams/*/rules`, `/api/rules/*`)

- [ ] **Step 1: Write the failing tests.**
  - **Teams, by keyboard only:**
    - Tab to "New team";
    - type a name, Enter two v1 operators, open the policy panel, tick one, paste a folder URL with Enter;
    - Enter on "Create team".
    - The POST body equals what was typed.
    - Then edit the team: rename it and save; the PUT carries `version`.
  - **Rules:**
    - open Rules, choose "Review", reload: the filter stays;
    - open a rule, press Back: `rule page back keeps filter`, at the same `scrollY`;
    - browser Back and Forward between Rules and the rule page.
  - **At 390 px:** no sideways page scroll on Teams, Rules and the rule page.
  - **axe** finds no serious violation on Teams, the open team window, Rules and the rule page.
- [ ] **Step 2: Run them.** `npm run e2e`. Expected: FAIL.
- [ ] **Step 3: Fix what fails.**
- [ ] **Step 4: Run all five commands.** Expected: PASS.
- [ ] **Step 5: Commit.** `Test Teams, Rules and the rule page in the browser`.

## Requirement coverage

TM-1 (Task 1). TM-2, TM-3 (Task 2). RU-1 to RU-4, RU-7, LM-2, LM-3 (Task 3). RP-1 to RP-4, WK-3, WK-10 (Task 4). FR-6, NF-4 (Task 5). NF-5 (Tasks 3, 4).

## Texts to approve

- The stale list (LM-3): "Grafana can't be reached. These are the rules as of <stamp>."
- The team save conflict (backend `version_changed`): "Someone else changed this team. Reload it to see their changes."

## Not in this plan

- **Migrate, Edit, Delete, the ⋯ menu and Migrate this folder** on Rules and the rule page: `2026-12-02-icecream-frontend-actions.md`.
- **Check fixed, Check fixed (N rules) and check results:** ICE-20, after the MVP.
- **The tab numbers in the team header:** the weekly plan adds `GET /api/teams/{team_id}/tabs`, and `2026-12-02-icecream-frontend-weekly.md` wires them.
- **The alert page** that the rule page links to: the weekly frontend plan.
