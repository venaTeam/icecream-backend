"""check_folder_permission against the grants Grafana 12.3 answers (see the handoff, Step 1).

`GET /api/access-control/folders/<uid>` lists every grant on the folder, a subfolder's inherited
ones included (`isInherited: true`), each with a text level: "View", "Edit" or "Admin".
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
import pytest
import respx

from icecream.deps import Caller
from icecream.grafana.client import GrafanaClient
from icecream.grafana.errors import FolderNotFoundError, GrafanaError
from icecream.permissions import FolderPermission, check_folder_permission
from icecream.session.store import SessionData
from tests.conftest import ADMIN_TOKEN, GRAFANA

VIEW, EDIT = FolderPermission.VIEW, FolderPermission.EDIT
PERMISSIONS = f"{GRAFANA}/api/access-control/folders/f1"
FOLDER = f"{GRAFANA}/api/folders/f1"


def caller(role: str | None, *, login: str = "alice", teams: tuple[int, ...] = ()) -> Caller:
    data = SessionData(login=login, org_role=role, teams=[{"id": team} for team in teams])
    return Caller(session=None, data=data)  # type: ignore[arg-type]


VIEWER, EDITOR, ADMIN, NO_ROLE = caller("Viewer"), caller("Editor"), caller("Admin"), caller(None)
BY_LOGIN = caller(None, login="carol")
BY_TEAM = caller(None, teams=(7,))


def grant(permission: Any = "View", **fields: Any) -> dict[str, Any]:
    """One item as `/api/access-control/folders/<uid>` answers it on Grafana 12.3."""
    return {
        "id": 1,
        "roleName": "managed:...",
        "isManaged": True,
        "isInherited": False,
        "isServiceAccount": False,
        "userId": None,
        "userLogin": None,
        "teamId": None,
        "team": None,
        "builtInRole": None,
        "actions": ["folders:read"],
        "permission": permission,
        **fields,
    }


# A new root folder on Grafana 12.3: its creator Admin, Viewer View, Editor Edit, and the
# unmanaged Admin role entry.
ROOT_DEFAULTS = [
    grant("Admin", userId=1, userLogin="admin"),
    grant("View", builtInRole="Viewer"),
    grant("Edit", builtInRole="Editor"),
    grant("Admin", builtInRole="Admin", isManaged=False),
]
# `checkout-sub` under `checkout`, with Edit granted to team 7 on `checkout` only (Step 1).
SUBFOLDER = [
    grant("Admin", userId=1, userLogin="admin", isManaged=False, isInherited=True),
    grant("Edit", teamId=7, team="ops", isManaged=False, isInherited=True),
    grant("Edit", builtInRole="Editor", isManaged=False, isInherited=True),
    grant("View", builtInRole="Viewer", isManaged=False, isInherited=True),
    grant("Admin", builtInRole="Admin", isManaged=False),
]

CASES: list[tuple[str, Caller, list[dict[str, Any]], FolderPermission, bool]] = [
    # built-in role grants: the role or any higher one
    ("viewer-view-default", VIEWER, ROOT_DEFAULTS, VIEW, True),
    ("viewer-edit-default", VIEWER, ROOT_DEFAULTS, EDIT, False),
    ("editor-view-default", EDITOR, ROOT_DEFAULTS, VIEW, True),
    ("editor-edit-default", EDITOR, ROOT_DEFAULTS, EDIT, True),
    ("no-role-view-default", NO_ROLE, ROOT_DEFAULTS, VIEW, False),
    ("viewer-view-editor-grant", VIEWER, [grant("Edit", builtInRole="Editor")], VIEW, False),
    ("editor-view-viewer-grant", EDITOR, [grant("View", builtInRole="Viewer")], VIEW, True),
    ("editor-edit-viewer-grant", EDITOR, [grant("View", builtInRole="Viewer")], EDIT, False),
    ("role-case-ignored", EDITOR, [grant("Edit", builtInRole="editor")], EDIT, True),
    ("unknown-role", EDITOR, [grant("Admin", builtInRole="Owner")], VIEW, False),
    # the legacy endpoint's `role` field is not read
    ("legacy-role-field", EDITOR, [grant("Edit", role="Editor")], VIEW, False),
    # team grants
    ("team-view", BY_TEAM, [grant("View", teamId=7, team="ops")], VIEW, True),
    ("team-view-for-edit", BY_TEAM, [grant("View", teamId=7, team="ops")], EDIT, False),
    ("team-edit", BY_TEAM, [grant("Edit", teamId=7, team="ops")], EDIT, True),
    ("team-admin", BY_TEAM, [grant("Admin", teamId=7, team="ops")], EDIT, True),
    ("other-team", BY_TEAM, [grant("Admin", teamId=99, team="db")], VIEW, False),
    ("team-0-is-no-team", caller(None, teams=(0,)), [grant("Admin", teamId=0)], VIEW, False),
    # user grants
    ("login-view", BY_LOGIN, [grant("View", userId=5, userLogin="carol")], VIEW, True),
    ("login-view-for-edit", BY_LOGIN, [grant("View", userLogin="carol")], EDIT, False),
    ("login-admin", BY_LOGIN, [grant("Admin", userLogin="carol")], EDIT, True),
    ("other-login", BY_LOGIN, [grant("Admin", userLogin="dave")], VIEW, False),
    # a service account named like the user is not the user
    (
        "service-account-login",
        BY_LOGIN,
        [grant("Admin", userId=9, userLogin="carol", isServiceAccount=True)],
        VIEW,
        False,
    ),
    (
        "empty-login-is-no-login",
        caller(None, login=""),
        [grant("Admin", userLogin="")],
        VIEW,
        False,
    ),
    # only "View", "Edit" and "Admin" are levels: anything else grants nothing
    ("level-empty", EDITOR, [grant("", builtInRole="Editor")], VIEW, False),
    ("level-lowercase", EDITOR, [grant("edit", builtInRole="Editor")], VIEW, False),
    ("level-other-text", BY_TEAM, [grant("Owner", teamId=7)], VIEW, False),
    ("level-number", EDITOR, [grant(2, builtInRole="Editor")], VIEW, False),
    ("level-bool", EDITOR, [grant(True, builtInRole="Editor")], VIEW, False),
    ("level-list", EDITOR, [grant(["Edit"], builtInRole="Editor")], VIEW, False),
    ("level-missing", BY_TEAM, [{"teamId": 7}], VIEW, False),
    # a subfolder's inherited grants count, as in Grafana
    ("subfolder-team-member", BY_TEAM, SUBFOLDER, EDIT, True),
    ("subfolder-non-member", caller(None, teams=(8,)), SUBFOLDER, VIEW, False),
    ("subfolder-viewer-view", VIEWER, SUBFOLDER, VIEW, True),
    ("subfolder-viewer-edit", VIEWER, SUBFOLDER, EDIT, False),
    ("subfolder-editor-edit", EDITOR, SUBFOLDER, EDIT, True),
    # no grants: refused
    ("empty-viewer", VIEWER, [], VIEW, False),
    ("empty-editor", EDITOR, [], EDIT, False),
    ("empty-team", BY_TEAM, [], VIEW, False),
    ("empty-login", BY_LOGIN, [], VIEW, False),
    # an org admin may do anything in the org's folders, as in Grafana, without asking
    ("admin-edit-no-grants", ADMIN, [], EDIT, True),
    ("admin-lowercase", caller("admin"), [], EDIT, True),
]


def check(
    who: Caller, level: FolderPermission, answer: Any, folder_status: int = 200
) -> tuple[bool, bool]:
    """(the check's answer, whether Grafana was asked); `answer` is the JSON, a Response or an
    exception for the permissions call, `folder_status` the folder's own answer."""

    async def run() -> bool:
        async with httpx.AsyncClient() as http:
            admin = GrafanaClient(http, GRAFANA, token=ADMIN_TOKEN, admin=True)
            return await check_folder_permission(admin, "f1", who, level)

    with respx.mock(assert_all_called=False) as mock:
        mock.get(FOLDER).respond(folder_status, json={})
        route = mock.get(PERMISSIONS)
        if isinstance(answer, Exception):
            route.mock(side_effect=answer)
        elif isinstance(answer, httpx.Response):
            route.mock(return_value=answer)
        else:
            route.respond(json=answer)
        return asyncio.run(run()), route.called


@pytest.mark.parametrize(
    ("who", "grants", "level", "expected"),
    [case[1:] for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_permissions(
    who: Caller, grants: list[dict[str, Any]], level: FolderPermission, expected: bool
) -> None:
    allowed, asked = check(who, level, grants)
    assert allowed is expected
    # An org admin is never checked with Grafana; everyone else always is.
    assert asked is (who.data.org_role not in ("Admin", "admin"))


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500, text="down"),
        httpx.Response(403, json={"message": "forbidden"}),
        httpx.Response(401, json={}),
        httpx.Response(404, json={}),
        httpx.Response(200, text="not json"),
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
    ],
    ids=["500", "403", "401", "404", "bad-json", "unreachable", "timeout"],
)
@pytest.mark.parametrize("who", [VIEWER, EDITOR, NO_ROLE, BY_LOGIN, BY_TEAM])
def test_a_failing_call_is_refused(who: Caller, answer: httpx.Response | Exception) -> None:
    """A failure raises: never True, and the route answers it as an error, not as "no access"."""
    with pytest.raises((GrafanaError, ValueError)):
        check(who, VIEW, answer)


