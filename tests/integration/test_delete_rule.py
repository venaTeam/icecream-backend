"""Delete a rule (ICE-17 Task 8, ED-7) on a real SQL Server (`icecream_it`, or `SQL_TEST_DATABASE`),
with Grafana and the compliance service faked over HTTP.

The harness is test_migrate.py's: its fixtures, its rules and its clean-up, whose uids start with
`icecream-mig-` and a random part of this run (the weeks seeded here too). `rule_changes` is
append-only, so a test counts the audit rows it adds instead of deleting them. Run with
`pytest -m integration -rs tests/integration/test_delete_rule.py`.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool, connect
from fastapi.testclient import TestClient

from icecream.actions import lock
from icecream.contract.models import TeamIn
from icecream.errors import DatabaseUnavailableError
from icecream.teams import TeamStore
from tests.conftest import ADMIN_TOKEN, GRAFANA, RULES, mock_permissions
from tests.integration import test_migrate as base
from tests.integration import test_migrate_and_delete as migrated
from tests.integration.test_migrate import (
    COPY,
    DST,
    ORIGINAL,
    POLICY,
    PREFIX,
    RUN,
    SECRET_LABEL,
    SECRET_VALUE,
    SRC,
    Grafana,
    error,
    migrate,
    original_rule,
)
from tests.test_permissions import grant

pytestmark = pytest.mark.integration

# The fixtures of test_migrate.py, under their own names.
client = base.client
copy_uids = base.copy_uids  # autouse
grafana = base.grafana
pool = base.pool
sign_in = base.sign_in
sql_settings = base.sql_settings
team_id = base.team_id

DELETED = "This rule was deleted."
NEEDS_ACCESS = "This rule requires Grafana folder access."
NOT_DELETED = "Grafana did not delete the rule. Nothing changed."
TO_DST = {"folder_url": f"{GRAFANA}/dashboards/f/{DST}/x"}


def delete_call(uid: str) -> str:
    return f"DELETE {RULES.removeprefix(GRAFANA)}/{uid}"


def delete(http: TestClient, team: str, uid: str = ORIGINAL) -> httpx.Response:
    return http.delete(f"/api/rules/{uid}", params={"team": team})


def page(http: TestClient, team: str, uid: str = ORIGINAL) -> httpx.Response:
    return http.get(f"/api/rules/{uid}", params={"team": team})


def listed(http: TestClient, team: str) -> dict[str, dict[str, Any]]:
    """The rules of the team's Rules page by uid."""
    answer = http.get(f"/api/teams/{team}/rules")
    assert answer.status_code == 200, answer.text
    return {row["uid"]: row for s in answer.json()["sections"] for row in s["rules"]}


def audit_rows(pool: WebDatabasePool, uid: str) -> list[dict[str, Any]]:
    with pool.connect() as db:
        return db.query(
            """SELECT rule_uid, rule_title, folder_uid, team_id, action, fields,
                      reopened_original_uid, changed_by
               FROM rule_changes WHERE rule_uid = :uid ORDER BY id""",
            {"uid": uid},
        )


@pytest.fixture
def audited(pool: WebDatabasePool) -> Callable[..., list[dict[str, Any]]]:
    """The audit rows of a rule that this test added (the table cannot be cleaned)."""
    before = {uid: len(audit_rows(pool, uid)) for uid in (ORIGINAL, COPY)}
    return lambda uid=ORIGINAL: audit_rows(pool, uid)[before[uid] :]


