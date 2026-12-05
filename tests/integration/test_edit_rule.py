"""Save the edit of a v1 or v2 rule (ICE-17 Task 7) on a real SQL Server (`icecream_it`, or
`SQL_TEST_DATABASE`), with Grafana and the compliance service faked over HTTP.

The harness is test_migrate.py's: its fixtures, its folders and its clean-up, whose uids start with
`icecream-mig-` and a random part of this run. `rule_changes` is append-only, so a test counts
the audit rows it adds instead of deleting them. Run with
`pytest -m integration -rs tests/integration/test_edit_rule.py`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.actions import edit as edit_action
from icecream.errors import DatabaseUnavailableError
from tests.conftest import GRAFANA, RULES, mock_permissions
from tests.integration import test_migrate as base
from tests.integration import test_migrate_and_delete as audit
from tests.integration.test_migrate import (
    ORIGINAL,
    POLICY,
    PREFIX,
    SECOND_POLICY,
    SECRET_LABEL,
    SECRET_VALUE,
    SRC,
    UPDATED,
    Grafana,
    error,
    original_rule,
    resolve,
)
from tests.test_permissions import grant

pytestmark = pytest.mark.integration

# The fixtures of test_migrate.py and test_migrate_and_delete.py, under their own names.
audited = audit.audited
client = base.client
grafana = base.grafana
pool = base.pool
sign_in = base.sign_in
sql_settings = base.sql_settings
team_id = base.team_id

NEW_UPDATED = "2026-03-05T06:07:08Z"
PUT = f"PUT {RULES.removeprefix(GRAFANA)}/{ORIGINAL}"
CHANGED = "This rule changed in Grafana after you opened it. Load it again to see the changes."
NEEDS_ACCESS = "This rule requires Grafana folder access."
TEMPLATE = '{{ $labels.instance }} "x" \\ {{ if gt $value 1.0 }}high{{ end }}'


class Puts:
    """The PUT of the rule: what is sent, and from then on Grafana has the rule as sent."""

    def __init__(self, grafana: Grafana) -> None:
        self.grafana = grafana
        self.sent: list[dict[str, Any]] = []
        self.route = grafana.mock.put(f"{RULES}/{ORIGINAL}").mock(side_effect=self._put)

    def _put(self, request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        rule = {**sent, "updated": NEW_UPDATED}
        self.sent.append(sent)
        self.grafana.original.respond(json=rule)
        return httpx.Response(200, json=rule)


@pytest.fixture
def puts(grafana: Grafana) -> Puts:
    return Puts(grafana)


def serve(grafana: Grafana, rule: dict[str, Any]) -> dict[str, Any]:
    """Grafana's rule list and its read of the rule are `rule`."""
    grafana.original.respond(json=rule)
    grafana.serve(rule)
    return rule


def v1_rule(**extra: Any) -> dict[str, Any]:
    """A v1 rule with labels the form never shows, one of them with capitals."""
    return original_rule(
        labels={
            "Team": "Ops",
            "object": "gateway",
            "component": "gw",
            "application": "Checkout",
            "severity": "high",
            "node_name": "node-1",
            "environment": "production",
            "secret": SECRET_LABEL,
        },
        annotations={
            "message": "Old message",
            "Runbook_url": "https://runbook.example/old",
            "summary": "Latency",
        },
        **extra,
    )


V1_FORM = {
    "message": "Old message",
    "Runbook_url": "https://runbook.example/old",
    "application": "Checkout",
    "severity": "high",
    "node_name": "node-1",
    "environment": "production",
}


def v2_rule(**extra: Any) -> dict[str, Any]:
    return original_rule(
        title="Checkout latency-v2",
        labels={
            POLICY: "TRUE",  # Grafana keeps the case it was given
            "Send-Alert": "true",
            "site": "dc1",
            "component": "gateway",
            "application": "Checkout",
            "severity": "critical",
            "Team": "Ops",
            "secret": SECRET_LABEL,
        },
        annotations={"message": "Latency is high", "summary": "Latency"},
        **extra,
    )


V2_FORM = {
    "site": "dc1",
    "component": "gateway",
    "application": "Checkout",
    "severity": "critical",
    "message": "Latency is high",
}


def body(team_id: str, **extra: Any) -> dict[str, Any]:
    return {"team": team_id, "values": V1_FORM, "updated": UPDATED, **extra}


def edit(http: TestClient, team_id: str, **extra: Any) -> httpx.Response:
    return http.put(f"/api/rules/{ORIGINAL}", json=body(team_id, **extra))


