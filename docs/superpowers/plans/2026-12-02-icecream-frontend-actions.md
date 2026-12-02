# Icecream frontend: the forms, the migration queue and the rule actions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build ICE-18:
- the field form, and unfinished work kept in the page;
- the migration queue with Previous and Next;
- the Migrate rules picker with Load by URL, the folder page and the done page;
- New v2 rule, Edit v2 and Edit v1;
- the rule actions (Migrate, Edit, Delete, ⋯) on every screen;
- the refusal when the rule changed in Grafana.

This completes the MVP.

**Architecture:**
- **Unfinished work** is one React context, `WorkProvider`, inside `TeamLayout`. It holds the migration queue and the new-rule draft for the open team, in memory only, and drops them on the FR-4 events.
- **Forms** are built from one `StandardFieldsForm` that reuses the weekly plan's `FieldCard` and `fieldState`, and today's `sortFieldsForDisplay` and `validateFormValues`, moved into `src/standard/`.
- **The backend decides** everything that changes Grafana. The browser checks required fields and values first only to show them sooner, with the same rules (`contract/field-cases.json`).
- **Action addresses:**
  - `/teams/:teamId/migrate` (the picker);
  - `/teams/:teamId/migrate/rule/:uid` (one rule, or the walk of the picker or a folder);
  - `/teams/:teamId/migrate/queue?rules=<uid,…>` (a selection);
  - `/teams/:teamId/migrate/done`;
  - `/teams/:teamId/folders/:folderUid`;
  - `/teams/:teamId/new`;
  - `/teams/:teamId/edit/:uid`.

**Tech Stack:** React 18, TypeScript, Vite, React Router 6, openapi-fetch, Vitest with jsdom, Testing Library, Playwright with `page.route` mocks, `@axe-core/playwright`.

**Spec:** alerts-bi-design branch `backup/icecream-spec`:
- `docs/icecream-spec.md`: MG-1 to MG-9, NW-1, ED-1 to ED-4, ED-7, FR-2, FR-3, FR-4, FR-9, FR-10, GR-3 to GR-6, AL-3, AL-6, RU-2, RU-6.
- `docs/icecream-jira-tasks.md`: ICE-18.
- The mock `app.js`: `loadTarget` `:1232`, `createRule` `:1250`, `createCurrent` `:1265`, `editV1Form` `:1302`, `saveEdit` `:1325`, `startQueue`, `freshMig`, `backTarget` `:996`, the action pages and their texts; `index.html` for `.resume`, `.queue-nav`, `.lanes`, `.standard-form`.

**Depends on:**
- Frame plan, all tasks (`Confirm`, `RuleMenu`, `RuleStrip`, `TeamHeader`).
- Frontend teams-rules plan, all tasks.
- Frontend weekly plan: Tasks 3 to 5 (the screens that link here, `FieldCard`, `fieldState`).
- Backend actions plan: Task 2 (the models; run `npm run contract:pull && npm run gen:api` first). Tasks 3 to 8 are needed for the local checks.

## Global Constraints

