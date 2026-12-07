"""The assistant's model: any OpenAI-compatible `/chat/completions` endpoint with tool calling,
through the official `openai` SDK.

The on-prem model and Anthropic's compatibility endpoint both speak this format, so the
assistant is pointed at either through LLM_BASE_URL.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, replace
from typing import Any, cast

import openai
from openai import AsyncOpenAI, omit

from icecream.assistant.config import AssistantSettings

log = logging.getLogger(__name__)

UNREADABLE = "The model's answer could not be read"
USAGE_KEYS = ("prompt_tokens", "completion_tokens")


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    # The raw JSON text the model produced; parsed by the tool runner.
    arguments: str


@dataclass(frozen=True)
class ModelReply:
    content: str | None
    tool_calls: list[ToolCall]
    usage: dict[str, int]
    # Stopped at the token limit (finish_reason "length").
    cut: bool = False


class ModelError(Exception):
    """The model could not give a usable answer."""


class ModelTimeoutError(ModelError):
    """The model did not answer within the call's timeout."""


def build_client(settings: AssistantSettings) -> AsyncOpenAI:
    # No retries: the turn owns its deadline, and a hidden retry would run past it.
    return AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key.get_secret_value() if settings.llm_api_key else "not-used",
        max_retries=0,
        timeout=settings.llm_timeout_ms / 1000,
    )


class ChatModel:
    def __init__(
        self,
        client: AsyncOpenAI,
        model: str,
        *,
        max_completion_tokens: int,
        max_tokens_field: str = "max_tokens",
    ) -> None:
        self._client = client
        self._model = model
        self._max_completion_tokens = max_completion_tokens
        self._max_tokens_field = max_tokens_field

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        timeout_s: float,
    ) -> ModelReply:
        limit = self._max_completion_tokens if self._max_completion_tokens > 0 else None
        reply = await self._complete(messages, tools, timeout_s, limit)
        # A reasoning model can spend the whole limit on hidden reasoning and say nothing:
        # ask once more with twice the room. The caller's timeout covers both calls.
        if limit and reply.cut and not reply.tool_calls and not (reply.content or "").strip():
            log.warning("[assistant] empty answer at the token limit: retrying with %d", limit * 2)
            again = await self._complete(messages, tools, timeout_s, limit * 2)
            keys = {*reply.usage, *again.usage}
            usage = {k: reply.usage.get(k, 0) + again.usage.get(k, 0) for k in keys}
            reply = replace(again, usage=usage)
        return reply

    async def _complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        timeout_s: float,
        limit: int | None,
    ) -> ModelReply:
        field = self._max_tokens_field
        # Raised `from None` throughout: the SDK's own text can carry the model's error body.
        try:
            completion = await self._client.chat.completions.create(
                model=self._model,
                # Plain dicts, not the SDK's param types.
                messages=cast(Any, messages),
                tools=cast(Any, tools) if tools is not None else omit,
                tool_choice="auto" if tools is not None else omit,
                # One of the two, never both (LLM_MAX_TOKENS_FIELD).
                max_tokens=limit if limit and field == "max_tokens" else omit,
                max_completion_tokens=limit if limit and field == "max_completion_tokens" else omit,
                timeout=timeout_s,
            )
        except openai.APITimeoutError:
            raise ModelTimeoutError(f"The model did not answer within {timeout_s:.0f}s") from None
        except openai.APIStatusError as exc:
            raise ModelError(f"The model answered HTTP {exc.status_code}") from None
        except openai.OpenAIError:
            raise ModelError("Could not reach the model") from None
        # Only the SDK's JSON decode error of a 200 that isn't JSON: a bug in building the
        # request (a TypeError, say) must not pass for an unreadable answer.
        except ValueError as exc:
            log.warning("[assistant] model answer unreadable: %s", type(exc).__name__)
            raise ModelError(UNREADABLE) from None
        # A 200 that isn't an answer: the SDK builds what it can from the body, or hands back text.
        try:
            return _parse(completion)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            log.warning("[assistant] model answer unreadable: %s", type(exc).__name__)
            raise ModelError(UNREADABLE) from None


def _arguments(value: Any) -> str:
    """Arguments as JSON text; some servers send an object instead of a string."""
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False)
    return str(value or "{}")


def _parse(completion: Any) -> ModelReply:
    choice = completion.choices[0]
    message = choice.message
    cut = getattr(choice, "finish_reason", None) == "length"
    if cut:
        log.warning("[assistant] model answer cut at its token limit")
    calls: list[ToolCall] = []
    for index, call in enumerate(message.tool_calls or []):
        call_id = getattr(call, "id", None)
        # Some servers send no id, or the same one twice; each tool message must name its call.
        if not call_id or any(c.id == str(call_id) for c in calls):
            call_id = f"icecream_call_{index}"
        calls.append(
            ToolCall(
                id=str(call_id),
                name=str(call.function.name),
                arguments=_arguments(call.function.arguments),
            )
        )
    content = message.content
    raw_usage = completion.usage
    usage = {
        key: value for key in USAGE_KEYS if isinstance(value := getattr(raw_usage, key, None), int)
    }
    return ModelReply(content if isinstance(content, str) else None, calls, usage, cut)
