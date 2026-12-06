"""What the assistant holds for the life of the app: its settings, its limits, its model client."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Request
from openai import AsyncOpenAI

from icecream.assistant.config import AssistantSettings
from icecream.assistant.evidence.cache import EvidenceCache
from icecream.assistant.grafana import AssistantGrafana
from icecream.assistant.llm import ChatModel
from icecream.assistant.usage import Usage
from icecream.grafana.access import ViewCache

# Context searches per person per window: the panel debounces typing to one search per pause
# (250 ms), so 20 in 10 s is far above a person and stops only a script.
SEARCH_LIMIT = 20
SEARCH_WINDOW_S = 10.0


@dataclass
class AssistantRuntime:
    settings: AssistantSettings
    # One slot per turn in flight (ASSISTANT_MAX_CONCURRENCY).
    semaphore: asyncio.Semaphore
    model: ChatModel
    # The model's HTTP client, closed with the app (kept apart so a swapped `model` still closes it).
    client: AsyncOpenAI
    # Icecream's service account, with the backtest's longer timeout; on Icecream's HTTP client.
    grafana: AssistantGrafana
    # Usage metrics for /api/assistant/metrics.
    usage: Usage
    # Whether each login may query each data source, 30 s per (login, data source UID).
    query_access: ViewCache | None = None
    # Each rule's evidence by its `updated`: Grafana evaluates a rule's query once per version.
    evidence_cache: EvidenceCache | None = None
    # shortcut: in-process limits, one replica only; upgrade when Icecream runs more than one
    # replica. The logins with a turn in flight (one each), and each login's recent searches.
    in_flight: set[str] = field(default_factory=set)
    searches: dict[str, list[float]] = field(default_factory=dict)

    def may_search(self, login: str, now: float) -> bool:
        """Count one context search for `login`; False when it is over SEARCH_LIMIT."""
        recent = [t for t in self.searches.get(login, []) if now - t < SEARCH_WINDOW_S]
        allowed = len(recent) < SEARCH_LIMIT
        self.searches[login] = [*recent, now] if allowed else recent
        return allowed

    async def close(self) -> None:
        """Release what the runtime holds, after Icecream's own shutdown."""
        await self.client.close()


def get_runtime(request: Request) -> AssistantRuntime:
    runtime: AssistantRuntime = request.app.state.assistant
    return runtime


RuntimeDep = Annotated[AssistantRuntime, Depends(get_runtime)]
