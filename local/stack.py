"""One command for the whole local stack (see local/README.md).

    poetry run python local/stack.py up | down | reset

up     Grafana and Prometheus (this repository's compose), the admin checkout's SQL Server, the
       database icecream_local with admin's migrations, the seeded Grafana, the mock's six teams
       in SQL, and the settings to reach them in .env. Never deletes anything.
down   Stops both compose projects. Deletes nothing.
reset  The only command that deletes: it drops icecream_local (that name and no other) and
       removes this compose project's Grafana volume, and with it the older seed's folders.

A SQL Server that is already running (the container alerts-bi-sqlserver, whichever checkout's
compose project started it) is used as it is. down and reset stop SQL Server through admin's own
compose project, so they leave a server of another project running.

Needs ALERTS_BI_ADMIN_DIR, the alerts-bi-admin checkout of branch feat/icecream or later, which has
the sample loader (the environment, or a line in .env), and
POETRY when the poetry on PATH is older than 2 (admin's pyproject needs 2).

Prints step names and counts only. What the steps print is held back, but for the lines of the two
that print counts; a failed step is named with the command to run by hand, never with its output.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shlex
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from alerts_bi_shared.config.sql import SqlConfig
from alerts_bi_shared.db.connection import connect, quote_identifier
from alerts_bi_shared.logging_setup import configure_logging
from dotenv import dotenv_values

import seed_grafana
from env_file import update_env_file
from grafana_ctl import local_compose

REPO = Path(__file__).resolve().parents[1]
SAMPLE = REPO / "local" / "sample" / "mock_teams.json"
LOADER = "scripts/load_icecream_sample.py"  # in the admin checkout, from its feat/icecream
ENV_PATH = REPO / ".env"
DATABASE = "icecream_local"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
NOT_LOCAL = (
    "Refusing: SQL_HOST is not this machine. The stack drops and fills a database, so it runs "
    "only against 127.0.0.1, localhost or ::1."
)
SQL_CONTAINER = "alerts-bi-sqlserver"  # container_name in admin's compose file
SESSION_SECRET_PLACEHOLDERS = ("", "change-me-in-production")
MIN_SESSION_SECRET_LENGTH = 16  # Settings.from_env refuses less
SQL_DEFAULTS = {
    "SQL_HOST": "localhost",
    "SQL_PORT": "1433",
    "SQL_USER": "sa",
    "SQL_ENCRYPT": "false",
    "SQL_TRUST_SERVER_CERTIFICATE": "true",
}
STEPS = 7


class StackError(Exception):
    """A failure whose text is safe to print."""


def _run(
    args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run an argument list; its output is held for the caller, never shown."""
    return subprocess.run(list(args), cwd=cwd, env=env, capture_output=True, text=True, check=False)


def _step(
    args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
) -> str:
    """Run a step that must succeed; returns what it printed."""
    done = _run(args, cwd=cwd, env=env)
    if done.returncode != 0:
        raise StackError(
            f"A step failed (exit {done.returncode}). Run it by hand to see why: {shlex.join(args)}"
        )
    return done.stdout


def _say(number: int, text: str) -> None:
    print(f"[{number}/{STEPS}] {text}", flush=True)


def _compose(file: Path, *args: str) -> list[str]:
    return ["docker", "compose", "-f", str(file), *args]


def admin_dir(env_path: Path = ENV_PATH) -> Path:
    named = os.environ.get("ALERTS_BI_ADMIN_DIR") or dotenv_values(env_path).get(
        "ALERTS_BI_ADMIN_DIR"
    )
    if not named:
        raise StackError("Set ALERTS_BI_ADMIN_DIR to the alerts-bi-admin checkout.")
    folder = Path(named).expanduser().absolute()
    if not (folder / "docker-compose.yml").is_file():
        raise StackError("ALERTS_BI_ADMIN_DIR is not the alerts-bi-admin checkout.")
    if not (folder / LOADER).is_file():
        raise StackError(
            "ALERTS_BI_ADMIN_DIR has no scripts/load_icecream_sample.py: use the admin checkout "
            "of branch feat/icecream (or later)."
        )
    return folder


