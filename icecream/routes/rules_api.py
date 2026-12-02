"""A rule, a folder and the rule actions (stage 2 reads; stage 4 actions, ICE-17).

Every read names the team: states are the team's (RS-6).
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends

from icecream.contract import errors, not_built
from icecream.contract.models import FolderRules, Resolved, ResolveIn, RulePage
from icecream.deps import require_session

router = APIRouter(dependencies=[Depends(require_session)])


@router.get("/api/rules/{uid}", responses=errors(404, 501))
async def rule_page(uid: str, team: str, week: date | None = None) -> RulePage:
    not_built()


@router.post("/api/rules/resolve", responses=errors(400, 404, 501))
async def resolve(body: ResolveIn) -> Resolved:
    not_built()


@router.get("/api/folders/{uid}/rules", responses=errors(404, 501))
async def folder_rules(uid: str, team: str) -> FolderRules:
    not_built()


@router.get("/api/rules/{uid}/form", responses=errors(404, 501))
async def rule_form(uid: str, team: str) -> None:
    not_built()


@router.post("/api/rules/{uid}/migrate", responses=errors(400, 404, 409, 501))
async def migrate(uid: str) -> None:
    not_built()


@router.post("/api/rules", responses=errors(400, 409, 501))
async def create_rule() -> None:
    not_built()


@router.put("/api/rules/{uid}", responses=errors(400, 404, 409, 501))
async def edit_rule(uid: str) -> None:
    not_built()


@router.delete("/api/rules/{uid}", responses=errors(404, 409, 501))
async def delete_rule(uid: str, team: str) -> None:
    not_built()
