"""Login, logout and who is signed in."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter

from icecream.contract import errors
from icecream.contract.models import LoginIn, Me, Status
from icecream.deps import Caller, CallerDep, ServicesDep, SessionDep
from icecream.errors import ApiError, DatabaseUnavailableError
from icecream.grafana.client import GRAFANA_UNREACHABLE
from icecream.grafana.errors import GrafanaAuthError, failure
from icecream.grafana.users import role_in_org, team_refs
from icecream.permissions import is_org_admin
from icecream.session.store import SessionData

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth")

WRONG_ACCOUNT = "The username or password is not valid."


@router.post("/login", responses=errors(400))
async def login(body: LoginIn, services: ServicesDep, session: SessionDep) -> Me:
    if not body.username or not body.password:
        raise ApiError(400, "bad_request", "Invalid login payload.")
    grafana = services.user_grafana(body.username, body.password)

    # The password is checked by Grafana (and LDAP behind it) and then dropped.
    try:
        user = await grafana.get_current_user()
    except GrafanaAuthError:
        raise ApiError(401, "unauthorized", WRONG_ACCOUNT) from None
    except Exception as exc:
        # Grafana down, slow, or refusing for another reason (a 403 or 429 included): the user
        # can only try again, so every one is the same 502, and Grafana's answer is dropped.
        log.warning("[login] Grafana could not check the account: %s", failure(exc))
        raise ApiError(502, "grafana_error", GRAFANA_UNREACHABLE) from None

    teams: list[dict[str, Any]] = []
    try:
        user_teams, user_orgs, admin_org = await asyncio.gather(
            grafana.get_current_user_teams(),
            grafana.get_current_user_orgs(),
            services.admin.current_org_id(),
        )
        teams = team_refs(user_teams)
        # The role that counts is the one in the org the admin account works in,
        # not the user's current org.
        org_role = role_in_org(user_orgs, admin_org)
    except Exception as exc:
        # Fail closed: membership is unknown, so no session.
        log.warning("[login] could not fetch user teams/org role: %s", failure(exc))
        raise ApiError(502, "grafana_error", GRAFANA_UNREACHABLE) from None
    # Not in the service account's org: answered as a wrong password, so membership
    # is not revealed.
    if org_role is None:
        raise ApiError(401, "unauthorized", WRONG_ACCOUNT)

    who = user.get("login") or body.username
    data = SessionData(
        login=who,
        user_id=user.get("id"),
        org_role=org_role,
        teams=teams,
        last_verified_at=services.clock(),
    )
    try:
        await session.login(data)
    except DatabaseUnavailableError:
        raise
    except Exception:
        log.exception("Session save failed")
        raise ApiError(500, "session_error", "Could not save session.") from None
    return Me(login=who, is_admin=is_org_admin(Caller(session, data)))


@router.post("/logout", responses=errors())
async def logout(session: SessionDep) -> Status:
    await session.destroy()
    return Status(status="ok")


@router.get("/me", responses=errors())
async def me(caller: CallerDep) -> Me:
    return Me(login=caller.login, is_admin=is_org_admin(caller))
