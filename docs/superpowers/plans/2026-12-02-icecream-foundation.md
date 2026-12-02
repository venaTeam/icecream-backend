# Icecream foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Icecream buildable and runnable locally. The admin weekly run calls Claude with the Anthropic key, both new repositories run their tests in CI, and a Docker Desktop stack with Grafana 12 holds editable test rules.

**Architecture:** Admin gets a second `LlmClient` adapter (official `anthropic` SDK) chosen by `LLM_PROVIDER`, on a local branch that also merges admin `main` into `dev`. icecream-backend becomes the `icecream` package under Poetry. Both new repositories get a GitHub Actions workflow that runs tests only. The local stack reuses admin's SQL Server and Elasticsearch containers, adds Grafana 12.3.0 and Prometheus, and seeds them through Grafana's HTTP API, so the rules stay editable.

**Tech Stack:** Python 3.12, Poetry 2.3.1, pytest, ruff, mypy (strict), respx, `anthropic` Python SDK, FastAPI. React 18, TypeScript, Vite, Vitest, Node 22. Docker Desktop: `grafana/grafana:12.3.0`, `prom/prometheus:v2.50.1`, `mcr.microsoft.com/mssql/server:2022-CU14-ubuntu-22.04`, `docker.elastic.co/elasticsearch/elasticsearch:8.15.0`. GitHub Actions.

**Spec:** Yarin's decisions of 2026-12-02 (this session), the changes in
`alerts-bi-design` branch `feat/icecream-assistant-design`, file
`docs/superpowers/specs/2026-12-02-icecream-plan-changes.md`, and the technical plan and spec on
`origin/icecream/spec` (`docs/icecream-technical-plan.md`, `docs/icecream-spec.md`). Read them with
`git show`; never check out `icecream/*`.

## Global Constraints

- ICE-2 is skipped for now (no production access). Its unknowns stay open; nothing here assumes their answers.
- Never touch `dev`, `main`, `icecream/*` or `epics/*` of the existing repositories. Admin work happens in a new worktree on the local branch `feat/icecream`. Nothing is pushed except to `venaTeam/icecream-backend` and `venaTeam/icecream-frontend`, and only after Yarin's OK (Task 7).
- Never print, log or commit a key or token. The Anthropic key is read from `migration-ui-backend/.env` (`LLM_API_KEY`) into an untracked env file only.
- Admin invariants: no edit to applied migrations, prompt text, `PROMPT_VERSION`, `response_json_schema()`, the expected-results oracle, or the LLM retry and audit behavior. The journal hashes `response_json_schema()`, so that function must not change.
- Python 3.12+, Poetry 2.3.1 with a committed `poetry.lock`, pytest, ruff, strict mypy (admin's AGENTS.md; the technical plan's constraints).
- CI runs tests only: lint, types and tests. No image build and no registry push.
- Local Grafana is `grafana/grafana:12.3.0` on `127.0.0.1:3400`. `assistant-grafana` keeps `127.0.0.1:3300` and is not touched.
- Model: `claude-opus-5-5` unless Yarin names another one.

## Review Focus

1. An unset `LLM_PROVIDER` must leave today's OpenAI path exactly as it is (Task 2, `test_default_provider_is_openai`).
2. The key must never reach an exception message, attempt metadata or a log (Task 2, `test_errors_do_not_contain_key`; Task 6, `test_seed_never_prints_token`).
3. A response cut off at `max_tokens` must count as a failed attempt, never as a partly accepted batch (Task 2, `test_max_tokens_is_incomplete`).
4. Dropping `maxLength` from what Claude sees must not drop the 1,000-character check. The pipeline's own check rejects the batch, and the journaled schema hash stays the same (Task 2, `test_schema_for_claude_drops_only_maxlength`).
5. Running the seed again on a Grafana that already has the rules updates them, with no duplicates and no 409 crash (Task 6, `test_seed_is_idempotent`).

---

### Task 1: Admin worktree with `main` merged into `dev`

**Files:**
- Create: worktree `/Users/yarin/GitProjects/alerts-bi-namespace/worktrees/alerts-bi-admin-icecream`, branch `feat/icecream`

**Interfaces:**
- Produces: an admin tree at migration `022_long_key_fields`, with `LlmConfig.concurrency` (from `main`). Tasks 2 and 3 build on it.

