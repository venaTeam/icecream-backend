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

from icecream.actions.migrate import migrate
from icecream.actions.reads import get_standard, get_team, open_rule
from icecream.actions.write import CHANGED
from icecream.assistant.agent import TurnTimeoutError, run_turn
from icecream.assistant.backend import IcecreamBackend, ToolError
from icecream.assistant.config import AssistantSettings
from icecream.assistant.evidence.cache import PreviewCache
from icecream.assistant.grafana import AssistantGrafana
from icecream.assistant.llm import ChatModel, ModelError, build_client
from icecream.assistant.prompt import OpenItem, build_system_prompt
from icecream.assistant.rule_draft import checked_draft, draft_messages
from icecream.assistant.runtime import AssistantRuntime, RuntimeDep
from icecream.assistant.tools import Toolbox
from icecream.assistant.usage import Usage, migration_counts
from icecream.contract.models import MigrateIn
from icecream.deps import Caller, CallerDep, Services, ServicesDep, require_session
from icecream.errors import ApiError, error_response
from icecream.grafana.access import ViewCache
from icecream.grafana.errors import failure
from icecream.grafana.queries import BACKTEST_TIMEOUT_S
from icecream.requests import MigrationRequest
from icecream.routes.requests import open_request
from icecream.urls import (
    folder_url,
    parse_absolute_url,
    parse_folder_uid,
    parse_rule_uid,
    quote_component,
    rule_view_url,
)
from icecream.validation import StrictBody, parse_body
from icecream.weekly import RuleLabel, label_of

log = logging.getLogger(__name__)

# Not in the OpenAPI schema: turned on, the assistant adds no operation to the contract.
router = APIRouter(
    prefix="/api/assistant", dependencies=[Depends(require_session)], include_in_schema=False
)


# The rule page's draft (v3), beside Icecream's rule routes: also not in the schema.
rules_router = APIRouter(dependencies=[Depends(require_session)], include_in_schema=False)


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
# Icecream's own text for a body it can't take (errors.py, RequestValidationError).
CARD_MESSAGE = "Some fields are not valid."
MAX_CONTEXT_ITEMS = 8
BAD_CONTEXT = (
    "context must hold one Grafana rule link (rule_url), one folder link (folder_url), "
    f"or 1 to {MAX_CONTEXT_ITEMS} rule and folder links (items)."
)
MAX_SEARCH_RESULTS = 10
MAX_SEARCH_CHARS = 100
# How often a running turn checks whether the person is still there.
DISCONNECT_POLL_S = 1.0
# nginx's "client closed request": logged only, nobody receives it.
CLIENT_GONE = 499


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
    # The migration request open on the review screen: added to the prompt only when the person
    # may read it (`open_request`, the decision the request's own route makes).
    request_id: int | None = Field(default=None, ge=1, le=2**63 - 1)
    # The request form's current values, from the browser: untrusted text. The prompt keeps the
    # standard's own fields only, each cut to its length limit (`prompt._known_values`).
    draft: dict[str, str] | None = None


class ChatBody(StrictBody):
    messages: list[ChatMessage]
    context: ChatContext | None = None


