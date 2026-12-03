"""The assistant's routes and the one function that Icecream calls to mount them."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Any, Literal

from alerts_bi_shared.logging_setup import log as shared_log
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from icecream.actions.migrate import migrate
from icecream.actions.reads import get_standard
from icecream.actions.write import CHANGED
from icecream.assistant.agent import TurnTimeoutError, run_turn
from icecream.assistant.backend import BACKTEST_TIMEOUT_S, IcecreamBackend
from icecream.assistant.config import AssistantSettings
from icecream.assistant.evidence.checks import SOURCES
from icecream.assistant.grafana import AssistantGrafana
from icecream.assistant.llm import ChatModel, ModelError, build_client
from icecream.assistant.prompt import OpenItem, build_system_prompt
from icecream.assistant.runtime import AssistantRuntime, RuntimeDep
from icecream.assistant.tools import Toolbox
from icecream.assistant.usage import Usage, migration_counts
from icecream.contract.models import MigrateIn
from icecream.deps import CallerDep, Services, ServicesDep, require_session
from icecream.errors import ApiError, error_response
from icecream.grafana.access import FolderAccess
from icecream.grafana.errors import failure
from icecream.routes.status import _bearer_token_matches
from icecream.rules import viewable
from icecream.urls import (
    folder_url,
    parse_absolute_url,
    parse_folder_uid,
    parse_rule_uid,
    quote_component,
    rule_view_url,
)
from icecream.validation import StrictBody, parse_body

log = logging.getLogger(__name__)

# Not in the OpenAPI schema: turned on, the assistant adds no operation to the contract.
router = APIRouter(
    prefix="/api/assistant", dependencies=[Depends(require_session)], include_in_schema=False
)
# Scraped by Prometheus with its own bearer token, so no session (A19).
metrics_router = APIRouter(prefix="/api/assistant", include_in_schema=False)


@router.get("/status")
async def status(services: ServicesDep, runtime: RuntimeDep) -> dict[str, Any]:
    return {
        "enabled": True,
        "grafana_url": services.settings.grafana_url,
        "dry_run": runtime.settings.dry_run_enabled,
    }


MAX_MESSAGES = 40
MAX_TOTAL_CHARS = 32000
LIMITS_MESSAGE = (
    f"Send 1 to {MAX_MESSAGES} messages, ending with a user message, with no empty messages "
    f"and at most {MAX_TOTAL_CHARS} characters in total."
)
BUSY_MESSAGE = "Assistant is busy, try again in a moment."
FAILED_MESSAGE = "The assistant could not answer. Try again."
TIMEOUT_MESSAGE = "That took too long. Try a narrower question."
EVENT_MESSAGE = 'Send {kind: "card_applied", field, source} with a standard field and source.'
# Icecream's own text for a body it can't take (errors.py, RequestValidationError).
CARD_MESSAGE = "Some fields are not valid."
MAX_CONTEXT_ITEMS = 8
BAD_CONTEXT = (
    "context must hold one Grafana rule link (rule_url), one folder link (folder_url), "
    f"or 1 to {MAX_CONTEXT_ITEMS} rule and folder links (items)."
)
MAX_SEARCH_RESULTS = 10
MAX_SEARCH_CHARS = 100


class ChatMessage(StrictBody):
    role: Literal["user", "assistant"]
    content: str


class ContextItem(StrictBody):
    kind: Literal["rule", "folder"]
    url: str = Field(max_length=2000)


class ChatContext(StrictBody):
    # What is open beside the panel: a rule or a folder, or `items`, a list the user built from
    # context chips, the first being what is open on screen. At most one of the three.
    rule_url: str | None = Field(default=None, max_length=2000)
    folder_url: str | None = Field(default=None, max_length=2000)
    items: list[ContextItem] | None = Field(
        default=None, min_length=1, max_length=MAX_CONTEXT_ITEMS
    )
    # The team page the chat is open on: a card migrates for it. Checked by the card's create.
    team: str | None = Field(default=None, max_length=64)


class ChatBody(StrictBody):
    messages: list[ChatMessage]
    context: ChatContext | None = None


class EventBody(StrictBody):
    kind: Literal["card_applied"]
    field: str = Field(min_length=1, max_length=64)
    source: str = Field(min_length=1, max_length=32)


class CardIn(StrictBody):
    """A migration card, as /chat showed it. Unknown keys are refused, not dropped: a card never
    deletes the original or picks another folder (A2)."""

    model_config = ConfigDict(strict=True, extra="forbid")

    team: str
    values: dict[str, str]
    policy: str
    # None or "" when Grafana gave the rule no `updated`: answered as changed, never migrated.
    updated: str | None

    @model_validator(mode="before")
    @classmethod
    def _reject_nulls(cls, data: Any) -> Any:
        # StrictBody's check, with `updated` let through as null.
        if isinstance(data, dict) and any(
            name in data and data[name] is None for name in cls.model_fields if name != "updated"
        ):
            raise ValueError("null is not allowed")
        return data


@router.post("/chat")
async def chat(
    request: Request, caller: CallerDep, services: ServicesDep, runtime: RuntimeDep
) -> JSONResponse:
    body = await parse_body(request, ChatBody, LIMITS_MESSAGE)
    _check_limits(body)
    context_items = _context_items(services.settings.grafana_url, body.context)
    if runtime.semaphore.locked():
        return error_response(429, "busy", BUSY_MESSAGE)

    async with runtime.semaphore:
        schema = await get_standard(services)  # 502 compliance_error when it can't load
        settings = runtime.settings
        toolbox = Toolbox(
            IcecreamBackend(services, caller, runtime.grafana),
            schema,
            team=body.context.team if body.context else None,
            dry_run=settings.dry_run_enabled,
            user_texts=[m.content for m in body.messages if m.role == "user"],
            open_rule_url=next((i.link for i in context_items[:1] if i.kind == "rule"), None),
        )
        started = time.monotonic()
        try:
            result = await run_turn(
                [message.model_dump() for message in body.messages],
                system_prompt=build_system_prompt(
                    schema, dry_run=settings.dry_run_enabled, context=context_items
                ),
                model=runtime.model,
                tools=toolbox,
                max_steps=settings.max_tool_steps,
                deadline_s=settings.turn_deadline_ms / 1000,
                llm_timeout_s=settings.llm_timeout_ms / 1000,
                clock=time.monotonic,
            )
        except TurnTimeoutError:
            log.warning("[assistant] turn timed out")
            return error_response(504, "timeout", TIMEOUT_MESSAGE)
        except ModelError as exc:
            log.warning("[assistant] model error: %s", failure(exc))
            return error_response(502, "assistant_error", FAILED_MESSAGE)

    seconds = time.monotonic() - started
    # No login, message or answer (NF-5, NF-6).
    shared_log.info(
        "assistant.turn",
        "Answered a chat message",
        steps=len(result.steps),
        tools=",".join(step.tool for step in result.steps) or "-",
        ms=int(seconds * 1000),
        prompt_tokens=result.usage.get("prompt_tokens", 0),
        completion_tokens=result.usage.get("completion_tokens", 0),
    )
    runtime.usage.turn(caller.login, seconds, len(toolbox.suggestions))
    return JSONResponse(
        {
            "reply": result.reply,
            "suggestions": [asdict(suggestion) for suggestion in toolbox.suggestions],
            "migrations": list(toolbox.migrations.values()),
            "checklists": toolbox.checklists,
            "steps": [asdict(step) for step in result.steps],
        }
    )


def _check_limits(body: ChatBody) -> None:
    messages = body.messages
    if (
        not 1 <= len(messages) <= MAX_MESSAGES
        or messages[-1].role != "user"
        or any(not message.content.strip() for message in messages)
        or sum(len(message.content) for message in messages) > MAX_TOTAL_CHARS
    ):
        raise ApiError(400, "bad_request", LIMITS_MESSAGE)


def _canonical(grafana_url: str, kind: str, raw: str) -> OpenItem | None:
    """A rule or folder link rebuilt from its UID on Icecream's Grafana: no text of the
    request's own reaches the prompt."""
    if parse_absolute_url(raw) is None:
        return None
    if kind == "rule":
        uid = parse_rule_uid(raw)
        return OpenItem("rule", rule_view_url(grafana_url, quote_component(uid))) if uid else None
    folder = parse_folder_uid(raw)
    return OpenItem("folder", folder_url(grafana_url, quote_component(folder))) if folder else None


