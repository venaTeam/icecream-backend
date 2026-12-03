"""Teams, their Rules screen and the notification policies (stage 2; ICE-8 builds them)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from icecream.contract import errors, not_built
from icecream.contract.models import Policy, RulesPage, State, Team, TeamIn, TeamSummary
from icecream.deps import CallerDep, Services, ServicesDep, require_session
from icecream.errors import COMPLIANCE_FAILED, ApiError, compliance_error
from icecream.grafana.rule_cache import GrafanaUnavailable
from icecream.standard import OPERATOR_LABEL_PREFIX
from icecream.teams import TEAM_NOT_FOUND
from icecream.urls import quote_component

log = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(require_session)])


async def _folder_titles(services: Services) -> Mapping[str, str]:
    """Grafana's folder titles; with no list at all a folder shows its UID, not an error."""
    try:
        return (await services.rule_cache.snapshot()).folders
    except GrafanaUnavailable:
        return {}


@router.get("/api/teams", responses=errors())
async def list_teams(services: ServicesDep) -> list[TeamSummary]:
    return await run_in_threadpool(services.teams.list)


@router.get("/api/teams/{team_id}", responses=errors(404))
async def get_team(team_id: str, services: ServicesDep) -> Team:
    record = await run_in_threadpool(services.teams.get, team_id)
    if record is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    return record.titled(await _folder_titles(services))


@router.post("/api/teams", responses=errors(409))
async def create_team(body: TeamIn, caller: CallerDep, services: ServicesDep) -> Team:
    record = await run_in_threadpool(services.teams.create, body, caller.login)
    return record.titled(await _folder_titles(services))


@router.put("/api/teams/{team_id}", responses=errors(404, 409))
async def update_team(team_id: str, body: TeamIn, caller: CallerDep, services: ServicesDep) -> Team:
    record = await run_in_threadpool(services.teams.update, team_id, body, caller.login)
    return record.titled(await _folder_titles(services))


@router.get("/api/teams/{team_id}/rules", responses=errors(404, 501))
async def team_rules(
    team_id: str, state: State | None = None, week: date | None = None
) -> RulesPage:
    not_built()


def _policy_names(answer: Any) -> list[str]:
    """`policies`, as the frontend's `fetchNotificationPolicies` reads it: a list of names."""
    names = answer.get("policies") or []
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise TypeError("The compliance service answered policies in another shape")
    return names


@router.get("/api/policies", response_model=list[Policy], responses=errors())
async def list_policies(services: ServicesDep) -> list[Policy] | JSONResponse:
    try:
        response = await services.compliance.request(
            "GET", f"/notification-policies?prefix={quote_component(OPERATOR_LABEL_PREFIX)}"
        )
        if not response.is_success:
            # The status only: what compliance answered is neither logged nor passed on.
            log.warning("[policies] load failed: HTTP %s", response.status_code)
            raise ApiError(502, "compliance_error", COMPLIANCE_FAILED)
        names = _policy_names(response.json())
    except Exception as exc:
        return compliance_error(exc)
    used_by = await run_in_threadpool(services.teams.v2_users)
    return [Policy(name=name, used_by=used_by.get(name, [])) for name in names]
