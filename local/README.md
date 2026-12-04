# Local stack

A Grafana 12 with editable test rules, for developing Icecream on your machine. Docker, Poetry
and a checkout of `migration-compliance` are all you need.

| Service    | URL                   | Login         |
| ---------- | --------------------- | ------------- |
| Grafana    | http://127.0.0.1:3400 | admin / admin |
| Prometheus | http://127.0.0.1:9092 | none          |

## One command

The whole stack, with the mock's six teams, from the repository root:

```bash
export ALERTS_BI_ADMIN_DIR=../alerts-bi-admin   # on branch feat/icecream or later: it has the migrations and scripts/load_icecream_sample.py
poetry run python local/stack.py up
```

`up` runs, in order, and prints step names and counts only:

1. `docker compose -p icecream -f local/docker-compose.yml up -d --wait` (Grafana, Prometheus; every
   call on this file names the project `icecream`, so an exported `COMPOSE_PROJECT_NAME` cannot
   redirect `stop` or `down -v`);
2. admin's SQL Server (`docker compose -f $ALERTS_BI_ADMIN_DIR/docker-compose.yml up -d sqlserver`),
   then waits until it answers. A server that is already running is used as it is, whichever
   checkout's compose project started it;
3. creates the database `icecream_local` if it is missing;
4. `poetry run alerts-bi-admin db setup` in the admin checkout, on `icecream_local`;
5. the Grafana seed below;
6. admin's `scripts/load_icecream_sample.py`, which writes the six teams, their published weeks and
   their migrated rules into `icecream_local`, with its alert links pointing at this stack's Grafana
   (`--grafana-url http://127.0.0.1:3400`);
7. writes `SQL_DATABASE=icecream_local`, the SQL connection settings and `SESSION_COOKIE_SECURE=auto`
   into `.env` (mode 600, your other lines kept). It also writes a `SESSION_SECRET` when `.env` has
   none, and keeps the one it has.

It refuses to run (`up`, `reset`) when `SQL_HOST` is not this machine (`127.0.0.1`, `localhost`
or `::1`): it drops and fills a database. It never prints a setting from `.env` (not the SQL password, the token or the session secret), and
holds back what its steps print. A step that fails is named with the command to run by hand.
The SQL password comes from the environment (`SQL_PASSWORD`), then admin's `.env`, then the running
`alerts-bi-sqlserver` container. If the `poetry` on your PATH is older than 2, which admin's
`pyproject.toml` needs, name one: `POETRY=~/.venvs/poetry231/bin/poetry`.

`stack.py down` stops Grafana, Prometheus and SQL Server (through admin's compose project: a server
another project started keeps running). It deletes nothing, and `up` starts it all again.

`stack.py reset` is the only command that deletes. It drops `icecream_local` (that name and no
other) and removes this compose project's Grafana volume, so the older seed's `checkout` and `data`
folders go too. Run `up` afterwards for a clean stack.

### Cases the old fake Grafana was for

```bash
poetry run python local/grafana_ctl.py stop           # Grafana down (LM-3)
poetry run python local/grafana_ctl.py start          # and back, once it is healthy
poetry run python local/grafana_ctl.py touch ckt-lat-p99
```

`touch` rewrites that rule's `summary` annotation through the API, so its `updated` moves without
Icecream having done it (GR-6). A slow Grafana is covered by the respx unit tests of the rule
cache only: the real container has no delay switch.

### Checking it

`ICECREAM_STACK=1 poetry run pytest tests/local -q -rs` runs `up`, signs in as `admin` / `admin`
and lists the six teams, and touches a rule. It builds the real stack (it reseeds Grafana on :3400
and rebuilds `icecream_local`), so it is off unless you set `ICECREAM_STACK=1`.

## By hand

SQL Server and Elasticsearch are admin's. To start only them:

```bash
docker compose -f ../alerts-bi-admin/docker-compose.yml up -d es sqlserver
```

Then create the schema with admin's migrations, in its checkout, before starting this backend
(Icecream has no migrations of its own; `GET /healthz` answers 503 until they are applied):

```bash
poetry run alerts-bi-admin db setup
```

Give the backend the same `SQL_*` settings in `.env` (see `.env.example`).

## Start and seed

From the repository root:

```bash
docker compose -f local/docker-compose.yml up -d --wait
poetry run python local/seed_grafana.py
```

