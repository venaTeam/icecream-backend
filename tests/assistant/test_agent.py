"""The tool loop: rounds of model calls and tool runs, with step and time limits."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest
import respx

from icecream.assistant.agent import ModelLike, TurnTimeoutError, run_turn
from icecream.assistant.config import AssistantSettings
from icecream.assistant.llm import (
    ChatModel,
    ModelError,
    ModelReply,
    ModelTimeoutError,
    ToolCall,
    build_client,
)
from icecream.assistant.tool_types import ToolOutcome
from tests.assistant.conftest import ASSISTANT_ENV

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
    options: dict[str, Any] = {
        "max_steps": 6,
        "max_tool_calls": 16,
        "deadline_s": 240.0,
        "llm_timeout_s": 120.0,
    }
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


# The OpenAI /v1 format on the wire: the real ChatModel against a fake /chat/completions.

LLM = "http://llm.test/v1/chat/completions"


def v1_answer(
    content: str | None,
    tool_calls: list[dict[str, Any]] | None = None,
    finish_reason: str = "stop",
    usage: dict[str, int] | None = None,
) -> httpx.Response:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    body: dict[str, Any] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def v1_call(call_id: str, name: str, arguments: str) -> dict[str, Any]:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


def sent(route: respx.Route) -> list[dict[str, Any]]:
    return [json.loads(c.request.content) for c in route.calls]


async def v1_turn(
    answers: list[httpx.Response], mock: respx.MockRouter, **overrides: Any
) -> tuple[Any, FakeTools, list[dict[str, Any]]]:
    route = mock.post(LLM).mock(side_effect=answers)
    model = ChatModel(
        build_client(AssistantSettings.from_env(ASSISTANT_ENV)),
        "test-model",
        max_completion_tokens=0,
    )
    tools = FakeTools()
    result = await turn(model, tools, Clock(), **overrides)
    return result, tools, sent(route)


async def test_v1_round_trip_with_two_calls_in_one_turn(mock: respx.MockRouter) -> None:
    calls_ = [
        v1_call("call_a", "check_rule", '{"rule_url":"o1"}'),
        v1_call("call_b", "get_rule_definition", "{}"),
    ]
    result, tools, bodies = await v1_turn(
        [
            # content null beside tool_calls, and no usage at all.
            v1_answer(None, calls_, "tool_calls"),
            v1_answer(
                "Done", usage={"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11}
            ),
        ],
        mock,
    )
    assert result.reply == "Done"
    assert tools.ran == [("check_rule", '{"rule_url":"o1"}'), ("get_rule_definition", "{}")]
    assert result.usage == {"prompt_tokens": 9, "completion_tokens": 2}
    first, second = bodies
    assert first == {
        "model": "test-model",
        "messages": [{"role": "system", "content": "SYSTEM"}, *HISTORY],
        "tools": DEFINITIONS,
        "tool_choice": "auto",
    }
    assert set(second) == {"model", "messages", "tools", "tool_choice"}
    assert second["messages"][2:] == [
        {"role": "assistant", "content": None, "tool_calls": calls_},
        {"role": "tool", "tool_call_id": "call_a", "content": '{"result": "check_rule"}'},
        {
            "role": "tool",
            "tool_call_id": "call_b",
            "content": '{"result": "get_rule_definition"}',
        },
    ]


async def test_v1_forced_final_answer_sends_the_history_without_tools(
    mock: respx.MockRouter,
) -> None:
    result, _, bodies = await v1_turn(
        [
            v1_answer(None, [v1_call("call_a", "check_rule", "{}")], "tool_calls"),
            v1_answer("Final"),
        ],
        mock,
        max_steps=1,
    )
    assert result.reply == "Final"
    assert set(bodies[1]) == {"model", "messages"}
    assert [m["role"] for m in bodies[1]["messages"]] == [
        "system",
        "user",
        "assistant",
        "tool",
    ]


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param('{"rule_url": "o', id="cut short at the token limit"),
        pytest.param("not json", id="not json"),
        pytest.param("[1, 2]", id="not an object"),
    ],
)
async def test_v1_bad_arguments_reach_the_tool_raw_and_go_back_as_an_object(
    mock: respx.MockRouter, arguments: str
) -> None:
    # vLLM, Ollama and Anthropic parse the arguments in the history and answer 400 to these.
    result, tools, bodies = await v1_turn(
        [
            v1_answer(None, [v1_call("call_a", "check_rule", arguments)], "length"),
            v1_answer("Sorry."),
        ],
        mock,
    )
    assert result.reply == "Sorry."
    assert tools.ran == [("check_rule", arguments)]
    echoed = bodies[1]["messages"][2]["tool_calls"][0]["function"]
    assert echoed == {"name": "check_rule", "arguments": "{}"}


async def test_v1_replaced_call_ids_pair_each_tool_message_with_its_call(
    mock: respx.MockRouter,
) -> None:
    calls_ = [v1_call("", "check_rule", "{}"), v1_call("", "get_rule_definition", "{}")]
    _, _, bodies = await v1_turn([v1_answer(None, calls_, "tool_calls"), v1_answer("ok")], mock)
    assistant, *tool_messages = bodies[1]["messages"][2:]
    ids = [c["id"] for c in assistant["tool_calls"]]
    assert ids == ["icecream_call_0", "icecream_call_1"]
    assert [m["tool_call_id"] for m in tool_messages] == ids


async def test_tool_calls_stop_at_the_cap_across_rounds() -> None:
    """I3: past max_tool_calls a call is answered TOOL_LIMIT and never runs."""
    model = ScriptedModel([calls(*["check_rule"] * 3), calls(*["check_rule"] * 3), text("Done")])
    tools = FakeTools()
    result = await turn(model, tools, Clock(), max_tool_calls=4)
    assert len(tools.ran) == 4
    assert [s.ok for s in result.steps] == [True] * 4 + [False] * 2
    refused = json.loads(model.calls[2]["messages"][-1]["content"])
    assert refused["code"] == "TOOL_LIMIT"


async def test_after_the_cap_the_model_answers_without_tools() -> None:
    """N4: once the cap is reached the turn offers no more tools, so it ends in one more call."""
    model = ScriptedModel([calls(*["check_rule"] * 5), text("Done")])
    tools = FakeTools()
    result = await turn(model, tools, Clock(), max_tool_calls=2, max_steps=6)
    assert result.reply == "Done"
    assert len(tools.ran) == 2 and len(result.steps) == 5
    assert [call["tools"] for call in model.calls][1] is None
    assert len(model.calls) == 2
