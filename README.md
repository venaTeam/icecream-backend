# icecream-backend

FastAPI backend of Icecream: one site for the weekly alert review and rule migration, replacing
alerts-bi-portal and the alerts-migration tool. The product spec and technical plan live in
alerts-bi-design (`docs/icecream-spec.md`, `docs/icecream-technical-plan.md`).

**Status: seed only.** This is a snapshot of migration-ui-backend `feat/python-backend` (`0a77493`),
Python parts only. It still runs as the migration backend (`python -m app`, SQLite registry, sessions
in memory). ICE-3 turns it into the Icecream backend: SQL Server, the `icecream/` package, CI.