def publish(pool: WebDatabasePool, team: str, name: str, rule_uid: str, alerts: int) -> None:
    """A published week of the team, newest, with `alerts` v1 alerts of the rule."""
    run_id, end, now = f"{PREFIX}w-{name}", datetime(2026, 11, 30), datetime(2026, 12, 1, 9, 0)
    with pool.connect() as db, db.transaction():
        db.execute(
            """INSERT INTO runs (run_id, run_at, team_id, team_display_name, window_start,
                                 window_end, registry_version, registry_sha256,
                                 registry_entry_snapshot, ruleset_version, prompt_version,
                                 llm_assessed, phase_derived, app_version, status, started_at,
                                 completed_at)
               VALUES (:run_id, :now, :team_id, N'Icecream It Mig', :start, :end, N'v', N'0',
                       N'{}', N'r', N'p', 1, N'phase_0', N'test', N'completed', :now, :now)""",
            {"run_id": run_id, "now": now, "team_id": team,
             "start": end - timedelta(days=7), "end": end},
        )  # fmt: skip
        db.execute(
            """INSERT INTO review_publications (run_id, team_id, window_start, window_end,
                                                published_at, published_by)
               VALUES (:run_id, :team_id, :start, :end, :now, N'it')""",
            {"run_id": run_id, "team_id": team,
             "start": end - timedelta(days=7), "end": end, "now": now},
        )  # fmt: skip
        for i in range(alerts):
            db.execute(
                """INSERT INTO run_icecream_alerts (run_id, alert_id, alert_schema, application,
                                                    key_field, component, message, rule_uid,
                                                    problem_mask, checked, cycles, events,
                                                    first_seen, last_seen)
                   VALUES (:run_id, :alert_id, N'v1', N'app', :key, NULL, NULL, :rule_uid,
                           0, 1, 2, 5, :now, :now)""",
                {"run_id": run_id, "alert_id": hashlib.sha256(f"{run_id}/{i}".encode()).digest(),
                 "key": f"k{i}", "rule_uid": rule_uid, "now": now},
            )  # fmt: skip


def v2_labels() -> dict[str, str]:
    return {POLICY: "true", "Send-Alert": "true", "component": "gateway", "secret": SECRET_LABEL}


# What is deleted.


