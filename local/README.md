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
cannot be edited through the API, and Icecream edits and deletes rules. It creates:

- the data source `local-prom` (the Prometheus above);
- folders `checkout` ("Checkout Platform") and `data` ("Data Platform");
- the contact points and policy routes `Appchi - Checkout Platform` and `Appchi - Data Platform`,
  which the policy picker lists;
- per folder, 3 v1 rules and 2 v2 rules with fixed UIDs (`chk-v1-1` to `chk-v2-2`, `data-v1-1` to
  `data-v2-2`), in the group `local`. The last v2 rule of each folder has no `site`, so it fails
  the standard but still sends to V2;
- the service account `icecream-local` (role Admin) and a token for it.

It writes `GRAFANA_URL` and `GRAFANA_ADMIN_TOKEN` into the repository's `.env` (git-ignored, mode
600) and keeps your other lines there. It prints counts only, never the token.

Run it again whenever you like: existing objects are updated in place. Each run replaces the
token, so restart the backend afterwards.

The v1 rules are a placeholder: their labels follow admin's `V1_FIELDS`, not a confirmed v1 rule
format. When the real shape is known, change `v1_rule` in `seed_data.py`; nothing else depends on it.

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

Log in with `admin` / `admin`, and open the folder `checkout` or `data`.

## Reset

```bash
docker compose -f local/docker-compose.yml down -v   # also drops Grafana's data
```