class CardIn(StrictBody):
    """A migration card, as /chat showed it. Unknown keys are refused, not dropped: a card never
    deletes the original or picks another folder (A2)."""

    model_config = ConfigDict(strict=True, extra="forbid")

    team: str
    values: dict[str, str]
    # None or "" when Grafana gave the rule no `updated`: answered as changed, never migrated.
    updated: str | None

    @model_validator(mode="before")
    @classmethod
    def _drop_policy(cls, data: Any) -> Any:
        # An older saved card still has a policy: dropped, never read (G-2). Any other unknown key
        # is still refused.
        return {k: v for k, v in data.items() if k != "policy"} if isinstance(data, dict) else data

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
) -> Response:
    body = await parse_body(request, ChatBody, LIMITS_MESSAGE)
    _check_limits(body)
    context_items = _context_items(services.settings.grafana_url, body.context)
    login = caller.login
    # One turn in flight per person, within the global cap: nobody can hold every slot.
    if runtime.semaphore.locked() or login in runtime.in_flight:
        return error_response(429, "busy", BUSY_MESSAGE)
    runtime.in_flight.add(login)
    try:
        async with runtime.semaphore:
            schema = await get_standard(services)  # 502 compliance_error when it can't load
            readable = await _readable_request(
                services, caller, body.context.request_id if body.context else None
            )
            settings = runtime.settings
            toolbox = Toolbox(
                IcecreamBackend(
                    services, caller, runtime.grafana, runtime.query_access, runtime.previews
                ),
                schema,
                team=body.context.team if body.context else None,
                dry_run=settings.dry_run_enabled,
                user_texts=[m.content for m in body.messages if m.role == "user"],
                open_rule_url=next((i.link for i in context_items[:1] if i.kind == "rule"), None),
                open_folder_url=next(
                    (i.link for i in context_items[:1] if i.kind == "folder"), None
                ),
            )
            started = time.monotonic()
            turn = asyncio.ensure_future(
                run_turn(
                    [message.model_dump() for message in body.messages],
                    system_prompt=build_system_prompt(
                        schema,
                        dry_run=settings.dry_run_enabled,
                        context=context_items,
                        request=readable,
                        draft=body.context.draft if body.context else None,
                    ),
                    model=runtime.model,
                    tools=toolbox,
                    max_steps=settings.max_tool_steps,
                    max_tool_calls=settings.max_tool_calls,
                    deadline_s=settings.turn_deadline_ms / 1000,
                    llm_timeout_s=settings.llm_timeout_ms / 1000,
                    clock=time.monotonic,
                )
            )
            try:
                if not await _until_done_or_gone(turn, request):
                    log.info("[assistant] the person left: turn stopped")
                    return Response(status_code=CLIENT_GONE)
                result = turn.result()
            except TurnTimeoutError:
                log.warning("[assistant] turn timed out")
                return error_response(504, "timeout", TIMEOUT_MESSAGE)
            except ModelError as exc:
                log.warning("[assistant] model error: %s", failure(exc))
                return error_response(502, "assistant_error", FAILED_MESSAGE)
            finally:
                turn.cancel()  # a no-op once it is done; stops it if this handler is cancelled
    finally:
        runtime.in_flight.discard(login)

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
            "actions": toolbox.actions,
            "steps": [asdict(step) for step in result.steps],
        }
    )


class DraftBody(StrictBody):
    team_id: str = Field(max_length=64)


DRAFT_BODY_MESSAGE = "Send the team_id of the team the rule is drafted for."
# A tool's refusal as the rule routes answer it: a rule the caller may not View is not found.
DRAFT_REFUSALS: dict[str, tuple[int, str]] = {
    "RULE_NOT_FOUND": (404, "rule_deleted"),
    "INVALID_URL": (404, "rule_deleted"),
    "NO_TEAM": (404, "not_found"),
}


@rules_router.post("/api/rules/{uid}/draft")
async def draft(
    uid: str, request: Request, caller: CallerDep, services: ServicesDep, runtime: RuntimeDep
) -> Response:
    """The rule's V2 application, component and message, drafted by one model call over its
    evidence and alerts (no tools), each checked as a card's is. The chat's limits: one call in
    flight per person, within the global cap (429 `busy`: the page retries)."""
    body = await parse_body(request, DraftBody, DRAFT_BODY_MESSAGE)
    login = caller.login
    if runtime.semaphore.locked() or login in runtime.in_flight:
        return error_response(429, "busy", BUSY_MESSAGE)
    runtime.in_flight.add(login)
    try:
        async with runtime.semaphore:
            await get_team(services, body.team_id)
            schema = await get_standard(services)
            backend = IcecreamBackend(
                services, caller, runtime.grafana, runtime.query_access, runtime.previews
            )
            try:
                evidence = await backend.evidence(uid)
                alerts = await backend.rule_alerts(uid, body.team_id)
            except ToolError as exc:
                status, code = DRAFT_REFUSALS.get(exc.code, (502, "grafana_unavailable"))
                return error_response(status, code, exc.message)
            try:
                reply = await runtime.model.complete(
                    draft_messages(evidence, alerts),
                    tools=None,
                    timeout_s=runtime.settings.llm_timeout_ms / 1000,
                )
            except ModelError as exc:
                log.warning("[assistant] draft model error: %s", failure(exc))
                return error_response(502, "assistant_error", FAILED_MESSAGE)
    finally:
        runtime.in_flight.discard(login)
    return JSONResponse(checked_draft(reply.content, evidence, schema))


