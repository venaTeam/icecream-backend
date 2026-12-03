"""check_folder_permission against the grant shapes Grafana 12 answers (see the handoff, Step 1).

`GET /api/folders/<uid>/permissions` lists a folder's own grants. On Grafana 12.3 it lists none
of a subfolder's inherited grants: a subfolder with only inherited grants answers `[]`.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
import respx

from icecream.deps import Caller
from icecream.grafana.client import GrafanaClient
from icecream.grafana.errors import GrafanaError
from icecream.permissions import FolderPermission, check_folder_permission
from icecream.session.store import SessionData
from tests.conftest import ADMIN_TOKEN, GRAFANA

VIEW, EDIT = FolderPermission.VIEW, FolderPermission.EDIT
PERMISSIONS = f"{GRAFANA}/api/folders/f1/permissions"


def caller(role: str | None, *, login: str = "alice", teams: tuple[int, ...] = ()) -> Caller:
    data = SessionData(login=login, org_role=role, teams=[{"id": team} for team in teams])
    return Caller(session=None, data=data)  # type: ignore[arg-type]


VIEWER, EDITOR, ADMIN, NO_ROLE = caller("Viewer"), caller("Editor"), caller("Admin"), caller(None)
BY_LOGIN = caller(None, login="carol")
BY_TEAM = caller(None, teams=(7,))


def legacy(**grant: Any) -> dict[str, Any]:
    """One item as `/api/folders/<uid>/permissions` answers it on Grafana 12.3."""
    return {
        "userId": 0,
        "userLogin": "",
        "teamId": 0,
        "team": "",
        "permission": 1,
        "inherited": False,
        **grant,
    }


# A new root folder's grants on Grafana 12.3: its creator Admin, Editor Edit, Viewer View.
ROOT_DEFAULTS = [
    legacy(userId=1, userLogin="admin", permission=4),
    legacy(role="Editor", permission=2),
    legacy(role="Viewer", permission=1),
]

CASES: list[tuple[str, Caller, list[dict[str, Any]], FolderPermission, bool]] = [
    # role grants: the role or any higher one
    ("viewer-view-default", VIEWER, ROOT_DEFAULTS, VIEW, True),
    ("viewer-edit-default", VIEWER, ROOT_DEFAULTS, EDIT, False),
    ("editor-view-default", EDITOR, ROOT_DEFAULTS, VIEW, True),
    ("editor-edit-default", EDITOR, ROOT_DEFAULTS, EDIT, True),
    ("no-role-view-default", NO_ROLE, ROOT_DEFAULTS, VIEW, False),
    ("viewer-view-editor-grant", VIEWER, [legacy(role="Editor", permission=2)], VIEW, False),
    ("editor-view-viewer-grant", EDITOR, [legacy(role="Viewer", permission=1)], VIEW, True),
    ("editor-edit-viewer-grant", EDITOR, [legacy(role="Viewer", permission=1)], EDIT, False),
    ("role-case-ignored", EDITOR, [legacy(role="editor", permission=2)], EDIT, True),
    ("builtin-editor-edit", EDITOR, [legacy(builtInRole="Editor", permission=2)], EDIT, True),
    ("builtin-viewer-edit", VIEWER, [legacy(builtInRole="Editor", permission=2)], EDIT, False),
    ("builtin-wins-over-role", VIEWER, [legacy(builtInRole="Editor", role="Viewer")], VIEW, False),
    ("unknown-role", EDITOR, [legacy(role="Owner", permission=4)], VIEW, False),
    # team grants
    ("team-view", BY_TEAM, [legacy(teamId=7, team="ops", permission=1)], VIEW, True),
    ("team-view-for-edit", BY_TEAM, [legacy(teamId=7, team="ops", permission=1)], EDIT, False),
    ("team-edit", BY_TEAM, [legacy(teamId=7, team="ops", permission=2)], EDIT, True),
    ("team-admin", BY_TEAM, [legacy(teamId=7, team="ops", permission=4)], EDIT, True),
    ("other-team", BY_TEAM, [legacy(teamId=99, team="db", permission=4)], VIEW, False),
    ("team-0-is-no-team", caller(None, teams=(0,)), [legacy(permission=4)], VIEW, False),
    # user grants
    ("login-view", BY_LOGIN, [legacy(userId=5, userLogin="carol", permission=1)], VIEW, True),
    ("login-view-for-edit", BY_LOGIN, [legacy(userLogin="carol", permission=1)], EDIT, False),
    ("login-admin", BY_LOGIN, [legacy(userLogin="carol", permission=4)], EDIT, True),
    ("other-login", BY_LOGIN, [legacy(userLogin="dave", permission=4)], VIEW, False),
    ("empty-login-is-no-login", caller(None, login=""), [legacy(permission=4)], VIEW, False),
    # grants without a numeric level grant nothing
    ("level-as-text", EDITOR, [legacy(role="Editor", permission="Edit")], VIEW, False),
    ("level-as-bool", EDITOR, [legacy(role="Editor", permission=True)], VIEW, False),
    ("level-missing", BY_TEAM, [{"teamId": 7}], VIEW, False),
    # an inherited grant, when an older Grafana lists it, counts as Grafana counts it
    ("inherited-team", BY_TEAM, [legacy(teamId=7, permission=2, inherited=True)], EDIT, True),
    # Grafana 12.3's answer for a subfolder with only inherited grants: refused
    ("subfolder-viewer", VIEWER, [], VIEW, False),
    ("subfolder-editor", EDITOR, [], EDIT, False),
    ("subfolder-team", BY_TEAM, [], VIEW, False),
    ("subfolder-login", BY_LOGIN, [], VIEW, False),
    # an org admin may do anything in the org's folders, as in Grafana, without asking
    ("admin-edit-no-grants", ADMIN, [], EDIT, True),
    ("admin-lowercase", caller("admin"), [], EDIT, True),
]


def check(who: Caller, level: FolderPermission, answer: Any) -> tuple[bool, bool]:
    """(the check's answer, whether Grafana was asked); `answer` is the JSON, a Response or an
    exception for the permissions call."""

    async def run() -> bool:
        async with httpx.AsyncClient() as http:
            admin = GrafanaClient(http, GRAFANA, token=ADMIN_TOKEN, admin=True)
            return await check_folder_permission(admin, "f1", who, level)

    with respx.mock(assert_all_called=False) as mock:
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


def test_a_paged_answer_is_read() -> None:
    assert check(BY_TEAM, EDIT, {"items": [legacy(teamId=7, permission=2)]}) == (True, True)
