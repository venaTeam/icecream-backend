"""Notification policies, proxied from the compliance service."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from icecream.deps import ServicesDep, require_session
from icecream.errors import compliance_answer, compliance_error
from icecream.standard import OPERATOR_LABEL_PREFIX
from icecream.urls import quote_component

router = APIRouter(dependencies=[Depends(require_session)], include_in_schema=False)


@router.get("/api/notification-policies")
async def list_policies(request: Request, services: ServicesDep) -> JSONResponse:
    # Express took `prefix` only when it was a single string.
    values = request.query_params.getlist("prefix")
    prefix = values[0] if len(values) == 1 else OPERATOR_LABEL_PREFIX
    try:
        response = await services.compliance.request(
            "GET",
            f"/notification-policies?prefix={quote_component(prefix)}",
        )
        return compliance_answer(response)
    except Exception as exc:
        return compliance_error(exc)
