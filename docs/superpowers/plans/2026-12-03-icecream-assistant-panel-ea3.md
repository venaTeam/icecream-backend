# EA-3: the Alert Standard assistant's panel inside Icecream — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the assistant's chat panel from the migration tool (migration-frontend `feat/alert-assistant`) into icecream-frontend as a lazy-loaded chunk behind one setting, off by default, that talks only to EA-2's `/api/assistant/*` as the signed-in person, in English or Hebrew (right to left inside the panel only), and whose migration card creates a v2 copy through Icecream's migrate action and refreshes Icecream's screens.

**Architecture:** All panel code lives in `src/assistant/`. Icecream's frame gets one mount point: one `lazy(() => import("../assistant/Assistant"))` in `src/frame/TopBar.tsx`, behind the build-time constant `__ASSISTANT__`; with it off, the branch is dead code, no chunk is built or requested and the frame is the mock's. The chunk renders its own entry button in the top bar and portals the panel to `document.body`, docked on the right; its own CSS makes room for it beside `#main`. The panel's pure parts (texts, bidi, chat state, storage, markdown, evidence lines) move with their tests; its views are rewritten on Icecream's tokens to match the mock below.

**Tech Stack:** React 18, TypeScript 5.6, Vite 5, React Router 7, Vitest + Testing Library, Playwright + `@axe-core/playwright` (all already in `package.json`; no new dependency).

**Spec:** `/Users/yarin/GitProjects/alerts-bi-namespace/worktrees/alerts-bi-design-assistant/docs/superpowers/specs/2026-12-02-icecream-assistant-design.md` (rows EA-3/EA-4, "Boundary", "Who the assistant acts as", "Language", "Anti-goals", and the 2026-12-03 change under "Priority").

