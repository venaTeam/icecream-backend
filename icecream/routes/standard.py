"""The standard: its fields (stage 2, ICE-8), and the schema proxied for today's screens."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from icecream.contract import errors
from icecream.contract.models import StandardField
from icecream.deps import ServicesDep, require_session
from icecream.errors import compliance_answer, compliance_error
from icecream.grafana.errors import failure
from icecream.standard import standard_fields

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/standard", dependencies=[Depends(require_session)])


@router.get("", response_model=list[StandardField], responses=errors())
async def list_fields(services: ServicesDep) -> list[StandardField] | JSONResponse:
    try:
        return standard_fields(await services.standard_schema.get())
    except Exception as exc:
        log.error("[standard] failed: %s", failure(exc))
        return compliance_error(exc)


@router.get("/schema", include_in_schema=False)
async def get_schema(services: ServicesDep) -> JSONResponse:
    try:
        response = await services.compliance.request("GET", "/standard/schema")
        return compliance_answer(response)
    except Exception as exc:
        return compliance_error(exc)
