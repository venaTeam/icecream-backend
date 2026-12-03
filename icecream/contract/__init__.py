"""The API contract: its models, the error responses every route declares, and the 501 stub."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NoReturn

from icecream.contract.models import ErrorBody
from icecream.errors import ApiError

# No session, another origin or no permission, an invalid request, Grafana or compliance
# failed, the database is down.
COMMON_ERRORS = (401, 403, 422, 502, 503)


def errors(*extra: int, codes: Mapping[int, str] | None = None) -> dict[int | str, dict[str, Any]]:
    """A route's `responses`: the common errors and its own, each as an ErrorBody. `codes` says
    which `error` codes the route answers with under a status, for the client that tells them apart."""
    responses: dict[int | str, dict[str, Any]] = {
        status: {"model": ErrorBody} for status in sorted({*COMMON_ERRORS, *extra})
    }
    # Python 3.13 renamed this phrase; the committed file must not depend on the interpreter.
    responses[422]["description"] = "Unprocessable Entity"
    for status, text in (codes or {}).items():
        responses[status]["description"] = text
    return responses


def not_built() -> NoReturn:
    """The answer of a route a later task builds."""
    raise ApiError(501, "not_implemented", "Not built yet.")