def test_a_non_list_answer_is_refused() -> None:
    with pytest.raises(TypeError):
        check(BY_TEAM, VIEW, {"items": [grant("Edit", teamId=7)]})


@pytest.mark.parametrize(
    ("folder_status", "error"), [(404, FolderNotFoundError), (200, GrafanaError)]
)
def test_a_500_is_a_missing_folder_only_when_grafana_has_no_such_folder(
    folder_status: int, error: type[Exception]
) -> None:
    """Grafana 12.3 answers a folder it doesn't have with 500, not 404."""
    with pytest.raises(error) as info:
        check(BY_TEAM, VIEW, httpx.Response(500, json={"message": "InternalError"}), folder_status)
    assert isinstance(info.value, FolderNotFoundError) is (folder_status == 404)


def test_a_403_for_the_service_account_is_logged_without_its_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """With the service account refused, every caller reads as "no access": the log says why."""
    caplog.set_level(logging.DEBUG)
    secret = "Bearer glsa-secret-body"
    with pytest.raises(GrafanaError):
        check(BY_TEAM, VIEW, httpx.Response(403, json={"message": secret}))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == [
        "[grafana] the service account may not read folder permissions (HTTP 403)"
    ]
    assert secret not in caplog.text


def test_other_failures_do_not_get_the_403_warning(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(GrafanaError):
        check(BY_TEAM, VIEW, httpx.Response(401, json={}))
    assert "may not read folder permissions" not in caplog.text