def _context_items(grafana_url: str, context: ChatContext | None) -> list[OpenItem]:
    """What the user has open or attached, in order; ApiError 400 for anything else."""
    if context is None:
        return []
    given = [
        (kind, raw)
        for kind, raw in (("rule", context.rule_url), ("folder", context.folder_url))
        if raw is not None
    ]
    if context.items is not None:
        if given:
            raise ApiError(400, "bad_request", BAD_CONTEXT)
        given = [(item.kind, item.url) for item in context.items]
    elif not given and context.team is not None:
        return []  # a team page with nothing open beside the chat
    elif len(given) != 1:
        raise ApiError(400, "bad_request", BAD_CONTEXT)
    items = [_canonical(grafana_url, kind, raw) for kind, raw in given]
    unique: list[OpenItem] = []
    for item in items:
        if item is None:
            raise ApiError(400, "bad_request", BAD_CONTEXT)
        if item not in unique:  # duplicates add nothing; keep the first
            unique.append(item)
    return unique


@router.get("/context-search")
async def context_search(caller: CallerDep, services: ServicesDep, q: str = "") -> JSONResponse:
    """Rules and folders the person may View whose name matches `q`, for the panel's
    + Context picker. Only the folders that match are checked (A15); a check that can't be
    made hides the folder (fail closed)."""
    text = q.strip()
    if not text or len(text) > MAX_SEARCH_CHARS:
        return error_response(400, "bad_request", f"q must be 1 to {MAX_SEARCH_CHARS} characters.")
    snapshot = await services.rule_cache.snapshot()
    titles = snapshot.folders
    needle = text.casefold()

    def title_of(folder: str) -> str:
        return titles.get(folder) or folder

    def folder_matches(folder: str) -> bool:
        return needle in title_of(folder).casefold() or text == folder

    matched_rules = [
        rule
        for rule in snapshot.rules.values()
        if rule.folder_uid
        and (
            needle in rule.title.casefold() or text == rule.uid or folder_matches(rule.folder_uid)
        )
    ]
    matched_folders = [folder for folder in titles if folder_matches(folder)]
    access = FolderAccess(services.admin, caller, services.view_cache)
    may_view = await access.can_view_all(
        [*matched_folders, *(rule.folder_uid for rule in matched_rules)]
    )
    base = services.settings.grafana_url
    found_rules: list[tuple[int, dict[str, Any]]] = []
    for rule in matched_rules:
        if not viewable(may_view, rule.folder_uid):
            continue
        name = rule.title.casefold()
        rank = 0 if name.startswith(needle) else 1 if needle in name else 2
        found_rules.append(
            (
                rank,
                {
                    "uid": rule.uid,
                    "title": rule.title,
                    "folder_uid": rule.folder_uid,
                    "folder_title": title_of(rule.folder_uid),
                    "url": rule_view_url(base, quote_component(rule.uid)),
                    "v2": rule.schema == "v2",
                },
            )
        )
    found_folders = [
        {"uid": uid, "title": title_of(uid), "url": folder_url(base, quote_component(uid))}
        for uid in matched_folders
        if viewable(may_view, uid)
    ][:MAX_SEARCH_RESULTS]
    # Name matches first (starts with, then contains), then rules found by their folder's name.
    best = [item for _, item in sorted(found_rules, key=lambda pair: pair[0])][:MAX_SEARCH_RESULTS]
    return JSONResponse({"rules": best, "folders": found_folders})


