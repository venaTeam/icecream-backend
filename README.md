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

Logs go to stderr through `alerts_bi_shared` as stream `icecream` (`LOG_LEVEL`, `LOG_FORMAT`,
`LOG_FORWARD_URL`), one `http.request` record per request.

The integration tests need a migrated SQL Server and only read it:

```bash
SQL_HOST=localhost SQL_PASSWORD=... poetry run pytest -q -m integration -rs
```

They use `SQL_TEST_DATABASE` (default `alerts_bi_test`) and `master`, and skip when SQL Server
can't be reached.

## The shared library

`alerts-bi-shared` is a wheel in `vendor/`, built from alerts-bi-admin's `packages/shared`
(`poetry build -f wheel`); `vendor/SHA256SUMS` has its checksum and `vendor/SOURCE` the branch,
commit and rebuild command (0.1.11 is on admin's `feat/icecream` until admin releases it). To take
a new version, copy the wheel in, update `SHA256SUMS`, `SOURCE` and the two lines in
`pyproject.toml`, then run `poetry lock`.