def edit_v1(http: TestClient, team_id: str, **values: str) -> httpx.Response:
    return edit(http, team_id, values={**V1_FORM, **values})


def edit_v2(http: TestClient, team_id: str, **values: str) -> httpx.Response:
    return edit(http, team_id, values={**V2_FORM, **values})


# What is saved.


def test_v1_edit_keeps_other_labels(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    serve(grafana, v1_rule())

    response = edit_v1(client, team_id, severity="critical", message="New message")

    assert response.status_code == 200, response.text
    [sent] = puts.sent
    old = v1_rule()
    # `object`, `component`, `Team` (with its capital) and the unknown ones stay, byte for byte.
    assert sent["labels"] == {**old["labels"], "severity": "critical"}
    assert sent["annotations"] == {**old["annotations"], "message": "New message"}
    # The rest of the rule is the one just read: query, group, title, folder (ED-2).
    assert {k: v for k, v in sent.items() if k not in ("labels", "annotations")} == {
        k: v for k, v in old.items() if k not in ("labels", "annotations")
    }
    assert puts.route.calls.last.request.headers["X-Disable-Provenance"] == "true"
    [change] = audited()
    assert (change["action"], json.loads(change["fields"])) == ("edit_v1", ["message", "severity"])


def test_the_answer_has_the_rule_and_its_states(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    serve(grafana, v1_rule())

    response = edit_v1(client, team_id, severity="critical")

    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["rule"]["uid"] == ORIGINAL
    assert answer["rule"]["title"] == "Checkout latency"
    assert answer["rule"]["schema"] == "v1"
    # No state moves by an edit before Check fixed exists (ICE-19): before and after agree.
    assert answer["state"] == answer["rule"]["state"] == answer["previous"]


def test_a_second_save_of_the_same_form_is_no_conflict(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    """The answer has the rule's new `updated`: sent with the next save, it matches (GR-6)."""
    serve(grafana, v1_rule())

    first = edit_v1(client, team_id, severity="critical")
    assert (first.status_code, first.json()["updated"]) == (200, NEW_UPDATED)
    second = edit(
        client,
        team_id,
        values={**V1_FORM, "severity": "high"},
        updated=first.json()["updated"],
    )

    assert second.status_code == 200, second.text
    assert [p["labels"]["severity"] for p in puts.sent] == ["critical", "high"]
    # The form's own `updated` is stale now.
    stale = edit_v1(client, team_id, severity="error")
    assert error(stale)[:2] == (409, "changed")


def test_nothing_changed_answers_the_rules_updated(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    serve(grafana, v1_rule())

    response = edit(client, team_id, values=V1_FORM)

    assert (response.status_code, response.json()["updated"]) == (200, UPDATED)
    assert puts.sent == []


def test_the_change_shows_at_once(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    serve(grafana, v1_rule())
    assert resolve(client, ORIGINAL).status_code == 200  # the rule list is cached, as it was

    assert edit_v1(client, team_id, severity="critical").status_code == 200

    # The list still says "high": the page is built from the cache the save put (NF-2).
    page = client.get(f"/api/rules/{ORIGINAL}", params={"team": team_id}).json()
    assert {"name": "severity", "value": "critical"} in page["labels"]


def test_v1_severity_outside_the_v2_list_saves(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    """A19: a v1 rule is held to lengths only, never to V2's allowed values."""
    serve(grafana, v1_rule())

    assert edit_v1(client, team_id, severity="error").status_code == 200
    assert puts.sent[0]["labels"]["severity"] == "error"


def test_v1_length_is_checked(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    serve(grafana, v1_rule())

    response = edit_v1(client, team_id, application="x" * 51)

    assert error(response)[:2] == (400, "invalid_values")
    assert response.json()["fields"] == {"application": "Longer than 50 characters"}
    assert puts.sent == []


def test_emptied_optional_removed(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    serve(grafana, v1_rule())

    response = edit_v1(client, team_id, Runbook_url="  ", node_name="")

    assert response.status_code == 200, response.text
    [sent] = puts.sent
    assert "node_name" not in sent["labels"]  # a label removed, not saved empty
    assert "Runbook_url" not in sent["annotations"]  # an annotation removed
    assert sent["labels"].keys() == v1_rule()["labels"].keys() - {"node_name"}
    assert sent["annotations"].keys() == {"message", "summary"}
    assert [json.loads(row["fields"]) for row in audited()] == [["Runbook_url", "node_name"]]


def test_a_value_is_saved_in_the_label_it_is_read_from(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    """The standard reads a label in any case: `Application` is the form's `application`."""
    rule = v1_rule()
    rule["labels"] = {
        "Application": "Checkout",
        **{k: v for k, v in rule["labels"].items() if k != "application"},
    }
    serve(grafana, rule)

    assert edit_v1(client, team_id, application="Billing").status_code == 200

    [sent] = puts.sent
    assert (sent["labels"]["Application"], "application" in sent["labels"]) == ("Billing", False)


def test_empty_message(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    serve(grafana, v1_rule())

    for message in ("", "   ", "\t\n" + chr(0xA0)):
        response = edit_v1(client, team_id, message=message)
        assert error(response) == (400, "message", "The message can't be empty.")
        assert response.json()["fields"] == {"message": "The message can't be empty."}

    assert puts.sent == []
    assert audited() == []


def test_template_and_quotes_kept(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    serve(grafana, v1_rule())
    message = f"  {TEMPLATE}  "

    assert edit_v1(client, team_id, message=message).status_code == 200

    # Exactly as sent, after the trim the forms use: no escaping, no unquoting, no rewriting.
    assert puts.sent[0]["annotations"]["message"] == TEMPLATE
    assert json.loads(puts.route.calls.last.request.content)["annotations"]["message"] == TEMPLATE


def test_v1_edit_ignores_a_policy_in_the_body(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    """A body has no policy (G-2); one that is sent changes nothing."""
    serve(grafana, v1_rule())

    response = edit(client, team_id, values={**V1_FORM, "severity": "critical"}, policy=POLICY)

    assert response.status_code == 200, response.text
    [sent] = puts.sent
    assert sent["labels"] == {**v1_rule()["labels"], "severity": "critical"}  # no policy label
    assert [json.loads(row["fields"]) for row in audited()] == [["severity"]]


def test_v1_edit_cannot_switch_to_v2(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    serve(grafana, v1_rule())

    # Not through a value of its own.
    response = edit(client, team_id, values={**V1_FORM, POLICY: "true"})
    assert error(response)[:2] == (400, "unknown_field")
    assert puts.sent == []
    assert audited() == []


def test_v1_only_its_six_fields(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    serve(grafana, v1_rule())

    for field in ("component", "object", "site", "Send-Alert", "Team", "title"):
        response = edit(client, team_id, values={**V1_FORM, field: "x"})
        assert error(response)[:2] == (400, "unknown_field")
        assert list(response.json()["fields"]) == [field]

    assert puts.sent == []


def test_nothing_changed_saves_nothing(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    serve(grafana, v1_rule())

    for values in (V1_FORM, {}, {"severity": " high "}):  # the trimmed value is the same
        response = edit(client, team_id, values=values)
        assert response.status_code == 200, response.text
        assert response.json()["previous"] == response.json()["state"]

    serve(grafana, v2_rule())
    assert edit_v2(client, team_id).status_code == 200

    assert grafana.writes() == []
    assert audited() == []


# v2.


def test_edit_keeps_the_rules_own_operator(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    """G-2: the team's first operator is POLICY; this rule's is another, mapped second."""
    own = v2_rule()
    own["labels"] = {k: v for k, v in own["labels"].items() if k != POLICY}
    own["labels"][SECOND_POLICY] = "TRUE"
    serve(grafana, own)

    response = edit_v2(client, team_id, severity="warning")

    assert response.status_code == 200, response.text
    [sent] = puts.sent
    assert sent["labels"] == {**own["labels"], "severity": "warning"}
    assert [json.loads(row["fields"]) for row in audited()] == [["severity"]]


def test_v2_edit_ignores_a_policy_in_the_body(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    serve(grafana, v2_rule())

    response = edit(client, team_id, values={**V2_FORM, "severity": "warning"}, policy="Appchi - x")

    assert response.status_code == 200, response.text
    [sent] = puts.sent
    assert sent["labels"] == {**v2_rule()["labels"], "severity": "warning"}  # no Appchi - x
    assert [json.loads(row["fields"]) for row in audited()] == [["severity"]]


def test_v2_edit_keeps_the_rest(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    serve(grafana, v2_rule())

    response = edit_v2(client, team_id, severity="warning", message=TEMPLATE)

    assert response.status_code == 200, response.text
    [sent] = puts.sent
    old = v2_rule()
    # The policy as Grafana has it ("TRUE"), `Send-Alert` and `Team` stay; so does `summary`.
    assert sent["labels"] == {**old["labels"], "severity": "warning"}
    assert sent["annotations"] == {**old["annotations"], "message": TEMPLATE}
    assert [json.loads(row["fields"]) for row in audited()] == [["message", "severity"]]


def test_v2_values_are_checked_as_a_whole(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    serve(grafana, v2_rule())

    missing = edit_v2(client, team_id, site=" ")
    assert error(missing)[:2] == (400, "missing_fields")
    assert missing.json()["message"] == "Fill in the required fields: site."

    # What was not sent is checked as the rule has it: severity "bogus" on a rule already.
    wrong = edit_v2(client, team_id, severity="bogus")
    assert error(wrong)[:2] == (400, "invalid_values")
    assert wrong.json()["fields"] == {"severity": "“bogus” is not an allowed value"}

    assert puts.sent == []


# What is refused before anything changes.


def test_unknown_team_is_not_found_first(client: TestClient, grafana: Grafana, puts: Puts) -> None:
    response = edit(client, f"{PREFIX}nobody", updated="stale")

    assert error(response) == (404, "not_found", "Team not found.")
    assert grafana.original.call_count == 0  # before anything is read
    assert puts.sent == []


def test_rule_gone(client: TestClient, grafana: Grafana, puts: Puts, team_id: str) -> None:
    grafana.original.respond(404)

    assert error(edit_v1(client, team_id)) == (404, "rule_deleted", "This rule was deleted.")
    assert puts.sent == []


def test_grafana_down_on_the_read(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    grafana.original.respond(500, json={"message": SECRET_VALUE})

    response = edit_v1(client, team_id)

    assert response.status_code == 502
    assert SECRET_VALUE not in response.text
    assert puts.sent == []


def test_changed_meanwhile(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    serve(grafana, v1_rule(updated="2026-03-04T09:09:09Z"))  # someone saved after the form

    response = edit_v1(client, team_id, severity="critical")

    assert error(response) == (409, "changed", CHANGED)  # GR-6
    assert puts.sent == []
    assert audited() == []
    # Loading it again gives the form its new `updated`, and the save passes.
    form = client.get(f"/api/rules/{ORIGINAL}/form", params={"team": team_id}).json()
    values = {**V1_FORM, "severity": "critical"}
    assert edit(client, team_id, values=values, updated=form["updated"]).status_code == 200


def test_no_edit_right(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], SRC)
    viewer = sign_in("Editor")  # the folder gives its Editors View only

    for updated in (UPDATED, "stale"):  # the right is asked before the form is compared (A6)
        response = edit(
            viewer, team_id, values={**V1_FORM, "severity": "critical"}, updated=updated
        )
        assert error(response) == (403, "folder_access", NEEDS_ACCESS)

    assert puts.sent == []
    assert audited() == []


def test_no_edit_right_on_the_folder_it_is_in_now(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
) -> None:
    """The folder asked is the rule's own, read fresh: not the team's, not the cache's."""
    mock_permissions(mock, [grant("Edit", builtInRole="Editor")], SRC)
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], base.DST)
    editor = sign_in("Editor")
    serve(grafana, v1_rule())
    assert resolve(editor, ORIGINAL).status_code == 200  # cached in SRC
    serve(grafana, v1_rule(folderUID=base.DST))  # moved since

    response = edit_v1(editor, team_id, severity="critical")

    assert error(response) == (403, "folder_access", NEEDS_ACCESS)
    assert puts.sent == []


# What fails after the checks.


def test_audit_fails_still_saved(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve(grafana, v1_rule())

    def broken(**_: Any) -> None:
        raise DatabaseUnavailableError

    client.app.state.services.rule_changes.record = broken  # type: ignore[attr-defined]
    caplog.set_level(logging.DEBUG)
    try:
        response = edit_v1(client, team_id, message=SECRET_VALUE, severity="critical")
    finally:
        del client.app.state.services.rule_changes.record  # type: ignore[attr-defined]

    assert response.status_code == 200, response.text  # Grafana has it (A11)
    assert puts.sent[0]["labels"]["severity"] == "critical"
    assert audited() == []
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any(ORIGINAL in text and "not recorded" in text for text in errors), caplog.text
    assert SECRET_VALUE not in caplog.text
    assert SECRET_LABEL not in caplog.text
    # The cache has it all the same: the next read is of the saved rule.
    page = client.get(f"/api/rules/{ORIGINAL}", params={"team": team_id}).json()
    assert {"name": "severity", "value": "critical"} in page["labels"]


def test_audit_has_names_not_values(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    pool: WebDatabasePool,
    audited: Callable[[], list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve(grafana, v1_rule())
    caplog.set_level(logging.DEBUG)

    response = edit_v1(client, team_id, message=SECRET_VALUE, application="Secret-App")

    assert response.status_code == 200, response.text
    [change] = audited()
    assert change == {
        "rule_uid": ORIGINAL,
        "rule_title": "Checkout latency",
        "folder_uid": SRC,
        "team_id": team_id,
        "action": "edit_v1",
        "fields": json.dumps(["application", "message"]),
        "reopened_original_uid": None,
        "changed_by": "alice",
    }
    # No value, old or new, in the audit row or in a log (NF-5, NF-6).
    for secret in (SECRET_VALUE, "Secret-App", SECRET_LABEL, "Old message"):
        assert secret not in str(change)
        assert secret not in caplog.text


def test_grafana_refuses_the_put(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve(grafana, v1_rule())
    assert resolve(client, ORIGINAL).status_code == 200  # cached
    puts.route.mock(side_effect=None).respond(400, json={"message": SECRET_VALUE})
    caplog.set_level(logging.DEBUG)

    response = edit_v1(client, team_id, message=SECRET_VALUE, severity="critical")

    assert error(response) == (
        502,
        "save_failed",
        "The change could not be saved in Grafana. Load the rule again to see what is there.",
    )
    assert SECRET_VALUE not in response.text + caplog.text
    assert audited() == []
    # Nothing is shown that Grafana did not take.
    page = client.get(f"/api/rules/{ORIGINAL}", params={"team": team_id}).json()
    assert {"name": "severity", "value": "high"} in page["labels"]


def test_rule_deleted_before_the_put(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    serve(grafana, v1_rule())
    puts.route.mock(side_effect=None).respond(404)

    assert error(edit_v1(client, team_id, severity="critical")) == (
        404,
        "rule_deleted",
        "This rule was deleted.",
    )


# Fix round 1: what fails once Grafana has the change, and a rule with no folder.


def test_answer_fails_after_the_put_says_it_was_saved(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GR-5: the first state read (before the PUT) works; the one for the answer raises."""
    serve(grafana, v1_rule())
    real, builds = edit_action.load_team_rules, []

    async def second_fails(*args: Any, **kwargs: Any) -> Any:
        builds.append(1)
        if len(builds) > 1:
            raise DatabaseUnavailableError
        return await real(*args, **kwargs)

    monkeypatch.setattr(edit_action, "load_team_rules", second_fails)
    caplog.set_level(logging.DEBUG)

    response = edit_v1(client, team_id, message=SECRET_VALUE, severity="critical")

    assert error(response) == (
        503,
        "saved_not_shown",
        "Saved in Grafana, but the rule could not be reloaded here. Load it again.",
    )
    assert len(puts.sent) == 1  # Grafana has the change ...
    [change] = audited()  # ... and so has the audit
    assert (change["action"], json.loads(change["fields"])) == ("edit_v1", ["message", "severity"])
    assert any(
        ORIGINAL in r.getMessage() and "could not be reloaded" in r.getMessage()
        for r in caplog.records
        if r.levelno == logging.ERROR
    ), caplog.text
    assert SECRET_VALUE not in caplog.text + response.text


def test_a_save_answered_with_no_json_is_saved(
    client: TestClient,
    grafana: Grafana,
    puts: Puts,
    team_id: str,
    audited: Callable[[], list[dict[str, Any]]],
) -> None:
    """A 2xx whose body is not JSON: Grafana has the change, so it is no `save_failed`."""
    serve(grafana, v1_rule())

    def saved_as_text(request: httpx.Request) -> httpx.Response:
        puts._put(request)  # Grafana has the change
        return httpx.Response(200, text="OK")

    puts.route.mock(side_effect=saved_as_text)

    response = edit_v1(client, team_id, severity="critical")

    assert response.status_code == 200, response.text
    assert response.json()["updated"] is None  # nothing to send with the next save: load the form
    assert [json.loads(row["fields"]) for row in audited()] == [["severity"]]
    page = client.get(f"/api/rules/{ORIGINAL}", params={"team": team_id}).json()
    assert {"name": "severity", "value": "critical"} in page["labels"]  # Grafana's, read on open


def test_a_rule_with_no_folder_grants_nothing(
    client: TestClient, grafana: Grafana, puts: Puts, team_id: str
) -> None:
    grafana.original.respond(json={k: v for k, v in v1_rule().items() if k != "folderUID"})

    response = edit_v1(client, team_id, severity="critical")

    assert error(response) == (403, "folder_access", NEEDS_ACCESS)
    assert puts.sent == []