def test_delete_v1(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[..., list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    publish(pool, team_id, "a", ORIGINAL, 3)
    assert listed(client, team_id)[ORIGINAL]["alerts"] == 3  # the rule list is cached, with it
    deleting = grafana.delete(ORIGINAL)
    caplog.set_level(logging.DEBUG)

    response = delete(client, team_id)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "deleted": {"uid": ORIGINAL, "title": "Checkout latency"},
        "folder": {"uid": SRC, "title": "Checkout API", "url": f"{GRAFANA}/dashboards/f/{SRC}/"},
        "alerts": 3,
        "reopened_original": None,
    }
    assert deleting.call_count == 1
    assert grafana.writes() == [delete_call(ORIGINAL)]
    assert audited() == [
        {
            "rule_uid": ORIGINAL,
            "rule_title": "Checkout latency",
            "folder_uid": SRC,
            "team_id": team_id,
            "action": "delete",
            "fields": None,  # names only, never values (NF-6)
            "reopened_original_uid": None,
            "changed_by": "alice",
        }
    ]
    # It leaves Rules at once, though Grafana's list still has it (NF-2); its alerts stay (WK-10).
    assert ORIGINAL not in listed(client, team_id)
    assert error(page(client, team_id)) == (404, "rule_deleted", DELETED)
    for secret in (SECRET_LABEL, ADMIN_TOKEN):
        assert secret not in caplog.text


def test_delete_v2(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[..., list[dict[str, Any]]],
) -> None:
    rule = original_rule(labels=v2_labels(), title="Checkout latency-v2")
    grafana.original.respond(json=rule)
    grafana.serve(rule)
    deleting = grafana.delete(ORIGINAL)
    assert listed(client, team_id)[ORIGINAL]["schema"] == "v2"

    response = delete(client, team_id)

    assert response.status_code == 200, response.text
    # The team has no week: no alerts.
    assert (response.json()["deleted"]["title"], response.json()["alerts"]) == (
        "Checkout latency-v2",
        0,
    )
    assert response.json()["reopened_original"] is None  # a rule made new is no copy
    assert deleting.call_count == 1
    assert [change["action"] for change in audited()] == ["delete"]
    assert ORIGINAL not in listed(client, team_id)


def test_the_lock_is_held_while_the_rule_is_deleted(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    during: list[int] = []

    def deleting(request: httpx.Request) -> httpx.Response:
        during.append(migrated.lock_probe(pool))
        return httpx.Response(204)

    grafana.delete(ORIGINAL).mock(side_effect=deleting)

    assert delete(client, team_id).status_code == 200

    assert during == [-1]  # held during the DELETE, so a migration of it waits (GR-4)
    assert migrated.lock_probe(pool) == 0  # and released after it


def test_a_migration_in_flight_holds_the_delete_off(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lock, "LOCK_TIMEOUT_MS", 200)
    with connect(load_sql_config(), pool.database, autocommit=True) as other:
        held = other.query_one(
            """SET NOCOUNT ON; DECLARE @r INT;
               EXEC @r = sp_getapplock @Resource = :r, @LockMode = 'Exclusive',
                                       @LockOwner = 'Session';
               SELECT @r AS r""",
            {"r": f"icecream-migrate:{ORIGINAL}"},
        )
        assert held == {"r": 0}
        response = delete(client, team_id)

    assert error(response) == (
        409,
        "migration_running",
        "Someone is migrating this rule right now. Try again in a moment.",
    )
    assert grafana.writes() == []


# A copy: the original may be migrated again (LM-1).


def test_delete_copy_reopens_original(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[..., list[dict[str, Any]]],
) -> None:
    assert ORIGINAL in listed(client, team_id)  # the rule list is cached
    assert migrate(client, team_id).status_code == 200  # the original stays, with its copy
    assert page(client, team_id).json()["rule"]["state"] == "migrated"

    def deleting(request: httpx.Request) -> httpx.Response:
        grafana.copy().respond(404)  # Grafana has no copy from now on
        return httpx.Response(204)

    grafana.delete(COPY).mock(side_effect=deleting)

    response = delete(client, team_id, COPY)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "deleted": {"uid": COPY, "title": "Checkout latency-v2"},
        "folder": {"uid": SRC, "title": "Checkout API", "url": f"{GRAFANA}/dashboards/f/{SRC}/"},
        "alerts": 0,
        "reopened_original": {"uid": ORIGINAL, "title": "Checkout latency"},
    }
    [change] = audited(COPY)
    assert (change["action"], change["reopened_original_uid"]) == ("delete", ORIGINAL)
    assert audited() == []  # the original itself was not changed
    # The next read of the original: not migrated, and the copy is not listed.
    assert page(client, team_id).json()["rule"]["state"] == "ready_to_migrate"
    rules = listed(client, team_id)
    assert (rules[ORIGINAL]["state"], rules[ORIGINAL]["migrated"]) == ("ready_to_migrate", None)
    assert COPY not in rules
    # And it migrates again.
    assert migrate(client, team_id).json()["copy"]["uid"] == f"{COPY}2"


def test_reopened_original_without_view_is_its_uid(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
) -> None:
    """A21: the title of the original only for a caller who may View its folder."""
    copy = original_rule(uid=COPY, title="Checkout latency-v2", folderUID=DST, labels=v2_labels())
    grafana.serve(original_rule(), copy)
    grafana.copy().respond(json=copy)
    grafana.delete(COPY)
    mock_permissions(mock, [grant("Edit", builtInRole="Editor")], DST)
    mock_permissions(mock, [], SRC)  # nothing on the original's folder
    editor = sign_in("Editor")
    with editor.app.state.services.registry.transaction() as tx:  # type: ignore[attr-defined]
        tx.insert_migration(
            original_uid=ORIGINAL,
            original_title="Checkout latency",
            created_uid=COPY,
            created_title="Checkout latency-v2",
            folder_uid=DST,
            deleted_original=False,
            created_via="clone",
            migrated_by="alice",
            team_id=team_id,
        )

    response = delete(editor, team_id, COPY)

    assert response.status_code == 200, response.text
    assert response.json()["deleted"] == {"uid": COPY, "title": "Checkout latency-v2"}
    assert response.json()["reopened_original"] == {"uid": ORIGINAL, "title": ORIGINAL}


def test_delete_copy_of_deleted_original(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[..., list[dict[str, Any]]],
) -> None:
    grafana.delete(ORIGINAL)
    assert migrate(client, team_id, delete_original=True, **TO_DST).json()["original_deleted"]
    grafana.original.respond(404)
    grafana.delete(COPY)

    response = delete(client, team_id, COPY)

    assert response.status_code == 200, response.text
    assert response.json()["deleted"]["uid"] == COPY
    assert response.json()["reopened_original"] is None  # there is no original to open again
    assert [change["reopened_original_uid"] for change in audited(COPY)] == [None]


def test_a_second_live_copy_keeps_the_original_migrated(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    """LM-1: an older live copy still counts, so deleting the newer one reopens nothing."""
    assert ORIGINAL in listed(client, team_id)  # the rule list is cached
    assert migrate(client, team_id).status_code == 200
    second = f"{COPY}2"
    newer = original_rule(uid=second, title="Checkout latency-v2")
    grafana.copy(second).respond(json=newer)
    client.app.state.services.rule_cache.put(newer)  # type: ignore[attr-defined]
    with client.app.state.services.registry.transaction() as tx:  # type: ignore[attr-defined]
        tx.insert_migration(
            original_uid=ORIGINAL,
            original_title="Checkout latency",
            created_uid=second,
            created_title="Checkout latency-v2",
            folder_uid=SRC,
            deleted_original=False,
            created_via="clone",
            migrated_by="alice",
            team_id=team_id,
        )
    grafana.delete(second)

    response = delete(client, team_id, second)

    assert response.status_code == 200, response.text
    assert response.json()["reopened_original"] is None
    assert page(client, team_id).json()["rule"]["state"] == "migrated"


# What is refused before anything changes.


def test_unknown_team_is_not_found_first(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool
) -> None:
    response = delete(client, f"{PREFIX}nobody")

    assert error(response) == (404, "not_found", "Team not found.")
    assert grafana.original.call_count == 0  # before anything is read
    assert grafana.writes() == []


def test_no_right(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[..., list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], SRC)
    viewer = sign_in("Editor")  # the folder gives its Editors View only
    grafana.delete(ORIGINAL)
    caplog.set_level(logging.DEBUG)

    response = delete(viewer, team_id)

    assert error(response) == (403, "folder_access", NEEDS_ACCESS)
    assert grafana.writes() == []
    assert audited() == []
    assert SECRET_LABEL not in response.text + caplog.text


def test_the_folder_asked_is_the_one_it_is_in_now(
    sign_in: Callable[[str], TestClient],
    mock: respx.MockRouter,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
) -> None:
    mock_permissions(mock, [grant("Edit", builtInRole="Editor")], SRC)
    mock_permissions(mock, [grant("View", builtInRole="Viewer")], DST)
    editor = sign_in("Editor")
    assert listed(editor, team_id)[ORIGINAL]  # cached in SRC
    grafana.original.respond(json=original_rule(folderUID=DST))  # moved since

    assert error(delete(editor, team_id))[:2] == (403, "folder_access")
    assert grafana.writes() == []


def test_a_rule_with_no_folder_grants_nothing(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.original.respond(json={k: v for k, v in original_rule().items() if k != "folderUID"})

    assert error(delete(client, team_id)) == (403, "folder_access", NEEDS_ACCESS)
    assert grafana.writes() == []


def test_already_gone(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[..., list[dict[str, Any]]],
) -> None:
    grafana.original.respond(404)  # deleted in Grafana since the screen was opened

    assert error(delete(client, team_id)) == (404, "rule_deleted", DELETED)
    assert grafana.writes() == []
    assert audited() == []


def test_grafana_down_on_the_read(
    client: TestClient, grafana: Grafana, pool: WebDatabasePool, team_id: str
) -> None:
    grafana.original.respond(500, json={"message": SECRET_VALUE})

    response = delete(client, team_id)

    assert response.status_code == 502
    assert SECRET_VALUE not in response.text
    assert grafana.writes() == []


# What Grafana does with the DELETE.


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(403, json={"message": SECRET_VALUE}),
        httpx.Response(500, json={"message": SECRET_VALUE}),
        httpx.ConnectError(SECRET_VALUE),
    ],
    ids=["refused", "failed", "lost"],
)
def test_grafana_refuses(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[..., list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
    answer: httpx.Response | Exception,
) -> None:
    assert ORIGINAL in listed(client, team_id)  # cached
    grafana.delete(ORIGINAL).mock(side_effect=[answer])
    caplog.set_level(logging.DEBUG)

    response = delete(client, team_id)

    assert error(response) == (502, "delete_failed", NOT_DELETED)
    assert SECRET_VALUE not in response.text + caplog.text
    assert audited() == []
    # Nothing changed: the rule is still listed and has its page.
    assert ORIGINAL in listed(client, team_id)
    assert page(client, team_id).status_code == 200


def test_the_rule_is_gone_at_the_delete(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[..., list[dict[str, Any]]],
) -> None:
    """Someone deleted it between the read and the DELETE: it is gone all the same."""
    grafana.delete(ORIGINAL).respond(404)

    response = delete(client, team_id)

    assert response.status_code == 200, response.text
    assert [change["action"] for change in audited()] == ["delete"]
    assert ORIGINAL not in listed(client, team_id)


def test_audit_fails_still_deleted(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
    audited: Callable[..., list[dict[str, Any]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(**_: Any) -> None:
        raise DatabaseUnavailableError

    client.app.state.services.rule_changes.record = broken  # type: ignore[attr-defined]
    deleting = grafana.delete(ORIGINAL)
    caplog.set_level(logging.DEBUG)
    try:
        response = delete(client, team_id)
    finally:
        del client.app.state.services.rule_changes.record  # type: ignore[attr-defined]

    assert response.status_code == 200, response.text  # Grafana has deleted it (A11)
    assert deleting.call_count == 1
    assert audited() == []
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any(ORIGINAL in text and "not recorded" in text for text in errors), caplog.text
    assert SECRET_LABEL not in caplog.text
    assert ORIGINAL not in listed(client, team_id)  # the cache has it all the same


# A rule that fired for two teams.


def test_shared_rule_two_teams(
    client: TestClient,
    grafana: Grafana,
    pool: WebDatabasePool,
    team_id: str,
) -> None:
    other = TeamStore(pool, GRAFANA).create(
        TeamIn(
            name=f"Icecream Mig {RUN} Other",
            v1_operators=[],
            v2_operators=[POLICY],
            folders=[f"{GRAFANA}/dashboards/f/{DST}/x"],
        ),
        "alice",
    )
    # A uid of its own: `rule_changes` keeps every delete of this run's other tests.
    shared = f"{ORIGINAL}-shared"
    rule = original_rule(uid=shared)
    grafana.serve(rule)
    grafana.copy(shared).respond(json=rule)
    publish(pool, team_id, "a", shared, 3)
    publish(pool, other.team_id, "b", shared, 2)
    grafana.delete(shared)
    for team in (team_id, other.team_id):  # the rule is in the list of both
        assert shared in listed(client, team)
        assert page(client, team, shared).status_code == 200

    response = delete(client, other.team_id, shared)  # a team whose folders do not hold the rule

    assert response.status_code == 200, response.text
    assert response.json()["alerts"] == 2  # the team's own alerts of it
    for team in (team_id, other.team_id):
        assert shared not in listed(client, team)
        gone = page(client, team, shared)
        assert error(gone) == (404, "rule_deleted", DELETED)
