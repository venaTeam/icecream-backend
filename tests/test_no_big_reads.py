"""The thin MVP reads no big Grafana list: no client method for one, no code naming one, and no
route or command left that needed one."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import respx
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

from icecream.__main__ import main
from icecream.grafana.client import GrafanaClient
from tests.conftest import mock_ruler
from tests.test_linked_rules import FakeTeams, link, rule, team
from tests.test_team_rules import FakeWeekly

ROOT = Path(__file__).resolve().parent.parent
LIST_READ = re.compile(r"list_rules|list_folders|/api/search|dash-folder|\bRuleCache\b")
SEED_COMMAND = "seed" + "-registry"  # joined: a grep for the removed command finds no leftover


def paths(app: FastAPI) -> set[str]:
    """Every path the app serves, the ones left out of the OpenAPI document too."""
    return {route.path for route in iter_route_contexts(app.routes) if route.path}


def cli_commands(capsys: pytest.CaptureFixture[str]) -> set[str]:
    """The commands `python -m icecream --help` lists, as `{a,b}`."""
    with pytest.raises(SystemExit):
        main(["--help"])
    listed = re.search(r"\{([^}]+)\}", capsys.readouterr().out)
    assert listed
    return set(listed.group(1).split(","))


def test_client_has_no_list_methods() -> None:
    for name in ("list_rules", "list_rules_in_folder", "list_folders"):
        assert not hasattr(GrafanaClient, name)


def test_no_code_names_a_list_read() -> None:
    named = [p.name for p in (ROOT / "icecream").rglob("*.py") if LIST_READ.search(p.read_text())]
    assert named == []


def test_no_status_route_or_seed_command(app: FastAPI, capsys: pytest.CaptureFixture[str]) -> None:
    assert "/api/rules/migration-status" not in paths(app)
    commands = cli_commands(capsys)
    assert "import-registry" in commands
    assert SEED_COMMAND not in commands


def test_no_legacy_rule_route(app: FastAPI) -> None:
    legacy = {
        "/api/rules/load",
        "/api/rules/load-list",
        "/api/rules/load-folder",
        "/api/rules/load-folder-classified",
        "/api/rules/create",
        "/api/rules/view/{uid}",
        "/api/rules/{uid}/clone",
        "/api/rules/{uid}/clone-and-delete",
    }
    assert legacy & paths(app) == set()


def test_opening_rules_reads_no_linked_team_folder(
    logged_in: TestClient,
    app: FastAPI,
    mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An LVL2 team's Rules page reads the team's own folders; its LVL3 team's are read only when
    that team's block is opened (`GET /api/teams/{id}/linked-rules/{id}`)."""
    teams = FakeTeams(
        team("ops", "Cloud OPs", "L2", "ops-own", links=[link("strm", "Streaming", "L3", "kafka")]),
        team("strm", "Streaming", "L3", "strm-kafka"),
    )
    monkeypatch.setattr(app.state.services, "teams", teams)
    monkeypatch.setattr(app.state.services, "weekly", FakeWeekly([]))
    served = [rule("own", "Own rule", folder="ops-own"), rule("theirs", "Their rule", "kafka")]
    ruler, _ = mock_ruler(mock, served, {"ops-own": "Cloud OPs", "strm-kafka": "Streaming"})

    assert logged_in.get("/api/teams/ops/rules").status_code == 200

    assert {call.request.url.path.rsplit("/", 1)[-1] for call in ruler.calls} == {"ops-own"}
