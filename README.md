# icecream-backend

FastAPI backend of Icecream: one site for the weekly alert review and rule migration, replacing
alerts-bi-portal and the alerts-migration tool. The product spec and technical plan live in
alerts-bi-design (`docs/icecream-spec.md`, `docs/icecream-technical-plan.md`).

**Status: seed only.** This is a snapshot of migration-ui-backend `feat/python-backend` (`0a77493`),
Python parts only. It still runs as the migration backend (`python -m icecream`, SQLite registry,
sessions in memory). ICE-3 turns it into the Icecream backend: the `icecream/` package, Poetry and
CI are in place; SQL Server follows.

## Develop

Poetry 2.3.1 and Python 3.12:

```bash
poetry install
poetry run ruff check . && poetry run mypy icecream && poetry run pytest -q
poetry run python -m icecream   # serve on UI_BACKEND_PORT (default 3000)
```