async def _until_done_or_gone(turn: asyncio.Future[Any], request: Request) -> bool:
    """Wait for the turn; False, with the turn cancelled, once the person has disconnected
    (closed the tab, navigated away): a turn nobody reads stops spending model tokens."""
    while not turn.done():
        await asyncio.wait({turn}, timeout=DISCONNECT_POLL_S)
        if not turn.done() and await request.is_disconnected():
            turn.cancel()
            return False
    return True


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


async def _readable_request(
    services: Services, caller: Caller, request_id: int | None
) -> MigrationRequest | None:
    """The request, when the caller may read it: the decision of `GET /api/requests/{id}`
    itself (`open_request`). None, with no word of why, for a request that does not exist, one
    the caller may not read and a check that can't be made. Reads: the request and the owner
    team (SQL), the rule and the View answer of its folder (Grafana, the answer kept 30 s)."""
    if request_id is None:
        return None
    request = await run_in_threadpool(services.requests.get, request_id)
    if request is None:
        return None
    try:
        await open_request(services, caller, request)
    except ApiError as exc:
        if exc.status not in (403, 404):  # a refusal is silent; an outage is logged, by code only
            log.warning("[assistant] a request could not be checked: %s", exc.error)
        return None
    return request


class SearchBody(StrictBody):
    q: str
    # The team page the chat is open on: its rules are what is searched.
    team: str = Field(max_length=64)


@router.post("/context-search")
async def context_search(
    request: Request, caller: CallerDep, services: ServicesDep, runtime: RuntimeDep
) -> JSONResponse:
    """The team's rules and folders whose name matches `q`, for the panel's + Context picker:
    the rules in its folders (the team's cache) and those that fired from elsewhere, named from
    their alerts, as the team's screens list them, with no View check. A pasted rule link that
    names none of them is opened (`open_rule`: its folder's View check); one that is hidden or
    gone finds nothing. `q` comes in the body, never the URL, so the typed text stays out of
    the request log (EA-4 M2)."""
    bad_query = f"q must be 1 to {MAX_SEARCH_CHARS} characters."
    body = await parse_body(request, SearchBody, bad_query)
    text = body.q.strip()
    if not text or len(text) > MAX_SEARCH_CHARS:
        return error_response(400, "bad_request", bad_query)
    if not runtime.may_search(caller.login, time.monotonic()):
        return error_response(429, "busy", BUSY_MESSAGE)
    team = await get_team(services, body.team)
    snapshot = await services.rule_cache.snapshot(team)

    def fired_elsewhere() -> dict[str, RuleLabel]:
        week = services.weekly.week(team.team_id, None)
        if week is None:
            return {}
        unheld = set(services.weekly.rule_uids(week.run_id)) - snapshot.rules.keys()
        return services.weekly.rule_labels(week.run_id, unheld)

    labels = await run_in_threadpool(fired_elsewhere)
    titles = snapshot.folders
    needle = text.casefold()

    def title_of(folder: str) -> str:
        return titles.get(folder) or folder

    def folder_matches(folder: str) -> bool:
        return needle in title_of(folder).casefold() or text == folder

    base = services.settings.grafana_url

    def found(uid: str, title: str, folder: str, v2: bool) -> dict[str, Any]:
        # A rule outside the team's folders has no folder here.
        held = folder in team.folder_uids
        return {
            "uid": uid,
            "title": title,
            "folder_uid": folder if held else "",
            "folder_title": title_of(folder) if held else "",
            "url": rule_view_url(base, quote_component(uid)),
            "v2": v2,
        }

    rules = [
        found(rule.uid, rule.title, rule.folder_uid, rule.schema == "v2")
        for rule in snapshot.rules.values()
    ] + [
        found(uid, label_of(label), "", label.alert_schema == "v2") for uid, label in labels.items()
    ]
    found_rules: list[tuple[int, dict[str, Any]]] = []
    for rule in rules:
        name = rule["title"].casefold()
        if (
            needle in name
            or text == rule["uid"]
            or (rule["folder_uid"] and folder_matches(rule["folder_uid"]))
        ):
            found_rules.append((0 if name.startswith(needle) else 1 if needle in name else 2, rule))
    found_folders = [
        {"uid": uid, "title": title_of(uid), "url": folder_url(base, quote_component(uid))}
        for uid in team.folder_uids
        if folder_matches(uid)
    ][:MAX_SEARCH_RESULTS]
    # Only a rule link: a bare word would reach Grafana's request URL, which is logged (EA-4 M2).
    pasted = parse_rule_uid(text) if "/" in text and parse_folder_uid(text) is None else None
    if pasted is not None and not any(rule["uid"] == pasted for _, rule in found_rules):
        try:
            live, _raw = await open_rule(services, caller, pasted)
        except ApiError as exc:
            if exc.status not in (403, 404):  # hidden and gone answer alike: nothing
                raise
        else:
            found_rules.append(
                (-1, found(live.uid, live.title, live.folder_uid, live.schema == "v2"))
            )
    # The opened rule first, then name matches (starts with, then contains), then rules found by
    # their folder's name.
    best = [item for _, item in sorted(found_rules, key=lambda pair: pair[0])][:MAX_SEARCH_RESULTS]
    return JSONResponse({"rules": best, "folders": found_folders})


