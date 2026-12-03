"""Smoke check: one tool-call round trip against any OpenAI-compatible /v1 endpoint.

It goes through the assistant's own client and tool loop, with one dummy tool, and reads the same
settings the backend reads (LLM_BASE_URL, LLM_MODEL, LLM_API_KEY, LLM_MAX_COMPLETION_TOKENS,
LLM_MAX_TOKENS_FIELD, LLM_TIMEOUT_MS). It prints PASS or FAIL per step and exits non-zero on any
FAIL. The key is never printed.

    LLM_BASE_URL=... LLM_MODEL=... LLM_API_KEY=... \\
        poetry run python evals/assistant/check_openai_endpoint.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import openai

from icecream.assistant.agent import run_turn
from icecream.assistant.config import AssistantSettings
from icecream.assistant.llm import ChatModel, ModelReply, build_client
from icecream.assistant.tool_types import ToolOutcome

# A value the model cannot guess: it is in the final answer only if the tool result got back.
STATUS = "frozen-mango-7"
TOOL = {
    "type": "function",
    "function": {
        "name": "get_ticket_status",
        "description": "Look up a ticket's status. The only source of ticket statuses.",
        "parameters": {
            "type": "object",
            "properties": {"ticket": {"type": "string", "description": "The ticket id"}},
            "required": ["ticket"],
            "additionalProperties": False,
        },
    },
}
SYSTEM = "You answer questions about tickets. Ticket statuses come only from get_ticket_status."
QUESTION = (
    "What is the status of ticket T-42? You must call get_ticket_status to find out; "
    "do not guess. Then answer in one short sentence that quotes the status exactly."
)


class Recorder:
    """The assistant's model, keeping every reply so each step can be checked."""

    def __init__(self, model: ChatModel) -> None:
        self.model = model
        self.replies: list[ModelReply] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        timeout_s: float,
    ) -> ModelReply:
        reply = await self.model.complete(messages, tools=tools, timeout_s=timeout_s)
        self.replies.append(reply)
        return reply


class Tools:
    def __init__(self) -> None:
        self.definitions = [TOOL]

    async def run(self, name: str, arguments: str) -> ToolOutcome:
        return ToolOutcome({"ticket": "T-42", "status": STATUS}, True, "Ticket status")


def report(step: str, ok: bool, detail: str = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'}  {step}" + (f": {detail}" if detail else ""))
    return ok


def why(exc: Exception, key: str) -> str:
    """The error, with the server's own message when it gave one (the backend hides it)."""
    text = str(exc)
    cause = exc.__context__
    if isinstance(cause, openai.APIStatusError):
        text += f" {cause.body}"
    return text.replace(key, "***") if key else text


def called_the_tool(reply: ModelReply) -> tuple[bool, str]:
    calls = [c for c in reply.tool_calls if c.name == "get_ticket_status"]
    if not calls:
        return False, f"no call to get_ticket_status (text: {(reply.content or '')[:120]!r})"
    try:
        arguments = json.loads(calls[0].arguments)
    except ValueError:
        return False, f"arguments are not JSON: {calls[0].arguments[:120]!r}"
    if not isinstance(arguments, dict) or "T-42" not in str(arguments.get("ticket")):
        return False, f"unexpected arguments: {calls[0].arguments[:120]!r}"
    return True, f"id {calls[0].id!r}, arguments {calls[0].arguments}"


async def round_trip(settings: AssistantSettings, *, max_steps: int) -> tuple[Recorder, Any]:
    client = build_client(settings)
    model = Recorder(
        ChatModel(
            client,
            settings.llm_model,
            max_completion_tokens=settings.llm_max_completion_tokens,
            max_tokens_field=settings.llm_max_tokens_field,
        )
    )
    try:
        result: Any = await run_turn(
            [{"role": "user", "content": QUESTION}],
            system_prompt=SYSTEM,
            model=model,
            tools=Tools(),
            max_steps=max_steps,
            max_tool_calls=settings.max_tool_calls,
            deadline_s=settings.turn_deadline_ms / 1000,
            llm_timeout_s=settings.llm_timeout_ms / 1000,
            clock=time.monotonic,
        )
    except Exception as exc:
        result = exc
    finally:
        await client.close()
    return model, result


def check_answer(step: str, model: Recorder, result: Any, key: str) -> bool:
    if isinstance(result, Exception):
        return report(step, False, why(result, key))
    final = model.replies[-1]
    ok = STATUS in result.reply and not final.tool_calls
    return report(step, ok, repr(result.reply[:200]))


async def main() -> int:
    try:
        settings = AssistantSettings.from_env(os.environ)
    except ValueError as exc:
        print(f"FAIL  settings: {exc}")
        return 1
    key = settings.llm_api_key.get_secret_value() if settings.llm_api_key else ""
    limit = settings.llm_max_completion_tokens
    print(f"endpoint  {settings.llm_base_url}  model {settings.llm_model}")
    print(
        f"key {'set' if key else 'not set'}; token limit "
        + (f"{limit} in {settings.llm_max_tokens_field}" if limit else "not sent")
    )

    results: list[bool] = []
    # Tools offered on every call, as in a normal answer.
    model, result = await round_trip(settings, max_steps=2)
    first = model.replies[0] if model.replies else None
    if first is None:
        results.append(report("1. the model calls the tool", False, why(result, key)))
    else:
        results.append(report("1. the model calls the tool", *called_the_tool(first)))
    second_sent = len(model.replies) >= 2
    if first is not None and first.tool_calls:
        detail = "" if second_sent else why(result, key)
        results.append(report("2. the tool result is sent back and accepted", second_sent, detail))
    else:
        results.append(report("2. the tool result is sent back and accepted", False, "no call"))
    results.append(check_answer("3. the final answer uses the tool result", model, result, key))

    # The step-limit path: the last call carries the tool history but offers no tools.
    model, result = await round_trip(settings, max_steps=1)
    results.append(check_answer("4. a final answer without tools offered", model, result, key))

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
