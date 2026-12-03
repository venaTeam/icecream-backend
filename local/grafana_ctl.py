"""Drive the local Grafana for the cases the old fake Grafana was for (see local/README.md).

    poetry run python local/grafana_ctl.py stop | start | touch <rule uid>

stop, start  Grafana down and back up (LM-3). The rest of the stack keeps running.
touch        Rewrites the rule's `summary` annotation through the API, so its `updated` moves
             without Icecream having done it (GR-6). Other fields are sent back as they were.

A slow Grafana is not here: the real container has no delay switch, and the respx unit tests of
the rule cache cover it.
"""

from __future__ import annotations

import argparse
import shlex
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import httpx

from seed_grafana import ADMIN_AUTH, DEFAULT_GRAFANA_URL, EDITABLE

LOCAL_COMPOSE = Path(__file__).resolve().parent / "docker-compose.yml"
# The file's own `name:`, said again on every call: an exported COMPOSE_PROJECT_NAME would
# otherwise send `stop` or `down -v` to another project.
LOCAL_PROJECT = "icecream"


def local_compose(*args: str) -> list[str]:
    """A `docker compose` command on this repository's compose file, in its own project."""
    return ["docker", "compose", "-p", LOCAL_PROJECT, "-f", str(LOCAL_COMPOSE), *args]


def _docker(action: str, args: list[str]) -> None:
    try:
        subprocess.run(args, check=True)
    except (subprocess.CalledProcessError, OSError):
        raise SystemExit(f"Docker could not {action}. Run it by hand: {shlex.join(args)}") from None


def touch(http: httpx.Client, uid: str) -> tuple[str, str]:
    """Change the rule's summary; returns its `updated` before and after."""
    # One path segment, whatever the UID holds (a slash, a "?").
    path = f"/api/v1/provisioning/alert-rules/{quote(uid, safe='')}"
    got = http.get(path)
    got.raise_for_status()
    rule = got.json()
    rule["annotations"] = {
        **rule.get("annotations", {}),
        # A different text each time, or Grafana may leave `updated` alone.
        "summary": f"touched at {datetime.now(UTC).isoformat()}",
    }
    put = http.put(path, json=rule, headers=EDITABLE)
    put.raise_for_status()
    return str(rule["updated"]), str(put.json()["updated"])


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("stop", help="stop Grafana")
    commands.add_parser("start", help="start Grafana and wait until it is healthy")
    toucher = commands.add_parser("touch", help="change a rule's summary through the API")
    toucher.add_argument("uid", help="the rule's UID")
    args = parser.parse_args(argv)

    if args.command == "stop":
        _docker("stop Grafana", local_compose("stop", "grafana"))
    elif args.command == "start":
        _docker("start Grafana", local_compose("up", "-d", "--wait", "grafana"))
    else:
        try:
            with httpx.Client(base_url=DEFAULT_GRAFANA_URL, auth=ADMIN_AUTH, timeout=15.0) as http:
                before, after = touch(http, args.uid)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            # Never Grafana's own text; a 404 is most likely a wrong UID.
            hint = " Is the UID right?" if status == 404 else ""
            raise SystemExit(f"Grafana answered {status}.{hint}") from None
        except httpx.TransportError:
            raise SystemExit("Grafana did not answer. Is it up? (grafana_ctl.py start)") from None
        print(f"{args.uid}: updated {before} -> {after}")


if __name__ == "__main__":
    main()