@router.post("/events")
async def record_event(request: Request, services: ServicesDep, runtime: RuntimeDep) -> Response:
    """The page applied a suggestion card (usage metrics). Labels stay few: the field must
    be a standard field and the source a known evidence source, or "none"."""
    body = await parse_body(request, EventBody, EVENT_MESSAGE)
    schema = await get_standard(services)
    fields = {str(f.get("name")) for f in schema.get("fields") or []}
    if body.field not in fields or body.source not in (SOURCES | {"none"}):
        raise ApiError(400, "bad_request", EVENT_MESSAGE)
    runtime.usage.card_applied(body.field, body.source)
    return Response(status_code=204)


@router.post("/migrations/{uid}")
async def create_from_card(
    uid: str, request: Request, caller: CallerDep, services: ServicesDep
) -> JSONResponse:
    """The card's create: Icecream's own migrate, as the signed-in person, into the original's
    folder, keeping the original (GR-1 to GR-6). Its ApiErrors are answered unchanged."""
    card = await parse_body(request, CardIn, CARD_MESSAGE)
    if not card.updated:
        raise ApiError(409, "changed", CHANGED)
    migrated = await migrate(
        services,
        caller,
        uid,
        MigrateIn(
            team=card.team,
            values=card.values,
            policy=card.policy,
            folder_url=None,
            delete_original=False,
            updated=card.updated,
        ),
        created_via="assistant",
    )
    return JSONResponse(migrated.model_dump(mode="json", by_alias=True))