- [ ] **Step 1: Install Poetry 2.3.1 beside the installed 1.8.3.** Run `python3.12 -m venv ~/.venvs/poetry231 && ~/.venvs/poetry231/bin/pip install poetry==2.3.1`. Below, `poetry` means `~/.venvs/poetry231/bin/poetry`. Expected: `poetry --version` prints `2.3.1`.
- [ ] **Step 2: Create the worktree.** In `alerts-bi-admin`, run `git fetch origin && git worktree add -b feat/icecream ../worktrees/alerts-bi-admin-icecream origin/main && git -C ../worktrees/alerts-bi-admin-icecream branch --unset-upstream`. The current checkout is not touched.
- [ ] **Step 3: Merge `origin/dev` (7 commits) into the branch.** Run `git merge --no-ff origin/dev`. Resolve conflicts by keeping both sides' behavior, and stop and report any conflict outside CI files. Expected: `alembic` heads show `022_long_key_fields`.
- [ ] **Step 4: Run the unit tests.** Run `poetry install && poetry run pytest tests/engine/unit tests/unit -q`. Expected: all pass. If one fails on `origin/main` too, record it as already broken and continue.
- [ ] **Step 5: Commit the merge** (already made by `git merge`) and record the head with `git log -1 --oneline`.

### Task 2: `AnthropicLlmClient` in the admin engine

**Files:**
- Create: `src/engine/llm/anthropic_client.py`
- Modify: `src/engine/config/llm.py` (`LlmConfig`, `load_llm_config`), `src/engine/run/orchestrator.py:96-106` (`select_llm_client`), `pyproject.toml`, `poetry.lock`, `.env.example` (`LLM_PROVIDER` line), `src/engine/llm/__init__.py` (export)
- Test: `tests/engine/unit/test_anthropic_client.py`, `tests/engine/unit/test_config.py` (add `LLM_PROVIDER` to its env list at line 39)

**Interfaces:**
- Consumes: `LlmClient`, `Completion`, `LlmTransportError` (`src/engine/llm/client.py`); `response_json_schema()` (`src/engine/llm/response.py`); `LlmConfig`.
- Produces:
  - `LlmConfig.provider: str = "openai"`, read from `LLM_PROVIDER`. Allowed values: `"openai"` and `"anthropic"`; anything else raises `ValueError("LLM_PROVIDER must be openai or anthropic")`.
  - `class AnthropicLlmClient`, with `requires_audit = True`, `model_version: str`, `__init__(self, config: LlmConfig, client: Any | None = None)` and `complete(self, *, system_prompt: str, request_text: str, batch_id: str, attempt: int) -> Completion`.
  - `def schema_for_claude() -> dict[str, Any]`.

- [ ] **Step 1: Add the dependency.** Run `poetry add "anthropic>=1,<2"` (if no 1.x is published, take the newest 0.x and pin `<1`). Expected: `poetry.lock` updated, `poetry check` passes.
- [ ] **Step 2: Write the failing tests.** The fake client is a `types.SimpleNamespace` whose `messages.create(**kwargs)` records `kwargs` and returns `SimpleNamespace(model=..., stop_reason=..., content=[SimpleNamespace(type="text", text=...)], usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=3))`. Config uses `api_key="sk-test-SECRET"` and `model="claude-opus-5-5"`.
  - `test_request_shape`: `kwargs` has `model == "claude-opus-5-5"` and `system == <system_prompt>`; `messages == [{"role": "user", "content": <request_text>}]`; `output_config == {"format": {"type": "json_schema", "schema": schema_for_claude()}}`; `cache_control == {"type": "ephemeral"}`; no `"temperature"` key; `max_tokens == 16000` when `max_completion_tokens` is None, else that value.
  - `test_success_returns_text_and_metadata`: with `stop_reason="end_turn"`, the result is `Completion(text, {"model": ..., "finish_reason": "end_turn", "input_tokens": 10, "output_tokens": 5, "cached_tokens": 3})`.
  - `test_max_tokens_is_incomplete`: `stop_reason="max_tokens"` raises `LlmTransportError` with `.kind == "incomplete"` and `.response_text` set.
  - `test_refusal_is_refusal`: `stop_reason="refusal"` gives `.kind == "refusal"`.
  - `test_empty_text_is_empty`: whitespace-only text gives `.kind == "empty"`.
  - `test_timeout_and_status_errors`: when `create` raises `anthropic.APITimeoutError`, `.kind == "timeout"`; when it raises `anthropic.APIStatusError` with header `retry-after: 7`, `.kind == "transport"` and `.retry_after == 7.0`.
  - `test_errors_do_not_contain_key`: for every error case above, `"sk-test-SECRET"` is not in `str(exc)`, `exc.metadata` or `exc.response_text`.
  - `test_schema_for_claude_drops_only_maxlength`: `schema_for_claude()` has no `"maxLength"` key at any depth. Removing every `maxLength` key from `response_json_schema()` gives exactly `schema_for_claude()`. `response_json_schema()["properties"]["verdicts"]["items"]["properties"]["justification"]["maxLength"] == 1000`, i.e. unchanged.
  - `test_default_provider_is_openai` (in `test_config.py`): with `LLM_PROVIDER` unset, `load_llm_config().provider == "openai"`, and `select_llm_client` returns an `OpenAiLlmClient` when the model is enabled. With `LLM_PROVIDER=anthropic` it returns an `AnthropicLlmClient`. `LLM_PROVIDER=gpt` raises `ValueError`.
  - `test_anthropic_needs_no_base_url`: provider `anthropic` with `LLM_BASE_URL` empty constructs the client, and `LLM_MODEL` empty raises `ValueError("LLM_MODEL is required to call the model")`.
