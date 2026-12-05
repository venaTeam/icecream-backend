"""V2-3: a rule's pending period and no-data / error states, written through Edit (`EditIn.settings`)
on a real SQL Server, with Grafana faked over HTTP. The harness is test_edit_rule.py's.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import pytest
import respx
from fastapi.testclient import TestClient

from tests.conftest import mock_permissions
from tests.integration import test_edit_rule as edit_base
from tests.integration.test_edit_rule import (
    NEEDS_ACCESS,
    Puts,
    serve,
    v1_rule,
    v2_rule,
)
from tests.integration.test_migrate import ORIGINAL, SRC, UPDATED, Grafana, error
from tests.test_permissions import grant

pytestmark = pytest.mark.integration

audited = edit_base.audited
client = edit_base.client
grafana = edit_base.grafana
pool = edit_base.pool
puts = edit_base.puts
sign_in = edit_base.sign_in
sql_settings = edit_base.sql_settings
team_id = edit_base.team_id

STUCK = {"noDataState": "Alerting", "execErrState": "KeepLast"}


def apply(http: TestClient, team_id: str, settings: dict[str, Any], updated: str = UPDATED) -> Any:
    """The fix card's click: no field changed, the settings, the fix's `updated`."""
    body = {"team": team_id, "values": {}, "updated": updated, "settings": settings}
    return http.put(f"/api/rules/{ORIGINAL}", json=body)


@pytest.mark.parametrize("rule", [v1_rule, v2_rule], ids=["v1", "v2"])
def test_settings_only_edit_audits_names_only(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
    rule: Callable[..., dict[str, Any]],
) -> None:
    old = serve(grafana, rule(**STUCK))
    caplog.set_level(logging.DEBUG)

    response = apply(
        client, team_id, {"for": "10m", "no_data_state": "OK", "exec_err_state": "Error"}
    )

    assert response.status_code == 200, response.text
    [sent] = puts.sent
    # The three settings, and nothing else: labels (the operator too, R-B3) and annotations stay.
    assert sent == {**old, "for": "10m", "noDataState": "OK", "execErrState": "Error"}
    [change] = audited()
    assert json.loads(change["fields"]) == ["execErrState", "for", "noDataState"]
    for value in ("10m", "Alerting", "KeepLast"):
        assert value not in str(change)
        assert value not in caplog.text


def test_a_setting_the_rule_has_already_is_no_change(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    serve(grafana, v1_rule(**STUCK))  # `for` is 5m

    response = apply(client, team_id, {"for": "5m", "exec_err_state": "Error"})

    assert response.status_code == 200, response.text
    assert puts.sent[0]["execErrState"] == "Error"
    assert [json.loads(row["fields"]) for row in audited()] == [["execErrState"]]
    # Nothing different at all: nothing is sent.
    assert apply(client, team_id, {"for": "5m"}, response.json()["updated"]).status_code == 200
    assert len(puts.sent) == 1


def test_values_the_rule_fails_today_never_refuse_a_settings_only_apply(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    """A fix changes settings only: a v1 rule with an empty message and a v2 rule missing a
    required label take it, labels and annotations as their own; with a value changed, the same
    rules are still held to the existing checks."""
    v1 = v1_rule(**STUCK)
    v1["annotations"] = {**v1["annotations"], "message": ""}
    v2 = v2_rule(**STUCK)
    v2["labels"] = {k: v for k, v in v2["labels"].items() if k != "site"}
    settings = {"no_data_state": "OK", "exec_err_state": "Error"}
    for old, value, refused in (
        (v1, {"severity": "critical"}, "message"),
        (v2, {"component": "checkout"}, "missing_fields"),
    ):
        serve(grafana, old)
        changed = {"team": team_id, "values": value, "updated": UPDATED, "settings": settings}
        control = client.put(f"/api/rules/{ORIGINAL}", json=changed)
        assert control.status_code == 400, control.text
        assert error(control)[1] == refused
        assert puts.sent == []

        response = apply(client, team_id, settings)

        assert response.status_code == 200, response.text
        assert puts.sent.pop() == {**old, "noDataState": "OK", "execErrState": "Error"}
    assert [json.loads(row["fields"]) for row in audited()] == [["execErrState", "noDataState"]] * 2


def test_a_stale_settings_only_apply_is_a_409(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    serve(grafana, v1_rule(**STUCK))

    response = apply(client, team_id, {"for": "10m"}, updated="2026-01-01T00:00:00Z")

    assert error(response)[:2] == (409, "changed")
    assert puts.sent == []


def test_bad_duration_is_a_400_on_for(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    serve(grafana, v1_rule())
    message = "'5 minutes' is not a duration like 30s, 5m or 1h30m."

    response = apply(client, team_id, {"for": "5 minutes"})

    assert error(response) == (400, "for", message)
    assert response.json()["fields"] == {"for": message}
    assert puts.sent == []
    assert audited() == []


def test_a_huge_duration_is_a_400_on_for_that_does_not_repeat_it(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    """Python's `int` refuses a 4,300-digit string: that was a 500, and the 400 echoed the value."""
    serve(grafana, v1_rule())
    sent = "9" * 90_000 + "m"

    response = apply(client, team_id, {"for": sent})

    status, field, message = error(response)
    assert (status, field) == (400, "for")
    assert message == f"'{sent[:16]}' is not a duration like 30s, 5m or 1h30m."
    assert len(response.text) < 1_000
    assert puts.sent == []
    assert audited() == []


def test_settings_edit_without_folder_edit_is_refused(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    """G-1: only the person's own Edit on the rule's folder writes."""
    serve(grafana, v1_rule(**STUCK))
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], SRC)
    viewer = sign_in("Editor")

    response = apply(viewer, team_id, {"no_data_state": "OK", "exec_err_state": "Error"})

    assert error(response) == (403, "folder_access", NEEDS_ACCESS)
    assert puts.sent == []
    assert audited() == []
