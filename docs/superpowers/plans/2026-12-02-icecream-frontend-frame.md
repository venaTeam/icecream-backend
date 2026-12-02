# Icecream frontend: typed client and page frame Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Finish ICE-3's frontend part and build ICE-10.
- ICE-3: a client typed from the backend's OpenAPI file, design tokens, self-hosted Archivo, a check that the build loads no outside address, and component and browser tests in CI.
- ICE-10: the page frame with shareable addresses, the top bar, the team header and tabs, sign-in, and the common parts. The common parts are the strip, tags with tooltips, help, the ⋯ menu, the confirm dialog, and the V2 standard drawer.

**Architecture:**
- React Router 6 gives each page an address.
- One `AppShell` route draws the top bar. A `TeamLayout` route draws the team header and tabs around `/teams/:id/*`.
- The API client is `openapi-fetch` over types that `openapi-typescript` generates from `contract/openapi.json`, which is copied from icecream-backend.
- The styles come from the mock's `index.html`, split per component, with DESIGN.md's values as CSS custom properties.
- Pages after this plan's scope render a "Not built yet" placeholder inside the frame.
- The old migration screens stay reachable at `/legacy` until ICE-11 and ICE-18 replace them, so the local migrate flow keeps working.

**Tech Stack:** React 18, TypeScript 5.6, Vite 5, Vitest 2 with jsdom, Testing Library (`@testing-library/react`, `user-event`, `jest-dom`), `axe-core`, Playwright with `@axe-core/playwright` (Chromium), `react-router-dom@6`, `openapi-typescript`, `openapi-fetch`, `@fontsource-variable/archivo`, Node 22.

**Spec:** alerts-bi-design branch `backup/icecream-spec`, read with `git show` or `git archive`:
- `docs/icecream-spec.md`: FR-1 to FR-9, SI-1 to SI-3, ST-2, RU-4, WK-5, RS-5.
- `docs/icecream-technical-plan.md`: "Frontend".
- `docs/icecream-jira-tasks.md`: ICE-3 and ICE-10.
- The mock: `docs/mockups/icecream/index.html`, `app.js` and `DESIGN.md`.

**Depends on:** the backend plan's Task 3 (`contract/openapi.json`) before Task 2 here. Tasks 1, 3 and 4 don't wait for it.

## Global Constraints

- Repository `icecream-frontend`, local branch `main`. **Push nothing to any origin** until Yarin approves, and he approves only once the MVP is proven working (2026-12-02).
- **Every screen text is the spec's, which is the mock's.** Where the two differ, the mock wins: FR-7 and FR-8 say the texts are the mock's. That applies to the tag tooltips (`app.js:76-84`, `:82-84`, `:795`), the help texts (`app.js:92-93`) and the drawer (`index.html:480-502`). Copy them character for character, curly quotes included.
- **Texts approved by Yarin on 2026-12-02:**
  - wrong account: "The username or password is not valid.";
  - Grafana unreachable at sign-in: "Grafana can't be reached. Try again.".
- All text is rendered by React as text; nothing uses `dangerouslySetInnerHTML` (NF-5).
- Colour is never the only signal (RS-5).
- Every tooltip appears on hover and on keyboard focus, and has the same text in a visually hidden element for screen readers (FR-7).
- Minimum width is 390 px (NF-4). Respect `prefers-reduced-motion`.
- The build loads no outside address (NF-7).
- Commands: `npm run typecheck`, `npm test` (Vitest), `npm run e2e` (Playwright on `vite preview`, with the API mocked by `page.route`), `npm run build`, `npm run check:addresses`.
- Every commit ends with the Co-Authored-By and Claude-Session lines.

## Review Focus

