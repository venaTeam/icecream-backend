# Local stack

A Grafana 12 with editable test rules, for developing Icecream on your machine. Docker, Poetry
and a checkout of `migration-compliance` are all you need.

| Service    | URL                   | Login         |
| ---------- | --------------------- | ------------- |
| Grafana    | http://127.0.0.1:3400 | admin / admin |
| Prometheus | http://127.0.0.1:9092 | none          |

There is no SQL Server or Elasticsearch here. When you need them, start admin's:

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
mock's invented sample in `local/sample/mock_teams.json` (six teams, 71 rules). It creates:

- the data source `local-prom` (the Prometheus above);
- the sample's 10 folders, titled as the sample has them (`ckt-api` is "Checkout / API");
- a contact point and a policy route for each of the sample's 8 `Appchi - <operator>` policies,
  which the policy picker lists;
- every rule of every team, with the mock's UID, title, folder, labels and annotations, in the
  group `local`. A v1 rule has no `Send-Alert` (its shape is a placeholder, see below). A v2 rule
  has `Send-Alert` and its `Appchi - <operator>` label set to `true`. A rule listed by two teams
  is created once. Every rule queries `vector(0)`, so nothing fires locally;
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

```bash
docker compose -f local/docker-compose.yml down -v   # also drops Grafana's data
```
