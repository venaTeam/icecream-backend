"""Create a v2 rule (ICE-17 Task 6) on a real SQL Server (`icecream_it`, or `SQL_TEST_DATABASE`),
with Grafana and the compliance service faked over HTTP.

The harness is test_migrate.py's: its fixtures, its folders and its clean-up, whose uids start with
`icecream-mig-` and a random part of this run. The new rule's uid is its `COPY`. `rule_changes`
is append-only, so the test counts the audit rows of the new uid. Run with
`pytest -m integration -rs tests/integration/test_create_rule.py`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.db.connection import WebDatabasePool
from fastapi.testclient import TestClient

from icecream.actions import create as create_action
from tests.conftest import ADMIN_TOKEN, GRAFANA, RULES, mock_permissions
from tests.integration import test_migrate as base
from tests.integration.test_migrate import (
    COPY,
    DST,
    PREFIX,
    SECRET_LABEL,
    SECRET_VALUE,
    SRC,
    VALUES,
    Grafana,
    error,
    registry_down,
    resolve,
    saved_then_timed_out,
)
from tests.test_permissions import grant

pytestmark = pytest.mark.integration

# The fixtures of test_migrate.py, under their own names.
client = base.client
grafana = base.grafana
pool = base.pool
sign_in = base.sign_in
sql_settings = base.sql_settings
team_id = base.team_id
bare_team_id = base.bare_team_id

POLICY = base.POLICY
TITLE = "Disk almost full"
NEW = COPY  # the new rule's uid
IN_SRC = f"{GRAFANA}/dashboards/f/{SRC}/checkout-api"
IN_DST = f"{GRAFANA}/dashboards/f/{DST}/checkout-v2"
NEEDS_ACCESS = "The destination requires Grafana folder access."
PASTE_FOLDER = "Paste the folder's URL from Grafana; it contains /dashboards/f/."
NOT_CREATED = "The v2 rule could not be created."
POST_RULE = f"POST {RULES.removeprefix(GRAFANA)}"
DELETE_NEW = f"DELETE {RULES.removeprefix(GRAFANA)}/{NEW}"


@pytest.fixture(autouse=True)
def new_uids(monkeypatch: pytest.MonkeyPatch) -> None:
    """The new rules' uids, in the order they are chosen: COPY, then COPY2, COPY3, ..."""
    uids = iter([COPY, *(f"{COPY}{n}" for n in range(2, 10))])
    monkeypatch.setattr(create_action, "new_uid", lambda: next(uids))


def body(team_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "team": team_id,
        "folder_url": IN_SRC,
        "title": TITLE,
        "values": VALUES,
        **extra,
    }


def create(http: TestClient, team_id: str, **extra: Any) -> httpx.Response:
    return http.post("/api/rules", json=body(team_id, **extra))


def records(pool: WebDatabasePool) -> list[dict[str, Any]]:
    with pool.connect() as db:
        return db.query(
            """SELECT original_uid, original_title, created_uid, created_title, folder_uid,
                      deleted_original, created_via, migrated_by, team_id, source
               FROM rule_migrations WHERE created_uid LIKE :p ORDER BY id""",
            {"p": f"{PREFIX}%"},
        )


def audit_count(pool: WebDatabasePool) -> int:
    with pool.connect() as db:
        row = db.query_one(
            "SELECT COUNT(*) AS n FROM rule_changes WHERE rule_uid LIKE :p", {"p": f"{PREFIX}%"}
        )
    assert row is not None
    return int(row["n"])


# What is made.


