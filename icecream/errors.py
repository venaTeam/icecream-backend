"""Error responses in one shape: `{"error": str, "message": str, "fields"?: {name: message}}`."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException

from icecream.grafana.errors import (
    FolderNotFoundError,
    GrafanaAdminAuthError,
    GrafanaAPIError,
    GrafanaError,
    RuleNotFoundError,
)

ADMIN_ERROR = "Grafana Admin Error"


class ApiError(Exception):
    """An error answered as `{"error": ..., "message": ...}` with an HTTP status."""

    def __init__(
        self, status: int, error: str, message: str, fields: dict[str, str] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.error = error
        self.message = message
        self.fields = fields


class BodyError(Exception):
    """A body express.json() would reject; answered with the one error body."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status
        self.text = text


def error_response(
    status: int, error: str, message: str, fields: dict[str, str] | None = None
) -> JSONResponse:
    body: dict[str, Any] = {"error": error, "message": message}
    if fields is not None:
        body["fields"] = fields
    return JSONResponse(body, status_code=status)


def compliance_error(exc: Exception) -> JSONResponse:
    """A call to the compliance service failed outright (network, bad JSON, ...)."""
    if isinstance(exc, ApiError | GrafanaError):
        return grafana_error(exc, "Compliance Service Error")
    return error_response(502, "Compliance Service Error", str(exc))


def grafana_error(exc: Exception, fallback_error: str) -> JSONResponse:
    """The answer for a failed Grafana-backed action; anything unexpected is a 502."""
    if isinstance(exc, ApiError):
        return error_response(exc.status, exc.error, exc.message, exc.fields)
    if isinstance(exc, GrafanaAdminAuthError):
        return error_response(502, ADMIN_ERROR, str(exc))
    if isinstance(exc, RuleNotFoundError | FolderNotFoundError):
        return error_response(404, "Not Found", str(exc))
    if isinstance(exc, GrafanaAPIError):
        status = 403 if exc.status_code == 403 else 502 if exc.status_code >= 500 else 400
        return error_response(status, "Grafana API Error", str(exc))
    return error_response(502, fallback_error, str(exc))


# Starlette's own 404 and 405 (and any HTTPException a route raises) by status.
_HTTP_ERRORS = {
    404: ("not_found", "Not found."),
    405: ("method_not_allowed", "Method not allowed."),
}


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError) -> Response:
        return error_response(exc.status, exc.error, exc.message, exc.fields)

    @app.exception_handler(BodyError)
    async def _body_error(_request: Request, exc: BodyError) -> Response:
        return error_response(
            exc.status, "too_large" if exc.status == 413 else "bad_request", exc.text
        )

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(_request: Request, exc: RequestValidationError) -> Response:
        # Only the validation message: `input` and `ctx` can hold what was submitted.
        fields: dict[str, str] = {}
        for problem in exc.errors():
            name = ".".join(str(part) for part in problem["loc"] if part != "body")
            fields.setdefault(name or "body", problem["msg"])
        return error_response(422, "invalid_request", "Some fields are not valid.", fields)

    @app.exception_handler(HTTPException)
    async def _http_error(_request: Request, exc: HTTPException) -> Response:
        error, message = _HTTP_ERRORS.get(exc.status_code, ("http_error", "Request failed."))
        response = error_response(exc.status_code, error, message)
        response.headers.update(exc.headers or {})  # 405 carries `Allow`
        return response

    @app.exception_handler(Exception)
    async def _internal_error(_request: Request, _exc: Exception) -> Response:
        # No logging here: RequestLogMiddleware, outside every route, logs the traceback
        # (never the request body) before this answer goes out.
        return error_response(500, "internal", "Something went wrong.")