def _sql_found(admin: Path) -> dict[str, str]:
    """The SQL settings but the password: the environment, then admin's .env, then defaults."""
    file = dotenv_values(admin / ".env")
    return {
        key: os.environ.get(key) or file.get(key) or default
        for key, default in SQL_DEFAULTS.items()
    }


def require_local_sql(admin: Path) -> None:
    """The stack drops and fills a database, so only on this machine; before anything else runs."""
    if _sql_found(admin)["SQL_HOST"].strip().lower() not in LOCAL_HOSTS:
        raise StackError(NOT_LOCAL)


def sql_settings(admin: Path) -> dict[str, str]:
    """The SQL server's settings: the environment, then admin's .env, then what admin's own
    container was started with. The password is only ever held, never printed."""
    require_local_sql(admin)
    file = dotenv_values(admin / ".env")
    password = (
        os.environ.get("SQL_PASSWORD")
        or file.get("SQL_PASSWORD")
        or file.get("MSSQL_SA_PASSWORD")
        or _container_password()
    )
    if not password:
        raise StackError("No SQL password: set SQL_PASSWORD, in the environment or admin's .env.")
    return {**_sql_found(admin), "SQL_PASSWORD": password}


def _container_password() -> str | None:
    done = _run(
        [
            "docker",
            "inspect",
            "--format",
            "{{range .Config.Env}}{{println .}}{{end}}",
            SQL_CONTAINER,
        ]
    )
    for line in done.stdout.splitlines():
        key, _, value = line.partition("=")
        if key == "MSSQL_SA_PASSWORD":
            return value
    return None


def sql_config(settings: Mapping[str, str]) -> SqlConfig:
    return SqlConfig(
        host=settings["SQL_HOST"],
        port=int(settings["SQL_PORT"]),
        user=settings["SQL_USER"],
        password=settings["SQL_PASSWORD"],
        database=DATABASE,
        test_database="",  # only admin's guarded reset uses it
        encrypt=settings["SQL_ENCRYPT"].lower() == "true",
        trust_server_certificate=settings["SQL_TRUST_SERVER_CERTIFICATE"].lower() == "true",
        request_timeout_ms=15000,
    )


def wait_for_sql(config: SqlConfig, seconds: float = 180) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            with connect(config, "master") as db:
                db.query("SELECT 1 AS one")
            return
        except Exception:
            # Never its text: it can quote the login. Not up yet, most likely.
            if time.monotonic() > deadline:
                raise StackError("SQL Server did not answer in time.") from None
            time.sleep(3)


def ensure_database(config: SqlConfig) -> bool:
    """Create icecream_local if it is missing; True when it was."""
    with connect(config, "master", autocommit=True) as master:
        found = master.query_one(
            "SELECT 1 AS present FROM sys.databases WHERE name = :name", {"name": DATABASE}
        )
        if found is None:
            master.execute(f"CREATE DATABASE {quote_identifier(DATABASE)}")
    return found is None


def drop_database(config: SqlConfig, name: str) -> None:
    """The one drop in the stack, and only of icecream_local."""
    if name != DATABASE:
        raise ValueError(f"refusing to drop {name!r}: only {DATABASE!r} may be dropped")
    quoted = quote_identifier(name)
    with connect(config, "master", autocommit=True) as master:
        # Single-user mode rolls back a backend still holding connections.
        master.execute(
            f"IF EXISTS (SELECT 1 FROM sys.databases WHERE name = N'{name}') BEGIN "
            f"ALTER DATABASE {quoted} SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
            f"DROP DATABASE {quoted}; END"
        )


def _admin_env(settings: Mapping[str, str]) -> dict[str, str]:
    """Admin's steps run in its own virtualenv, on icecream_local, with the settings found here.
    The active virtualenv (the one running this) would make poetry use it instead."""
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "POETRY_ACTIVE")}
    return {**env, **settings, "SQL_DATABASE": DATABASE}


def _poetry() -> str:
    return os.environ.get("POETRY") or "poetry"


