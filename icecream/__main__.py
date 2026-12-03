"""`python -m icecream`: serve on UI_BACKEND_PORT, or run one of the two commands of the cutover.

    import-registry PATH   read the old tool's migrations.db into SQL Server, once
    seed-registry          find the copies made before the registry, in every folder

They print counts only; an error prints one fixed text and exits non-zero.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import httpx
import uvicorn
from dotenv import load_dotenv

from icecream.compliance.client import COMPLIANCE_TIMEOUT, ComplianceClient
from icecream.config import Settings
from icecream.errors import COMPLIANCE_FAILED, SOMETHING_WRONG, ApiError
from icecream.grafana.client import GrafanaClient
from icecream.grafana.rule_cache import RuleCache
from icecream.logs import configure
from icecream.registry.old_import import (
    OLD_FILE_UNREADABLE,
    OldRegistryUnreadable,
    import_old_registry,
)
from icecream.registry.seed_all import seed_registry
from icecream.registry.store import SqlRegistry
from icecream.sql import open_pool
from icecream.standard import StandardSchemaCache

IMPORT_FAILED = "The import failed. Nothing was imported."


def _import_registry(settings: Settings, path: Path) -> str:
    try:
        pool = open_pool(settings)
        try:
            counts = import_old_registry(path, pool)
        finally:
            pool.dispose()
    except OldRegistryUnreadable:
        raise SystemExit(OLD_FILE_UNREADABLE) from None
    except Exception:
        # Never its text: SQL Server's can quote a value it refused.
        raise SystemExit(IMPORT_FAILED) from None
    return f"read {counts.read}, inserted {counts.inserted}, already there {counts.already_there}"


async def _seed(settings: Settings) -> int:
    token = settings.grafana_admin_token
    assert token  # Settings.from_env requires it
    pool = open_pool(settings)
    try:
        async with (
            httpx.AsyncClient(verify=not settings.grafana_insecure_tls) as grafana_http,
            httpx.AsyncClient(timeout=COMPLIANCE_TIMEOUT) as compliance_http,
        ):
            # The service account the service itself uses: no other way to reach Grafana.
            admin = GrafanaClient(grafana_http, settings.grafana_url, token=token, admin=True)
            compliance = ComplianceClient(
                compliance_http,
                settings.compliance_service_url,
                grafana_url=settings.grafana_url,
                token=token,
            )
            cache = RuleCache(admin, clock=time.time)
            await cache.snapshot()  # Grafana first: with no rule list, nothing else is asked
            try:
                schema = await StandardSchemaCache(compliance).get()
            except ApiError:
                raise
            except Exception:
                raise ApiError(502, "compliance_error", COMPLIANCE_FAILED) from None
            return await seed_registry(cache, SqlRegistry(pool, time.time), schema)
    finally:
        pool.dispose()


def _seed_registry(settings: Settings) -> str:
    try:
        written = asyncio.run(_seed(settings))
    except ApiError as exc:  # Grafana, compliance, the database: each has its own fixed text
        raise SystemExit(exc.message) from None
    except Exception:
        raise SystemExit(SOMETHING_WRONG) from None
    return f"seeded {written} migration(s)"


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m icecream")
    commands = parser.add_subparsers(dest="command", title="commands (none: serve)")
    importer = commands.add_parser("import-registry", help="import the old tool's registry file")
    importer.add_argument("path", type=Path, help="the old tool's migrations.db")
    commands.add_parser("seed-registry", help="find copies made before the registry")
    args = parser.parse_args(argv)

    load_dotenv(Path.cwd() / ".env")
    if args.command is None:
        settings = Settings.from_env()
        uvicorn.run(
            "icecream.main:create_app", factory=True, host="0.0.0.0", port=settings.port, workers=1
        )
        return
    try:
        settings = Settings.from_env()
    except ValueError as exc:  # names the settings that are wrong, never a value
        raise SystemExit(str(exc)) from None
    # Counts only: the libraries' own lines can quote what SQL Server or Grafana answered.
    configure(replace(settings, log_level="error"))
    if args.command == "import-registry":
        print(_import_registry(settings, args.path))
    else:
        print(_seed_registry(settings))


if __name__ == "__main__":
    main()
