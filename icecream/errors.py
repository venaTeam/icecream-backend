"""Error responses in one shape: `{"error": str, "message": str, "fields"?: {name: message}}`."""

from __future__ import annotations

import logging
from typing import Any

import httpx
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
    failure,
)

log = logging.getLogger(__name__)

ADMIN_ERROR = "grafana_admin_error"
COMPLIANCE_FAILED = "The compliance service failed."
SOMETHING_WRONG = "Something went wrong."
INVALID = "Some fields are not valid."  # the message of every 422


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


class DatabaseUnavailableError(ApiError):
    """SQL Server can't answer: never read as signed out, and never let through."""

    def __init__(self) -> None:
        super().__init__(503, "database_unavailable", "The database can't be reached. Try again.")


class RegistryUnavailableError(DatabaseUnavailableError):
    """The migration registry can't be read: answered as 503, never as "not migrated"."""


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
        return grafana_error(exc, "compliance_error")
    # Never the exception's text: it can quote what the service or Grafana answered.
    log.warning("[compliance] call failed: %s", failure(exc))
    return error_response(502, "compliance_error", COMPLIANCE_FAILED)


def compliance_answer(response: httpx.Response) -> JSONResponse:
    """A compliance answer: a success as it came, a failure in the one error body.

    A failure keeps only a plain-string `message`; `detail` and `input` can echo what was sent.
    """
    if response.is_success:
        return JSONResponse(response.json(), status_code=response.status_code)
    try:
        message = response.json().get("message")
    except (ValueError, AttributeError):
        message = None
    if not isinstance(message, str) or not message:
        message = COMPLIANCE_FAILED
    # The client already turned 401/403 into GrafanaAdminAuthError; a 5xx is a failed upstream.
    status = 502 if response.status_code >= 500 else response.status_code
    return error_response(status, "compliance_error", message)


def grafana_error(exc: Exception, fallback_error: str = "request_failed") -> JSONResponse:
    """The answer for a failed Grafana-backed action; anything unexpected is a 502."""
    if isinstance(exc, ApiError):
        return error_response(exc.status, exc.error, exc.message, exc.fields)
    if isinstance(exc, GrafanaAdminAuthError):
        return error_response(502, ADMIN_ERROR, str(exc))
    if isinstance(exc, RuleNotFoundError | FolderNotFoundError):
        return error_response(404, "not_found", str(exc))
    if isinstance(exc, GrafanaAPIError):
        status = 403 if exc.status_code == 403 else 502 if exc.status_code >= 500 else 400
        return error_response(status, "grafana_error", str(exc))
    # Never the exception's text: a ValueError on Grafana's own values can quote them.
    message = COMPLIANCE_FAILED if fallback_error == "compliance_error" else SOMETHING_WRONG
    return error_response(502, fallback_error, message)


# Starlette's own 404 and 405 (and any HTTPException a route raises) by status.
_HTTP_ERRORS = {
    404: ("not_found", "Not found."),
    405: ("method_not_allowed", "Method not allowed."),
    413: ("too_large", "Payload Too Large"),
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
        problems = exc.errors()
        # Malformed JSON answers as the legacy body reader does, not with an offset as a field.
        if any(problem["type"] == "json_invalid" for problem in problems):
            return error_response(400, "bad_request", "Bad Request")
        # Only the validation message: `input` and `ctx` can hold what was submitted.
        fields: dict[str, str] = {}
        for problem in problems:
            # A body field by its path in the body (a nested key may itself be `body`);
            # query, path and header fields as `<location>.<name>`.
            loc = problem["loc"]
            parts = loc[1:] if loc[0] == "body" else loc
            fields.setdefault(".".join(str(part) for part in parts) or "body", problem["msg"])
        return error_response(422, "invalid_request", INVALID, fields)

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
        return error_response(500, "internal", SOMETHING_WRONG)