@router.post("/migrations/{uid}")
async def create_from_card(
    uid: str, request: Request, caller: CallerDep, services: ServicesDep
) -> JSONResponse:
    """The card's create: Icecream's own migrate, as the signed-in person, into the original's
    folder, keeping the original (GR-1 to GR-6). Its ApiErrors are answered unchanged."""
    card = await parse_body(request, CardIn, CARD_MESSAGE)
    if not card.updated:
        raise ApiError(409, "changed", CHANGED)
    # Migrate sets the operator, never the card's: a saved card or a hand-made request can't
    # choose it.
    migrated = await migrate(
        services,
        caller,
        uid,
        MigrateIn(
            team=card.team,
            values=card.values,
            folder_url=None,
            delete_original=False,
            updated=card.updated,
        ),
        created_via="assistant",
    )
    return JSONResponse(migrated.model_dump(mode="json", by_alias=True))


def mount(app: FastAPI, services: Services, env: Mapping[str, str] | None = None) -> None:
    """Build the runtime and add the routes; raises ValueError for a bad assistant configuration."""
    settings = AssistantSettings.from_env(os.environ if env is None else env)
    # The SDK logs each request, the whole chat included, at DEBUG.
    logging.getLogger("openai").setLevel(logging.WARNING)
    client = build_client(settings)
    model = ChatModel(
        client,
        settings.llm_model,
        max_completion_tokens=settings.llm_max_completion_tokens,
        max_tokens_field=settings.llm_max_tokens_field,
    )
    grafana = AssistantGrafana(
        services.grafana_http,
        services.settings.grafana_url,
        token=services.settings.grafana_admin_token,
        admin=True,
        timeout=BACKTEST_TIMEOUT_S,
    )
    usage = Usage(lambda: migration_counts(services.pool), services.clock, app.state.metrics)
    runtime = AssistantRuntime(
        settings,
        asyncio.Semaphore(settings.max_concurrency),
        model,
        client,
        grafana,
        usage,
        query_access=ViewCache(services.clock),
        previews=PreviewCache(),
    )
    # Through Icecream's own log (a stdlib INFO line is dropped). The model's name only: never
    # LLM_BASE_URL (it may hold credentials) or the key.
    shared_log.info(
        "assistant.on",
        "Assistant on: model {model}, token limit {token_limit} per model call, dry run {dry_run}",
        model=settings.llm_model,
        # The default applies when LLM_MAX_COMPLETION_TOKENS is unset: say which is in force.
        token_limit=settings.llm_max_completion_tokens or "not sent",
        dry_run="on" if settings.dry_run_enabled else "off",
    )
    app.state.assistant = runtime
    app.include_router(router)
    app.include_router(rules_router)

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