def test_creates_the_rule(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    audits = audit_count(pool)
    assert resolve(client, base.ORIGINAL).status_code == 200  # the rule list is cached

    response = create(client, team_id, title=f"  {TITLE} ")  # the title is trimmed

    assert response.status_code == 200, response.text
    assert response.json() == {
        "rule": {"uid": NEW, "title": TITLE},
        "url": f"{GRAFANA}/alerting/grafana/{NEW}/view",
        "folder": {"uid": SRC, "title": "Checkout API", "url": f"{GRAFANA}/dashboards/f/{SRC}/"},
    }
    [sent] = grafana.posted
    assert (sent["uid"], sent["title"], sent["folderUID"]) == (NEW, TITLE, SRC)
    assert sent["labels"] == {
        **{k: v for k, v in VALUES.items() if k != "message"},
        POLICY: "true",
        "Send-Alert": "true",
    }
    assert sent["annotations"] == {"message": "Latency is high"}
    assert grafana.post.calls.last.request.headers["X-Disable-Provenance"] == "true"
    # No original; the team and the caller are recorded (A8). No audit row for a create.
    assert records(pool) == [
        {
            "original_uid": None,
            "original_title": None,
            "created_uid": NEW,
            "created_title": TITLE,
            "folder_uid": SRC,
            "deleted_original": False,
            "created_via": "create",
            "migrated_by": "alice",
            "team_id": team_id,
            "source": "icecream",
        }
    ]
    assert audit_count(pool) == audits
    # The rule shows at once (NF-2): resolving it reads the cached list, not Grafana.
    reads = grafana.copy().call_count
    assert resolve(client, NEW).json()["schema"] == "v2"
    assert grafana.copy().call_count == reads


def test_another_folder(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    response = create(client, team_id, folder_url=IN_DST)

    assert response.status_code == 200, response.text
    assert response.json()["folder"] == {
        "uid": DST,
        "title": "Checkout V2",
        "url": f"{GRAFANA}/dashboards/f/{DST}/",
    }
    assert grafana.posted[0]["folderUID"] == DST
    assert [row["folder_uid"] for row in records(pool)] == [DST]


def test_new_rule_listed_outside_team_folders(
    client: TestClient, grafana: Grafana, team_id: str
) -> None:
    """RU-2, LM-2: a rule the team made in a folder it never added is its own, and new."""
    assert resolve(client, base.ORIGINAL).status_code == 200  # the rule list is cached
    assert create(client, team_id, folder_url=IN_DST).status_code == 200

    page = client.get(f"/api/teams/{team_id}/rules").json()

    outside = next(s for s in page["sections"] if s["folder"] is None)
    [row] = [r for r in outside["rules"] if r["uid"] == NEW]
    # Its placeholder query (`vector(0) == 1`) can never fire until someone writes one (Yarin
    # accepted it, 2026-12-03): V2, should be deleted, with Can't fire.
    assert (row["new"], row["state"], row["schema"], row["title"]) == (
        True,
        "v2_delete",
        "v2",
        TITLE,
    )
    assert row["problems"] == ["cant_fire"]
    assert row["folder"]["uid"] == DST
    # The team's own folder lists no such rule.
    inside = next(s for s in page["sections"] if s["folder"] and s["folder"]["uid"] == SRC)
    assert NEW not in [r["uid"] for r in inside["rules"]]


# What is refused, in the form's order, before anything is changed.


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        # The folder first, whatever else is missing.
        ({"folder_url": None, "title": ""}, ("folder_url", PASTE_FOLDER)),
        ({"folder_url": "", "title": " "}, ("folder_url", PASTE_FOLDER)),
        ({"folder_url": "nope", "title": None}, ("folder_url", PASTE_FOLDER)),
        ({"folder_url": "https://evil.test/dashboards/f/x/y"}, ("folder_url", PASTE_FOLDER)),
        ({"folder_url": SRC}, ("folder_url", PASTE_FOLDER)),  # a bare uid is no URL
        # Then the title.
        ({"title": None}, ("title", "Give the rule a title.")),
        ({"title": ""}, ("title", "Give the rule a title.")),
        ({"title": " \t "}, ("title", "Give the rule a title.")),
    ],
)
def test_each_missing_part_in_order(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    change: dict[str, Any],
    expected: tuple[str, str],
) -> None:
    response = client.post("/api/rules", json={**body(team_id), **change})

    assert response.status_code == 400
    assert (response.json()["error"], response.json()["message"]) == expected
    assert response.json()["fields"] == {expected[0]: expected[1]}
    assert grafana.writes() == []
    assert records(pool) == []


def test_unknown_team_is_not_found_first(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool
) -> None:
    response = client.post(
        "/api/rules",
        json={"team": f"{PREFIX}nobody", "folder_url": None, "title": None, "values": {}},
    )

    assert error(response) == (404, "not_found", "Team not found.")
    assert grafana.writes() == []


def test_body_policy_is_ignored_and_the_first_mapped_operator_written(
    client: TestClient, grafana: Grafana, team_id: str
) -> None:
    """G-2: the body has no policy, and one that is sent is ignored (two are mapped)."""
    response = create(client, team_id, policy="Appchi - other")

    assert response.status_code == 200, response.text
    [sent] = grafana.posted
    assert {k for k in sent["labels"] if k.startswith("Appchi - ")} == {POLICY}


def test_team_without_operator_is_400_no_operator_and_nothing_written(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, bare_team_id: str
) -> None:
    # After the folder and the title, before the values: these are empty and are not reported.
    response = create(client, bare_team_id, values={})

    assert error(response) == (400, "no_operator", "No v2 operator mapped")
    assert grafana.writes() == []
    assert records(pool) == []


def test_values_are_checked_after_the_operator(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    missing = create(client, team_id, values={})
    assert (missing.status_code, missing.json()["error"]) == (400, "missing_fields")
    assert missing.json()["message"].startswith("Fill in the required fields: site, ")

    wrong = create(client, team_id, values={**VALUES, "severity": "bogus"})
    assert (wrong.status_code, wrong.json()["error"]) == (400, "invalid_values")
    assert wrong.json()["fields"] == {"severity": "“bogus” is not an allowed value"}

    assert grafana.writes() == []
    assert records(pool) == []


def test_no_edit_on_the_folder(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
) -> None:
    mock_permissions(mock, [grant("Edit", builtInRole="Editor")], SRC)
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], DST)
    editor = sign_in("Editor")

    response = create(editor, team_id, folder_url=IN_DST)

    assert error(response) == (403, "folder_access", NEEDS_ACCESS)
    assert grafana.writes() == []
    assert records(pool) == []
    assert create(editor, team_id).status_code == 200  # the folder it may Edit


