"""`python -m icecream`: serve on UI_BACKEND_PORT, or run the command of the cutover.

    import-registry PATH   read the old tool's migrations.db into SQL Server, once

It prints counts only; an error prints one fixed text and exits non-zero.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from icecream.config import Settings
from icecream.logs import configure
from icecream.registry.old_import import (
    OLD_FILE_UNREADABLE,
    OldRegistryUnreadable,
    import_old_registry,
)
from icecream.sql import open_pool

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


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m icecream")
    commands = parser.add_subparsers(dest="command", title="commands (none: serve)")
    importer = commands.add_parser("import-registry", help="import the old tool's registry file")
    importer.add_argument("path", type=Path, help="the old tool's migrations.db")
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
    print(_import_registry(settings, args.path))


if __name__ == "__main__":
    main()
