# Handoff: Icecream, 2026-12-04 → next session

**Next session's job:** build the 10 approved V2-acceleration improvements. Three things come first, in this order:

1. **Finish and merge `lane/migrate-simpler` and `lane/cant-fire`.** They are built, reviewed, and in fix round 1. Then restart the demo backend.
2. **Seed the five cloud teams** next to the current sample.
3. **Finish the spec and plans for the 10 improvements.** Get Yarin's approval of their texts, then build them with subagent-driven development, in parallel lanes where the plans allow.

Reports from this session are copied to `icecream-backend/.superpowers/handoff-2026-12-04/` (git-ignored). The scratchpad they came from may be gone.

## Binding rules (Yarin; see also memory)

- **Pushing**
  - No push to any origin until Yarin approves. Local branches and commits only.
  - Local `--no-ff` merges into the icecream repos' main are OK.
  - Never touch dev/main of the existing repos, or Segev's branches.
- **Scale**
  - The V1 pipeline is **12M alerts per 24h** (about 84M a week).
  - Every new computation over alerts uses ES aggregations (composite/date_histogram with `after_key`) or set-based SQL, with bounded memory and batched writes. Never Python loops over alert documents.
  - Each task that touches alerts states its query shape and its cost at 84M docs a week, plus a measured synthetic-load check.
  - Seed data stays small: "dont make the teams real scale just make sure the code covers it".
- **Ponytail mode is on:** the smallest complete change; reuse before adding; no new layers.
- **The operator is forced.** The server sets `Appchi-$operator` from the team's admin mapping (`team_operators`, schema `v2`, first by position). It is never asked for and never chosen by the model or a user. A team with no mapping gets no card, and the assistant says an admin must map one. Several v1 operators map onto one v2 operator.
- **No "guess" in model text.** The assistant puts the **best-fit value** on the card as a draft and says which of the alert's values it comes from. If nothing fits at all, it tells the user which of the alert's values shows it. A test forbids "guess" in model-facing text.
- **Texts.** Every new screen or model text needs Yarin's approval (English, plus Hebrew wherever the assistant has Hebrew; Icecream's main screens are English only). Collect texts in one list and ask once.
- **Examples:** generic, Kafka-style examples only. Get example lists approved.
- **Tests**
  - Browser tests run **headless**. Open a visible browser only when he asks to see something.
  - Run frontend e2e with `CI=1`, so Playwright never reuses another worktree's server on ports 4173-4175.
- **Ports and processes**
  - Ports :3000, :5180, :8000 and :8200 are Yarin's demo. Stop only processes you started, by their PID.
  - Never stop the shared Grafana (:3400), SQL, ES or Prometheus containers.
- **Secrets**
  - Never print secrets. Read them into a variable or a single process's environment.
  - The model key is the `KEY=` line of `anthropic-key.env`.
  - The Grafana admin password is `icecream-frontend/e2e-live/helpers.ts` ADMIN.
  - The SQL password comes from `docker inspect alerts-bi-sqlserver` (`MSSQL_SA_PASSWORD`).
- **Admin against Icecream:** `SQL_DATABASE=icecream_local ADMIN_REGISTRY_PATH=` plus `--database icecream_local`.

## State of the repos (local)

| Repo / worktree | Branch | State |
|---|---|---|
| icecream-backend | main `2cfb780` | Includes EA-1 (OpenAI /v1 + tools), EA-4 security fixes, the eval set (`evals/assistant/`) and the relaxed asks check |
| icecream-frontend | main `94e4c1a` | Includes EA-3, EA-4, the Hebrew fixes (messages on the right, LTR runs, one direction per answer) and the "@" mention |
| `worktrees/icecream-backend-migrate` | `lane/migrate-simpler` | Built and reviewed; fix round 1 committed (up to `b04510a` or later). **Not merged.** |
| `worktrees/icecream-frontend-cantfire` | `lane/cant-fire` | Can't fire tag; contract synced from backend `b04510a`. **Not merged.** |
| `worktrees/alerts-bi-design-assistant` | `feat/icecream-assistant-design` | The v2-acceleration spec: `docs/superpowers/specs/2026-12-04-v2-acceleration-design.md` |
| `worktrees/icecream-backend-v2acc`, `worktrees/icecream-frontend-v2acc`, `worktrees/alerts-bi-admin-v2acc` | `plan/v2-acceleration` | Plans `docs/superpowers/plans/2026-12-04-v2-acceleration-<repo>.md` |
| `worktrees/alerts-bi-admin-icecream` | `feat/icecream` | Engine base for admin work |

**Planning state** (details in `v2acc-plan-report.md` in the handoff folder):

