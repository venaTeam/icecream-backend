"""The weekly screens (stage 3; ICE-14 and ICE-16 build them; the contract has their models)."""

from __future__ import annotations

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
from icecream.deps import ServicesDep, require_session
from icecream.errors import ApiError
from icecream.teams import TEAM_NOT_FOUND

router = APIRouter(prefix="/api/teams/{team_id}", dependencies=[Depends(require_session)])


@router.get("/weeks", responses=errors(404))
async def weeks(team_id: str, services: ServicesDep) -> Weeks:
    """The team's published weeks with their History numbers, newest first (HI-1)."""
    if await run_in_threadpool(services.teams.get, team_id) is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rows = await run_in_threadpool(services.weekly.history, team_id)
    return Weeks(weeks=rows, phase=rows[0].phase if rows else "no_data")


@router.get("/overview", responses=errors(404, 501))
async def overview(team_id: str, week: date | None = None, app: str | None = None) -> Overview:
    not_built()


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