- Repository `icecream-frontend`, local branch `main`. **Push nothing to any origin** until Yarin approves after the MVP (through ICE-18) is proven working.
- **Every screen text is the mock's,** or the spec's where the mock has none; others under "Texts to approve". The backend's error `message` is shown as given.
- **Nothing changes Grafana** until a button that says so is pressed. Opening, loading and leaving a form change nothing (GR-1). Delete always asks first (`Confirm`).
- **Migrate** is always the dark main button (`btn primary`), whatever the rule's state (FR-10). **Check fixed** is absent until ICE-20.
- The ⋯ menu has **Edit** and **Delete rule** only, appears where FR-9 says, and never on a form's own rule.
- No `dangerouslySetInnerHTML`; values with templates and HTML are text. Keyboard for everything; 390 px with no sideways page scroll.
- The old components `OperatorSelector` and `BacktestPreview` are deleted with their tests. `/legacy` keeps working until Yarin retires it.
- UI/UX improvements beyond the mock are suggestions for Yarin, not applied.
- Commands: `npm run typecheck`, `npm test`, `npm run e2e`, `npm run build`, `npm run check:addresses`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` only.

## Review Focus

1. **Moving Previous and Next through a queue of seven rules,** with values typed on rules 2 and 5, then creating rule 5. The typed values of rule 2 are still there, the next rule not created opens (possibly an earlier one), and the list becomes a select above 6 rules (MG-7). Task 3: `seven rules keep typed values and advance to next not created`.
2. **The backend refuses the create:** 409 title exists, 409 already migrated by someone else, or 409 changed. The form stays on the rule with everything typed and shows the message. On `changed`, **Load again** keeps the typed values beside the new ones (GR-3, GR-4, GR-6). Task 3: `refusals keep typed values`, `load again keeps typed`.
3. **Unfinished work across the FR-4 events.** Switching team, signing out, starting another migration and Cancel drop the queue. **Back to** keeps it. A queue and a new-rule draft can be unfinished together, and the header shows both Continue buttons. Task 2: one test per event.
4. **Delete from the ⋯ menu of a copy, on Rules.** The confirmation names the rule, its folder, its alerts that stay, and the original that loses Migrated. **Keep it** sends nothing; confirming returns to the same Rules address and filter (ED-4, ED-7). Task 8: `delete copy names reopened original`, `keep it sends nothing`.
5. **Create v2 rule and delete the original when the delete fails.** The answer has `original_deleted: false` and a warning: the done page lists the copy as created and shows "The v2 rule was created. The original was not deleted.", and the original stays in the list of rules left (GR-5, MG-8). Task 5: `done page shows partial outcome`.

---

### Task 1: The field form

**Files:**
- Create in `src/standard/`:
  - `StandardFieldsForm.tsx`, `StandardFieldsForm.test.tsx`
  - `PolicySelect.tsx`, `DestinationPicker.tsx`, and their tests
- Move: `src/utils/ruleHelpers.ts` → `src/standard/ruleHelpers.ts` (`sortFieldsForDisplay`, `validateFormValues`, `getInitialValues`; `buildRulePayload` stays for `/legacy`), with its test
- Delete: `src/components/OperatorSelector.tsx`, `src/components/BacktestPreview.tsx` and their tests

**Interfaces:**
- Consumes: `GET /api/standard` → `StandardField[]`; `GET /api/policies`; the weekly plan's `FieldCard` and `fieldState`.
- Produces:
  - **`StandardFieldsForm({ fields, values, carried, onChange, missing })`:**
    - `Send-Alert` and `Appchi-$operator` are hidden;
    - the order is site, required, with a default, the rest (`sortFieldsForDisplay`, MG-6);
    - each field is an editable `FieldCard` with its badge: "Carried over" for a name in `carried` whose value passes, `Default applied: <def>`, "Required", or "Needs input" with the reason;
    - `missing` fields are marked.
  - `missingRequired(fields, values) -> string[]`.
  - **`PolicySelect({ team, value, onChange })`:**
    - label "Notification policy";
    - optgroups "This team" (the team's v2 operators, in order) and "Other policies";
    - the first option "Choose a policy".
  - **`DestinationPicker({ team, originalFolder?, value, onChange })`** (MG-5):
    - label "Create the v2 rule in";
    - options "The same folder as the original" (only with `originalFolder`), the team's folders, and "Another folder";
    - "Another folder" shows a "Folder URL" input;
    - when the team has no folders, only the URL input, marked "optional, same folder if empty".

- [ ] **Step 1: Write the failing tests.**
  - Each badge.
  - The order.
  - The hidden fields.
  - `component` carried from `object`, and empty with "Needs input" without it.
  - Each destination.
  - The policy groups and the first option.
  - The missing list.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement;** move the helpers and update the imports of `/legacy`.
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the field form, the policy and the destination`.