- [ ] **Step 3: Run the tests.** `poetry run pytest tests/engine/unit/test_anthropic_client.py tests/engine/unit/test_config.py -q`. Expected: FAIL (import error).
- [ ] **Step 4: Implement.**
  - The SDK client: `anthropic.Anthropic(api_key=config.api_key or None, base_url=config.base_url or None, timeout=config.timeout_ms / 1000, max_retries=0)`. `max_retries=0` for the same reason as the OpenAI adapter's docstring: the pipeline owns retries.
  - Retry-after parsing: the same rule as `openai_client._retry_after`, delta-seconds only.
  - Text: join the `text` blocks; ignore `thinking` blocks.
  - Docstring: one line on why `temperature` is omitted (Claude 4.7+ rejects values below 1) and why `maxLength` is dropped (structured outputs don't support string length; `response.py:78` still enforces 1,000).
  - In `select_llm_client`, branch on `config.llm.provider`.
- [ ] **Step 5: Run the checks.** `poetry run pytest tests/engine/unit -q && poetry run ruff check . && poetry run mypy src`. Expected: all pass.
- [ ] **Step 6: Commit.** `git add -A && git commit -m "feat(llm): add Anthropic adapter selected by LLM_PROVIDER"` (with the Co-Authored-By and Claude-Session lines).

### Task 3: One weekly run on Claude, measured first

**Files:**
- Create: `/Users/yarin/GitProjects/alerts-bi-namespace/worktrees/alerts-bi-admin-icecream/.env` (untracked; `.gitignore` already covers `.env`)

**Interfaces:**
- Consumes: Task 2's `LLM_PROVIDER=anthropic`; the running `alerts-bi-sqlserver` and `alerts-bi-es` containers.

- [ ] **Step 1: Write `.env`.** Copy `.env.example`. Set `ES_URL=http://localhost:9200`, the SQL values for `alerts-bi-sqlserver`, `LLM_ENABLED=true`, `LLM_PROVIDER=anthropic`, `LLM_MODEL=claude-opus-5-5`, `LLM_BASE_URL=` empty, `LLM_MAX_BATCH_SIZE=200`. Copy `LLM_API_KEY` from `migration-ui-backend/.env` with a script that never echoes it: `grep '^LLM_API_KEY=' ../../migration-ui-backend/.env >> .env`. Check with `grep -c '^LLM_API_KEY=.' .env` printing `1`.
- [ ] **Step 2: Set up the database and mock data.** `poetry run alerts-bi-admin db setup`. If ES has no mock alerts for `checkout-api`, generate them with `scripts/generate_mock_alerts.py` (see its `--help`).
- [ ] **Step 3: Estimate before spending.** Run `poetry run alerts-bi-admin run --team checkout-api --fake-llm --database alerts_bi_test` and read from its output how many alerts and batches go to the model. Report the batch count and a cost estimate to Yarin: per batch, the system prompt (cached after the first call) plus up to 200 alerts, at $4 / $20 per million tokens. **Wait for Yarin's OK.**
- [ ] **Step 4: Run live.** `poetry run alerts-bi-admin run --team checkout-api --database alerts_bi_test`. Expected: the run completes. `llm_review_attempts` holds `succeeded` rows with `metadata_json` naming `claude-opus-5-5`, and no attempt fails validation. Report the attempt count, total tokens and cached tokens.

### Task 4: icecream-backend as the `icecream` package under Poetry, with CI

**Files:**
- Move: `app/` → `icecream/` (`git mv`); every `from app` / `import app` in `icecream/` and `tests/`
- Create: `pyproject.toml` `[project]` section and `poetry.lock`; `.github/workflows/test.yml`
- Modify: `pyproject.toml` (`known-first-party = ["icecream", "tests"]`), `Dockerfile` (`COPY icecream ./icecream`, `CMD ["python", "-m", "icecream"]`), `README.md` (run commands)
- Delete: `requirements.txt` (its pins move into `pyproject.toml`)

**Interfaces:**
- Produces: package `icecream` (the current `app` modules, unchanged in behavior). The command `poetry run pytest` passes. `python -m icecream` starts the server.

- [ ] **Step 1: Rename.** `git mv app icecream`, then replace `\bapp\.` and `from app ` imports with `icecream` in `icecream/` and `tests/`. Expected: `grep -rnE '(from|import) app\b' icecream tests` prints nothing.
- [ ] **Step 2: Move to Poetry.** Add `[project]` with `name = "icecream-backend"`, `requires-python = ">=3.12"` and the runtime pins of `requirements.txt` as `dependencies`. Put the dev pins (`pytest`, `respx`, `ruff`, `mypy`) in `[tool.poetry.group.dev.dependencies]`, with `package-mode = false` under `[tool.poetry]`. Run `poetry lock && poetry install`. In the Dockerfile, replace the requirements install with `pip install poetry==2.3.1 && poetry config virtualenvs.create false && poetry install --only main --no-root`, and copy `pyproject.toml` and `poetry.lock` instead of `requirements.txt`. No image is built now. Expected: `poetry run python -c "import icecream.main"` exits 0.
- [ ] **Step 3: Run the checks.** `poetry run ruff check . && poetry run mypy icecream && poetry run pytest -q`. Expected: all pass, with as many tests as before the move (count them before Step 1 with `pytest --collect-only -q | tail -1`).
- [ ] **Step 4: Write `.github/workflows/test.yml`.** Trigger on `push` (all branches) and `pull_request`. One job on `ubuntu-latest`:
  - `actions/checkout@v4`
  - `actions/setup-python@v5` with `3.12`
  - `pipx install poetry==2.3.1`
  - `poetry install`
  - `poetry run ruff check .`
  - `poetry run mypy icecream`
  - `poetry run pytest -q`

  No build or push steps.
- [ ] **Step 5: Validate the workflow locally.** Run `python3.12 -c "import yaml,sys;yaml.safe_load(open('.github/workflows/test.yml'))"` (or `actionlint` if installed). Expected: no error.
- [ ] **Step 6: Commit.** `git add -A && git commit -m "Rename the package to icecream, move to Poetry and add the test workflow"`.

### Task 5: icecream-frontend test workflow

**Files:**
- Create: `.github/workflows/test.yml`

- [ ] **Step 1: Check the seed passes locally.** `npm ci && npm run typecheck && npm test`. Expected: all pass. If a test fails on the seed, report it and stop.
- [ ] **Step 2: Write the workflow.** Trigger on `push` (all branches) and `pull_request`. One job on `ubuntu-latest`:
  - `actions/checkout@v4`
  - `actions/setup-node@v4` with `node-version: 22` and `cache: npm`
  - `npm ci`
  - `npm run typecheck`
  - `npm test`

  No build or deploy.
- [ ] **Step 3: Commit.** `git add .github && git commit -m "Add the test workflow"`.

### Task 6: Local stack with Grafana 12 and seeded rules

**Files:**
- Create: `local/docker-compose.yml`, `local/prometheus.yml`, `local/seed_grafana.py`, `local/README.md`
- Test: `tests/local/test_seed_grafana.py`

**Interfaces:**
- Consumes: `httpx` (already a dependency); the `icecream` package from Task 4.
- Produces:
  - Grafana at `http://127.0.0.1:3400` (admin/admin, local only).
  - Folders `checkout` ("Checkout Platform") and `data` ("Data Platform").
  - Contact points and policy routes `Appchi - Checkout Platform` and `Appchi - Data Platform`. Compliance's `_collect_policy_names` reads receiver names, so these are what the policy picker lists.
  - Per folder, 3 v1 rules and 2 v2 rules with fixed UIDs, plus a service account `icecream-local` with role Admin.
  - `GRAFANA_URL` and `GRAFANA_ADMIN_TOKEN` written into the repository's `.env`. Only those two lines are replaced; other lines are kept.

- [ ] **Step 1: Write the compose file.** Project name `icecream`.
  - `grafana`: image `grafana/grafana:12.3.0`, ports `127.0.0.1:3400:3000`, volume `grafana-data`, `GF_SECURITY_ADMIN_PASSWORD=admin`.
  - `prometheus`: image `prom/prometheus:v2.50.1`, ports `127.0.0.1:9092:9090`, config `local/prometheus.yml` scraping itself, so `up` exists.
  - No SQL Server or Elasticsearch service. `local/README.md` starts admin's (`docker compose -f ../alerts-bi-admin/docker-compose.yml up -d es sqlserver`) and runs migration-compliance from its checkout.
- [ ] **Step 2: Write the failing tests** with respx against `http://grafana.test`:
  - `test_seed_creates_everything`: an empty Grafana receives:
    - one data source with uid `local-prom`, type `prometheus`, url `http://prometheus:9090`;
    - 2 folders;
    - 2 contact points;
    - one policy-tree `PUT` whose routes match label `Appchi - Checkout Platform` = `true` and `Appchi - Data Platform` = `true`;
    - 10 rule `POST`s to `/api/v1/provisioning/alert-rules`, each with header `X-Disable-Provenance: true`;
    - a service account and a token.
  - `test_seed_is_idempotent`: when rules with the same UIDs already exist (GET returns 200), the seed sends `PUT /api/v1/provisioning/alert-rules/{uid}` instead of POST, and finishes without error.
  - `test_rule_shapes`: v1 rules follow the v1 example Yarin supplies (labels, annotations and how a v1 rule routes to Appchi v1). Until then they are a placeholder: labels `object`, `application`, `operator`, `severity="error"` and no `Send-Alert`. That guess comes from admin's `V1_FIELDS` (`src/engine/domain/normalize.py`) and is not a confirmed v1 rule format. v2 rules have `Send-Alert="true"`, `Appchi - <team>="true"` and the required fields from `migration-compliance/src/standard/schema.json` (`component`, `application`, `site`, annotation `message`). One v2 rule per folder lacks `site`, so it fails the standard but still sends to V2 (ST-1). Every query is PromQL on data source `local-prom`.
  - `test_seed_never_prints_token`: the token from the mocked response does not appear in `capsys` output, and `.env` gets `GRAFANA_ADMIN_TOKEN=<token>` with file mode `0o600`.
- [ ] **Step 3: Run the tests.** `poetry run pytest tests/local -q`. Expected: FAIL (no module).
- [ ] **Step 4: Implement `seed_grafana.py`.**
  - Signature: `main(grafana_url: str = "http://127.0.0.1:3400", env_path: Path = Path(".env")) -> None`. It uses one `httpx.Client` with basic auth `admin`/`admin`.
  - The rules are module-level data with fixed UIDs (`chk-v1-1` … `data-v2-2`), generic titles (for example "Kafka consumer lag high", "PostgreSQL replication delay") and the group `local`.
  - It prints only counts.
- [ ] **Step 5: Run the checks.** `poetry run pytest -q && poetry run ruff check . && poetry run mypy icecream local`. Expected: all pass.
- [ ] **Step 6: Run it for real.** `docker compose -f local/docker-compose.yml up -d && poetry run python local/seed_grafana.py && poetry run python local/seed_grafana.py`. Expected: both runs finish. In Grafana, `GET /api/v1/provisioning/alert-rules` lists 10 rules with `provenance` empty, so they stay editable. Starting the backend with the seeded `.env` and calling its existing rules route for folder `checkout` returns the v1 and v2 lanes.
- [ ] **Step 7: Commit.** `git add local tests/local && git commit -m "Add the local stack with Grafana 12 and seeded rules"`.

### Task 7: Push the new repositories and see CI pass (after Yarin's OK)

- [ ] **Step 1: Ask Yarin for the OK to push** `main` and `dev` of `venaTeam/icecream-backend` and `venaTeam/icecream-frontend`.
- [ ] **Step 2: Push.** `git push origin main && git push origin main:dev` in each repository.
- [ ] **Step 3: Watch.** `gh run watch --repo venaTeam/<repo> --exit-status`. Expected: green in both. On a failure, fix it in a new commit; never skip a check.

## Not in this plan

- The rest of ICE-3:
  - publishing `rule_uid_of` in the shared library;
  - the API contract and its generated client;
  - `/healthz`, the error body and the log helper;
  - SQL Server in place of SQLite (with ICE-6).

  These come in the next plan, with ICE-4 to ICE-6 and ICE-10.
- ICE-12's loader for the mock's teams (it needs teams in the database, ICE-4, and the read model, ICE-5).
- Refusal fallbacks to another model. The engine's audit records one model for each run, and a refusal is already a recorded failed attempt.
