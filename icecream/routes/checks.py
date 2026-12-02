"""Check fixed (stage 5, ICE-19): 501 until then."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from icecream.contract import errors, not_built
from icecream.deps import require_session

router = APIRouter(dependencies=[Depends(require_session)])


@router.post("/api/rules/{uid}/fixed-checks", responses=errors(404, 409, 501))
async def start_check(uid: str) -> None:
    not_built()


@router.get("/api/rules/{uid}/fixed-checks/{check_id}", responses=errors(404, 501))
async def check_result(uid: str, check_id: str, team: str) -> None:
    not_built()


@router.post("/api/teams/{team_id}/folders/{uid}/fixed-checks", responses=errors(409, 501))
async def start_folder_checks(team_id: str, uid: str) -> None:
    not_built()
