"""The one-command local stack (local/stack.py) and the Grafana switches (local/grafana_ctl.py).

The unit tests stub every subprocess and SQL call. The integration tests build the real local
stack (Docker, the admin SQL Server, Grafana on :3400): they run only with ICECREAM_STACK=1, and
need the admin checkout (ALERTS_BI_ADMIN_DIR, default: the sibling alerts-bi-admin-icecream) and
a poetry 2 (POETRY=<path>, when the poetry on PATH is older):

    ICECREAM_STACK=1 poetry run pytest tests/local -q -rs
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared import logging_setup
from alerts_bi_shared.config.sql import SqlConfig
from alerts_bi_shared.db.connection import encryption_connect_args
from dotenv import dotenv_values
from fastapi.testclient import TestClient

import grafana_ctl
import seed_data
import stack
from env_file import update_env_file
from icecream.config import Settings
from icecream.main import create_app


@pytest.fixture(autouse=True)
def _keep_test_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    """`stack.main` sets the process's log level to error; undo it so later tests still see logs."""
    monkeypatch.setattr(logging_setup, "_settings", logging_setup._settings)


REPO = Path(stack.__file__).resolve().parents[1]
GRAFANA = "http://grafana.test"
PASSWORD = "Pw-4-the-sql-server!"
TOKEN = "glsa_stub_token_0123"
SQL_USER = "svc_icecream"
ENV_KEYS = ("SQL_HOST", "SQL_PORT", "SQL_USER", "SQL_PASSWORD", "ALERTS_BI_ADMIN_DIR", "POETRY")
SAMPLE = json.loads((REPO / "local" / "sample" / "mock_teams.json").read_text())
TEAM_IDS = {team["id"] for team in SAMPLE["teams"]}
needs_stack = pytest.mark.skipif(
    os.environ.get("ICECREAM_STACK") != "1",
    reason="builds the real local stack (Docker, SQL Server, Grafana on :3400); set ICECREAM_STACK=1",
)