1. **A `next` address that leaves the site.** `//evil.example`, `https://evil.example`, `/\evil.example` and `javascript:alert(1)` must land on `/teams` after sign-in, never off-site (SI-3). Task 5: `test_next_only_inside_site`.
2. **A rule title or message holding HTML.** `<img src=x onerror=alert(1)>` must show as literal text in the strip and in tooltips (NF-5). Task 3: `strip renders HTML as text`.
3. **The session expires while a page is open.** Any later 401 must go to `/sign-in?next=<current path and query>` once, with no loop, and must not wipe the page's filters from the address (FR-6). Task 4: `401 mid-page goes to sign-in with next`.
4. **390 px wide.** The top bar, the team switcher, the two buttons and the five tabs stay usable with no horizontal page scroll. Task 4: Playwright `frame at 390px`.
5. **Escape inside a menu that sits inside the drawer.** Escape closes only the innermost layer and returns focus to its trigger (FR-9, ST-2). Task 6: `escape closes innermost only`.

---

### Task 1: Tooling, tokens, the font, and CI with component and browser tests

**Files:**
- Modify: `package.json`
  - `name` becomes `"icecream-frontend"`.
  - Add `react-router-dom@6`, `openapi-fetch`, `@fontsource-variable/archivo`.
  - Add dev dependencies `jsdom`, `@testing-library/react`, `@testing-library/user-event`, `@testing-library/jest-dom`, `axe-core`, `@playwright/test`, `@axe-core/playwright`, `openapi-typescript`.
  - Add scripts `e2e`, `gen:api`, `contract:pull` and `check:addresses`.
- Modify: `vite.config.ts:17-20`: `environment: "jsdom"`, `include: ["src/**/*.test.{ts,tsx}"]`, `setupFiles: ["src/test/setup.ts"]`.
- Modify: `.github/workflows/test.yml`. After `npm test`, add these steps:
  - `npx playwright install --with-deps chromium`
  - `npm run build`
  - `npm run check:addresses`
  - `npm run e2e`

  Nothing is deployed and no image is built.
