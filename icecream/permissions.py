"""Folder permission checks for the user, applied before every admin-account action."""

from __future__ import annotations

import math
from enum import IntEnum
from typing import TYPE_CHECKING, Any

from icecream.grafana.client import GrafanaClient

if TYPE_CHECKING:
    from icecream.deps import Caller

# A built-in role grant means "this role or higher", so an Admin passes an
# Editor-only grant.
BUILT_IN_ROLE_RANK = {"viewer": 1, "editor": 2, "admin": 3}
# The access-control API's text levels; any other value grants nothing. "Query" is a data
# source's lowest level (Grafana Enterprise), as View is a folder's.
LEVELS = {"View": 1, "Query": 1, "Edit": 2, "Admin": 4}


class FolderPermission(IntEnum):
    """Grafana's folder permission levels (4 is Admin)."""

    VIEW = 1
    EDIT = 2


def is_org_admin(caller: Caller) -> bool:
    """Org admins can do anything in any folder of their org, as in Grafana."""
    org_role = caller.data.org_role
    return isinstance(org_role, str) and org_role.lower() == "admin"


async def check_folder_permission(
    admin: GrafanaClient, folder_uid: str, caller: Caller, level: FolderPermission
) -> bool:
    """True when the user holds `level` or more on the folder by role, team or user grant,
    set on the folder or inherited from a parent."""
    if is_org_admin(caller):
        return True
    return grants_allow(await admin.get_folder_permissions(folder_uid), caller, level)


def grants_allow(items: list[dict[str, Any]], caller: Caller, level: int) -> bool:
    """True when one of the access-control API's grants gives the user `level` or more, by
    role, team or user grant. An org Admin is allowed everything, as in Grafana."""
    if is_org_admin(caller):
        return True
    org_role = caller.data.org_role
    team_ids = {team.get("id") for team in caller.data.teams}
    for item in items:
        # A service account's grant is never the user's, even under the same login.
        if item.get("isServiceAccount"):
            continue
        permission = item.get("permission")
        # Fail closed: a grant without a known level grants nothing.
        if not isinstance(permission, str) or LEVELS.get(permission, 0) < level:
            continue

        role_value = item.get("builtInRole")
        if (
            isinstance(role_value, str)
            and role_value
            and isinstance(org_role, str)
            and org_role
            and BUILT_IN_ROLE_RANK.get(org_role.lower(), -1)
            >= BUILT_IN_ROLE_RANK.get(role_value.lower(), math.inf)
        ):
            return True

        team_id = item.get("teamId")
        if team_id and team_id in team_ids:
            return True

        user_login = item.get("userLogin")
        if user_login and user_login == caller.login:
            return True

    return False