class Calls:
    """A stand-in for subprocess.run and the SQL steps; remembers what it was asked."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.envs: list[Mapping[str, str] | None] = []
        self.cwds: list[Path | None] = []
        self.sql: list[str] = []
        self.fail: str | None = None  # a word of the command that fails
        self.running = False  # whether SQL Server's container is already up
        self.setup_output = "applied 025_web_sessions\napplied 026_rule_migrations\n"

    def run(self, args: Sequence[str], **options: Any) -> subprocess.CompletedProcess[str]:
        command = list(args)
        self.commands.append(command)
        self.envs.append(options.get("env"))
        self.cwds.append(options.get("cwd"))
        assert options.get("capture_output") is True, "a step's output must be held back"
        assert isinstance(args, list), "an argument list, never a shell string"
        code = 1 if self.fail and self.fail in command else 0
        # Every command says something secret on both streams; none of it may reach the output.
        noise = f"{PASSWORD} {TOKEN}"
        stdout = noise
        if command[:3] == ["docker", "inspect", "--format"]:
            stdout = f"PATH=/bin\nMSSQL_SA_PASSWORD={PASSWORD}\n"
            if "State.Running" in command[3]:
                stdout = "true\n" if self.running else "false\n"
        elif "load_icecream_sample.py" in " ".join(command):
            stdout = "Checkout Platform: 6 weeks, 160 alert rows, 2 migrated rules\n"
        elif command[-2:] == ["db", "setup"]:
            stdout = self.setup_output
        return subprocess.CompletedProcess(command, code, stdout, noise)

    def poetry_runs(self) -> list[tuple[Path | None, Mapping[str, str] | None]]:
        """The working directory and environment of each admin step."""
        found = zip(self.commands, self.cwds, self.envs, strict=True)
        return [(cwd, env) for command, cwd, env in found if command[0] == "poetry"]

    def started(self) -> list[list[str]]:
        """The commands that are not a question to Docker."""
        return [c for c in self.commands if c[:2] != ["docker", "inspect"]]

    def installed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(stack.subprocess, "run", self.run)
        monkeypatch.setattr(stack, "wait_for_sql", lambda config: self.sql.append("wait"))
        monkeypatch.setattr(
            stack, "ensure_database", lambda config: self.sql.append("create") or True
        )
        monkeypatch.setattr(stack, "drop_database", lambda config, name: self.sql.append(name))


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    found = Calls()
    found.installed(monkeypatch)

    def seed(grafana_url: str, env_path: Path) -> None:
        update_env_file(env_path, {"GRAFANA_URL": grafana_url, "GRAFANA_ADMIN_TOKEN": TOKEN})
        print("Seeded Grafana: 1 data source, 10 folders, 8 contact points, 71 rules.")

    monkeypatch.setattr(stack.seed_grafana, "main", seed)
    return found


@pytest.fixture
def admin(tmp_path: Path) -> Path:
    folder = tmp_path / "admin"
    (folder / "scripts").mkdir(parents=True)
    (folder / "docker-compose.yml").write_text("services: {}\n")
    (folder / "scripts" / "load_icecream_sample.py").write_text("")
    (folder / ".env").write_text(
        f"SQL_HOST=127.0.0.1\nSQL_PORT=14330\nSQL_USER={SQL_USER}\n"
        f"SQL_PASSWORD={PASSWORD}\nSQL_DATABASE=alerts_bi_dev\nSQL_TEST_DATABASE=alerts_bi_test\n"
    )
    return folder


def test_stack_prints_no_secret(
    calls: Calls, admin: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env_path = tmp_path / ".env"

    stack.up(admin, env_path)

    shown = capsys.readouterr()
    written = dict(dotenv_values(env_path))
    # Every value `up` writes: the SQL settings, the Grafana URL and token, the session secret.
    assert {"SQL_PASSWORD", "GRAFANA_ADMIN_TOKEN", "SESSION_SECRET", "SQL_DATABASE"} <= set(written)
    for key, value in written.items():
        assert value
        assert value not in shown.out + shown.err, key
    assert written["SQL_PASSWORD"] == PASSWORD
    assert written["SQL_USER"] == SQL_USER
    assert (env_path.stat().st_mode & 0o777) == 0o600
    # What it does say: step names and counts.
    assert "2 migrations applied" in shown.out
    assert "160 alert rows" in shown.out


def test_stack_up_runs_the_steps_in_order(calls: Calls, admin: Path, tmp_path: Path) -> None:
    stack.up(admin, tmp_path / ".env")

    local, theirs = str(grafana_ctl.LOCAL_COMPOSE), str(admin / "docker-compose.yml")
    assert calls.started() == [
        ["docker", "compose", "-p", "icecream", "-f", local, "up", "-d", "--wait"],
        ["docker", "compose", "-f", theirs, "up", "-d", "sqlserver"],
        ["poetry", "run", "alerts-bi-admin", "db", "setup"],
        [
            "poetry",
            "run",
            "python",
            "scripts/load_icecream_sample.py",
            "--sample",
            str(stack.SAMPLE),
            "--grafana-url",
            "http://127.0.0.1:3400",  # the local Grafana: where seed_grafana put the rules
        ],
    ]
    assert calls.sql == ["wait", "create"]
    # Admin's two steps run in its checkout, on the disposable database, with the settings it
    # needs, and not inside this repository's virtualenv.
    runs = calls.poetry_runs()
    assert [cwd for cwd, _ in runs] == [admin, admin]
    for _, env in runs:
        assert env is not None
        assert env["SQL_DATABASE"] == "icecream_local"
        assert env["SQL_PASSWORD"] == PASSWORD
        assert "VIRTUAL_ENV" not in env


def test_up_writes_the_connection_settings_and_keeps_the_other_lines(
    calls: Calls, admin: Path, tmp_path: Path
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("LOG_LEVEL=debug\nSQL_DATABASE=alerts_bi_dev\nSESSION_COOKIE_SECURE=true\n")

    stack.up(admin, env_path)

    written = dotenv_values(env_path)
    assert written["LOG_LEVEL"] == "debug"
    assert written["SQL_DATABASE"] == "icecream_local"
    assert written["SQL_HOST"] == "127.0.0.1"
    assert written["SQL_PORT"] == "14330"
    assert written["SESSION_COOKIE_SECURE"] == "auto"
    assert written["GRAFANA_ADMIN_TOKEN"] == TOKEN


@pytest.mark.parametrize(
    "before", ["", "SESSION_SECRET=", "SESSION_SECRET=change-me-in-production"]
)
def test_a_missing_session_secret_is_made_and_kept(
    calls: Calls, admin: Path, tmp_path: Path, before: str
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(before)

    stack.up(admin, env_path)
    first = dotenv_values(env_path)["SESSION_SECRET"]
    assert first
    assert len(first) >= 16
    assert first != "change-me-in-production"

    stack.up(admin, env_path)
    assert dotenv_values(env_path)["SESSION_SECRET"] == first


def test_a_real_session_secret_is_kept(calls: Calls, admin: Path, tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("SESSION_SECRET=mine-mine-mine-mine-1\n")

    stack.up(admin, env_path)

    assert dotenv_values(env_path)["SESSION_SECRET"] == "mine-mine-mine-mine-1"


def test_the_password_comes_from_the_running_container_when_nothing_else_has_it(
    calls: Calls, admin: Path, tmp_path: Path
) -> None:
    (admin / ".env").write_text("SQL_HOST=localhost\n")

    stack.up(admin, tmp_path / ".env")

    # After SQL Server is started: the container exists only then.
    flat = [" ".join(command) for command in calls.commands]
    inspected = next(i for i, command in enumerate(flat) if ".Config.Env" in command)
    assert inspected > flat.index(
        f"docker compose -f {admin / 'docker-compose.yml'} up -d sqlserver"
    )
    assert dotenv_values(tmp_path / ".env")["SQL_PASSWORD"] == PASSWORD


def test_a_running_sql_server_is_used_as_it_is(calls: Calls, admin: Path, tmp_path: Path) -> None:
    calls.running = True  # e.g. started by another checkout's compose project

    stack.up(admin, tmp_path / ".env")

    assert not any("sqlserver" in command for command in calls.started())
    assert calls.sql == ["wait", "create"]


def test_the_environment_beats_the_admin_file(
    calls: Calls, admin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SQL_PASSWORD", "from-the-environment-1!")

    stack.up(admin, tmp_path / ".env")

    assert dotenv_values(tmp_path / ".env")["SQL_PASSWORD"] == "from-the-environment-1!"


def test_a_failed_step_names_itself_and_nothing_it_printed(
    calls: Calls, admin: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.fail = "setup"

    code = stack.main(["up"], admin, tmp_path / ".env")

    shown = capsys.readouterr()
    assert code == 1
    assert "alerts-bi-admin db setup" in shown.err
    assert PASSWORD not in shown.out + shown.err
    assert TOKEN not in shown.out + shown.err
    # It stopped there: no seed, no loader.
    assert not (tmp_path / ".env").exists()


def test_down_stops_both_and_deletes_nothing(calls: Calls, admin: Path) -> None:
    stack.down(admin)

    assert calls.commands == [
        ["docker", "compose", "-p", "icecream", "-f", str(grafana_ctl.LOCAL_COMPOSE), "stop"],
        ["docker", "compose", "-f", str(admin / "docker-compose.yml"), "stop", "sqlserver"],
    ]
    assert calls.sql == []


def test_reset_drops_the_local_database_and_grafanas_volume_only(calls: Calls, admin: Path) -> None:
    stack.reset(admin)

    assert calls.sql == ["wait", "icecream_local"]
    flat = [" ".join(command) for command in calls.commands]
    assert f"docker compose -p icecream -f {grafana_ctl.LOCAL_COMPOSE} down -v" in flat
    assert all("-v" not in command for command in calls.commands if str(admin) in " ".join(command))
    # Admin's SQL Server was started to be asked, and stopped again.
    theirs = f"docker compose -f {admin / 'docker-compose.yml'}"
    assert flat.index(f"{theirs} up -d sqlserver") < flat.index(f"{theirs} stop sqlserver")


def test_nothing_but_the_local_database_is_ever_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_connection(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("connected")

    monkeypatch.setattr(stack, "connect", no_connection)
    config = SqlConfig("h", 1, "u", "p", "d", "t", False, True, 1000)
    for name in (
        "alerts_bi_test",
        "alerts_bi_dev",
        "icecream_it",
        "icecream_local_2",
        "master",
        "",
    ):
        with pytest.raises(ValueError, match="refusing"):
            stack.drop_database(config, name)


def test_the_librarys_own_lines_are_not_shown(
    calls: Calls, admin: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # alerts_bi_shared says which server it reaches, once per server, when it connects unencrypted.
    stack.main(["down"], admin, tmp_path / ".env")
    unencrypted = SqlConfig(
        "sql-warning.example.test", 14333, "u", "p", "d", "t", False, True, 1000
    )

    encryption_connect_args(unencrypted)

    shown = capsys.readouterr()
    assert "sql-warning.example.test" not in shown.out + shown.err


def test_the_childs_own_text_is_not_shown_when_nothing_was_applied(
    calls: Calls, admin: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # With no "applied" line the child's own text is not passed on: a fixed one is shown.
    calls.setup_output = f"anything it likes, {PASSWORD} {TOKEN}\n"

    stack.up(admin, tmp_path / ".env")

    shown = capsys.readouterr()
    assert "Migrations: up to date" in shown.out
    assert PASSWORD not in shown.out + shown.err
    assert TOKEN not in shown.out + shown.err


def test_an_unexpected_error_shows_its_type_and_never_its_text(
    calls: Calls,
    admin: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuses(config: SqlConfig) -> None:
        raise RuntimeError(f"login failed for {SQL_USER} with {PASSWORD}")

    monkeypatch.setattr(stack, "ensure_database", refuses)

    assert stack.main(["up"], admin, tmp_path / ".env") == 1

    shown = capsys.readouterr()
    assert "Failed: RuntimeError" in shown.err
    for secret in (PASSWORD, SQL_USER, "login failed"):
        assert secret not in shown.out + shown.err


@pytest.mark.parametrize("command", ["up", "reset"])
@pytest.mark.parametrize("host", ["db.example.test", "10.0.0.5", "localhost.example.test", "::2"])
def test_a_sql_server_that_is_not_this_machine_is_refused(
    calls: Calls,
    admin: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
    host: str,
) -> None:
    (admin / ".env").write_text(f"SQL_HOST={host}\nSQL_PASSWORD={PASSWORD}\n")

    assert stack.main([command], admin, tmp_path / ".env") == 1

    shown = capsys.readouterr()
    assert shown.err.strip() == stack.NOT_LOCAL
    assert host not in shown.out + shown.err
    # Before anything ran or was written.
    assert calls.commands == []
    assert calls.sql == []
    assert not (tmp_path / ".env").exists()


def test_the_environment_cannot_aim_the_stack_at_another_server(
    calls: Calls, admin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SQL_HOST", "db.example.test")

    assert stack.main(["reset"], admin, tmp_path / ".env") == 1
    assert calls.sql == []


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "LocalHost"])
def test_this_machine_is_accepted_under_any_of_its_names(
    calls: Calls, admin: Path, tmp_path: Path, host: str
) -> None:
    (admin / ".env").write_text(f"SQL_HOST={host}\nSQL_PASSWORD={PASSWORD}\n")

    assert stack.main(["up"], admin, tmp_path / ".env") == 0


@pytest.mark.parametrize("command", ["up", "down", "reset"])
def test_every_call_on_this_repos_compose_file_names_its_project(
    calls: Calls,
    admin: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    # An exported COMPOSE_PROJECT_NAME would otherwise send `down -v` to another project.
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "alerts-bi")

    assert stack.main([command], admin, tmp_path / ".env") == 0

    local = [c for c in calls.commands if str(grafana_ctl.LOCAL_COMPOSE) in c]
    assert local
    for compose in local:
        assert compose[:6] == [
            "docker",
            "compose",
            "-p",
            "icecream",
            "-f",
            str(grafana_ctl.LOCAL_COMPOSE),
        ]


def test_the_admin_directory_is_required(
    calls: Calls, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert stack.main(["up"], None, tmp_path / ".env") == 1
    assert "ALERTS_BI_ADMIN_DIR" in capsys.readouterr().err
    assert calls.commands == []


def test_the_admin_directory_can_be_named_in_env_file(
    calls: Calls, admin: Path, tmp_path: Path
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(f"ALERTS_BI_ADMIN_DIR={admin}\n")

    assert stack.admin_dir(env_path) == admin


def test_an_admin_checkout_without_the_sample_loader_is_refused(
    calls: Calls, admin: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # An admin checkout of main has the migrations but not the loader; fail before any step runs.
    (admin / "scripts" / "load_icecream_sample.py").unlink()
    env_path = tmp_path / ".env"
    env_path.write_text(f"ALERTS_BI_ADMIN_DIR={admin}\n")

    assert stack.main(["up"], None, env_path) == 1

    assert "feat/icecream" in capsys.readouterr().err
    assert calls.commands == []


# -- grafana_ctl: the switches the old fake Grafana was for ---------------------------------


@pytest.fixture
def grafana() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=GRAFANA, assert_all_called=False) as router:
        yield router


def test_touch_rewrites_only_the_summary(grafana: respx.MockRouter) -> None:
    rule = {
        "uid": "r1",
        "title": "Rule one",
        "labels": {"component": "api"},
        "annotations": {"message": "m", "summary": "old"},
        "updated": "2026-12-01T10:00:00Z",
    }
    grafana.get("/api/v1/provisioning/alert-rules/r1").respond(200, json=rule)
    put = grafana.put("/api/v1/provisioning/alert-rules/r1").respond(
        200, json={**rule, "updated": "2026-12-03T10:00:00Z"}
    )

    with httpx.Client(base_url=GRAFANA) as http:
        before, after = grafana_ctl.touch(http, "r1")

    assert (before, after) == ("2026-12-01T10:00:00Z", "2026-12-03T10:00:00Z")
    sent = json.loads(put.calls.last.request.content)
    assert sent["annotations"]["summary"] != "old"
    assert sent["annotations"]["message"] == "m"
    assert {k: v for k, v in sent.items() if k != "annotations"} == {
        k: v for k, v in rule.items() if k != "annotations"
    }
    # Editable in the UI afterwards, like the seed's rules.
    assert put.calls.last.request.headers["X-Disable-Provenance"] == "true"


def test_touch_gives_a_rule_with_no_summary_one(grafana: respx.MockRouter) -> None:
    rule = {"uid": "r1", "annotations": {}, "updated": "t1"}
    grafana.get("/api/v1/provisioning/alert-rules/r1").respond(200, json=rule)
    put = grafana.put("/api/v1/provisioning/alert-rules/r1").respond(200, json=rule)

    with httpx.Client(base_url=GRAFANA) as http:
        grafana_ctl.touch(http, "r1")

    assert json.loads(put.calls.last.request.content)["annotations"]["summary"]


def test_touch_of_an_unknown_rule_is_a_short_message() -> None:
    with respx.mock(base_url=grafana_ctl.DEFAULT_GRAFANA_URL) as router:
        router.get("/api/v1/provisioning/alert-rules/nope").respond(404, json={})

        with pytest.raises(SystemExit, match="Grafana answered 404"):
            grafana_ctl.main(["touch", "nope"])


def test_stop_and_start_drive_the_grafana_service(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(
        grafana_ctl.subprocess, "run", lambda args, **_options: seen.append(list(args))
    )
    local = str(grafana_ctl.LOCAL_COMPOSE)

    grafana_ctl.main(["stop"])
    grafana_ctl.main(["start"])

    assert seen == [
        ["docker", "compose", "-p", "icecream", "-f", local, "stop", "grafana"],
        ["docker", "compose", "-p", "icecream", "-f", local, "up", "-d", "--wait", "grafana"],
    ]


def test_a_uid_is_one_path_segment() -> None:
    with respx.mock(base_url=grafana_ctl.DEFAULT_GRAFANA_URL) as router:
        rule = {"uid": "x", "annotations": {}, "updated": "t"}
        got = router.route(method="GET").respond(200, json=rule)
        put = router.route(method="PUT").respond(200, json=rule)

        grafana_ctl.main(["touch", "a/b?c#d"])

    expected = b"/api/v1/provisioning/alert-rules/a%2Fb%3Fc%23d"
    assert got.calls.last.request.url.raw_path == expected
    assert put.calls.last.request.url.raw_path == expected


def test_touch_tells_an_unknown_uid_from_another_failure() -> None:
    with respx.mock(base_url=grafana_ctl.DEFAULT_GRAFANA_URL) as router:
        router.get("/api/v1/provisioning/alert-rules/gone").respond(404, json={})
        router.get("/api/v1/provisioning/alert-rules/sick").respond(500, text="stack trace")

        with pytest.raises(SystemExit) as unknown:
            grafana_ctl.main(["touch", "gone"])
        with pytest.raises(SystemExit) as failed:
            grafana_ctl.main(["touch", "sick"])

    assert str(unknown.value) == "Grafana answered 404. Is the UID right?"
    assert str(failed.value) == "Grafana answered 500."
    assert "stack trace" not in str(failed.value)


def test_touch_of_a_grafana_that_is_down_says_so() -> None:
    with respx.mock(base_url=grafana_ctl.DEFAULT_GRAFANA_URL) as router:
        router.get("/api/v1/provisioning/alert-rules/r1").mock(side_effect=httpx.ConnectError("x"))

        with pytest.raises(SystemExit, match="did not answer"):
            grafana_ctl.main(["touch", "r1"])


@pytest.mark.parametrize("command", ["stop", "start"])
@pytest.mark.parametrize(
    "failure", [subprocess.CalledProcessError(3, "docker"), FileNotFoundError()]
)
def test_a_docker_failure_is_a_fixed_message(
    monkeypatch: pytest.MonkeyPatch, command: str, failure: Exception
) -> None:
    def broken(args: Sequence[str], **_options: Any) -> None:
        raise failure

    monkeypatch.setattr(grafana_ctl.subprocess, "run", broken)

    with pytest.raises(SystemExit) as stopped:
        grafana_ctl.main([command])

    message = str(stopped.value)
    assert message.startswith("Docker could not ")
    assert "Traceback" not in message


# -- the real stack (ICECREAM_STACK=1) ------------------------------------------------------


@pytest.fixture(scope="module")
def built() -> None:
    """`stack.py up`, as a person runs it, once."""
    admin = os.environ.get("ALERTS_BI_ADMIN_DIR") or str(REPO.parent / "alerts-bi-admin-icecream")
    done = subprocess.run(
        [sys.executable, str(REPO / "local" / "stack.py"), "up"],
        cwd=REPO,
        env={**os.environ, "ALERTS_BI_ADMIN_DIR": admin},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


@pytest.fixture
def live(built: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """The backend, started the way `python -m icecream` would, on what `up` wrote to .env."""
    values = {key: value for key, value in dotenv_values(REPO / ".env").items() if value}
    for key in ("SQL_HOST", "SQL_PORT", "SQL_USER", "SQL_PASSWORD"):
        monkeypatch.setenv(key, values[key])
    with TestClient(create_app(Settings.from_env({**os.environ, **values}))) as client:
        yield client


@needs_stack
def test_stack_up(live: TestClient) -> None:
    assert live.get("/healthz").status_code == 200

    signed_in = live.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert signed_in.status_code == 200
    teams = live.get("/api/teams")
    assert teams.status_code == 200
    assert {team["team_id"] for team in teams.json()} == TEAM_IDS
    assert len(teams.json()) == 6


@needs_stack
def test_touch_moves_updated(built: None) -> None:
    uid = next(iter(seed_data.all_rules()))["uid"]
    path = f"/api/v1/provisioning/alert-rules/{uid}"
    with httpx.Client(
        base_url=grafana_ctl.DEFAULT_GRAFANA_URL, auth=grafana_ctl.ADMIN_AUTH
    ) as http:
        before = http.get(path).json()
        time.sleep(1.1)  # `updated` has a whole second's resolution
        grafana_ctl.touch(http, uid)
        after = http.get(path).json()

    assert datetime.fromisoformat(after["updated"]) > datetime.fromisoformat(before["updated"])
    assert after["annotations"]["summary"] != before["annotations"].get("summary")
    assert after["title"] == before["title"]
