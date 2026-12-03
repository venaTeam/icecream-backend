"""The assistant sits behind one switch and one import; with the switch off Icecream is unchanged."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.assistant.runtime import AssistantRuntime
from icecream.config import Settings
from tests.conftest import GRAFANA, memory_app

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contract" / "openapi.json"
PARENTS: dict[ast.AST, ast.AST] = {}


def assistant_imports(path: Path, package: tuple[str, ...] | None = None) -> list[ast.stmt]:
    """Import / ImportFrom nodes naming the assistant package, however spelled
    (`import a.b`, `from a import b`, `from .b import c`, `from . import b`).
    `package` is the file's own package; by default, taken from its path."""
    if package is None:
        package = path.relative_to(ROOT).parts[:-1]
    tree = ast.parse(path.read_text("utf-8"))
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            PARENTS[child] = parent
    found: list[ast.stmt] = []
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            anchor = package[: len(package) - node.level + 1] if node.level else ()
            base = ".".join((*anchor, node.module or "")).strip(".")
            names = [base, *(f"{base}.{alias.name}" for alias in node.names)]
        if any(n == "icecream.assistant" or n.startswith("icecream.assistant.") for n in names):
            assert isinstance(node, ast.stmt)
            found.append(node)
    return found


def enclosing(node: ast.stmt) -> tuple[str, str]:
    """The function and the `if` test that an import sits directly in."""
    guard, function = PARENTS[node], PARENTS[PARENTS[node]]
    assert isinstance(guard, ast.If)
    assert node in guard.body
    assert isinstance(function, ast.FunctionDef)
    return function.name, ast.unparse(guard.test)


def outside_the_assistant(root: Path, name: str) -> list[Path]:
    return [p for p in (ROOT / root).rglob("*.py") if p.relative_to(ROOT / root).parts[0] != name]


def test_only_main_imports_the_assistant_and_only_behind_the_switch() -> None:
    found = {
        p.relative_to(ROOT).as_posix(): nodes
        for p in outside_the_assistant(Path("icecream"), "assistant")
        if (nodes := assistant_imports(p))
    }
    assert list(found) == ["icecream/main.py"]
    assert len(found["icecream/main.py"]) == 1
    assert enclosing(found["icecream/main.py"][0]) == ("create_app", "settings.assistant_enabled")


def test_nothing_reaches_the_assistant_by_name() -> None:
    # importlib / __import__ with the package's name would dodge the AST walk.
    for p in outside_the_assistant(Path("icecream"), "assistant"):
        count = p.read_text("utf-8").count("icecream.assistant")
        assert count == (1 if p.name == "main.py" and p.parent.name == "icecream" else 0), p


def test_icecream_tests_never_import_the_assistant() -> None:
    offenders = [
        p for p in outside_the_assistant(Path("tests"), "assistant") if assistant_imports(p)
    ]
    assert offenders == []


@pytest.mark.parametrize(
    ("line", "package"),
    [
        ("import icecream.assistant", ("icecream",)),
        ("import icecream.assistant.routes as r", ("icecream",)),
        ("from icecream import assistant", ("icecream", "routes")),
        ("from icecream.assistant import routes", ("icecream",)),
        ("from icecream.assistant.routes import mount", ("icecream",)),
        ("from .assistant import routes", ("icecream",)),
        ("from . import assistant", ("icecream",)),
        ("from .. import assistant", ("icecream", "routes")),
        ("from ..assistant.routes import mount", ("icecream", "routes")),
    ],
)
def test_the_boundary_catches_every_spelling(
    line: str, package: tuple[str, ...], tmp_path: Path
) -> None:
    source = tmp_path / "spelled.py"
    source.write_text(f"def f() -> None:\n    {line}\n", "utf-8")
    assert len(assistant_imports(source, package)) == 1


def test_the_boundary_ignores_other_imports(tmp_path: Path) -> None:
    source = tmp_path / "other.py"
    source.write_text("from icecream import actions\nfrom .config import Settings\n", "utf-8")
    assert assistant_imports(source, ("icecream",)) == []


def test_icecream_runs_with_the_assistant_package_missing() -> None:
    # A fresh interpreter where importing the package fails: the off app still builds.
    script = (
        "import sys; sys.modules['icecream.assistant'] = None\n"
        "from tests.conftest import memory_app, Settings, GRAFANA, COMPLIANCE, ADMIN_TOKEN\n"
        "app = memory_app(Settings(grafana_url=GRAFANA, compliance_service_url=COMPLIANCE,"
        " session_secret='test-secret-0123456789', grafana_admin_token=ADMIN_TOKEN))\n"
        "assert not any(m.startswith('icecream.assistant') for m in sys.modules if sys.modules[m])\n"
        "from fastapi.testclient import TestClient\n"
        "assert TestClient(app).get('/api/assistant/status').status_code == 404\n"
    )
    subprocess.run([sys.executable, "-c", script], cwd=ROOT, check=True)


def test_off_api_is_the_committed_contract(settings: Settings) -> None:
    app = memory_app(replace(settings, assistant_enabled=False))
    assert app.openapi() == json.loads(CONTRACT.read_text())
    with TestClient(app) as c:
        unknown = c.get("/api/no-such-route")
        off = c.get("/api/assistant/status")
    # Icecream's own 404 body (errors.py maps Starlette's 404 to `not_found`), whatever it is.
    assert off.status_code == 404
    assert off.json() == unknown.json()


def test_on_api_publishes_no_new_operation(app: FastAPI) -> None:
    assert app.openapi() == json.loads(CONTRACT.read_text())


def test_status_when_on(logged_in: TestClient) -> None:
    assert logged_in.get("/api/assistant/status").json() == {
        "enabled": True,
        "grafana_url": GRAFANA,
        "dry_run": False,
    }


def test_status_needs_a_session(client: TestClient) -> None:
    assert client.get("/api/assistant/status").status_code == 401


def test_the_runtime_closes_after_icecreams_own_shutdown(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []

    async def close(self: AssistantRuntime) -> None:
        seen.append(app.state.services.grafana_http.is_closed)

    monkeypatch.setattr(AssistantRuntime, "close", close)
    with TestClient(app):
        assert seen == []
    assert seen == [True]