- Create:
  - `src/test/setup.ts`
  - `src/styles/tokens.css` (DESIGN.md's colours, type and sizes as `--ink`, `--line` … custom properties, the names as in `index.html:12-28`, without the mock-only `--mock` and `--mock-ink`)
  - `src/styles/base.css` (body, focus ring, `.sr` visually hidden, reduced motion)
  - `scripts/check-no-outside-address.mjs`
  - `playwright.config.ts` (`webServer: npm run preview`, Chromium, viewports 1280 and 390)
  - `e2e/smoke.spec.ts`
- Modify: `src/main.tsx` (import `@fontsource-variable/archivo`, `tokens.css`, `base.css`).

**Interfaces:**
- `check-no-outside-address.mjs` scans `dist/` for `https?://` and fails on any host except these:
  - `example.com` and its subdomains (placeholders);
  - `www.w3.org` (SVG namespaces).

- [ ] **Step 1: Install and configure.** `npm install`, then run `npm run typecheck && npm test`. Expected: the 24 existing tests pass in jsdom.
- [ ] **Step 2: Write the failing checks.**
  - A component test, `tokens.test.tsx`: `getComputedStyle(document.documentElement).getPropertyValue("--ink")` is `#14202B` once `tokens.css` is loaded.
  - A smoke Playwright test that opens `/` and finds the app root.
  - Put a `https://fonts.googleapis.com` string into a scratch file in `dist/`, and `npm run check:addresses` must fail; then remove it.
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run all five commands.** Expected: PASS, and `npm run check:addresses` prints `0 outside addresses`.
- [ ] **Step 5: Commit.** `Add tokens, the self-hosted font, the address check, and component and browser tests in CI`.

### Task 2: The typed API client from the contract

**Files:**
- Create:
  - `contract/openapi.json` (copied by `npm run contract:pull` from `../icecream-backend/contract/openapi.json`)
  - `src/api/schema.d.ts` (generated by `npm run gen:api`, committed)
  - `src/api/http.ts`
  - `src/api/contract.test.ts`
- Modify: `src/api/client.ts`. Its existing functions stay for `/legacy`, and its 401 handler (`:9`, `:23`) moves into `http.ts` and is shared.

**Interfaces:**
- `api = createClient<paths>({ baseUrl: import.meta.env.VITE_API_BASE_URL ?? "", credentials: "include" })`, with a middleware that calls the handler registered by `setUnauthorizedHandler` on every 401 except `POST /api/auth/login`.
- `type ApiError = components["schemas"]["ErrorBody"]`.
- `errorMessage(e: ApiError | undefined, fallback: string) -> string`.

- [ ] **Step 1: Write the failing tests.**
  - `contract.test.ts`: running `openapi-typescript` on `contract/openapi.json` in memory gives exactly `src/api/schema.d.ts`. This is the test that fails when code and contract differ.
  - With `fetch` mocked:
    - a 401 on `GET /api/auth/me` calls the handler once;
    - a 401 on login does not call it;
    - a 422 body's `fields` reach the caller;
    - 403, 409, 502 and 503 give `errorMessage` equal to the body's `message`.
  - `typecheck` fails if `api.GET("/api/teams/{team_id}/rules")` is called without `params.path.team_id`. Write this as a `// @ts-expect-error` line in the test.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Type the API client from the backend contract`.

### Task 3: Tags, help, the strip, the menu and the confirm dialog

**Files:**
- Create in `src/components/common/`:
  - `Tooltip.tsx`, `Tag.tsx`, `Help.tsx`, `RuleStrip.tsx`, `RuleMenu.tsx`, `Confirm.tsx`
  - `texts.ts`: every tag, state and help text, copied from the mock
  - matching `.css` files, taken from the mock's selectors: `.mk` and `#tip` (`index.html:142-147`), `.help` (`:209`), `.strip` (`:108-141`), `.menu` (`:242-246`), `dialog` (`:361-366`)
- Create: `src/components/common/*.test.tsx`, `src/components/common/Gallery.test.tsx`

**Interfaces:**
- `Tag({ kind: Problem | "not_checked" | "migrated" | "rule_deleted" | "fixed", fixedText?: string, label?: string })`. The `Problem` values are the contract's.
- `Help({ topic: "cycles" | "events" })`
- `Tooltip({ text, children })`. It shows on mouseenter and on focus, hides on Escape, mouseleave and blur. It uses one `role="tooltip"` element linked by `aria-describedby`, and the same text sits in a `.sr` span.
- `RuleStrip({ variant: "card" | "lane" | "hero" | "mini", schema: "v1" | "v2", title, href, state?: State, marks?: ReactNode, count?: number, actions?: ReactNode })`.
  - The format box shows only `v1` or `v2`.
  - The title is a link to `href`.
  - A `lane` card of schema v1 has the v1 bar across its top (RU-4).
- `RuleMenu({ onEdit?, onDelete? })`. A `button[aria-haspopup=menu]` opens `role=menu` with `menuitem`s "Edit" and "Delete rule" (`.danger`).
  - Arrow keys move between items.
  - Escape closes the menu and returns focus to the button (FR-9).
- `Confirm({ open, title, body, confirmLabel, cancelLabel = "Keep it", onConfirm, onCancel })`, on the native `<dialog>`. Focus returns to the opener.
- State names in `texts.ts` (`app.js:33-42`):

| State | Name |
|---|---|
| `delete_first` | "Delete first" |
| `fix_noise_first` | "Fix the noise first" |
| `review_first` | "Review first" |
| `ready_to_migrate` | "Ready to migrate" |
| `migrated` | "Migrated" |
| `v2_delete` | "V2, should be deleted" |
| `v2_better_message` | "V2, needs a better message" |
| `v2_not_checked` | "V2, not checked by the model" |
| `v2` | "V2" |
| `deleted` | "Deleted" |

- [ ] **Step 1: Write the failing tests.**
  - One test for each tag: its visible name, and its tooltip text equal to the mock's on hover and on focus. The `.sr` text is the same.
  - Cycles and Events help show the mock's texts.
  - `strip renders HTML as text`: the title `<img src=x onerror=alert(1)>` appears as text, and no `img` is in the DOM.
  - The strip shows `v1` or `v2` and never the UID.
  - Menu: keyboard open, arrows, Escape, focus returned.
  - Confirm: Escape cancels and focus is returned.
  - `Gallery.test.tsx` renders every part in every variant, and `axe-core` reports no violations (contrast is checked in Task 4's browser test).
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `npm run typecheck && npm test`.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add tags, help, the rule strip, the menu and the confirm dialog`.

### Task 4: The page frame, addresses, the top bar and the team header

**Files:**
- Replace: `src/App.tsx` with `src/routes.tsx`. The old `App.tsx` moves to `src/legacy/LegacyApp.tsx`, served at `/legacy/*`.
- Create in `src/frame/`:
  - `AppShell.tsx`, `TopBar.tsx`, `TeamLayout.tsx`, `TeamHeader.tsx`
  - `RequireSession.tsx`, `NotBuilt.tsx`
  - their `.css` files from the mock (`header.topbar` `index.html:60-70`; `.thead`, `.acts`, `.resume` `:72-73`, `:239`; `.tabbar` `:74-80`)
- Create: `src/frame/*.test.tsx`, `e2e/frame.spec.ts`, `e2e/fixtures.ts` (the `page.route` answers for `/api/auth/me`, `/api/teams`, `/api/teams/{id}`)

**Interfaces:**
- **Routes** (technical plan, "Frontend"):
  - `/sign-in`
  - `/teams`
  - `/teams/:teamId/{overview,plan,alerts,rules,history,migrate,new}`
  - `/rules/:uid`, `/alerts/:alertId`, `/edit/:uid`
  - `/legacy/*`
  - `/` redirects to `/teams`.

  Every page except `/sign-in` is inside `RequireSession`. Until its task builds a page, it shows `NotBuilt`.
- **`RequireSession`** calls `GET /api/auth/me` once per load. On 401 it navigates to `/sign-in?next=<encoded path+search>`. The global 401 handler does the same, and does it once.
- **`TopBar`** (FR-1, `app.js:625-635`), in order:
  - the logo;
  - a **Teams** link;
  - the team switcher (`select`, every team from `GET /api/teams`; a change navigates to `/teams/:id/overview`);
  - the page name;
  - a **The V2 standard** button;
  - the login from `/api/auth/me`;
  - **Sign out**, which calls `POST /api/auth/logout` and goes to `/sign-in`.
- **`TeamHeader`** (FR-2, FR-5):
  - **Buttons:** **Migrate rules** (`/teams/:id/migrate`) and **New v2 rule** (`/teams/:id/new`) sit in the same place on every team page. There is no Edit v2 rule button.
  - **Tabs:** **Overview**, **Action plan**, **Alerts**, **Rules**, **History**, as `role=tablist` links.
  - **Tab numbers:** Alerts and Rules show a number only when the props carry one.
  - **Filters:** week and application show on Overview, Action plan and Alerts only, kept in the query string (`?week=&app=`), so Back, Forward and reload keep them (FR-6).
  - The unfinished-work bar (`.resume`) is left for ICE-18.

- [ ] **Step 1: Write the failing tests.**
  - Component tests:
    - the top bar's parts and order;
    - the switcher navigates;
    - the header shows the two buttons on all five tabs;
    - the filters appear on three tabs only;
    - `401 mid-page goes to sign-in with next`.
  - Playwright tests:
    - open `/teams/checkout/alerts?week=2026-08-17`, then go Back, Forward and reload; the address and the selected tab stay;
    - an address without a session goes to `/sign-in?next=...`;
    - `frame at 390px`: `document.scrollingElement.scrollWidth <= 390`, and every tab and button is visible;
    - `@axe-core/playwright` reports no violations on `/teams/checkout/overview`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all five commands.** Expected: PASS. `/legacy` still loads a folder on the local stack.
- [ ] **Step 5: Commit.** `Add the page frame with addresses, the top bar and the team header`.

### Task 5: The sign-in page

**Files:**
- Modify: `src/components/LoginForm.tsx` (restyled with `.login`, css `index.html:175-177`)
- Create: `src/pages/SignIn.tsx`, `src/pages/SignIn.test.tsx`, `e2e/sign-in.spec.ts`

**Interfaces:**
- **Page content** (`app.js:643-651`): `h1` "Sign in"; fields "Username" and "Password"; a "Sign in" button; errors in `.error[role=alert]`.
- **An empty field:** "Enter your username and password.", with no request.
- **A 401:** the approved wrong-account text.
- **A 502:** the approved unreachable text.
- **Success:** go to `safeNext(next)`.
- `safeNext(next: string | null) -> string`:
  - returns `next` only when it starts with `/` and not `//` or `/\`, and parses as same-origin;
  - otherwise returns `/teams`.

- [ ] **Step 1: Write the failing tests.**
  - Component tests:
    - an empty username, an empty password, and both empty: no `fetch` call, and the empty text shows;
    - a 401 keeps the page and shows the text;
    - a success navigates.
  - `test_next_only_inside_site`: `safeNext` on `/teams/x/rules?state=migrated` gives the same address; on `//evil.example`, `https://evil.example`, `/\evil.example`, `javascript:alert(1)` and `null` it gives `/teams`.
  - Playwright: open `/teams/checkout/rules` without a session, sign in (mocked 200), and arrive at `/teams/checkout/rules`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all five commands.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the sign-in page`.

### Task 6: The V2 standard drawer

**Files:**
- Create: `src/components/StandardDrawer.tsx`, `src/components/standardText.ts`, `src/components/StandardDrawer.test.tsx`, `e2e/drawer.spec.ts`
- Modify: `src/frame/TopBar.tsx` (the button opens it), `src/frame/AppShell.tsx` (it renders once, on every page)

**Interfaces:**
- **The drawer:** a native `<dialog class="drawer">`, `min(480px, 100vw)` wide, titled "The V2 standard" (`index.html:480-502`, css `:367-372`).
- **Group "Needed to finish phase 1":** six items.
  - "Say what failed, where, and by how much"
  - "Report a problem, never a status"
  - "Don’t send what your own dashboard hides"
  - "Use real names"
  - "Fire once, clear once"
  - "Severity passes the wake-up test"
- **Group "Phase 2, after every alert is on V2":** two items, "State the impact as what users see" and "Give a runbook".
- **Each item:** the mock's paragraph, one "Not this" example and one "This" example.
- "Don’t send what your own dashboard hides" stays: ST-2 and the mock restored it on 2026-12-02. ICE-10's line "is not there" is stale.
- **Behaviour:** closing it with Escape or its close button returns focus to the opener, and the page behind keeps its state.

- [ ] **Step 1: Write the failing tests.**
  - The title, both groups and all eight item titles exactly.
  - It opens from the top bar on the sign-in-free pages and on `/teams/:id/rules`.
  - Type into an input on the page behind, open and close the drawer, and the typed value is still there.
  - Focus returns to the V2 standard button.
  - `escape closes innermost only`: with a `RuleMenu` open inside a test page, the first Escape closes the menu and keeps the drawer, and the second closes the drawer.
  - Playwright: axe on a page with the drawer open.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all five commands.** Expected: PASS.
- [ ] **Step 5: Commit.** `Add the V2 standard drawer`.

## Not in this plan

- **Tab numbers, the week and application data, and the unfinished-work bar.** They come with ICE-14 and ICE-18; the header takes them as props now.
- **Teams, Rules, the rule page and the folder page (ICE-11).** Their routes show `NotBuilt` until then.
- **Keeping the frontend's copy of `contract/openapi.json` in step with the backend's.** That's manual (`npm run contract:pull`). A drift between the two repositories is caught only when someone pulls.
