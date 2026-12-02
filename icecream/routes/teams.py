"""Teams, their Rules screen and the notification policies (stage 2; ICE-8 builds them)."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends

from icecream.contract import errors, not_built
from icecream.contract.models import Policy, RulesPage, State, Team, TeamIn, TeamSummary
from icecream.deps import require_session

router = APIRouter(dependencies=[Depends(require_session)])


@router.get("/api/teams", responses=errors(501))
async def list_teams() -> list[TeamSummary]:
    not_built()


@router.get("/api/teams/{team_id}", responses=errors(404, 501))
async def get_team(team_id: str) -> Team:
    not_built()


@router.post("/api/teams", responses=errors(409, 501))
async def create_team(body: TeamIn) -> Team:
    not_built()


@router.put("/api/teams/{team_id}", responses=errors(404, 409, 501))
async def update_team(team_id: str, body: TeamIn) -> Team:
    not_built()


@router.get("/api/teams/{team_id}/rules", responses=errors(404, 501))
async def team_rules(
    team_id: str, state: State | None = None, week: date | None = None
) -> RulesPage:
    not_built()


@router.get("/api/policies", responses=errors(501))
async def list_policies() -> list[Policy]:
    not_built()
