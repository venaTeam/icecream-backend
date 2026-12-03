"""`python -m icecream`: serving with no command, and what the two registry commands print when
they fail. The SQL side of both runs in tests/integration/test_old_import.py."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from icecream.__main__ import main
from icecream.grafana.client import GRAFANA_UNREACHABLE
from icecream.registry.old_import import (
    OLD_FILE_UNREADABLE,
    OldRegistryUnreadable,
    import_old_registry,
)
from tests.conftest import (
    ADMIN_TOKEN,
    COMPLIANCE,
    GRAFANA,
    RULES,
    FakePool,
    fake_pool,
)

DOWN = "Grafana can't be reached. Try again."


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakePool:
    """The service's settings, a directory with no .env, and a pool that records its statements."""
    monkeypatch.chdir(tmp_path)
    for name, value in {
        "SESSION_SECRET": "test-secret-0123456789",
        "GRAFANA_ADMIN_TOKEN": ADMIN_TOKEN,
        "GRAFANA_URL": GRAFANA,
        "COMPLIANCE_SERVICE_URL": COMPLIANCE,
        "UI_BACKEND_PORT": "3456",
    }.items():
        monkeypatch.setenv(name, value)
    pool = FakePool()
    monkeypatch.setattr("icecream.__main__.open_pool", lambda _settings: fake_pool(pool))
    return pool


def test_no_command_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    served: list[dict[str, Any]] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **options: served.append({app: options}))
    main([])
    assert served == [
        {
            "icecream.main:create_app": {
                "factory": True,
                "host": "0.0.0.0",
                "port": 3456,
                "workers": 1,
            }
        }
    ]


def test_grafana_unreachable_stops_seeding_with_the_fixed_text_and_writes_nothing(
    environment: FakePool, mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    mock.get(RULES).mock(side_effect=httpx.ConnectError("down: glsa_secret"))
    with pytest.raises(SystemExit) as raised:
        main(["seed-registry"])
    assert raised.value.code == GRAFANA_UNREACHABLE == DOWN
    assert environment.db.sql == []  # the registry was never asked
    output = capsys.readouterr()
    assert (output.out, output.err) == ("", "")  # not even a log line


def test_a_missing_setting_stops_a_command_with_its_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GRAFANA_ADMIN_TOKEN")
    with pytest.raises(SystemExit) as raised:
        main(["seed-registry"])
    assert raised.value.code == "Invalid configuration: GRAFANA_ADMIN_TOKEN must be set"


def test_an_old_file_that_is_not_there_is_not_created_and_stops_the_import(
    environment: FakePool, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "nowhere" / "migrations.db"
    with pytest.raises(SystemExit) as raised:
        main(["import-registry", str(missing)])
    assert raised.value.code == OLD_FILE_UNREADABLE
    assert not missing.parent.exists()
    assert environment.db.sql == []
    output = capsys.readouterr()
    assert (output.out, output.err) == ("", "")


def test_a_file_that_is_not_a_database_is_unreadable_and_nothing_is_written(
    environment: FakePool, tmp_path: Path
) -> None:
    path = tmp_path / "text.db"
    path.write_text("not a database, only some text that is long enough to be read as a header")
    with pytest.raises(OldRegistryUnreadable):
        import_old_registry(path, fake_pool(environment))
    assert environment.db.sql == []
