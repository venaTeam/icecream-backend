"""The tool loop: rounds of model calls and tool runs, with step and time limits."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from icecream.assistant.agent import ModelLike, TurnTimeoutError, run_turn
from icecream.assistant.llm import ModelError, ModelReply, ModelTimeoutError, ToolCall
from icecream.assistant.tool_types import ToolOutcome

pytestmark = pytest.mark.anyio

HISTORY = [{"role": "user", "content": "Is this rule good? o1"}]
DEFINITIONS = [{"type": "function", "function": {"name": "check_rule"}}]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class ScriptedModel:
    """Answers from a script; an exception in the script is raised instead."""

    def __init__(self, script: list[ModelReply | Exception], repeat_last: bool = False):
        self.script = script
        self.repeat_last = repeat_last
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        timeout_s: float,
    ) -> ModelReply:
        self.calls.append({"messages": list(messages), "tools": tools, "timeout_s": timeout_s})
        if len(self.script) > 1 or not self.repeat_last:
            item = self.script.pop(0)
        else:
            item = self.script[0]
        if isinstance(item, Exception):
            raise item
        return item


class FakeTools:
    def __init__(self, clock: Clock | None = None, advance: float = 0.0, ok: bool = True):
        self.definitions = DEFINITIONS
        self.clock = clock
        self.advance = advance
        self.ok = ok
        self.ran: list[tuple[str, str]] = []

    async def run(self, name: str, arguments: str) -> ToolOutcome:
        self.ran.append((name, arguments))
        if self.clock is not None:
            self.clock.now += self.advance
        content = {"result": name} if self.ok else {"error": "nope", "code": "FORBIDDEN"}
        return ToolOutcome(content, self.ok, f"label:{name}")


def text(content: str) -> ModelReply:
    return ModelReply(content, [], {"prompt_tokens": 10, "completion_tokens": 5})


def calls(*names: str) -> ModelReply:
    return ModelReply(
        None,
        [ToolCall(f"c{i}-{name}", name, '{"rule_url":"o1"}') for i, name in enumerate(names)],
        {"prompt_tokens": 10, "completion_tokens": 5},
    )


async def turn(model: ModelLike, tools: FakeTools, clock: Clock, **overrides: Any) -> Any:
    options: dict[str, Any] = {"max_steps": 6, "deadline_s": 240.0, "llm_timeout_s": 120.0}
    options.update(overrides)
    return await run_turn(
        HISTORY, system_prompt="SYSTEM", model=model, tools=tools, clock=clock, **options
    )


async def test_answers_without_tools() -> None:
    model = ScriptedModel([text("Hello")])
    result = await turn(model, FakeTools(), Clock())
    assert result.reply == "Hello"
    assert result.steps == []
    first = model.calls[0]["messages"]
    assert first[0] == {"role": "system", "content": "SYSTEM"}
    assert first[1:] == HISTORY
    assert result.usage == {"prompt_tokens": 10, "completion_tokens": 5}


async def test_chained_tools_then_answer() -> None:
    model = ScriptedModel([calls("check_rule"), calls("get_rule_definition"), text("Done")])
    tools = FakeTools()
    result = await turn(model, tools, Clock())
    assert result.reply == "Done"
    assert [step.label for step in result.steps] == [
        "label:check_rule",
        "label:get_rule_definition",
    ]
    third = model.calls[2]["messages"]
    tool_messages = [m for m in third if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_messages] == ["c0-check_rule", "c0-get_rule_definition"]
    assistant = [m for m in third if m["role"] == "assistant"]
    assert assistant[0]["tool_calls"][0]["function"] == {
        "name": "check_rule",
        "arguments": '{"rule_url":"o1"}',
    }
    assert result.usage == {"prompt_tokens": 30, "completion_tokens": 15}


async def test_step_limit_forces_final_answer() -> None:
    model = ScriptedModel([calls("check_rule"), calls("check_rule"), text("Final")])
    result = await turn(model, FakeTools(), Clock(), max_steps=2)
    assert result.reply == "Final"
    assert len(model.calls) == 3
    assert model.calls[2]["tools"] is None


async def test_deadline_forces_final_answer_or_timeout() -> None:
    clock = Clock()
    model = ScriptedModel([calls("check_rule")], repeat_last=True)
    with pytest.raises(TurnTimeoutError):
        await turn(model, FakeTools(clock, advance=230), clock, deadline_s=240.0)

    clock = Clock()
    model = ScriptedModel([calls("check_rule"), text("In time")])
    result = await turn(model, FakeTools(clock, advance=240), clock, deadline_s=260.0)
    assert result.reply == "In time"
    assert model.calls[-1]["tools"] is None
    assert model.calls[-1]["timeout_s"] == 20.0


async def test_tool_error_is_fed_back() -> None:
    model = ScriptedModel([calls("check_rule"), text("You have no access to that folder.")])
    result = await turn(model, FakeTools(ok=False), Clock())
    assert result.steps[0].ok is False
    tool_message = next(m for m in model.calls[1]["messages"] if m["role"] == "tool")
    assert '"FORBIDDEN"' in tool_message["content"]


async def test_empty_answer_is_a_model_error() -> None:
    with pytest.raises(ModelError):
        await turn(ScriptedModel([ModelReply("  ", [], {})]), FakeTools(), Clock())


async def test_capped_timeout_is_turn_timeout() -> None:
    model = ScriptedModel([ModelTimeoutError("slow")])
    with pytest.raises(TurnTimeoutError):
        await turn(model, FakeTools(), Clock(), deadline_s=50.0, llm_timeout_s=120.0)
    assert model.calls[0]["timeout_s"] == 50.0

    model = ScriptedModel([ModelTimeoutError("slow")])
    with pytest.raises(ModelTimeoutError):
        await turn(model, FakeTools(), Clock(), deadline_s=240.0, llm_timeout_s=120.0)


class HangingModel:
    """Never answers, and ignores the timeout it is given, as a server that trickles bytes does."""

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        timeout_s: float,
    ) -> ModelReply:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


async def test_a_model_that_ignores_its_timeout_is_cut_off_by_the_turn() -> None:
    with pytest.raises(ModelTimeoutError, match="did not answer within"):
        await turn(HangingModel(), FakeTools(), Clock(), deadline_s=240.0, llm_timeout_s=0.05)


async def test_a_hanging_call_that_runs_out_the_deadline_is_a_turn_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("icecream.assistant.agent.FINAL_ANSWER_MIN_S", 0.0)
    with pytest.raises(TurnTimeoutError):
        await turn(HangingModel(), FakeTools(), Clock(), deadline_s=0.05, llm_timeout_s=120.0)


async def test_text_written_alongside_tool_calls_is_kept() -> None:
    review = ModelReply(
        "**Standard check**: 6 fields missing.",
        [ToolCall("c1", "suggest_changes", '{"items": []}')],
        {},
    )
    model = ScriptedModel([review, text("I've added cards to copy.")])
    result = await turn(model, FakeTools(), Clock())
    assert result.reply == "**Standard check**: 6 fields missing.\n\nI've added cards to copy."


async def test_text_before_a_forced_final_answer_is_kept() -> None:
    model = ScriptedModel(
        [ModelReply("Looking at it.", [ToolCall("c1", "check_rule", "{}")], {}), text("Final")]
    )
    result = await turn(model, FakeTools(), Clock(), max_steps=1)
    assert result.reply == "Looking at it.\n\nFinal"


async def test_text_the_final_answer_repeats_is_shown_once() -> None:
    model = ScriptedModel(
        [ModelReply("X", [ToolCall("c1", "check_rule", "{}")], {}), text("X\n\nmore")]
    )
    result = await turn(model, FakeTools(), Clock())
    assert result.reply == "X\n\nmore"


async def test_invented_tool_names_are_recorded_as_unknown() -> None:
    model = ScriptedModel([calls("drop_database"), text("Sorry.")])
    result = await turn(model, FakeTools(), Clock())
    assert result.steps[0].tool == "unknown"


class SlowTools(FakeTools):
    async def run(self, name: str, arguments: str) -> ToolOutcome:
        await asyncio.sleep(5)
        return await super().run(name, arguments)


async def test_slow_tool_is_cut_at_the_deadline() -> None:
    model = ScriptedModel([calls("check_rule"), text("It took too long.")])
    started = time.monotonic()
    result = await turn(model, SlowTools(), Clock(), deadline_s=20.3)
    assert time.monotonic() - started < 2
    assert result.steps[0].ok is False
    tool_message = next(m for m in model.calls[1]["messages"] if m["role"] == "tool")
    assert '"TIMEOUT"' in tool_message["content"]


async def test_short_narration_next_to_tool_calls_is_dropped() -> None:
    narration = ModelReply(
        "I'll start by gathering everything in parallel.",
        [ToolCall("c1", "check_rule", "{}")],
        {},
    )
    model = ScriptedModel([narration, text("**Standard check**: compliant.")])
    result = await turn(model, FakeTools(), Clock())
    assert result.reply == "**Standard check**: compliant."
