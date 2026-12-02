"""The standard: its fields (stage 2, ICE-8), and the schema proxied for today's screens."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from icecream.contract import errors, not_built
from icecream.contract.models import StandardField
from icecream.deps import ServicesDep, require_session
from icecream.errors import compliance_answer, compliance_error

router = APIRouter(prefix="/api/standard", dependencies=[Depends(require_session)])


@router.get("", responses=errors(501))
async def list_fields() -> list[StandardField]:
    not_built()


@router.get("/schema", include_in_schema=False)
async def get_schema(services: ServicesDep) -> JSONResponse:
    try:
        response = await services.compliance.request("GET", "/standard/schema")
        return compliance_answer(response)
    except Exception as exc:
        return compliance_error(exc)
