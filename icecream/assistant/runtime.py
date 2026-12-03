"""What the assistant holds for the life of the app: its settings, its limits, its model client."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from openai import AsyncOpenAI

from icecream.assistant.config import AssistantSettings
from icecream.assistant.llm import ChatModel


@dataclass
class AssistantRuntime:
    settings: AssistantSettings
    # One slot per turn in flight (ASSISTANT_MAX_CONCURRENCY).
    semaphore: asyncio.Semaphore
    model: ChatModel
    # The model's HTTP client, closed with the app (kept apart so a swapped `model` still closes it).
    client: AsyncOpenAI

    async def close(self) -> None:
        """Release what the runtime holds, after Icecream's own shutdown."""
        await self.client.close()


def get_runtime(request: Request) -> AssistantRuntime:
    runtime: AssistantRuntime = request.app.state.assistant
    return runtime


RuntimeDep = Annotated[AssistantRuntime, Depends(get_runtime)]