The seed uses Grafana's HTTP API rather than file provisioning, because rules loaded from files
cannot be edited through the API, and Icecream edits and deletes rules. The data is the Icecream
mock's invented sample in `local/sample/mock_teams.json` (six teams, 71 rules), and the five cloud
teams of `local/sample/cloud_teams.json` (44 rules, below). It creates:

- the data source `local-prom` (the Prometheus above);
- the sample's 10 folders and the cloud teams' 9, titled as the sample has them (`ckt-api` is "Checkout / API");
- a contact point and a policy route for each of the sample's 8 `Appchi - <operator>` policies
  and the cloud teams' 5,
  which the policy picker lists;
- every rule of every team, with the mock's UID, title, folder, labels and annotations, in the
  group `local`. A v1 rule has no `Send-Alert` (its shape is a placeholder, see below). A v2 rule
  has `Send-Alert` and its `Appchi - <operator>` label set to `true`. A rule listed by two teams
  is created once. Each rule has a query that fits its title (`QUERIES` in `seed_data.py`) on
  series this Prometheus doesn't have, so nothing fires locally. Two ready-to-migrate rules,
  `coupon-service-errors` and `snapshot-size-jump`, query `vector(0)`: they can never fire, so
  Icecream shows them as Can't fire, in the Delete lane;
- the service account `icecream-local` (role Admin) and a token for it.

It writes `GRAFANA_URL` and `GRAFANA_ADMIN_TOKEN` into the repository's `.env` (git-ignored, mode
600) and keeps your other lines there. It prints counts only, never the token.

Run it again whenever you like: existing objects are updated in place. Each run replaces the
token, so restart the backend afterwards.

The v1 rules are a placeholder: they carry the mock's fields as labels, not a confirmed v1 rule
format. When the real shape is known, change `v1_rule` in `seed_data.py`; nothing else depends on it.

The seed never deletes. Folders and rules from an older seed (`checkout`, `data`, `chk-*`) stay
until you reset (below).
Delete the old `checkout` and `data` folders in Grafana (that deletes their rules), or reset
(below), and Grafana holds exactly the sample's rules.

## The five cloud teams

`local/sample/cloud_teams.json` is written for Icecream, not exported from the mock: Streaming
Platform, Compute, OpenShift Platform, Object Storage (S3) and LLM Platform (LLM API), each with its
v1 operators mapped onto one `Appchi - <operator>`, 44 rules in 9 folders (6 migrated, with their
`-v2` copies), panels, and a week of alerts. The Grafana seed above holds their rules. Two of them,
`cmp-swap` and `llm-provider-timeouts`, query a constant and show as Can't fire.

Their SQL rows and weeks come from admin. In its checkout, on `icecream_local`:

```bash
export SQL_DATABASE=icecream_local ADMIN_REGISTRY_PATH=
CLOUD=../icecream-backend/local/sample/cloud_teams.json
poetry run python scripts/load_icecream_sample.py --sample $CLOUD --teams-only \
  --grafana-url http://127.0.0.1:3400
poetry run python scripts/load_icecream_mock_alerts.py --sample $CLOUD --id-prefix icecream-cloud- \
  --weeks 4 --grafana-url http://127.0.0.1:3400
# for each team and each --run-at 2026-11-23T00:00:00Z and 2026-11-30T00:00:00Z, with the model
# (LLM_PROVIDER=anthropic, LLM_MODEL=claude-opus-5-5, LLM_API_KEY in the environment):
poetry run alerts-bi-admin run --team streaming --run-at 2026-11-23T00:00:00Z --database icecream_local
poetry run alerts-bi-admin publish --run-id <run id> --database icecream_local
```

The first writes the teams, their operators, folders, panels and migrated rules, and no week. The
second appends their alerts to ES for the four weeks from Monday 2 November 2026, under ids that start
with `icecream-cloud-`; running it again deletes only those. `stack.py up` does neither: reloading
the teams deletes their runs.

## Run the backend against it

Start `migration-compliance` from its checkout (the backend reads the standard from it, on port
8000 by default):

```bash
uvicorn src.main:app --port 8000
```

Then, from this repository:

```bash
poetry run python -m icecream
```

Log in with `admin` / `admin`, and open a folder such as `ckt-api` or `dp-etl`.

## Reset

`poetry run python local/stack.py reset` (above). By hand, Grafana's data only:

```bash
docker compose -f local/docker-compose.yml down -v   # also drops Grafana's data
```
