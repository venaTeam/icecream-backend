# icecream-backend

FastAPI backend of Icecream: one site for the weekly alert review and rule migration, replacing
alerts-bi-portal and the alerts-migration tool. The product spec and technical plan live in
alerts-bi-design (`docs/icecream-spec.md`, `docs/icecream-technical-plan.md`).

**Status: seed only.** This is a snapshot of migration-ui-backend `feat/python-backend` (`0a77493`),
Python parts only. It still runs as the migration backend (`python -m icecream`). ICE-3 turns it
into the Icecream backend: the `icecream/` package, Poetry, CI, the SQL settings, the `icecream`
log stream, `GET /healthz`, and sessions and the migration registry in SQL Server are in place.

## Develop

Poetry 2.3.1 and Python 3.12:

```bash
poetry install
poetry run ruff check . && poetry run mypy icecream && poetry run pytest -q -m "not integration"
poetry run python -m icecream   # serve on UI_BACKEND_PORT (default 3000)
```

`SESSION_SECRET` is required; the session cookie is `Secure` by default (`SESSION_COOKIE_SECURE=auto`
for plain-http local runs, as in `.env.example`).

## SQL Server

All SQL lives in alerts-bi-admin's migrations; this repository has none. Set up the database
there first (`poetry run alerts-bi-admin db setup`, which targets `SQL_DATABASE`), then give this
backend the same settings: `SQL_HOST`, `SQL_PORT`, `SQL_USER`, `SQL_PASSWORD`, `SQL_DATABASE`,
and optionally `SQL_ENCRYPT`, `SQL_TRUST_SERVER_CERTIFICATE` and `SQL_REQUEST_TIMEOUT_MS`.
`.env.example` lists them. `alerts_bi_shared` reads all but the database name; `SQL_DATABASE`
(default `alerts_bi_dev`) is in `Settings`.

`GET /healthz` answers 200 `{"status": "ok"}` when every table the backend uses can be selected,
and 503 `{"error": "schema_missing", ...}` when SQL Server can't be reached or a migration is
missing. It needs no session.

`GET /metrics` serves Prometheus metrics (`prometheus_client`), with no token: the frontend's
nginx forwards `/api/` only, so Prometheus scrapes the backend Service inside the cluster.
- `http_requests_total{method, route, status}` and `http_request_duration_seconds{method, route}`
  for every request. `route` is the route's template (`/api/rules/{uid}`); `method` is a
  standard method, or `other`. `route="unmatched"` is everything no API route answered: a 404,
  a preflight, a request the origin check or the session load refused (a 503 from every
  signed-in request when SQL is down shows here), and `/api/openapi.json`.
- The frontend pod has its own: the `nginx-exporter` container serves nginx's counters
  (`nginx_http_requests_total`, `nginx_connections_*`) on the `icecream-frontend` Service, port
  `9113`, path `/metrics`. The backend's are on the `icecream-backend` Service, port `3000`.
- With the assistant on, its usage metrics too (`assistant_turns_total`, `alert_migrations_total`,
  ...): counts and answer times only, no login, team, message, answer, label or annotation.

Logs go to stderr through `alerts_bi_shared` as stream `icecream` (`LOG_LEVEL`, `LOG_FORMAT`,
`LOG_FORWARD_URL`), one `http.request` record per request.

The integration tests need a migrated SQL Server and only read it:

```bash
SQL_HOST=localhost SQL_PASSWORD=... poetry run pytest -q -m integration -rs
```

They use `SQL_TEST_DATABASE` (default `alerts_bi_test`) and `master`, and skip when SQL Server
can't be reached.

## The Alert Standard assistant

The assistant (`icecream/assistant`, routes under `/api/assistant`) is **off** unless
`ASSISTANT_ENABLED=true`. Off, none of its routes exist and none of its settings are read. On, it
reads these, and the backend won't start when one is wrong:

| Setting | Default | |
|---|---|---|
| `ASSISTANT_ENABLED` | `false` | `true` turns the assistant on |
| `LLM_BASE_URL` | none, required | any OpenAI-compatible `/chat/completions` endpoint |
| `LLM_MODEL` | none, required | the model id |
| `LLM_API_KEY` | unset | sent as the bearer key; never logged |
| `LLM_TIMEOUT_MS` | `120000` | per model call, at least `1000` |
| `LLM_MAX_COMPLETION_TOKENS` | `16384` | each model call's token limit; `0` = not sent. The startup line `Assistant on` shows the one in force |
| `LLM_MAX_TOKENS_FIELD` | `max_tokens` | the request field that carries the limit: `max_tokens` or `max_completion_tokens` |
| `ASSISTANT_MAX_TOOL_STEPS` | `6` | model rounds with tools in one answer |
| `ASSISTANT_MAX_TOOL_CALLS` | `16` | tool calls in one answer, over all rounds; the rest are refused unrun |
| `ASSISTANT_MAX_CONCURRENCY` | `4` | answers in flight, at most one per person; more get 429 `busy` |
| `ASSISTANT_TURN_DEADLINE_MS` | `240000` | one answer, at least `30000`; under the Route and nginx timeouts |
| `ASSISTANT_DRY_RUN_ENABLED` | `false` | offers the Grafana backtest tool |