@metrics_router.get("/metrics")
async def metrics(request: Request, services: ServicesDep, runtime: RuntimeDep) -> Response:
    """Assistant usage for Prometheus; off (404) unless ASSISTANT_METRICS_TOKEN is set."""
    token = runtime.settings.metrics_token
    if token is None:
        raise HTTPException(404)
    if not _bearer_token_matches(request, token.get_secret_value()):
        return error_response(401, "unauthorized", "Invalid service token.")
    try:
        schema = await services.standard_schema.get()
        runtime.usage.start_applied_at_zero(str(f.get("name")) for f in schema.get("fields") or [])
    except Exception as exc:
        # Without the standard the applied counters still export, just not started at 0.
        log.warning("[assistant] metrics without the standard: %s", failure(exc))
    # The migration totals read SQL.
    body, content_type = await run_in_threadpool(
        runtime.usage.expose, request.headers.get("accept")
    )
    return Response(body, media_type=content_type)


def mount(app: FastAPI, services: Services, env: Mapping[str, str] | None = None) -> None:
    """Build the runtime and add the routes; raises ValueError for a bad assistant configuration."""
    settings = AssistantSettings.from_env(os.environ if env is None else env)
    # The SDK logs each request, the whole chat included, at DEBUG.
    logging.getLogger("openai").setLevel(logging.WARNING)
    client = build_client(settings)
    model = ChatModel(
        client, settings.llm_model, max_completion_tokens=settings.llm_max_completion_tokens
    )
    grafana = AssistantGrafana(
        services.grafana_http,
        services.settings.grafana_url,
        token=services.settings.grafana_admin_token,
        admin=True,
        timeout=BACKTEST_TIMEOUT_S,
    )
    usage = Usage(lambda: migration_counts(services.pool), services.clock)
    runtime = AssistantRuntime(
        settings, asyncio.Semaphore(settings.max_concurrency), model, client, grafana, usage
    )
    app.state.assistant = runtime
    app.include_router(router)
    app.include_router(metrics_router)

    # Wrapped, not edited: Icecream's lifespan stays as it is, and the runtime closes after it.
    icecream_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[Any]:
        try:
            async with icecream_lifespan(_app) as state:
                yield state
        finally:
            await runtime.close()

    app.router.lifespan_context = lifespan