def _session_secret(env_path: Path) -> dict[str, str]:
    current = dotenv_values(env_path).get("SESSION_SECRET") or ""
    if current in SESSION_SECRET_PLACEHOLDERS or len(current) < MIN_SESSION_SECRET_LENGTH:
        return {"SESSION_SECRET": secrets.token_urlsafe(32)}
    return {}


def _sql_running() -> bool:
    done = _run(["docker", "inspect", "--format", "{{.State.Running}}", SQL_CONTAINER])
    return done.returncode == 0 and done.stdout.strip() == "true"


def _start_sql(admin: Path) -> dict[str, str]:
    # Its container name is fixed, so a server another checkout's compose project started is used
    # as it is: `up` from this checkout would refuse the name, and could recreate that server.
    if not _sql_running():
        _step(_compose(admin / "docker-compose.yml", "up", "-d", "sqlserver"))
    settings = sql_settings(admin)
    wait_for_sql(sql_config(settings))
    return settings


def up(admin: Path, env_path: Path = ENV_PATH) -> None:
    require_local_sql(admin)
    _say(1, "Grafana and Prometheus: starting")
    _step(local_compose("up", "-d", "--wait"))

    _say(2, "SQL Server: starting, then waiting for it to answer")
    settings = _start_sql(admin)
    config = sql_config(settings)

    _say(3, "Database: " + ("created" if ensure_database(config) else "already there"))

    _say(4, "Admin's migrations: applying")
    env = _admin_env(settings)
    migrated = _step([_poetry(), "run", "alerts-bi-admin", "db", "setup"], cwd=admin, env=env)
    # One "applied <name>" line per migration; with none, a fixed text and not the child's own.
    count = sum(line.startswith("applied ") for line in migrated.splitlines())
    print(f"{count} migrations applied" if count else "Migrations: up to date")

    _say(5, "Grafana: seeding")
    seed_grafana.main(seed_grafana.DEFAULT_GRAFANA_URL, env_path)

    _say(6, "Sample teams: loading into SQL")
    loaded = _step(
        [
            _poetry(),
            "run",
            "python",
            LOADER,
            "--sample",
            str(SAMPLE),
            # The alert links point at this stack's Grafana, not at the sample's example host.
            "--grafana-url",
            seed_grafana.DEFAULT_GRAFANA_URL,
        ],
        cwd=admin,
        env=env,
    )
    print(loaded, end="")

    written = {
        **settings,
        "SQL_DATABASE": DATABASE,
        **_session_secret(env_path),
        # Plain http locally: Secure only over https.
        "SESSION_COOKIE_SECURE": "auto",
    }
    update_env_file(env_path, written)
    _say(7, f".env: {len(written)} settings written")


def down(admin: Path) -> None:
    _step(local_compose("stop"))
    _step(_compose(admin / "docker-compose.yml", "stop", "sqlserver"))
    print("Stopped. Nothing was deleted.")


def reset(admin: Path) -> None:
    require_local_sql(admin)
    settings = _start_sql(admin)
    drop_database(sql_config(settings), DATABASE)
    _step(_compose(admin / "docker-compose.yml", "stop", "sqlserver"))
    _step(local_compose("down", "-v"))
    print("Dropped the local database and removed Grafana's volume.")


def main(
    argv: Sequence[str] | None = None, admin: Path | None = None, env_path: Path = ENV_PATH
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("command", choices=("up", "down", "reset"))
    args = parser.parse_args(argv)
    # The libraries' own lines (SQL Server's host and port, a login failure) are not ours to show.
    configure_logging("icecream", level="error")
    try:
        folder = admin or admin_dir(env_path)
        if args.command == "up":
            up(folder, env_path)
        elif args.command == "down":
            down(folder)
        else:
            reset(folder)
    except StackError as exc:
        print(exc, file=sys.stderr)
        return 1
    except Exception as exc:
        # The type only: a driver's or Grafana's text can quote a login or a setting.
        print(
            f"Failed: {type(exc).__name__}. Nothing more is printed, in case it holds a secret.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