def test_title_taken_in_the_folder(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    taken = {**base.original_rule(), "uid": f"{PREFIX}other", "title": TITLE}
    grafana.list.respond(json=[base.original_rule(), taken])

    response = create(client, team_id)

    assert error(response) == (409, "title_exists", f"“{TITLE}” already exists in Checkout API.")
    assert grafana.writes() == []  # the existing rule is not overwritten (GR-3)
    assert records(pool) == []
    # The same title in another folder is no conflict.
    assert create(client, team_id, folder_url=IN_DST).status_code == 200


# What fails after the checks.


def test_the_uid_is_chosen_before_the_post(
    client: TestClient, grafana: Grafana, team_id: str
) -> None:
    assert create(client, team_id).status_code == 200
    assert grafana.posted[0]["uid"] == NEW


def test_create_fails(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.post.mock(side_effect=None).respond(500, json={"message": "boom"})
    removed = grafana.delete().respond(404)  # a 5xx may come after the save: it was not

    assert error(create(client, team_id)) == (502, "create_failed", NOT_CREATED)
    assert removed.call_count == 1
    assert records(pool) == []


def test_create_refused_deletes_nothing(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.post.mock(side_effect=None).respond(400, json={"message": "bad rule"})

    assert error(create(client, team_id)) == (502, "create_failed", NOT_CREATED)
    assert grafana.writes() == [POST_RULE]
    assert records(pool) == []


def test_timeout_after_save_removes_the_rule(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    saved_then_timed_out(grafana)
    grafana.delete()

    assert error(create(client, team_id)) == (502, "create_failed", NOT_CREATED)
    assert grafana.writes() == [POST_RULE, DELETE_NEW]
    assert records(pool) == []


def test_timeout_and_undo_fail_names_the_rule(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    saved_then_timed_out(grafana)
    grafana.delete().respond(500)

    assert error(create(client, team_id)) == (
        502,
        "create_and_undo_failed",
        f"The v2 rule “{TITLE}” may have been created in Grafana and could not be removed. "
        "Check the folder in Grafana, delete it if it is there, then try again.",
    )
    assert records(pool) == []


@pytest.mark.parametrize("answer", [{}, {"uid": NEW, "title": None}, []])
def test_answer_lacking_fields_uses_what_was_sent(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str, answer: Any
) -> None:
    grafana.post.mock(side_effect=None).respond(201, json=answer)

    response = create(client, team_id)

    assert response.status_code == 200, response.text
    assert response.json()["rule"] == {"uid": NEW, "title": TITLE}
    assert [(row["created_uid"], row["created_title"]) for row in records(pool)] == [(NEW, TITLE)]


def test_record_fails_rule_deleted(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    deleted = grafana.delete()
    assert resolve(client, base.ORIGINAL).status_code == 200  # the rule list is cached

    with registry_down(client):
        response = create(client, team_id)

    assert error(response) == (503, "record_failed", NOT_CREATED)
    assert deleted.call_count == 1
    assert records(pool) == []
    # The rule is gone from the cache too: resolving it asks Grafana, which has none.
    grafana.copy().respond(404)
    assert resolve(client, NEW).status_code == 404


def test_record_and_undo_fail_names_the_rule(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.delete().respond(500)

    with registry_down(client):
        response = create(client, team_id)

    assert error(response) == (
        503,
        "record_and_undo_failed",
        f"The v2 rule “{TITLE}” was created in Grafana but could not be recorded or removed. "
        "Delete it in Grafana, then try again.",
    )
    assert grafana.writes() == [POST_RULE, DELETE_NEW]
    assert records(pool) == []


def test_logs_no_values(
    client: TestClient,
    grafana: Grafana,
    team_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    values = {**VALUES, "message": SECRET_VALUE}

    assert create(client, team_id, values=values).status_code == 200
    grafana.copy().respond(404)
    grafana.delete(f"{COPY}2").respond(500)
    with registry_down(client):
        assert error(create(client, team_id, values=values))[1] == "record_and_undo_failed"
    grafana.post.mock(side_effect=None).respond(500, json={"message": SECRET_LABEL})
    grafana.delete(f"{COPY}3").respond(404)
    assert error(create(client, team_id, values=values))[1] == "create_failed"

    assert caplog.records  # the failures were logged
    for secret in (SECRET_LABEL, SECRET_VALUE, ADMIN_TOKEN, "Latency"):
        assert secret not in caplog.text