The per-person limits (one answer in flight, 20 context searches per 10 s) are kept in the
process: they hold for one replica only. An answer stops when the person disconnects.

When switching it on: each model call sends a token limit (16384) by default, in
`max_tokens`. OpenAI's reasoning models refuse that field: for them set
`LLM_MAX_TOKENS_FIELD=max_completion_tokens`. Any reasoning model counts its hidden reasoning
in the limit. An answer that comes back empty at the limit is asked for once more with twice
the limit, inside the same `LLM_TIMEOUT_MS`; if it is still empty the person gets a 502, so
raise `LLM_MAX_COMPLETION_TOKENS`. A reasoning model is also slow: `LLM_TIMEOUT_MS` and
`ASSISTANT_TURN_DEADLINE_MS` may need raising with it, and the turn deadline must stay under
nginx's `proxy_read_timeout` (300 s in the frontend's `deploy/nginx.conf.template`).

The data-source check before a rule preview or dry run allows Grafana OSS by its edition
(`/api/frontend/settings`, "Open Source"), where the permissions API is 404. On any other
edition the person needs Query on each of the rule's data sources.

### The model server

The assistant works with any server that speaks OpenAI's `/v1/chat/completions` with tool calling:
OpenAI, Anthropic's OpenAI-compatible endpoint, and self-hosted servers such as vLLM, TGI and
Ollama's `/v1`. It uses the official `openai` SDK and sends standard fields only: `model`,
`messages`, `tools`, `tool_choice` and, when set, the token limit. The server must support:

- `tools` of type `function`, with a JSON-schema `parameters` object;
- `tool_choice: "auto"` (on vLLM, start it with `--enable-auto-tool-choice` and a
  `--tool-call-parser` for the model);
- `assistant` messages that carry `tool_calls` (with `content` null) and `tool` messages that
  answer them by `tool_call_id`, several in one turn;
- a request with that tool history and no `tools`, for the answer forced at the step limit.

The token limit goes in `max_tokens` by default, the field every compatible server reads;
`max_completion_tokens` is OpenAI's newer name, which some servers reject or ignore. Set
`LLM_MAX_TOKENS_FIELD=max_completion_tokens` only for OpenAI's reasoning models, which take nothing
else. With `LLM_MAX_COMPLETION_TOKENS=0` neither is sent and the server's default applies; an
answer cut at a limit is kept and logged as `model answer cut at its token limit`; an empty one
is asked for once more with twice the limit.

Servers differ in small ways the assistant absorbs: arguments sent as an object instead of JSON text
are read; a call with no id, or a repeated id, gets its own; and arguments that are not a JSON object
reach the tool (which reports them as bad) but go back in the history as `{}`, because vLLM, Ollama
and Anthropic parse them there and reject the request otherwise.

To check a server before pointing the assistant at it, run one tool-call round trip with the same
settings:

```bash
LLM_BASE_URL=... LLM_MODEL=... LLM_API_KEY=... \
    poetry run python evals/assistant/check_openai_endpoint.py
```

It prints PASS or FAIL for each step (the model calls a dummy tool, the result is sent back, the
final answer uses it, and an answer with no tools offered) and exits non-zero on a FAIL. It never
prints the key. The model's answer quality is a separate question.

Local trial against Anthropic's OpenAI-compatible endpoint: add to the untracked `.env`

```bash
ASSISTANT_ENABLED=true
LLM_BASE_URL=https://api.anthropic.com/v1/
LLM_MODEL=<a Claude model id>
LLM_API_KEY=<your Anthropic key>
```

then sign in and `POST /api/assistant/chat` with `{"messages": [{"role": "user", "content":
"..."}], "context": {"team": "<team id>"}}`. To create a migration card it returns, send the card's
`team`, `values`, `policy` and `updated` to `POST /api/assistant/migrations/{uid}`; the original is
kept.

## Cutover from the old tool

The old migration tool kept its registry in a SQLite file, `migrations.db`. At cutover it is
imported once. The command takes the settings the service runs with, prints counts only, and on an
error prints one fixed line and exits non-zero.

1. Scale the old tool to zero and wait until it has stopped. A tool that stopped cleanly leaves
   `migrations.db` alone in its folder, with no `-wal` file beside it; copy the file where the
   import can read it.
2. `poetry run python -m icecream import-registry /path/to/migrations.db` writes every row with
   `source` `old tool`, in one transaction (a failure leaves nothing), and prints
   `read N, inserted N, already there N`. Run again, it inserts nothing and reports every row as
   already there; it never changes or deletes a row.

## The shared library

`alerts-bi-shared` is a wheel in `vendor/`, built from alerts-bi-admin's `packages/shared`
(`poetry build -f wheel`); `vendor/SHA256SUMS` has its checksum and `vendor/SOURCE` the branch,
commit and rebuild command (0.1.11 is on admin's `feat/icecream` until admin releases it). To take
a new version, copy the wheel in, update `SHA256SUMS`, `SOURCE` and the two lines in
`pyproject.toml`, then run `poetry lock`.