### Task 2: Unfinished work

**Files:**
- Create: `src/work/WorkProvider.tsx`, `src/work/WorkProvider.test.tsx`, `src/work/ResumeBar.tsx`
- Modify: `src/frame/TeamLayout.tsx` (wraps in `WorkProvider`, keyed by team), `src/frame/TeamHeader.tsx` (the Continue buttons and `ResumeBar`), `src/frame/TopBar.tsx` (Sign out calls `drop()`)

**Interfaces:**
- Produces:
  - `type QueueItem = { uid: string; title: string; values: Record<string, string | null>; carried: string[]; status: "open" | "created"; result?: Migrated }`.
  - `type Queue = { items: QueueItem[]; i: number; from: From; policy?: string; destination?: string; origin: "picker" | "folder" | "selection" | "rule" | "url" }`.
  - `type Draft = { folder?: string; title?: string; policy?: string; values: Record<string, string | null> }`.
  - `useWork() -> { queue?, draft?, startQueue(items, from, origin), setQueue(fn), dropQueue(), setDraft(fn), dropDraft() }`.
  - **`ResumeBar`** (FR-3):
    - "Migrating N rules: X of N done."
    - "New v2 rule “title” is not created yet."
  - **Header buttons:** "Migrate rules" reads "Continue migrating" while a queue is unfinished; "New v2 rule" reads "Continue new v2 rule" while a draft is unfinished. Each returns to its page with everything typed.
  - **Drop events** (FR-4): the provider remounts on a team switch; sign out drops all; `startQueue` replaces a queue; the form's Cancel drops its own. **Back to** drops nothing.

- [ ] **Step 1: Write the failing tests.**
  - One test for each FR-4 event.
  - A queue and a draft together.
  - The two bar texts.
  - Continue returns to rule X with its values.
  - Playwright: leave for another tab, then Continue.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test && npm run e2e`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Keep unfinished work in the page`.

### Task 3: The migration form and its queue

**Files:**
- Create: `src/pages/MigrateRule.tsx`, `src/pages/MigrateRule.test.tsx`, `src/components/migrate/QueueNav.tsx`, `src/components/migrate/StateWarning.tsx`, and their tests
- Modify: `src/routes.tsx` (`/teams/:teamId/migrate/rule/:uid`, `/teams/:teamId/migrate/queue`)

**Interfaces:**
- Consumes: `GET /api/rules/{uid}/form?team=` → `RuleForm`; `POST /api/rules/{uid}/migrate`.
- Produces:
  - **`/migrate/queue?rules=`** builds a queue from the selection, each rule once (MG-4), and opens its first rule.
  - **`QueueNav`** (MG-7):
    - "Rule X of N";
    - the list of rules as buttons, or one "Go to rule" select above 6, with "(done)" on created rules;
    - "Previous" and "Next", sticky while the form scrolls; the first has no Previous and the last no Next;
    - "View entire folder" links to the rule's folder page.
  - **The form, top to bottom:**
    - the rule strip without a ⋯ menu;
    - `Same rule:` the alerts that brought the person here, and `Also from this rule:` the others (MG-4);
    - `StateWarning` for a rule not Ready to migrate: `<State label>. <problem tips> You can still migrate it now.` (MG-3);
    - `DestinationPicker`, `PolicySelect` and `StandardFieldsForm`;
    - "Cancel", "Create v2 rule and delete the original" and "Create v2 rule".
  - **Delete the original:** "Create v2 rule and delete the original" opens `Confirm`:
    - title `Migrate and delete “<title>”?`;
    - body "Icecream creates and records the v2 copy, then deletes the original during this operation.";
    - confirm "Create v2 and delete".
  - **Before sending:** missing fields show `Fill in the required fields: a, b.` and nothing is sent.
  - **When the create succeeds:**
    - toast `Migrated “<title>”.`;
    - the item becomes `created`;
    - the form moves to the next item not created, also an earlier one;
    - with none left, it goes to `/migrate/done`.
  - **A rule already created** shows "Migrated", its date and "Open the v2 rule", and cannot be created again.
  - **Refusals keep everything typed** and show the message: 400, 403, 409 `title_exists`, 409 `already_migrated`, 409 `unavailable`, 502, 503 (GR-3, GR-4, GR-5).
  - **On 409 `changed`** (GR-6), the message and a "Load again" button (text to approve). Load again refetches the form and puts the new Grafana values beside the typed ones: each changed field shows `Now in Grafana: <value>` under the input (text to approve). Typed values stay.
  - The policy chosen stays for the next rule of the queue (MG-5).