| Document | Commit | State |
|---|---|---|
| Spec | `8013cdd` | Done: the smallest version of each improvement, rulings R-1 to R-20, and **51 texts for approval**. `check_docs.py` has not been run on it yet. |
| alerts-bi-admin plan | `8d45131` | Done, 4 tasks: migration 028, the parity aggregation, the parity step in the weekly run, and a measured check at 2M docs |
| icecream-backend plan | `07fb315` | Done, 12 tasks |
| icecream-frontend plan | `bfdd6d7` | **Unfinished:** a 9-task outline marked "STATUS: draft, unfinished". Write the steps for each task before building it. |

## Step 1: finish migrate-simpler and cant-fire

**What it does (approved):**
- The assistant proposes the migration card in its first answer, with best-fit drafts. The operator is forced.
- A rule whose query can never fire gets the `cant_fire` problem, which puts it in the Delete lane on every screen, tagged "Can't fire". The explanation: "The query can never meet its condition, so this rule never alerts. Delete it, or fix the query before you migrate it."
- The sample rules got realistic queries that never fire. Two rules stay dead on purpose: `coupon-service-errors` (checkout) and `snapshot-size-jump` (data).
- The sample is still 71 rules, 10 folders, 6 teams and 9 migrations.

**Fix round 1 contents:**
- `vector(1)` and other always-true constants are not "Can't fire".
- Crash hardening of `icecream/cant_fire.py`:
  - unknown evaluators;
  - recursion caps;
  - each ref evaluated once, under one global budget.
- The forced operator.
- The best-fit wording.
- The action plan's application filter applies to dead rules, and lane totals agree with the cards when no week is chosen.
- The eval case changes: M1, M5, U3, D1 and D2, plus the grader fixes.

**Fix round 1 status at handoff:**
- **Commits.** Backend `lane/migrate-simpler`: `2fd472e`, `4d86cc9`, `d4431da`, `6810ba0`, `4a18f5e`, `b04510a`. Frontend `lane/cant-fire`: `e1e1c49`. Both worktrees are clean.
- **Gates passed:**
  - backend: ruff, format and mypy; pytest 2149 passed, 32 skipped;
  - frontend: typecheck; vitest 1913; `CI=1` e2e 406 passed, 9 skipped; addresses 0; `dist/` clean.
- **Not run:**
  - `e2e-live` against the stack;
  - the eval rerun: 30 committed cases, about 33 turns, on the Anthropic key.
- **Needs Yarin's confirmation:** four model texts changed to remove "guess" without his verbatim approval. The main one is the prompt line "Never guess a rule's contents." → "Never invent a rule's contents."; the other three are tool descriptions. All four are listed in `migrate-cantfire-report.md`.

**To do:**
1. Read `migrate-cantfire-report.md` (its "Fix round 1" section) and `migrate-cantfire-review.md`.
2. Get Yarin to confirm the four "guess" → "invent" texts.
3. Run what did not run:
   - `e2e-live` headless;
   - the eval, once.
4. Dispatch a **scoped re-review** of the fix-round diff (from the base before `2fd472e` to HEAD). It checks the review findings (I1 always-true, the minors), the three security items, the forced operator, and the absence of "guess".
5. Merge `lane/migrate-simpler` into backend main and `lane/cant-fire` into frontend main, with `--no-ff`.
6. **Restart the demo backend** with the assistant on:

   ```bash
   cd icecream-backend
   LLM_API_KEY="$(sed -n 's/^KEY=//p' ../anthropic-key.env)" ASSISTANT_ENABLED=true \
     LLM_BASE_URL=https://api.anthropic.com/v1/ LLM_MODEL=claude-opus-5-5 \
     CORS_ORIGIN="http://localhost:5180,http://127.0.0.1:5180" \
     ~/.venvs/poetry231/bin/poetry run python -m icecream
   ```

   - The current :3000 process was started by the previous session (PID 23500 when this was written). Stop it only by that PID, and only if it is still that process.
   - The frontend :5180 is a Vite dev server, started with `ASSISTANT_ENABLED=true npm exec vite -- --port 5180 --strictPort --host 127.0.0.1`. It picks up merges by itself.
   - If the demo is down (it ran from the previous session), start all three:
     - frontend, from `icecream-frontend`: `ASSISTANT_ENABLED=true npm exec vite -- --port 5180 --strictPort --host 127.0.0.1`;
     - backend: the command above;
     - admin on :8200, from `worktrees/alerts-bi-admin-icecream`: `SQL_DATABASE=icecream_local ADMIN_REGISTRY_PATH= ADMIN_SECRET="$(openssl rand -hex 32)" ~/.venvs/poetry231/bin/poetry run alerts-bi-admin serve --database icecream_local`.

**Open question for Yarin:** checkout maps two v2 operators (`Appchi - checkout`, `Appchi - cart`). The ruling is to use the first by position, and it is recorded in the ledger. Confirm it if he raises it.

## Step 2: seed five cloud teams (approved)