**Mock (match it):** `/Users/yarin/GitProjects/alerts-bi-namespace/worktrees/alerts-bi-design-assistant/docs/mockups/icecream-assistant/index.html` — one file, open it in a browser and use its yellow state bar: 1 panel closed, 1b assistant off (the frame exactly as Icecream's mock), 2 the migration in the chat with the card, 2b the "+ Context" picker open, 3 after Create, 4 Hebrew, 4b Hebrew with the picker open. Its look is Icecream's `DESIGN.md` (`.../docs/mockups/icecream/DESIGN.md`).

**Backend it talks to:** EA-2 plan `docs/superpowers/plans/2026-12-03-icecream-assistant-backend-ea2.md` (Task 6 the card, Task 7 the routes) and its lane `worktrees/icecream-backend-assistant` (branch `lane/assistant`).

**Source (read-only, never modified):** `/Users/yarin/GitProjects/alerts-bi-namespace/migration-frontend` on `feat/alert-assistant`, read with `git show feat/alert-assistant:<path>`. Below, "the source X" means `src/components/assistant/X` there.

## Global Constraints

- Starts after ICE-18 is merged (Yarin, 2026-12-03). Work on a local branch `lane/assistant` from icecream-frontend `main` (with ICE-18) in its own worktree `worktrees/icecream-frontend-assistant`. Local commits only; no push to any origin; not merged into `main` until Yarin says so (no push until MVP).
- All assistant code, CSS and unit tests are in `src/assistant/`; its browser tests are `e2e/assistant-*.spec.ts` and `e2e-live/assistant.spec.ts`.
- The only reference to `src/assistant/` outside it is one `lazy(() => import("../assistant/Assistant"))` in `src/frame/TopBar.tsx`, under `__ASSISTANT__`. The assistant may import Icecream (`../api/http`, `../api/useApi`, `../frame/paths`, `../frame/RequireSession`, the tokens); Icecream never imports the assistant. A test enforces both.
- The setting: build-time `ASSISTANT_ENABLED`, `true` only for exactly `"true"`, read once in `vite.config.ts` into `define: { __ASSISTANT__: ... }`. Unset, no assistant chunk is built or requested, no `/api/assistant/*` call is made, and every screen is byte-for-byte the same DOM as `main`'s.
- On, the panel never probes the backend on page load: `GET /api/assistant/status` is called once, when the panel is first opened. A 404 from any `/api/assistant/*` means the backend has it off (EA-2: off = 404).
- The panel shows only what `/api/assistant/*` returns for the signed-in person; it reads no team data of its own. No conversation outlives a sign-out, a 401 or a team switch (Task 4).
- Every write goes through the card's Create, which calls `POST /api/assistant/migrations/{uid}` with `{team, values, policy, updated}` and nothing else; the backend calls Icecream's migrate with `created_via="assistant"`, `delete_original=False`. The panel has no delete, no folder choice and no Apply into Icecream's forms. After a create: `refreshAfterWrite()`.
- English and Hebrew, right to left, inside the panel only: the aside carries `lang` and `dir`; `<html>`, the top bar and `#main` stay `lang="en"`, left to right (NF-9). Codes (field keys, label values, UIDs, policies) are isolated left to right inside Hebrew.
- Look: Icecream's `DESIGN.md` tokens and parts (strip holders, `.btn`, `.badge`, hairlines, 4–8px corners, no shadows, no gradients, no emoji, inline SVG icons, Archivo). Match the mock.
- Responsive across desktop/laptop widths (1024–1920 px); no phone layout work (Yarin, 2026-12-03).
- The panel docks beside the page: nothing of the page is covered or cut off, no sideways page scroll. Checks at 1024 and 1280 px; axe at 1280 px. Assistant browser tests never run in the `phone` project.
- Accessibility: visible keyboard focus, `prefers-reduced-motion`, no serious or critical axe violation.
- Model answers are untrusted: rendered as text through the moved `markdown.tsx` (no raw HTML), links only to the Grafana origin from `/status`.
- Examples and test data use generic systems (Kafka-style: `kafka`, `broker`, `checkout-api`); no internal names. Never print or commit a key, token, password or session cookie.
- New person-facing texts are listed under "Texts to approve" and go to Yarin before merge; texts moved from the source keep their wording.
- Local stack rules for any live run: own free ports (never :3000, :5180, :5173), never stop or restart a shared container, only throwaway objects, the sample as it was afterwards.
- Out of scope: the security and accessibility review (EA-4, see "Hand-offs to EA-4"), saved conversations (EA-5), backend changes (EA-2), deploy manifests (the build arg is added to the OpenShift build in the release that turns the assistant on).

## Decisions

- **D1 The setting is a build arg, not a runtime fetch** (approved by Yarin, 2026-12-03). `ASSISTANT_ENABLED` at `vite build` (and a `Dockerfile` `ARG ASSISTANT_ENABLED=""`), compiled to the literal `__ASSISTANT__`, so Rollup drops the dynamic import and the chunk is not even in an off image. Why: no request of any kind when off (a runtime flag would need a config fetch or an nginx-injected value); same mechanism as `VITE_API_BASE_URL`. Cost: turning it on is a frontend rebuild, while the backend's switch is a runtime env. A frontend on with a backend off shows "The assistant is not enabled on this server." (the source text).
- **D2 The mount point is in the top bar.** `TopBar` renders `{Assistant && <Suspense fallback={null}><Assistant /></Suspense>}` first in `.who`, before "The V2 standard". The chunk draws the "Assistant" button there (only on a team's pages, `/teams/:teamId/*`; elsewhere it renders nothing but stays mounted) and portals the `<aside>` to `document.body`, so the panel is a top-level landmark (axe) and not inside the banner. Why the top bar: the entry sits with the frame's other global control; `AppShell` stays untouched.
- **D3 Docked, not overlaid.** The chunk's CSS: `--assistant-width: clamp(360px, 30vw, 460px)`; `body:has(#assistant-panel:not([hidden])) #main { margin-right: var(--assistant-width) }`; the aside is `position: fixed; right: 0; bottom: 0; top: var(--assistant-top)`, where `--assistant-top` is the top bar's bottom edge (clamped at 0), updated on scroll and resize. The top bar stays full width and uncovered. Icecream's CSS does not change.
- **D4 The page's open rule or folder is pre-added as a chip.** On `/teams/:t/rules/:uid`, `/teams/:t/migrate/rule/:uid` and `/teams/:t/edit/:uid` the tray starts with the rule's chip; on `/teams/:t/folders/:folderUid`, with the folder's; elsewhere on a team's pages it starts empty. The person can remove it (it comes back only when another page opens, the source `pruneRemoved`). Its title comes from one `GET /api/assistant/context-search?q=<uid>` when the page changes while the panel is open (the backend matches a uid exactly and answers only what the person may View); until then, or if nothing comes back, the chip shows the uid.
- **D4a Every message sends the same context shape: `{team, items?}`.** EA-2's `ChatContext` (lane/assistant `icecream/assistant/routes.py`) takes `items: [{kind: "rule" | "folder", url}]` (1 to `MAX_CONTEXT_ITEMS = 8`), exclusive with `rule_url`/`folder_url`, plus `team` (≤ 64 chars); a team page with no item sends `{team}` alone. So the panel always sends `context = {team: t, items: requestItems(tray)}` (the source function: rules and folders, in tray order, each once, at most 8), with `items` left out when the tray is empty, and never `rule_url`/`folder_url`. The page's chip is first, so the backend binds the cards to it (it takes the first item as the open rule). URLs are built from `/status`'s `grafana_url` (the source `ruleLink`/`folderLink`).
- **D10 The context tray and "+ Context" picker move from the source** (Yarin, 2026-12-03). The tray in the composer, the picker (search through `GET /api/assistant/context-search?q=`, debounced 250 ms, an older query's answer never shown for a newer one; a pasted Grafana rule or folder link on the configured Grafana, the source `parseGrafanaLink`), up to 8 items with the source's "not sent past 8" marking, the chips on sent messages ("Sent with"), `<bdi>` names and logical properties. "From this page" lists the page's own chip when it was removed. The search answers only what the backend returns for the signed-in person; nothing of it is kept: the tray and any result are in memory, dropped on team switch (the tray is keyed by team) and on sign-out (unmount). Not moved with it: the operator chip (see D11), the rule chip's "N missing / compliant" status (the source read it from the migration form's check; Icecream's form is not the panel's to read), `answerRuleUid` (only Apply used it), the folder's rule list as "From this page" options (it came from the migration tool's folder read).
- **D11 No operator chip.** The source showed the migration form's chosen notification policy as a chip that was never sent. In Icecream the policy lives in Icecream's own migration form (`WorkProvider`), which the panel must not read (D7, Icecream does not bend), and the card already shows the policy it will use (`card.policy`). A chip that is never sent and could disagree with the card would only mislead, so it is dropped.
- **D5 The conversation is per person and team, in the tab.** `sessionStorage["icecream.assistant.conversation.v1"] = {login, teamId, messages}`, as the source kept it (a reload keeps it, closing the tab drops it). It is restored only when `login` is `useSession().login` and `teamId` is the open team. It is removed: when the panel unmounts (it lives in the top bar inside `RequireSession`, so it unmounts only when the session is left: Sign out, or a 401 sending the person to sign-in), on the panel's own 401, and replaced by an empty one when another team opens (also an answer that comes after the switch is dropped). Why: a card carries its team, so it must never be created from another team's page; and as the source said, the next person on this browser may be another vendor. The interface language is a preference, not data: `localStorage["icecream.assistant.lang"]`, kept across sign-outs, defaulting to Hebrew for a Hebrew browser (the source `initialLang`).
- **D6 One click on the card is the confirmation** (approved by Yarin, 2026-12-03). The card shows every value that will be written, the policy, the folder and "the original v1 rule is kept"; **Create v2 rule** sends, **Not now** folds the card to one line with **Show the card** (no request). The source's extra Confirm step is dropped (the mock's Create / Not now).
- **D7 What is not moved** (approved by Yarin, 2026-12-03): the stand-alone `/assistant` page and its HTML entry, the token sign-in (`AssistantSignIn`), Apply and Apply all into a form (Icecream's forms do not bend; suggestions keep Copy), `POST /api/assistant/events` (only Apply sent it), the condition and dry-run blocks (`DryRun.tsx`: EA-2's card has no condition or dry run), the operator chip (D11), the folder-overview reading, `panelView.ts`, `createButtons.ts`, `FieldRenderer`/`StandardForm` changes, nginx changes.
- **D8 A plain `fetch` client.** The assistant's routes are outside the contract (`include_in_schema=False`), so `src/assistant/api.ts` uses `fetch` with `credentials: "include"` on `import.meta.env.VITE_API_BASE_URL ?? ""`, reports a 401 through Icecream's `reportUnauthorized(method, path)`, and reads a card error with Icecream's `failure(response, body)` so the backend's own message and code are shown.
- **D9 "Carried over" or "Changed" on each card value.** Evidence `source === "v1_label"`: **Carried over** (Icecream's badge text); any other evidence: **Changed**; no evidence: no badge. The evidence line under the value is the source `evidenceLine`.
- **D12 The live check adds one week row for its throwaway team** (approved by Yarin, 2026-12-03): Task 8's `live_db.py week`, refused for any team not named `T7 live ...` and any non-local SQL host, removed with the team.

## Review Focus

- **Icecream's screens beside the open panel at 1024 px.** Their breakpoints are on the window's width, so with the panel open a screen lays out for 1024 px in about 640 px. Expected: no sideways page scroll, every button of `#main` fully visible, nothing under the panel. Test in Task 7 (`beside the page at 1024 px nothing is cut off`, on Overview, Action plan, Alerts, Rules, the rule page, the migration form, History). If a screen fails, stop and report to Yarin; Icecream's CSS is not changed for the panel.
- **An answer that arrives after the team changed** (a chat turn or a context search still running when the person switches team, or a search answer for an older query). Expected: dropped; the new team's panel, tray and picker are empty and stay so; a hidden folder never appears because the picker lists only the newest answer. Test in Task 4 (`a reply after a team switch is dropped`) and Task 5 (`a search answer after a team switch is dropped`, `a hidden folder never appears`).
- **Create clicked twice, or a card for a rule already migrated from another tab.** Expected: one POST; the second answer is the backend's 409 `already_migrated` message on the card, with no Retry. Test in Task 6 (`a second click sends nothing`, `already migrated shows the backend's words and no retry`).
- **The session ends while a turn runs** (401 on `/api/assistant/chat`, or another tab signed out). Expected: the person is sent once to sign-in and no `icecream.assistant.conversation` key is left in `sessionStorage`. Test in Task 4 (`a 401 clears the conversation`) and Task 7 (`sign out leaves no conversation`).
- **Model text built from alert text** (an annotation carrying `<img onerror>` or `[click](javascript:...)` that the model repeats). Expected: shown as text; a link off the Grafana origin is plain text. Test in Task 2 (`markup in an answer is text`, `a link off the Grafana origin is not a link`).

---

### Task 1: The setting, the mount point and the boundary

**Files:**
- Modify: `vite.config.ts` (`define: { __ASSISTANT__: JSON.stringify(process.env.ASSISTANT_ENABLED === "true") }`), `src/vite-env.d.ts` (`declare const __ASSISTANT__: boolean;`), `src/frame/TopBar.tsx` (the mount point, D2), `Dockerfile` (`ARG ASSISTANT_ENABLED=""` + `ENV ASSISTANT_ENABLED=${ASSISTANT_ENABLED}` in the build stage), `package.json` (`"build:assistant": "tsc -b && ASSISTANT_ENABLED=true vite build --outDir dist-assistant"`), `.gitignore` (`dist-assistant/`), `playwright.config.ts`, `README.md` (one section: the setting, off by default, how to build it on, and that the backend needs `ASSISTANT_ENABLED=true` too)
- Create: `src/assistant/Assistant.tsx` (the chunk's default export: for now the entry button and an empty labelled aside; Task 4 fills it), `src/assistant/boundary.test.ts`, `e2e/assistant-off.spec.ts`, `e2e/assistant-on.spec.ts`

**Interfaces:**
- Produces: `export default function Assistant(): JSX.Element | null` in `src/assistant/Assistant.tsx`; the aside's id `assistant-panel`; the entry button's accessible name `Assistant` with `aria-expanded` and `aria-controls="assistant-panel"`.
- `playwright.config.ts`: a third `webServer` `npm run build:assistant && npx vite preview --outDir dist-assistant --port 4175 --strictPort`; a project `assistant` (`testMatch: /assistant-on\.spec\.ts/`, baseURL `http://localhost:4175`, viewport 1280×800); `desktop` gets `testIgnore: /assistant-on/`; `phone` gets `testIgnore: /assistant-/`.

- [ ] **Step 1: Write the failing tests**

```ts
// src/assistant/boundary.test.ts — reads every src file outside src/assistant/ as text
test("only the top bar loads the assistant, and only lazily", () => {
  const refs = filesOutside("src/assistant").filter((f) => /["'`](\.\.?\/)+assistant\//.test(read(f)));
  expect(refs).toEqual(["src/frame/TopBar.tsx"]);
  const bar = read("src/frame/TopBar.tsx");
  expect(bar.match(/import\(["']\.\.\/assistant\/Assistant["']\)/g)).toHaveLength(1);
  expect(bar).not.toMatch(/^import .*assistant\//m);
  expect(bar).toMatch(/__ASSISTANT__\s*\?\s*lazy\(/);
});
```
```ts
// e2e/assistant-off.spec.ts (desktop project; the default build, setting off)
test("with the setting off no assistant chunk or call, and the top bar is the mock's", async ({ page }) => {
  const { calls } = await mockApi(page, { extra: /* the rule-page and tab fixtures the other specs use */ });
  const urls: string[] = [];
  page.on("request", (r) => urls.push(r.url()));
  for (const at of ["overview", "plan", "alerts", "rules", "history", "rules/settlement"]) await page.goto(`/teams/checkout/${at}`);
  expect(urls.filter((u) => /\/api\/assistant|assets\/Assistant/.test(u))).toEqual([]);
  expect(calls.filter((c) => c.includes("/api/assistant"))).toEqual([]);
  await expect(page.locator(".who").getByRole("button")).toHaveText(["The V2 standard", "Sign out"]);
});

test("the off build holds no assistant code", () => {
  const assets = readdirSync("dist/assets").map((f) => readFileSync(join("dist/assets", f), "utf8"));
  expect(assets.some((t) => t.includes("Alert Standard assistant") || t.includes("/api/assistant"))).toBe(false);
});
```
```ts
// e2e/assistant-on.spec.ts (project "assistant", the dist-assistant build)
test("the entry opens the panel and asks the status once, on first open", async ({ page }) => {
  const { calls } = await mockApi(page, { extra: { "GET /api/assistant/status": STATUS } });
  await page.goto("/teams/checkout/rules");
  const entry = page.getByRole("button", { name: "Assistant" });
  await expect(entry).toHaveAttribute("aria-expanded", "false");
  expect(calls.filter((c) => c.includes("/api/assistant"))).toEqual([]);
  await entry.click();
  await expect(page.getByRole("complementary", { name: "Alert Standard assistant" })).toBeVisible();
  await entry.click();
  await entry.click();
  expect(calls.filter((c) => c === "GET /api/assistant/status")).toHaveLength(1);
});

test("no entry outside a team", async ({ page }) => {
  await mockApi(page);
  await page.goto("/teams");
  await expect(page.getByRole("button", { name: "Assistant" })).toHaveCount(0);
});
```
`STATUS = { enabled: true, grafana_url: "https://grafana.example.com", dry_run: false }`, kept in `e2e/fixtures.ts` with the other assistant fixtures of Tasks 4–7. `settlement` below stands for the uid of the `SETTLEMENT` rule-page fixture (`src/test/fixtures/rulePage.ts`, a v1 rule in Review first with a generic message); use its real uid.

- [ ] **Step 2: Run to verify they fail**

Run: `npx vitest run src/assistant/boundary.test.ts && npm run e2e -- e2e/assistant-off.spec.ts e2e/assistant-on.spec.ts`
Expected: FAIL (no mount point, no `build:assistant`).

- [ ] **Step 3: Implement the setting, the mount point and the stub chunk**

In `TopBar.tsx`, at module level: `const Assistant = __ASSISTANT__ ? lazy(() => import("../assistant/Assistant")) : null;` and, first in `.who`, `{Assistant && <Suspense fallback={null}><Assistant /></Suspense>}`. Nothing else in Icecream changes.

- [ ] **Step 4: Run to verify they pass, then everything**

Run: `npm run typecheck && npm test && npm run e2e`
Expected: PASS; the off build's existing suites unchanged (same counts as `main` plus the new cases).

- [ ] **Step 5: Commit**

```bash
git add vite.config.ts src/vite-env.d.ts src/frame/TopBar.tsx src/assistant Dockerfile package.json .gitignore playwright.config.ts README.md e2e/assistant-off.spec.ts e2e/assistant-on.spec.ts e2e/fixtures.ts
git commit -m "Add the assistant's mount point in the top bar, off unless ASSISTANT_ENABLED=true at build"
```

---

### Task 2: Move the pure parts: texts, bidi, chat state, markdown, evidence lines

**Files:**
- Create (moved from the source, then changed as below): `src/assistant/i18n.ts`, `bidi.ts`, `chatState.ts`, `markdown.tsx`, `evidenceLine.ts`, `clipboard.ts`, `icons.tsx` (only the icons Tasks 4–6 use), `types.ts` (the assistant types, from the source `src/types.ts` "Alert Standard assistant" block)
- Test (ported from the source tests of the same names): `src/assistant/i18n.test.ts`, `bidi.test.ts`, `chatState.test.ts`, `markdown.test.tsx`, `evidenceLine.test.ts`

**Interfaces:**
- Produces in `types.ts`: `Step {tool, label, ok}`, `Suggestion` (the source's), `EvidenceRef` (the source's), `Checklist` / `ChecklistItem` (the source's), `ChatMessage {role: "user" | "assistant"; content: string}`, and EA-2 Task 6's card:
  `Card = { rule_uid: string; rule_title: string; folder_uid: string; rule_url: string; team: string; policy: string; values: Record<string, string>; updated: string; labels: Record<string, string>; annotations: Record<string, string>; summary: string; evidence?: Record<string, EvidenceRef> }`;
  `Reply = { reply: string; suggestions: Suggestion[]; migrations: Card[]; checklists: Checklist[]; steps: Step[] }`;
  `Created = { copyUid: string; copyTitle: string; copyUrl: string; folderTitle: string; warning: string | null }` (from Icecream's `Migrated`).
- `i18n.ts`: `UiLang`, `t(lang, key, vars)`, `dirFor`, `initialLang(store, browserLang)`, `stepLabel(lang, step)`, `UiLangContext`, `useT`, `fillNodes`, `LANG_STORAGE_KEY = "icecream.assistant.lang"`. Drop the keys of D7's dropped parts (sign-in, token, apply, condition, dry run, verdicts, timeline, form starters' "apply" hint, and of D11: `contextOperatorTitle`, `chipMissing1`, `chipMissingN`, `chipCompliant`; the context and picker keys stay for Task 5) and add the keys under "Texts to approve" in both languages; `HE_STEP_LABELS` gains `gather_evidence`.
- `chatState.ts`: the source reducer and limits (`MAX_API_MESSAGES = 40`, `MAX_API_CHARS = 32000`, `toApiMessages`, `restoredChatState`, `RESTORED_MESSAGE`), with `DisplayMessage.migrationResults: Record<string, Created>`, the `migrated` action carrying `created: Created`, and a new `teamId` on `send` and `reply` (a reply whose `teamId` is not the state's is ignored). `ChatState` gains `teamId: string`; `initialChatState(teamId)`.
- `markdown.tsx`: the source renderer; `allowedHref(href, grafanaUrl)` unchanged (Grafana origin only).
- `evidenceLine.ts`: the source function; `badgeFor(e?: EvidenceRef): "carried" | "changed" | null` (D9).

- [ ] **Step 1: Port the source tests, then add**

```ts
test("markup in an answer is text", () => {  // Review Focus
  render(<Markdown text={'<img src=x onerror="alert(1)"> **bold**'} grafanaUrl={G} />);
  expect(document.querySelector("img")).toBeNull();
  expect(screen.getByText(/<img src=x/)).toBeInTheDocument();
});
test("a link off the Grafana origin is not a link", () => {  // Review Focus
  render(<Markdown text={"[a](javascript:alert(1)) [b](https://evil.example/x) [c](https://grafana.example.com/alerting/grafana/r1/view)"} grafanaUrl={G} />);
  expect(screen.getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["https://grafana.example.com/alerting/grafana/r1/view"]);
});
test("a reply for another team is ignored", () => {  // Review Focus (state level)
  const sent = chatReducer(initialChatState("checkout"), { type: "send", text: "hi", teamId: "checkout" });
  expect(chatReducer(sent, { type: "reply", reply: REPLY, teamId: "data" })).toBe(sent);
});
test("every key has English and Hebrew, and Hebrew prefixes stay on their word", () => {
  for (const key of Object.keys(STRINGS.en)) expect(STRINGS.he[key as StringKey]).toBeTruthy();
  expect(t("he", "openV2")).toContain("ה-⁠v2");
});
test("a value is carried over only when it is the v1 rule's own label", () => {
  expect([badgeFor({ source: "v1_label" }), badgeFor({ source: "draft" }), badgeFor(undefined)]).toEqual(["carried", "changed", null]);
});
test("the Hebrew step label of gather_evidence", () => {
  expect(stepLabel("he", { tool: "gather_evidence", label: "Read the rule's evidence", ok: true })).toBe("קריאת הראיות של הכלל");
});
```
Drop the source cases about the dropped parts (D7) and about `condition`/`dry_run` cleaning.

- [ ] **Step 2: Run to verify the new cases fail**

Run: `npx vitest run src/assistant`
Expected: FAIL on the new cases (ported ones fail until the files are moved).

- [ ] **Step 3: Move the files and make the changes above**

Rename imports from `../../types` / `../../api/client` to `./types` / `./api`; keep the source's validation and error handling.

- [ ] **Step 4: Run to verify they pass**

Run: `npx vitest run src/assistant && npm run typecheck`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/assistant
git commit -m "Move the assistant's texts, bidi, chat state, markdown and evidence lines into icecream"
```

---

### Task 3: The client for `/api/assistant/*`

**Files:**
- Create: `src/assistant/api.ts`
- Test: `src/assistant/api.test.ts` (ported from the source `src/api/assistant.test.ts`, changed as below)

**Interfaces:**
- Consumes: `reportUnauthorized` (`src/api/http.ts`), `failure`, `type Failure` (`src/api/useApi.ts`), Task 2's types.
- Produces:
  - `type AssistantErrorKind = "unauthorized" | "disabled" | "busy" | "timeout" | "invalid" | "failed"`; `class AssistantError extends Error { kind }` (the source's mapping: 401 unauthorized, 404 disabled, 429 busy, 504 timeout, the limits 400 invalid, anything else and no answer failed).
  - `status(): Promise<{ grafanaUrl: string; dryRun: boolean }>`
  - `chat(messages: ChatMessage[], context: { team: string; items?: ContextItem[] }): Promise<Reply>` (the source's reply checks; unknown keys ignored); `ContextItem = { kind: "rule" | "folder"; url: string }` (D4a)
  - `contextSearch(q: string, signal: AbortSignal): Promise<ContextSearchResult>`: `GET /api/assistant/context-search?q=${encodeURIComponent(q)}`; `ContextSearchResult = { rules: { uid: string; title: string; folder_uid: string; folder_title: string; url: string; v2: boolean }[]; folders: { uid: string; title: string; url: string }[] }` (EA-2's answer; the source's checks drop a malformed entry, never the whole answer)
  - `createFromCard(card: Card): Promise<{ created: Created } | { error: Failure }>`: `POST /api/assistant/migrations/${encodeURIComponent(card.rule_uid)}` with exactly `{team: card.team, values: card.values, policy: card.policy, updated: card.updated}`; maps Icecream's `Migrated` (`copy.uid`, `copy.title`, `copy_url`, `folder.title`, `warning`) to `Created`.
  - Every call: `credentials: "include"`, `Content-Type: application/json` on POST, and on 401 `reportUnauthorized(method, path)` before it throws or returns.

- [ ] **Step 1: Write the failing tests**

```ts
test("the card sends only what migrate takes", async () => {
  await createFromCard(CARD);
  const [url, init] = fetchMock.mock.calls[0];
  expect(String(url)).toBe("http://localhost/api/assistant/migrations/r-kafka");
  expect(JSON.parse(init.body)).toEqual({ team: "checkout", values: CARD.values, policy: "checkout-oncall", updated: "2026-11-30T08:00:00Z" });
});
test("a refused card keeps the backend's words and code", async () => {
  respond(409, { error: "already_migrated", message: "This rule was migrated already." });
  expect(await createFromCard(CARD)).toEqual({ error: { status: 409, code: "already_migrated", message: "This rule was migrated already.", fields: undefined } });
});
test("off on the backend is 'disabled'", async () => {
  respond(404, { detail: "Not Found" });
  await expect(status()).rejects.toMatchObject({ kind: "disabled" });
});
test("a 401 is reported to icecream once", async () => {
  respond(401, {});
  await expect(chat([USER], CONTEXT)).rejects.toMatchObject({ kind: "unauthorized" });
  expect(reportUnauthorizedSpy).toHaveBeenCalledWith("POST", "/api/assistant/chat");
});
test("context search asks for exactly what was typed", async () => {
  respond(200, { rules: [], folders: [{ uid: "kafka-consumers", title: "Kafka / Consumers", url: `${G}/dashboards/f/kafka-consumers/` }] });
  const found = await contextSearch("kafka & co", new AbortController().signal);
  expect(String(fetchMock.mock.calls[0][0])).toBe("http://localhost/api/assistant/context-search?q=kafka%20%26%20co");
  expect(found.folders.map((f) => f.uid)).toEqual(["kafka-consumers"]);
});
test("created maps icecream's Migrated", async () => {
  respond(200, MIGRATED);
  expect(await createFromCard(CARD)).toEqual({ created: { copyUid: "r-kafka-v2", copyTitle: "Kafka broker consumer lag", copyUrl: MIGRATED.copy_url, folderTitle: "Kafka / Brokers", warning: null } });
});
```

- [ ] **Step 2: Run to verify they fail** — `npx vitest run src/assistant/api.test.ts` → FAIL.
- [ ] **Step 3: Implement `api.ts`.**
- [ ] **Step 4: Run to verify they pass** — `npx vitest run src/assistant && npm run typecheck` → PASS.
- [ ] **Step 5: Commit**

```bash
git add src/assistant/api.ts src/assistant/api.test.ts
git commit -m "Talk to the assistant's routes as the signed-in person, with icecream's 401 handling"
```

---

### Task 4: The panel: entry, dock, chat, language and the conversation's life

**Files:**
- Modify: `src/assistant/Assistant.tsx`
- Create: `src/assistant/Panel.tsx` (header, log, composer with a slot for Task 5's tray), `src/assistant/Messages.tsx` (user and answer messages, steps, copy answer, error and retry; from the source `AssistantChat.tsx`, `StepsSummary.tsx`), `src/assistant/storage.ts` (from the source, changed per D5), `src/assistant/assistant.css`
- Test: `src/assistant/Panel.test.tsx`, `src/assistant/storage.test.ts` (ported); `e2e/assistant-on.spec.ts` (more cases)

**Interfaces:**
- Consumes: Tasks 2–3; `useSession()` (`src/frame/RequireSession.tsx`), `useMatch`/`useLocation` (react-router), `teamPath`/`rulePath` (`src/frame/paths.ts`).
- Produces:
  - `storage.ts`: `CONVERSATION_KEY = "icecream.assistant.conversation.v1"`; `loadConversation(store, login, teamId): DisplayMessage[]` (`[]` unless both match; the source's validation of every message); `saveConversation(store, login, teamId, messages)` (empty removes the key); `clearConversation(store)`.
  - `Assistant.tsx`: the entry button (D2), the portal, `--assistant-top` placement (D3), focus moves to the composer on open and back to the entry on close, Escape closes, `hidden` when closed (closed on every page load). Clears storage on unmount (D5).
  - `Panel.tsx` props: `{ lang: UiLang; onLang(l: UiLang): void; onClose(): void; teamId: string; login: string; pathname: string }`.
- Header (the mock): title, the EN / עב segmented control (`role="group"`, `aria-pressed`), **Clear chat** (the source's labelled button), close icon button (`aria-label` "Close the assistant"). Log: `role="log"`; an `aria-live="polite"` region gets `answerAnnouncement(reply)` per answer (the source's). Composer: the source's textarea, Enter sends, Shift+Enter breaks a line, the length check, Send; the hint and disclaimer lines. Empty state: the source's title and body, and starters per context: a rule (Is this alert good? / **Migrate this rule**), a folder (the source's two), none (the source's four general ones).

- [ ] **Step 1: Write the failing tests**

```ts
// storage.test.ts, besides the ported validation cases
test("a conversation is restored only for its person and team", () => {
  saveConversation(sessionStorage, "dana.levi", "checkout", MESSAGES);
  expect(loadConversation(sessionStorage, "dana.levi", "checkout")).toEqual(MESSAGES);
  expect(loadConversation(sessionStorage, "omer.katz", "checkout")).toEqual([]);
  expect(loadConversation(sessionStorage, "dana.levi", "data")).toEqual([]);
});
```
```tsx
// Panel.test.tsx (rendered inside a MemoryRouter + session, api mocked)
test("the panel's language and direction stay inside it", async () => {
  renderAssistant({ at: "/teams/checkout/rules/r-kafka" });
  await user.click(screen.getByRole("button", { name: "Assistant" }));
  await user.click(screen.getByRole("button", { name: "עב" }));
  const aside = screen.getByRole("complementary", { name: "עוזר תקן ההתראות" });
  expect([aside.lang, aside.dir]).toEqual(["he", "rtl"]);
  expect(document.documentElement.lang).toBe("en");
  expect(document.documentElement.dir).toBe("");
});
test("the chat sends the team", async () => {  // Task 5 adds the items
  renderAssistant({ at: "/teams/checkout/overview" });
  await ask("What makes a good alert?");
  expect(chatSpy).toHaveBeenCalledWith([{ role: "user", content: "What makes a good alert?" }], { team: "checkout" });
});
test("a reply after a team switch is dropped", async () => {  // Review Focus
  const answer = deferred<Reply>();
  chatSpy.mockReturnValue(answer.promise);
  await ask("Review this rule");
  navigateTo("/teams/data/rules");
  answer.resolve(REPLY);
  await settle();
  expect(screen.queryByText(REPLY.reply)).toBeNull();
  expect(loadConversation(sessionStorage, "dana.levi", "checkout")).toEqual([]);
});
test("a 401 clears the conversation", async () => {  // Review Focus
  chatSpy.mockRejectedValue(new AssistantError("unauthorized", ""));
  await ask("hi");
  expect(sessionStorage.getItem(CONVERSATION_KEY)).toBeNull();
});
test("leaving the session clears the conversation", async () => {
  const { unmount } = renderAssistant(...); await ask("hi"); await answered();
  unmount();
  expect(sessionStorage.getItem(CONVERSATION_KEY)).toBeNull();
});
test("a reload keeps the conversation", async () => { /* save, remount, open: messages shown */ });
test("the backend off says so", async () => {
  statusSpy.mockRejectedValue(new AssistantError("disabled", ""));
  await open();
  expect(screen.getByText("The assistant is not enabled on this server.")).toBeVisible();
});
test("the source's limits", () => { /* the ported too-long and Retry cases */ });
```
```ts
// e2e/assistant-on.spec.ts
test("open, ask, answer, close: keyboard only", async ({ page }) => {
  // Tab to Assistant, Enter: focus is in the composer; type, Enter sends; Shift+Enter makes a new line;
  // the answer and its steps appear; Escape closes and focus is on Assistant again.
});
test("sign out leaves no conversation", async ({ page }) => {  // Review Focus
  // ask once, then Sign out
  expect(await page.evaluate(() => Object.keys(sessionStorage).filter((k) => k.startsWith("icecream.assistant")))).toEqual([]);
});
```

- [ ] **Step 2: Run to verify they fail** — `npx vitest run src/assistant && npm run e2e -- e2e/assistant-on.spec.ts` → FAIL.

- [ ] **Step 3: Implement the panel to match the mock (states 1, 2 and 4, without the tray)**

React's StrictMode runs the unmount cleanup once on mount in dev: the save effect also runs on mount, so it writes the conversation back. `assistant.css` holds every assistant style, scoped under `#assistant-panel` and `.assistant-entry`, on Icecream's tokens (`src/styles/tokens.css`), with logical properties (`margin-inline-start`, `text-align: start`, `border-inline-start`) so Hebrew mirrors without a second stylesheet; D3's docking rules; user messages at the end edge on `--bay`; steps in a `<details>`; `prefers-reduced-motion`. The entry button copies the top bar's `.who button` look.

- [ ] **Step 4: Run to verify they pass, then everything**

Run: `npm run typecheck && npm test && npm run e2e`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/assistant e2e/assistant-on.spec.ts e2e/fixtures.ts
git commit -m "Dock the assistant's chat beside the page, in English or Hebrew, per person and team"
```

---

### Task 5: Context: the tray, the "+ Context" picker and the chips on sent messages

**Files:**
- Create (moved from the source, then changed per D4, D4a, D10, D11): `src/assistant/contextItems.ts`, `src/assistant/ContextChips.tsx`
- Modify: `src/assistant/Panel.tsx` (the tray in the composer; `context.items` on send; the tray keyed by team), `src/assistant/Messages.tsx` (`SentChips` above a user message), `src/assistant/chatState.ts` and `src/assistant/storage.ts` (a user message keeps `context?: ContextChip[]`, the source's `isChip` with kinds `rule | folder` only), `src/assistant/i18n.ts` (the source's context and picker texts, unchanged), `src/assistant/assistant.css`
- Test: `src/assistant/contextItems.test.ts`, `src/assistant/ContextChips.test.tsx` (ported, minus the operator, `missing`, `pageOptions` and `answerRuleUid` cases), `src/assistant/Panel.test.tsx`, `e2e/assistant-on.spec.ts`

**Interfaces:**
- Consumes: `contextSearch`, `ContextItem`, `ContextSearchResult` (Task 3); `status().grafanaUrl` (Task 3); the Panel (Task 4).
- Produces in `contextItems.ts` (the source's, with these changes): `MAX_CONTEXT_ITEMS = 8`; `ContextKind = "rule" | "folder"`; `ContextChip = { kind: ContextKind; uid: string; title: string; url?: string; v2?: boolean }` (no `missing`); `ruleLink`, `folderLink`, `parseGrafanaLink`, `chipKey`, `visibleChips`, `pruneRemoved`, `canAddMore`, `addChip`, `unsentKeys`, `requestItems`, `filterOptions`, `searchSections` unchanged; new `pageChip(pathname: string, grafanaUrl: string): ContextChip | null` (D4; title = uid until the lookup answers); `pageChips`, `pageOptions`, `chipStatusText`, `missingCount`, `answerRuleUid` are not moved.
- `ContextChips.tsx`: `ContextChipView`, `SentChips`, `ContextPicker` (props as the source's, `options` being the removed page chip, `search` = `contextSearch`), `ContextTray`; the source's search box is `role="combobox"` with `aria-expanded`, `aria-controls` → `role="listbox"`, `aria-autocomplete="list"`, `aria-activedescendant`; options `role="option"` with `aria-selected`, `aria-disabled` for one already in the tray; ArrowUp/ArrowDown move, Enter adds, Escape closes and returns focus to **+ Context**; `SEARCH_DEBOUNCE_MS = 250`; the query is cut at 100 characters (EA-2's `MAX_SEARCH_CHARS`).
- The tray state `{ removed: string[]; added: ContextChip[] }` lives in the Panel, keyed by `teamId` (a new team starts empty); it is never written to storage.

- [ ] **Step 1: Port the source tests, then add**

```tsx
test("the page's rule is pre-added, first, and removable", async () => {
  renderAssistant({ at: "/teams/checkout/rules/r-kafka" });
  await open();
  const tray = screen.getByRole("group", { name: "Context for your message" });
  expect(within(tray).getAllByText(/./, { selector: "bdi" }).map((b) => b.textContent)).toEqual(["Kafka broker consumer lag"]);  // title from context-search q=r-kafka
  await ask("Migrate this rule to v2.");
  expect(chatSpy.mock.calls[0][1]).toEqual({ team: "checkout", items: [{ kind: "rule", url: `${G}/alerting/grafana/r-kafka/view` }] });
  await user.click(within(tray).getByRole("button", { name: "Remove Kafka broker consumer lag" }));
  await ask("And in general?");
  expect(chatSpy.mock.calls[1][1]).toEqual({ team: "checkout" });
});
test("an added folder goes after the page's rule", async () => {
  await addFromPicker("kafka", "Kafka / Consumers");
  await ask("Compare them");
  expect(chatSpy.mock.calls[0][1].items).toEqual([
    { kind: "rule", url: `${G}/alerting/grafana/r-kafka/view` }, { kind: "folder", url: `${G}/dashboards/f/kafka-consumers/` }]);
});
test("picker by keyboard: combobox and listbox", async () => {
  await user.click(screen.getByRole("button", { name: "Context" }));
  const box = screen.getByRole("combobox", { name: "Search rules and folders…" });
  expect(box).toHaveFocus();
  await user.type(box, "kafka");
  await waitForSearch();
  expect(box).toHaveAttribute("aria-controls", screen.getByRole("listbox").id);
  await user.keyboard("{ArrowDown}");  // skips the option already in the tray (aria-disabled)
  const active = document.getElementById(box.getAttribute("aria-activedescendant")!)!;
  expect(active).toHaveAttribute("aria-selected", "true");
  expect(active).not.toHaveAttribute("aria-disabled");
  await user.keyboard("{Enter}");
  expect(trayTitles()).toContain(active.querySelector("bdi")!.textContent);
  await user.click(screen.getByRole("button", { name: "Context" }));
  await user.keyboard("{Escape}");
  expect(screen.getByRole("button", { name: "Context" })).toHaveFocus();
});
test("a hidden folder never appears", async () => {  // Review Focus: the backend left it out (no View)
  searchSpy.mockResolvedValue({ rules: [], folders: [{ uid: "kafka-consumers", title: "Kafka / Consumers", url: "…" }] });
  await typeInPicker("kafka");
  expect(optionTitles()).toEqual(["Kafka / Consumers", "Grafana rule or folder link…"]);
  searchSpy.mockResolvedValue({ rules: [], folders: [] });
  await typeInPicker("kafka-pay");
  expect(optionTitles()).toEqual(["Grafana rule or folder link…"]);  // nothing kept from the earlier answer
});
test("a search answer after a team switch is dropped", async () => {  // Review Focus
  const answer = deferred<ContextSearchResult>();
  searchSpy.mockReturnValue(answer.promise);
  await typeInPicker("kafka");
  navigateTo("/teams/data/overview");
  answer.resolve(RESULT);
  await settle();
  expect(screen.queryByRole("listbox")).toBeNull();
  expect(trayTitles()).toEqual([]);
});
test("a link off the configured Grafana is refused with the source's words", async () => { /* pickerLinkError */ });
test("past 8 items the rest is shown as not sent", () => { /* the ported unsentKeys case */ });
test("a sent message keeps its chips after a reload", async () => { /* SentChips from storage */ });
```
```ts
// e2e/assistant-on.spec.ts
test("in Hebrew the tray mirrors and a Latin title keeps its order", async ({ page }) => {
  await openOn(page, "/teams/checkout/rules/settlement");
  await page.getByRole("button", { name: "עב" }).click();
  const chip = page.locator("#assistant-panel .chip", { hasText: "Settlement queue backlog" });  // the fixture's title
  const title = chip.locator("bdi");
  await expect(title).toHaveText("Settlement queue backlog");
  const remove = (await chip.getByRole("button").boundingBox())!;
  expect(remove.x).toBeLessThan((await title.boundingBox())!.x);  // the × is at the inline end: left in RTL
  const add = (await page.getByRole("button", { name: "הקשר" }).boundingBox())!;
  expect(add.x).toBeGreaterThan((await chip.boundingBox())!.x);  // + Context starts the tray on the right
});
```

- [ ] **Step 2: Run to verify they fail** — `npx vitest run src/assistant && npm run e2e -- e2e/assistant-on.spec.ts` → FAIL.
- [ ] **Step 3: Move the files and wire the tray to match the mock (states 2, 2b, 4 and 4b).** Keep the source's validation and its "results of an older query are not shown for a newer one" check.
- [ ] **Step 4: Run to verify they pass, then everything** — `npm run typecheck && npm test && npm run e2e` → PASS.
- [ ] **Step 5: Commit**

```bash
git add src/assistant e2e/assistant-on.spec.ts e2e/fixtures.ts
git commit -m "Move the assistant's context tray and + Context picker, searching only what the person may open"
```

---

### Task 6: The cards: migrate (create, refresh, open the v2 rule), suggestions and checklists

**Files:**
- Create: `src/assistant/MigrationCard.tsx` (from the source, changed as below), `src/assistant/SuggestionCards.tsx` and `suggestionBlock.ts` (from the source, Copy only), `src/assistant/ChecklistCard.tsx` (from the source)
- Modify: `src/assistant/Messages.tsx` (draws the cards under their answer), `src/assistant/assistant.css`
- Test: `src/assistant/MigrationCard.test.tsx`, `SuggestionCards.test.tsx`, `ChecklistCard.test.tsx` (ported, minus Apply, condition and dry run); `e2e/assistant-on.spec.ts`

**Interfaces:**
- Consumes: `createFromCard` (Task 3), `refreshAfterWrite` (`src/api/useApi.ts`), `rulePath` (`src/frame/paths.ts`), `Link` (react-router), `badgeFor` / `evidenceLine` (Task 2), the `migrated` action (Task 2).
- Produces: `MigrationCard({ card, teamId, result, onCreated, lang })`; states `idle → sending → created | error`, plus `idle ⇄ folded` for **Not now** / **Show the card**; the source `migrationCardController` pattern (reads the latest state, so a second click while sending makes no call).
- The card (mock state 2): heading, the v1 → v2 mini strips with `card.rule_title`, **Folder** "Same folder as the v1 rule", **Notification policy** `card.policy` (mono, `dir="ltr"`), **Labels** and **Annotations** (`card.labels`, `card.annotations`) each row: key (mono, `dir="ltr"`), value in `<bdi dir={textDirection(value) ?? "ltr"}>`, the D9 badge, the evidence line; `card.summary` as text above the rows; the kept note; **Create v2 rule** (primary), **Not now**.
- Created (mock state 3): `role="status"` green box "Created “{title}”", **Open the v2 rule** = `<Link to={rulePath(teamId, created.copyUid)}>`, **Open in Grafana** = `created.copyUrl` (new tab, `rel="noopener noreferrer"`, only if on the Grafana origin), and `created.warning` as an amber line when set. Kept in `migrationResults`, so a reload shows the result, not the button.
- Error: the backend's message on the card; **Retry** only for status 0 or ≥ 500; never for 4xx.

- [ ] **Step 1: Write the failing tests**

```tsx
test("create sends once, refreshes icecream and links to the v2 rule", async () => {
  createSpy.mockResolvedValue({ created: CREATED });
  renderCard(CARD);
  await user.click(screen.getByRole("button", { name: "Create v2 rule" }));
  expect(createSpy).toHaveBeenCalledTimes(1);
  expect(refreshSpy).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("status")).toHaveTextContent("Created “Kafka broker consumer lag”");
  expect(screen.getByRole("link", { name: "Open the v2 rule" })).toHaveAttribute("href", "/teams/checkout/rules/r-kafka-v2");
});
test("a second click sends nothing", async () => {  // Review Focus
  createSpy.mockReturnValue(new Promise(() => {}));
  const create = screen.getByRole("button", { name: "Create v2 rule" });
  await user.click(create); await user.click(create);
  expect(createSpy).toHaveBeenCalledTimes(1);
});
test("already migrated shows the backend's words and no retry", async () => {  // Review Focus
  createSpy.mockResolvedValue({ error: { status: 409, code: "already_migrated", message: "This rule was migrated already." } });
  await clickCreate();
  expect(screen.getByText("This rule was migrated already.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  expect(refreshSpy).not.toHaveBeenCalled();
});
test("a 502 offers Retry", async () => { /* status 502 → Retry → second call */ });
test("not now sends nothing and can show the card again", async () => { /* Not now → "Show the card" → Create visible; createSpy not called */ });
test("each value says whether it was carried over", () => {
  renderCard(CARD);  // evidence: site v1_label, message draft
  expect(row("site")).toHaveTextContent("Carried over");
  expect(row("message")).toHaveTextContent("Changed");
});
test("the kept note is always on the card", () => {
  expect(screen.getByText("The original v1 rule is kept. Nothing is changed or deleted.")).toBeVisible();
});
test("the card has no way to delete or move", () => {
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByRole("combobox")).toBeNull();
});
test("suggestions copy, never apply", () => {
  expect(screen.queryByRole("button", { name: /Apply/ })).toBeNull();
});
```
```ts
// e2e/assistant-on.spec.ts: the CI variant of the end-to-end check (every answer mocked, the model included)
test("migrate a v1 rule from the panel", async ({ page }) => {
  const { calls } = await mockApi(page, { extra: { ...RULE_PAGE, "GET /api/assistant/status": STATUS,
    "POST /api/assistant/chat": REPLY_WITH_CARD, "POST /api/assistant/migrations/settlement": MIGRATED } });
  const bodies: unknown[] = [];
  page.on("request", (r) => r.url().includes("/api/assistant/migrations/") && bodies.push(r.postDataJSON()));
  await page.goto("/teams/checkout/rules/settlement");
  await openAndAsk(page, "Migrate this rule to v2.");
  const before = calls.length;
  await page.getByRole("button", { name: "Create v2 rule" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Created" })).toBeVisible();
  expect(bodies).toEqual([{ team: "checkout", values: CARD.values, policy: CARD.policy, updated: CARD.updated }]);
  // refreshAfterWrite: the rule page reads its rule again
  expect(calls.slice(before)).toContain("GET /api/rules/settlement");
  await page.getByRole("link", { name: "Open the v2 rule" }).click();
  await expect(page).toHaveURL("/teams/checkout/rules/settlement-v2");
});
```

- [ ] **Step 2: Run to verify they fail** — `npx vitest run src/assistant && npm run e2e -- e2e/assistant-on.spec.ts` → FAIL.
- [ ] **Step 3: Implement the cards to match the mock (states 2 and 3).**
- [ ] **Step 4: Run to verify they pass, then everything** — `npm run typecheck && npm test && npm run e2e` → PASS.
- [ ] **Step 5: Commit**

```bash
git add src/assistant e2e/assistant-on.spec.ts e2e/fixtures.ts
git commit -m "Create the v2 copy from the assistant's card, refresh icecream and open the new rule"
```

---

### Task 7: Keyboard, focus, axe and widths

**Files:**
- Modify: `e2e/assistant-on.spec.ts`; `src/assistant/*` only where a check below fails
- Test: `e2e/assistant-on.spec.ts`

**Interfaces:**
- Consumes: Tasks 1–6, the mocked fixtures of `e2e/fixtures.ts` and of the tab, rule-page and migrate-rule specs (`openOn` reuses them), `AxeBuilder` as `e2e/actions.spec.ts` uses it (serious and critical violations fail).

- [ ] **Step 1: Write the checks**

```ts
for (const [state, setUp] of [["English with a card", cardEn], ["Hebrew with a card", cardHe], ["the picker open with results", pickerOpen], ["the picker open in Hebrew", pickerOpenHe], ["after Create", created], ["an error with Retry", failed]] as const)
  test(`axe at 1280 px: ${state}`, async ({ page }) => {
    await setUp(page);
    const { violations } = await new AxeBuilder({ page }).analyze();
    expect(violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);
  });

for (const width of [1024, 1280])
  for (const at of ["overview", "plan", "alerts", "rules", "history", "rules/settlement", "migrate/rule/settlement"])
    test(`beside the page at ${width} px nothing is cut off: ${at}`, async ({ page }) => {  // Review Focus
      await page.setViewportSize({ width, height: 800 });
      await openOn(page, `/teams/checkout/${at}`);
      expect(await page.evaluate(() => document.scrollingElement!.scrollWidth - innerWidth)).toBe(0);
      const left = (await page.locator("#assistant-panel").boundingBox())!.x;
      for (const b of await page.locator("#main").getByRole("button").all())
        if (await b.isVisible()) expect((await b.boundingBox())!.x + (await b.boundingBox())!.width).toBeLessThanOrEqual(left);
      await page.getByRole("button", { name: "Context" }).click();  // the picker opens inside the panel, nothing of it off screen
      const picker = (await page.getByRole("dialog", { name: "Add context" }).boundingBox())!;
      expect(picker.x >= left && picker.x + picker.width <= width && picker.y >= 0).toBe(true);
      const bar = (await page.locator(".topbar").boundingBox())!;
      expect((await page.locator("#assistant-panel").boundingBox())!.y).toBeGreaterThanOrEqual(bar.y + bar.height - 1);
    });

test("keyboard reaches every control of the panel in order, focus is always visible", async ({ page }) => {
  // From Assistant: EN, עב, Clear chat, Close, the steps, Copy answer, Create v2 rule, Not now,
  // + Context, each chip's remove, the composer, Send. Each focused element has a non-"none" outline.
});
test("Hebrew stays inside the panel", async ({ page }) => {
  // עב pressed: aside lang he dir rtl; html lang en; getComputedStyle(#main).direction "ltr"; the top bar's texts unchanged;
  // every field key in the card has dir="ltr"; the composer's placeholder is the Hebrew one.
});
test("reduced motion: no transition in the panel", async ({ page }) => { /* emulateMedia reducedMotion: reduce */ });
```

- [ ] **Step 2: Run** — `npm run e2e -- e2e/assistant-on.spec.ts`. Expected: PASS, or failures fixed in `src/assistant/`. A width failure caused by an Icecream screen's own CSS is not fixed here: stop and report to the controller with the screen and a screenshot.
- [ ] **Step 3: Run everything** — `npm run typecheck && npm test && npm run e2e` → PASS.
- [ ] **Step 4: Commit**

```bash
git add e2e/assistant-on.spec.ts src/assistant
git commit -m "Prove the assistant's panel by keyboard, axe and at laptop widths"
```

---

### Task 8: End to end on the local stack: migrate a v1 rule from the panel with a real model

**Files:**
- Modify: `e2e-live/helpers.ts` (`startOwnSite(grafanaUrl, opts?: { dist?: string; backendDir?: string; env?: Record<string, string> })`: `dist` defaults to `"dist"`, passed to `vite preview --outDir`; `env` is added to the backend's environment only)
- Create: `e2e-live/assistant.spec.ts`, `e2e-live/live_db.py` (`week <backend dir> <team id>` inserts one `icecream_weeks` row for a `T7 live` team whose window holds now, copying the other columns from the newest sample week; `via <backend dir> <original uid>` prints the `created_via` of that rule's registry row; both refuse a non-local SQL host and any team not named `T7 live ...`, print no setting); `README.md` (the live assistant check: what it needs, what it writes, how it is undone)

**Interfaces:**
- Consumes: Tasks 1–7; `makeThrowaway`, `removeThrowaway`, `grafana`, `signIn`, `dropTeam`, `scan` (`e2e-live/helpers.ts`); EA-2's backend.
- Settings of the run (none committed):
  - `ICECREAM_BACKEND_DIR`: a backend checkout with EA-2 (`worktrees/icecream-backend-assistant` until EA-2 is on `main`).
  - The key: `ICECREAM_LLM_KEY_FILE`, default `/Users/yarin/GitProjects/alerts-bi-namespace/anthropic-key.env`; the test reads its `KEY=` line with `readFileSync` and passes it only as the backend's `LLM_API_KEY`. Never printed, logged, put in a trace or a report; the test is skipped with "No model key file" when the file is missing.
  - The backend's env: `ASSISTANT_ENABLED=true`, `LLM_BASE_URL=https://api.anthropic.com/v1/` (Anthropic's OpenAI-compatible endpoint), `LLM_MODEL=${ICECREAM_LIVE_LLM_MODEL ?? "claude-opus-5-5"}` (the model the old tool's local `.env` uses); dry run off.
  - The site: `npm run build:assistant` first; `startOwnSite(GRAFANA, { dist: "dist-assistant", backendDir, env })` on free ports.
  - Playwright tracing off for this file (`test.use({ trace: "off" })`): a trace would hold the session cookie.

- [ ] **Step 1: Write the test**

```ts
// e2e-live/assistant.spec.ts (serial; beforeAll: makeThrowaway, startOwnSite, sign in through the API,
// POST /api/teams {name: "T7 live assistant <id>", v1_operators: ["t7.live"], v2_operators: [<the first v2 policy the
// backend's policy list offers>], folders: [made.folderUrl]}, then `live_db.py week` (D12). afterAll, whatever happened: close the page, stop
// the site and backend, removeThrowaway(made) (the copy goes with the folder), dropTeam(teamId) (its week and registry rows go with it).

test("ask the assistant to migrate a v1 rule and confirm its card", async () => {
  test.setTimeout(360_000);
  await signIn(page, `/teams/${teamId}/rules/${made.rule}`);
  await page.getByRole("button", { name: "Assistant" }).click();
  const started = Date.now();
  await ask(page, "Migrate this rule to v2. Use site kafka-eu, severity warning, application checkout and component api.");
  const card = page.locator("#assistant-panel").getByRole("region", { name: "Migrate to V2" });
  await expect(card).toBeVisible({ timeout: 240_000 });  // the turn's deadline; one re-ask if the answer has no card
  test.info().annotations.push({ type: "answer seconds", description: String(Math.round((Date.now() - started) / 1000)) });
  await expect(card).toContainText("The original v1 rule is kept.");
  await card.getByRole("button", { name: "Create v2 rule" }).click();
  await expect(page.locator("#assistant-panel").getByRole("status")).toContainText("Created");
});

test("the v2 copy is in Grafana and the original is kept", async () => {
  const rules = await inFolder();  // GET /api/v1/provisioning/alert-rules, this folder only
  const original = rules.find((r) => r.uid === made.rule)!;
  const copy = rules.find((r) => r.uid !== made.rule)!;
  expect(original.labels).toEqual(ORIGINAL_LABELS);  // unchanged
  expect(copy.labels).toMatchObject({ site: "kafka-eu", severity: "warning", application: "checkout", component: "api" });
  expect(live_db("via", made.rule)).toBe("assistant");
});

test("icecream shows the copy, and History counts it", async () => {
  // the rule page refreshed without a reload: Migrated, with a link to the v2 copy
  await page.getByRole("link", { name: "Open the v2 rule" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(HTML_TITLE);  // the title reaches the page as text
  await page.goto(`/teams/${teamId}/rules`);
  await expect(page.locator(".strip.v2", { hasText: HTML_TITLE })).toBeVisible();
  await page.goto(`/teams/${teamId}/history`);
  const { weeks } = await (await page.request.get(`/api/teams/${teamId}/weeks`)).json();
  expect(weeks[0].rules_migrated).toBe(1);  // the only migration of this team is the assistant's
  await expect(page.locator(".hist-table tbody tr").first()).toContainText("1");
  await scan(page, "History after an assistant migration");
});
```

- [ ] **Step 2: Run against the local stack (by hand, never in CI)**

Run: `npm run build:assistant && ICECREAM_BACKEND_DIR=/Users/yarin/GitProjects/alerts-bi-namespace/worktrees/icecream-backend-assistant npx playwright test --config playwright.live.config.ts e2e-live/assistant.spec.ts`
Expected: 3 passed. Then confirm by hand that nothing is left: no `T7 live` folder in Grafana, no `T7 live` team, the demo on :3000/:5180 still answers, Grafana still the sample (the controller's rule and folder counts).

- [ ] **Step 3: Live-stack browser check (Yarin's demo-first rule)**

With the same own-port site and backend (not :3000/:5180), open the rule page in a browser, run the flow once in English and once in Hebrew, and take screenshots of mock states 2–4 for the handoff note. Record the answer times and any model misstep in the lane's handoff note; never the key or the session cookie.

- [ ] **Step 4: Commit**

```bash
git add e2e-live/helpers.ts e2e-live/assistant.spec.ts e2e-live/live_db.py README.md
git commit -m "Check the assistant's migration end to end on the local stack with a real model"
```

---

## Texts to approve

**Approved by Yarin, 2026-12-03:** the 15 texts in the table below.

**Added after approval — to approve:** none. The context tray and "+ Context" picker (Task 5) use only texts moved unchanged from the source `i18n.ts` (`contextAdd`, `contextAddTitle`, `contextTray`, `contextRemove`, `contextFolder`, `contextSent`, `pickerLabel`, `pickerSearch`, `pickerFromPage`, `pickerMore`, `pickerLink*`, `pickerFull`, `contextOverLimit`, `contextUnsentTitle`, `pickerRules`, `pickerFolders`, `pickerSearching`, `pickerNoResults`, `pickerSearchFailed`, `pickerAdded`), in English and Hebrew. A new text found while building goes here first.

New person-facing texts of the panel (the mock shows them). Every other text moves unchanged from the source `i18n.ts`, or is Icecream's own ("Carried over", "Open the v2 rule", "Notification policy"). Sample answers in the mock are illustrative model output, not texts.

| Where | English | Hebrew |
|---|---|---|
| Card fact | Folder | תיקייה |
| Card fact value | Same folder as the v1 rule | אותה תיקייה של כלל ה-v1 |
| Card badge | Changed | שונה |
| Card badge (Hebrew of Icecream's "Carried over") | — | הועבר |
| Card note (replaces the source's "The V1 rule keeps running. Nothing is changed or deleted.") | The original v1 rule is kept. Nothing is changed or deleted. | כלל ה-v1 המקורי נשמר. שום דבר לא משתנה ולא נמחק. |
| Card button (the source's "Create V2 rule", Icecream's casing) | Create v2 rule | יצירת כלל v2 |
| Card button | Not now | לא עכשיו |
| Card, folded | Not created. | לא נוצר. |
| Card, folded, button | Show the card | הצגת הכרטיס |
| Created, link (Hebrew of Icecream's "Open the v2 rule") | — | פתיחת כלל ה-v2 |
| Card fact (Hebrew of Icecream's "Notification policy") | — | מדיניות התראות |
| Rule starter | Migrate this rule | העברת הכלל ל-v2 |
| Rule starter hint | A v2 copy for you to check and create | עותק v2 שתבדקו ותיצרו |
| Rule starter prompt | Migrate this rule to v2. | תעביר את הכלל הזה ל-v2. |
| Rule starter hint (replaces "Changes you can apply to the form": there is no Apply) | What to fix before you migrate | מה לתקן לפני ההעברה |
| Step label (`gather_evidence`; English is the backend's) | — | קריאת הראיות של הכלל |

## Hand-offs to EA-4 (not solved here)

- Injection from alert text end to end: the panel renders text only and links only to the Grafana origin (Task 2), but whether the model can be steered to propose a misleading card (a value that looks carried over but is not) needs EA-4's review with real rule text.
- Previews and dry runs use Icecream's service account after the folder View check (EA-2 A8, accepted by Yarin 2026-12-03); the candidate mitigation (check the caller's datasource permission) is EA-4's.
- A screen-reader pass (VoiceOver and NVDA) in English and Hebrew, including the live region and the card's reading order; this plan has only axe, keyboard and focus checks.
- The tab order: the panel is portaled to the end of `<body>`, so from the page it comes after `#main`; EA-4 decides if a "skip to the assistant" link is needed.
- `assistant_cards_applied` stays at zero: Apply was not moved (D7). EA-4 or the metrics owner decides whether to drop the counter or count card creates.
- The model key file and process env on the local machine (Task 8) are local-only; production Secret handling stays with EA-2's deploy note.
- Per-person rate limiting beyond EA-2's concurrency semaphore, context search included (one search per 250 ms pause while typing).
- A pasted Grafana link to a rule or folder the person can't open is still added as a chip (the panel can't know); the backend's reads then answer as for a missing rule. EA-4 checks the answer gives nothing away.

## Carries to EA-2 (check before Tasks 5 and 6)

- The card's `evidence` is keyed by field name with the source's `EvidenceRef` shape (EA-2 Task 6 lists the key, not its shape). If it differs, Task 2's `types.ts` follows EA-2.
- `GET /api/assistant/status` keeps `{enabled, grafana_url, dry_run}` (used once per page load, on first open).
- `ChatContext` keeps `items` (1–8 `{kind, url}`) exclusive with `rule_url`/`folder_url`, plus `team`, and binds the cards to the first item; `context-search` keeps its `{rules, folders}` answer and its exact-uid match (D4, D4a). Both are in lane/assistant today; no change asked.

## Self-review

- **Spec coverage.** Boundary, frontend (separate lazy chunk, one mount point, off = never requested, frame unchanged): Task 1 and D1–D2. Language (English and Hebrew, RTL inside the panel only): Tasks 2, 4, 5 and 7. Who the assistant acts as (session, no second sign-in, card through migrate, original kept): Tasks 3 and 6, Global Constraints. EA-3 row (mount point, lazy panel restyled to DESIGN.md, RTL): Tasks 1, 4, 5, 6 and the mock. EA-4 row: listed hand-offs plus the axe and keyboard checks it builds on (Task 7). Anti-goals: the boundary test and the off build checks (Task 1). Yarin's end-to-end ask: Task 8, with Task 6's mocked variant for CI. The "+ Context" picker (Yarin, 2026-12-03): Task 5.
- **Tenancy.** The panel reads only `/api/assistant/*` answers; no team data is cached: the conversation is bound to login and team and removed on sign-out, 401 and team switch (D5, Task 4); the tray and search answers live in memory, keyed by team, and the picker lists only the backend's newest answer (D10, Task 5).
- **Type consistency.** `Card`, `Reply`, `Created`, `ChatState.teamId`, `ContextChip`, `ContextItem`, `ContextSearchResult`, `pageChip`, `requestItems`, `contextSearch`, `createFromCard`, `loadConversation(store, login, teamId)`, `CONVERSATION_KEY`, `badgeFor` and `__ASSISTANT__` are named the same in every task.
- **Proportion.** Signatures, decisions, test names and assertions; no component bodies. The views are specified by the mock.