- [ ] **Step 1: Write the failing tests.**
  - One rule, three rules.
  - `seven rules keep typed values and advance to next not created`.
  - Previous and Next at the ends.
  - "(done)" in the select.
  - The warning for a Delete-lane rule, with Create still enabled.
  - `refusals keep typed values`.
  - `load again keeps typed`.
  - Already created by someone else (409 `already_migrated`).
  - The confirm.
  - The policy kept.
  - Playwright: create, Next, Previous, Back, Continue.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test && npm run e2e`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the migration form and its queue`.

### Task 4: Migrate rules, with Load by URL

**Files:**
- Create: `src/pages/MigratePicker.tsx`, `src/pages/MigratePicker.test.tsx`
- Modify: `src/routes.tsx` (`/teams/:teamId/migrate`)

**Interfaces:**
- Consumes: `GET /api/teams/{team_id}/rules?state=all` (every v1 rule not migrated or deleted); `POST /api/rules/resolve`.
- Produces (MG-1, MG-2):
  - **"v1 rules left":**
    - the rules in state order, each with a checkbox, its state, and **Migrate**;
    - `N of M selected`, with "Select all" and "Clear selection";
    - "Migrate N rules" (off with no selection), or "Migrate selected rules";
    - none left: "Every v1 rule in the team's folders is migrated.".
  - **Opening rules:** a title or **Migrate** opens `/migrate/rule/:uid` with a queue of the whole list (origin `picker`); "Migrate N rules" makes a queue of the ticked rules only.
  - **"Load by URL":** a "Rule or folder URL" input and "Load":
    - a v1 rule opens its form;
    - a v2 rule opens `/edit/:uid` with Back to Migrate rules (ED-1);
    - a folder opens its folder page;
    - each refusal shows the backend's message under the input.

- [ ] **Step 1: Write the failing tests.**
  - The list.
  - Select all, Clear selection.
  - The disabled button.
  - "Every v1 rule…".
  - A Delete-lane rule picked.
  - Each Load by URL answer: rule, v2, folder, empty, not Grafana, no access, deleted, already migrated.
  - Playwright: pick two, migrate; load one by URL.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test && npm run e2e`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add Migrate rules with Load by URL`.

### Task 5: The folder page and the done page

**Files:**
- Create: `src/pages/FolderPage.tsx`, `src/pages/MigrateDone.tsx`, and their tests
- Modify: `src/routes.tsx`, `src/components/rules/FolderSection.tsx` ("Migrate this folder" when `v1_left > 0`, RU-6)

**Interfaces:**
- Consumes: `GET /api/folders/{uid}/rules?team=` → `FolderRules`.
- **The folder page** (MG-9), under the header's `Back to <from.label>`:
  - the folder's title, "Open folder in Grafana", and "Migrate N v1 rules";
  - two lanes side by side, stacked under 1000 px;
  - **"Appchi v1"** (`N left, N migrated`):
    - each rule not migrated has its state, problems, alerts and **Migrate**; the migrated ones follow with their date and "V2 copy";
    - "No v1 rules in this folder." when there are none;
    - "Every v1 rule in this folder is migrated." when all are.
  - **"Appchi V2"** (`N rules`):
    - each rule has its problems and **Edit**;
    - rules created since the page opened come first, tagged "Created" (tooltip "Created in icecream.");
    - "No v2 rules in this folder yet." when there are none.
  - An empty folder: "This folder has no alert rules.".
  - A v1 rule opens the form with a queue of the folder's v1 rules not migrated (origin `folder`), and **Back to** returns to the folder. A v2 rule opens Edit with Previous and Next over the folder's v2 rules.
