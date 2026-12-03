"""What the assistant holds for the life of the app: its settings, its limits, later its clients."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from icecream.assistant.config import AssistantSettings


@dataclass
class AssistantRuntime:
    settings: AssistantSettings
    # One slot per turn in flight (ASSISTANT_MAX_CONCURRENCY).
    semaphore: asyncio.Semaphore

    async def close(self) -> None:
        """Release what the runtime holds, after Icecream's own shutdown; nothing yet."""


def get_runtime(request: Request) -> AssistantRuntime:
    runtime: AssistantRuntime = request.app.state.assistant
    return runtime


RuntimeDep = Annotated[AssistantRuntime, Depends(get_runtime)]
