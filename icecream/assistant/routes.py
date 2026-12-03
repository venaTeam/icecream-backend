"""The assistant's routes and the one function that Icecream calls to mount them."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Depends, FastAPI

from icecream.assistant.config import AssistantSettings
from icecream.assistant.llm import ChatModel, build_client
from icecream.assistant.runtime import AssistantRuntime, RuntimeDep
from icecream.deps import Services, ServicesDep, require_session

# Not in the OpenAPI schema: turned on, the assistant adds no operation to the contract.
router = APIRouter(
    prefix="/api/assistant", dependencies=[Depends(require_session)], include_in_schema=False
)


@router.get("/status")
async def status(services: ServicesDep, runtime: RuntimeDep) -> dict[str, Any]:
    return {
        "enabled": True,
        "grafana_url": services.settings.grafana_url,
        "dry_run": runtime.settings.dry_run_enabled,
    }


def mount(app: FastAPI, services: Services, env: Mapping[str, str] | None = None) -> None:
    """Build the runtime and add the routes; raises ValueError for a bad assistant configuration."""
    settings = AssistantSettings.from_env(os.environ if env is None else env)
    # The SDK logs each request, the whole chat included, at DEBUG.
    logging.getLogger("openai").setLevel(logging.WARNING)
    client = build_client(settings)
    model = ChatModel(
        client, settings.llm_model, max_completion_tokens=settings.llm_max_completion_tokens
    )
    runtime = AssistantRuntime(settings, asyncio.Semaphore(settings.max_concurrency), model, client)
    app.state.assistant = runtime
    app.include_router(router)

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