- **The done page** (MG-8):
  - "N rules migrated", or "N rules created", or "No rules migrated";
  - per rule: `In <folder url>`, "Original v1 rule deleted" or the warning, and "Open the v2 rule";
  - `Back to <from.label>`;
  - "Migrate more rules", or "Create another rule" after New v2 rule; neither when opened from a folder.

- [ ] **Step 1: Write the failing tests.**
  - Empty folder.
  - All migrated.
  - Both lanes.
  - Created first.
  - Back from the form to the folder.
  - `done page shows partial outcome`.
  - Done with each mix.
  - Playwright: folder, open a rule, Next, migrate it, back to the folder; edit two v2 rules in a row.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test && npm run e2e`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the folder page and the done page`.

### Task 6: New v2 rule

**Files:**
- Create: `src/pages/NewRule.tsx`, `src/pages/NewRule.test.tsx`

**Interfaces:**
- Consumes: `POST /api/rules`.
- Produces (NW-1):
  - "Folder": a select of the team's folders, plus "Another folder" with a "Folder URL" input;
  - "Rule title", with placeholder "Checkout 5xx ratio above 1%";
  - `PolicySelect`;
  - "Continue to the fields", which checks in the mock's order ("Paste the folder's URL from Grafana; it contains /dashboards/f/.", "Give the rule a title.", "Choose a notification policy.");
  - then `StandardFieldsForm` and "Create rule".
  - The draft lives in `useWork().draft` (FR-3). Success toasts `Created “<title>”.` and opens the done page with "Create another rule".

- [ ] **Step 1: Write the failing tests.**
  - The three messages in order.
  - The two steps.
  - Continue new v2 rule returns with everything typed.
  - Title taken (409) keeps the values.
  - Playwright: create a rule, then see **new** on Rules.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test && npm run e2e`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add New v2 rule`.

### Task 7: Edit v2 and Edit v1

**Files:**
- Create: `src/pages/EditRule.tsx`, `src/pages/EditRule.test.tsx`, `src/components/edit/EditV1Fields.tsx`, `src/components/edit/DeleteRuleConfirm.tsx`, and their tests
- Modify: `src/routes.tsx` (`/teams/:teamId/edit/:uid`)

**Interfaces:**
- Consumes: `GET /api/rules/{uid}/form`, `PUT /api/rules/{uid}`, `DELETE /api/rules/{uid}`.
- **Edit v2** (ED-2):
  - the rule strip without ⋯, `PolicySelect` and `StandardFieldsForm`;
  - "Delete rule" and "Save changes";
  - the title can't be changed; missing fields show `Fill in the required fields: …`;
  - opened from a folder, Previous and Next walk the folder's v2 rules, keep what was typed on each, and saving stays on the rule.
- **Edit v1** (ED-3, `editV1Form`):
  - the strip with the state and folder, and "Open in Grafana";
  - What to fix;
  - six inputs: message (required), Runbook_url, application, severity, node_name, environment;
  - "Delete rule" and "Save changes";
  - an empty message shows "The message can't be empty." without a request;
  - the backend's `would_be_v2` message is shown as given.
- **Saving:** toast `Saved “<title>”.`, plus ` Now: <state label>.` when `state` differs from `previous`; then return to `from` (ED-4). A 409 `changed` behaves as in Task 3.
- **`DeleteRuleConfirm`** (ED-7):
  - title `Delete “<title>”?`;
  - body `This deletes the rule from Grafana (<folder>). Its N alerts stay in the weekly report.`, plus ` “<original>” loses its migrated status.` for a copy;
  - confirm "Delete rule", cancel "Keep it";
  - confirming sends DELETE and returns to `from`.

