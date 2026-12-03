"""One chat turn: let the model call tools in rounds, then return its answer.

Limits: at most `max_steps` tool rounds, `max_tool_calls` tool runs over the whole turn (the
rest of a reply's calls are answered TOOL_LIMIT without running, and the model then answers
without tools), and the whole turn inside
`deadline_s`. When
either runs out, the model is asked once more without tools so it has to answer, as long
as FINAL_ANSWER_MIN_S remain; otherwise the turn times out.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from icecream.assistant.llm import ModelError, ModelReply, ModelTimeoutError
from icecream.assistant.tool_types import TOOL_LABELS, ToolOutcome

FINAL_ANSWER_MIN_S = 20.0
EMPTY_ANSWER = "The model returned an empty answer."
# "I'll start by gathering everything." written next to a tool call is narration, not
# part of the answer: short single lines that announce an action are dropped.
NARRATION = re.compile(
    r"^(I'll|I will|I'm going to|I am going to|Let me|Let's|Now (?:I|let)|First,? I|Next,? I)\b",
    re.IGNORECASE,
)
NARRATION_MAX_CHARS = 240
UNKNOWN_TOOL = "unknown"
TOOL_TIMEOUT = {"error": "The lookup took too long.", "code": "TIMEOUT"}
TOOL_LIMIT = {
    "error": "Tool call limit for this answer reached: answer with what you have, and ask the "
    "user to continue in the next message.",
    "code": "TOOL_LIMIT",
}


class ModelLike(Protocol):
    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        timeout_s: float,
    ) -> ModelReply: ...


class ToolRunner(Protocol):
    definitions: list[dict[str, Any]]

    async def run(self, name: str, arguments: str) -> ToolOutcome: ...


@dataclass(frozen=True)
class Step:
    tool: str
    label: str
    ok: bool


@dataclass
class TurnResult:
    reply: str
    steps: list[Step] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)


class TurnTimeoutError(Exception):
    """The turn ran out of time before the model could answer."""


async def run_turn(
    history: list[dict[str, str]],
    *,
    system_prompt: str,
    model: ModelLike,
    tools: ToolRunner,
    max_steps: int,
    max_tool_calls: int,
    deadline_s: float,
    llm_timeout_s: float,
    clock: Callable[[], float],
) -> TurnResult:
    start = clock()
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}, *history]
    result = TurnResult(reply="")
    # Text the model writes next to its tool calls is part of the answer (Claude often
    # writes the review, then calls suggest_changes in the same message).
    said: list[str] = []
    # Names the model invents are recorded as "unknown", so they never reach logs or the UI.
    known = {d.get("function", {}).get("name") for d in tools.definitions}

    def remaining() -> float:
        return deadline_s - (clock() - start)

    async def call(with_tools: bool) -> ModelReply:
        timeout_s = min(llm_timeout_s, remaining())
        capped = timeout_s < llm_timeout_s
        try:
            # The SDK's timeouts apply to each phase (connect, write, every read), not to the
            # call as a whole: the turn enforces the real cap itself.
            reply = await asyncio.wait_for(
                model.complete(
                    messages, tools=tools.definitions if with_tools else None, timeout_s=timeout_s
                ),
                timeout=timeout_s,
            )
        except ModelTimeoutError as exc:
            if capped:
                raise TurnTimeoutError from exc
            raise
        except TimeoutError:
            if capped:
                raise TurnTimeoutError from None
            raise ModelTimeoutError(f"The model did not answer within {timeout_s:.0f}s") from None
        for key, value in reply.usage.items():
            result.usage[key] = result.usage.get(key, 0) + value
        return reply

    for _ in range(max_steps):
        # Keep enough time for a final answer.
        if remaining() <= FINAL_ANSWER_MIN_S:
            break
        reply = await call(with_tools=True)
        if not reply.tool_calls:
            result.reply = _answer(said, reply)
            return result
        if reply.content and reply.content.strip() and not _is_narration(reply.content.strip()):
            said.append(reply.content.strip())
        messages.append(
            {
                "role": "assistant",
                "content": reply.content,
                "tool_calls": [
                    {
                        "id": tool_call.id,
                        "type": "function",
                        "function": {
                            "name": tool_call.name,
                            "arguments": _echoed_arguments(tool_call.arguments),
                        },
                    }
                    for tool_call in reply.tool_calls
                ],
            }
        )
        for tool_call in reply.tool_calls:
            if len(result.steps) < max_tool_calls:
                outcome = await _run_tool(tools, tool_call.name, tool_call.arguments, remaining())
            else:
                label = TOOL_LABELS.get(tool_call.name, "Unknown tool")
                outcome = ToolOutcome(dict(TOOL_LIMIT), False, label)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": json.dumps(outcome.content, ensure_ascii=False),
                }
            )
            name = tool_call.name if tool_call.name in known else UNKNOWN_TOOL
            result.steps.append(Step(name, outcome.label, outcome.ok))
        if len(result.steps) >= max_tool_calls:
            break  # no more tools this turn: the model answers with what it has

    if remaining() < FINAL_ANSWER_MIN_S:
        raise TurnTimeoutError
    result.reply = _answer(said, await call(with_tools=False))
    return result


async def _run_tool(tools: ToolRunner, name: str, arguments: str, remaining: float) -> ToolOutcome:
    """Run one tool within the turn's time, keeping FINAL_ANSWER_MIN_S for the answer."""
    budget = remaining - FINAL_ANSWER_MIN_S
    label = TOOL_LABELS.get(name, "Unknown tool")
    if budget <= 0:
        return ToolOutcome(dict(TOOL_TIMEOUT), False, label)
    try:
        return await asyncio.wait_for(tools.run(name, arguments), timeout=budget)
    except TimeoutError:
        return ToolOutcome(dict(TOOL_TIMEOUT), False, label)


def _echoed_arguments(arguments: str) -> str:
    """The arguments sent back in the history: servers parse them (vLLM, Ollama, Anthropic) and
    reject text that is not a JSON object. The tool itself still gets the raw text."""
    try:
        parsed = json.loads(arguments)
    except ValueError:
        return "{}"
    return arguments if isinstance(parsed, dict) else "{}"


def _is_narration(text: str) -> bool:
    return len(text) <= NARRATION_MAX_CHARS and "\n" not in text and bool(NARRATION.match(text))


def _answer(said: list[str], reply: ModelReply) -> str:
    final = (reply.content or "").strip()
    # A model often repeats beside-the-tool text in its final answer; show it once.
    parts = [part for part in said if part not in final] + [final]
    text = "\n\n".join(part for part in parts if part)
    if not text:
        raise ModelError(EMPTY_ANSWER)
    return text
