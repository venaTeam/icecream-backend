"""The weekly screens (stage 3; ICE-14 and ICE-16 build them; the contract has their models)."""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from starlette.concurrency import run_in_threadpool

from icecream.contract import errors, not_built
from icecream.contract.models import (
    AlertPage,
    AlertsPage,
    Overview,
    Plan,
    Problem,
    SchemaVersion,
    State,
    TabCounts,
    Weeks,
)
from icecream.deps import CallerDep, ServicesDep, require_session
from icecream.errors import ApiError
from icecream.grafana.access import FolderAccess
from icecream.overview import build_overview
from icecream.rules import load_team_rules, viewable_uids
from icecream.teams import TEAM_NOT_FOUND

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/teams/{team_id}", dependencies=[Depends(require_session)])


@router.get("/weeks", responses=errors(404))
async def weeks(team_id: str, services: ServicesDep) -> Weeks:
    """The team's published weeks with their History numbers, newest first (HI-1)."""
    if await run_in_threadpool(services.teams.get, team_id) is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rows = await run_in_threadpool(services.weekly.history, team_id)
    return Weeks(weeks=rows, phase=rows[0].phase if rows else "no_data")


@router.get("/overview", responses=errors(404))
async def overview(
    team_id: str,
    caller: CallerDep,
    services: ServicesDep,
    week: date | None = None,
    app: str | None = None,
) -> Overview:
    """Where every alert of the week stands (OV-1 to OV-6): the chosen week's alerts, the rules'
    states of today. No week and no key is the empty form (`week` None); an unknown key is 404
    `week_not_found`."""
    team = await run_in_threadpool(services.teams.get, team_id)
    if team is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rules, _, groups, chosen = await load_team_rules(services, team, week, app)
    if chosen is None:
        return build_overview(team, rules, None, [], "no_data", None, False)
    weekly = services.weekly
    # Only the loudest alert needs the caller's View; every total counts every alert (GR-2).
    viewable = await FolderAccess(services.admin, caller, services.view_cache).can_view_all(
        rules.folders
    )
    applications, phase, loudest = await asyncio.gather(
        run_in_threadpool(weekly.applications, chosen.run_id),
        run_in_threadpool(weekly.phase, team_id, chosen.run_id),
        run_in_threadpool(weekly.loudest, chosen.run_id, app, viewable_uids(rules, viewable)),
    )
    # With no key the chosen week is the latest; with one, ask which that is.
    newest = chosen if week is None else await run_in_threadpool(weekly.week, team_id, None)
    latest = newest is not None and newest.run_id == chosen.run_id
    answer = build_overview(team, rules, chosen, groups, phase, loudest, latest, applications)
    log.info("[overview] team %s, week %s: %d alert(s)", team_id, chosen.key, answer.alerts)
    return answer


@router.get("/plan", responses=errors(404, 501))
async def plan(team_id: str, week: date | None = None, app: str | None = None) -> Plan:
    not_built()


@router.get("/alerts", responses=errors(404, 501))
async def alerts(
    team_id: str,
    week: date | None = None,
    app: str | None = None,
    fix: bool = True,
    schema: SchemaVersion | None = None,
    bucket: State | None = None,
    problem: Problem | None = None,
    rule: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
) -> AlertsPage:
    not_built()


@router.get("/alerts/{alert_id}", responses=errors(404, 501))
async def alert(team_id: str, alert_id: str, week: date | None = None) -> AlertPage:
    not_built()


@router.get("/tabs", responses=errors(404, 501))
async def tabs(team_id: str, week: date | None = None) -> TabCounts:
    not_built()