- [ ] **Step 1: Write the failing tests.**
  - Edit v2: fields, missing, policy change, Previous and Next from a folder.
  - Edit v1: six fields, empty message, would be v2, no alerts.
  - Values with templates stay text.
  - Save returns to `from`, and the toast has its forms.
  - The delete texts.
  - Keep it.
  - Two people (`changed`).
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add Edit v2 rule and Edit v1 rule`.

### Task 8: The rule actions on every screen

**Files:**
- Create: `src/components/rules/RuleActions.tsx`, `src/components/rules/RuleActions.test.tsx`, `e2e/actions.spec.ts`
- Modify: the screens that show a rule: `Rules.tsx` (`RuleRowStrip`), `RulePage.tsx`, `ActionPlan.tsx` (`StartHere`, `LaneColumn`, `V2List`), `Alerts.tsx`, `AlertPage.tsx`, `MigratePicker.tsx`, `FolderPage.tsx`

**Interfaces:**
- Produces `RuleActions({ rule: RuleRow, where: "rules" | "rule_page" | "plan" | "alerts" | "alert_page" | "picker" | "folder", from: From })`. It renders:
  - **Migrate** (`btn primary`) for a v1 rule not migrated or deleted, everywhere (FR-10).
  - For a v2 rule:
    - the button its state gives on the Action plan and the rule page (`v2_delete`: "Delete rule"; `v2_better_message`: "Edit v2 rule", primary; else "Edit");
    - "Edit" on the alert page and the folder page (FR-10).
  - The ⋯ `RuleMenu` with "Edit" and "Delete rule" on strips, cards and Start here rows (FR-9). Not on Alerts rows, not on a form's own rule, and without an item the rule already shows as a button.
- Each action passes `from`, so Edit and Delete return to the same address and filter (ED-4).
- "Delete the rule" in Start here opens `DeleteRuleConfirm` (AP-1).

- [ ] **Step 1: Write the failing tests.**
  - For each `where` and each state, the buttons and the menu items, against a table copied from FR-9 and FR-10.
  - `delete copy names reopened original`.
  - `keep it sends nothing`.
  - Playwright `actions.spec.ts`:
    - migrate from Rules, the rule page, the Action plan, an alert, the Alerts selection (three alerts of two rules gives a queue of two), the picker and a folder;
    - edit from the ⋯ menu on Rules and return to the same filter;
    - delete from the rule page and return to where it was opened;
    - axe on every action page at 390 and 1280 px.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all five commands, then `npm run e2e:live` on the local stack** (migrate, create, edit, delete for real against Grafana 12). Expected: PASS. This is the MVP check to show Yarin.
- [ ] **Step 5: Commit.** `Put the rule actions on every screen`.

## Requirement coverage

MG-6 (Task 1). FR-3, FR-4 (Task 2). MG-3, MG-4, MG-5, MG-7, GR-3 to GR-6 (Task 3). MG-1, MG-2 (Task 4). MG-8, MG-9, RU-6 (Task 5). NW-1 (Task 6). ED-1 to ED-4, ED-7 (Task 7). FR-9, FR-10, AL-3, AL-6, RU-2 (Task 8, and the teams-rules plan's team window).

## Texts to approve

- The "Load again" button and its note (GR-6): "Load again", and under a changed field "Now in Grafana: <value>".

## Not in this plan

- **Check fixed** on any screen, **Fix verified**, **Issue still found** and **Couldn’t check** warnings in the form (MG-3's check part): ICE-20.
- **ED-5 and ED-6 save checks** ("Runbook added", staying open on a failed check): ICE-19 and ICE-20.
- **Retiring `/legacy` and the legacy backend routes:** after Yarin sees the MVP.