Add them **next to** the current sample, without replacing it. All five are Grafana sources (`provider="grafana"`, with `alert_rule_url`). Storage & Virtualization was dropped.

| Team | v1 operators → v2 operator | What it covers |
|---|---|---|
| Streaming Platform | `STREAMING`, `kafka-ops`, `nifi_svc` → `Appchi - streaming` | Kafka brokers, under-replicated and offline partitions, consumer lag, ISR shrink, broker disk, request latency; NiFi backpressure, processor errors, node disconnected, heap, content repository |
| Compute | `COMPUTE`, `vm-ops` → `Appchi - compute` | Linux and Windows VMs: CPU, memory, filesystem 90%, node down, clock drift, swap, Windows service stopped |
| OpenShift Platform | `OCP_PLATFORM`, `ocp-ops` → `Appchi - openshift` | Node NotReady, CrashLoopBackOff, PVC almost full, etcd leader changes, API server latency, certificates expiring, ingress 5xx, cluster operator degraded |
| Object Storage (S3) | proposal: `S3_OPS`, `objstore` → `Appchi - storage` | Bucket 4xx/5xx and throttling, request latency, replication lag, quota near full |
| LLM Platform (LLM API) | proposal: `LLM_API`, `llm-ops` → `Appchi - llm` | Error rate, latency, rate limits, token usage, provider timeouts |

- **The S3 and LLM rows are proposals.** Yarin named the domains only. Confirm the names and operators with him before seeding.
- **Mix:**
  - Streaming is about 40% migrated, with flapping consumer lag, a generic "Kafka alert" message, and an "alive" heartbeat.
  - Compute is mostly v1: generic messages and a stuck disk-full alert.
  - OpenShift is mostly v2.
  - S3 and LLM are your call; give them a realistic mix.
  - Include some problems the weekly run detects.
- **Size:** about 40 Grafana rules in about 9 folders, and a few thousand alert rows per team per week. Seed 4 weeks (2 to 30 Nov 2026), and run the **2 latest weeks of every team** through the weekly engine with the model, then publish.
- **Tools:** extend the existing seeders, `icecream-backend/local/seed_data.py` and `alerts-bi-admin scripts/load_icecream_mock_alerts.py`. The latter is append-only under an id prefix.
- **Tests:** live tests pin the old sample (71/10/6/9, `SAMPLE_WEEK`). Keep them passing, and update them only where the new teams change totals.

## Step 3: the 10 improvements (approved: "1-10 approved, add all improvements")

1. Pre-filled migration drafts after every weekly run. These are deterministic evidence steps with no model call, one draft per rule.
2. Migrate a whole folder in one go: a checklist over the drafts and **Create selected**.
3. Ready-made fixes for the weekly problems:
   - generic message → a drafted message;
   - flapping → a `for` duration;
   - stuck → no-data and resolve settings;
   - heartbeat, hidden in panel and can't fire → bulk delete.
4. Prove v2 before deleting v1: compare each v1/v2 pair in the weekly run; after 2 clean weeks, suggest deleting v1.
5. Predictive progress: the change per week, "done by …", the top action, and an assistant `team_progress` tool.
6. Drift and regression checks: new v1 rules after the team starts migrating, and v2 rules that lose a required label.
7. Open on the draft: the panel shows the prepared card with no chat round and no model call.
8. Team conventions: a correction repeated twice becomes a suggested team default, which an admin approves.
9. The assistant reuses the weekly model's verdicts.
10. Weekly digest: the content plus a webhook sender behind a setting, OFF by default.

**Guardrails:** nothing writes to Grafana without a person's click and their folder Edit permission. The only unattended option is an admin per-team switch for fully evidenced drafts, OFF by default.

**Flow:**
1. Finish the spec and plans if they are partial.
2. Run the plans' self-review.
3. Send Yarin the "Texts for approval" list in one message. Use English and Hebrew where the assistant shows the text.
4. Build with `superpowers:subagent-driven-development`, one ledger per plan. Run the lanes in parallel only where the plan says they don't share files.
5. Run every gate. For anything touching alerts, run the measured scale check.
6. Make local merges. Ping Yarin when each improvement lands.

## Smaller open items

- **Deferred minors:**
  - A full tray announces its limit twice: `Panel.tsx`, the `mentionList.full` branch.
  - No `aria-expanded` on the "@" textarea, because axe rejects it. "+ Context" stays the accessible route.
- **For people before the assistant is switched on:**
  - a VoiceOver/NVDA pass;
  - the production keys in `deploy/openshift`;
  - a check against a real Enterprise Grafana for the data-source permission path.
- **Admin:**
  - weekly enrollment for SQL teams (no route sets `weekly_enabled`);
  - checkout's second v2 operator, from the sample.
- **Push:** still waiting for Yarin's approval.
