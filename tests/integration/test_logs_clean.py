"""At DEBUG, with the assistant off, no log record or stderr line carries the password, the service
token, the session cookie or a rule's label: a real sign-in, a screen read and one write, on
test_migrate.py's harness (SQL on `alerts_bi_test`, Grafana and compliance mocked)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.session.middleware import COOKIE_NAME
from tests.conftest import ADMIN_TOKEN, PASSWORD
from tests.integration import test_migrate as base

pytestmark = pytest.mark.integration

# The fixtures of test_migrate.py, under their own names.
copy_uids = base.copy_uids
grafana = base.grafana
pool = base.pool
sign_in = base.sign_in
sql_settings = base.sql_settings
team_id = base.team_id


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return replace(settings, log_level="debug")


def test_no_secret_in_logs(
    sign_in: Callable[[str], TestClient],
    grafana: base.Grafana,
    team_id: str,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    client = sign_in("Admin")  # the sign-in itself is logged at DEBUG too
    cookie = client.cookies[COOKIE_NAME]

    assert client.get(f"/api/folders/{base.SRC}/rules?team={team_id}").status_code == 200
    assert base.migrate(client, team_id).status_code == 200

    logged = caplog.text + "\n".join(str(record.__dict__) for record in caplog.records)
    logged += capsys.readouterr().err
    assert caplog.records, "the requests were logged"
    for secret in (PASSWORD, ADMIN_TOKEN, cookie, base.SECRET_LABEL):
        assert secret not in logged, secret
