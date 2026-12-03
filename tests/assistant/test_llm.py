"""The assistant's model client: the official `openai` SDK against an OpenAI-compatible endpoint."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.assistant.config import AssistantSettings
from icecream.assistant.llm import (
    ChatModel,
    ModelError,
    ModelReply,
    ModelTimeoutError,
    ToolCall,
    build_client,
)
from icecream.assistant.runtime import AssistantRuntime
from icecream.config import Settings
from tests.assistant.conftest import ASSISTANT_ENV
from tests.conftest import memory_app

LLM = "http://llm.test/v1/chat/completions"
TOOLS = [{"type": "function", "function": {"name": "check_rule", "parameters": {}}}]
MSGS = [{"role": "user", "content": "hi"}]


def answer(
    content: str | None = "ok",
    usage: dict[str, Any] | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    body: dict[str, Any] = {"choices": [{"index": 0, "message": message}]}
    if usage is not None:
        body["usage"] = usage
    return body


def call(arguments: Any, name: str = "check_rule") -> dict[str, Any]:
    return {"id": "c1", "type": "function", "function": {"name": name, "arguments": arguments}}


ANSWER = answer()


def model(max_completion_tokens: int = 0, env: dict[str, str] = ASSISTANT_ENV) -> ChatModel:
    client = build_client(AssistantSettings.from_env(env))
    return ChatModel(client, "test-model", max_completion_tokens=max_completion_tokens)


def complete(
    m: ChatModel, tools: list[dict[str, Any]] | None = None, timeout_s: float = 5
) -> ModelReply:
    return asyncio.run(m.complete(MSGS, tools=tools, timeout_s=timeout_s))


def request_body(route: respx.Route) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(route.calls.last.request.content)
    return body


def test_tool_calls_and_text_are_parsed(mock: respx.MockRouter) -> None:
    usage = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    mock.post(LLM).respond(json=answer("hi", usage, [call('{"rule_url":"u"}')]))
    assert complete(model(), TOOLS) == ModelReply(
        "hi",
        [ToolCall("c1", "check_rule", '{"rule_url":"u"}')],
        {"prompt_tokens": 3, "completion_tokens": 2},
    )


def test_a_plain_answer_has_no_calls_and_no_usage(mock: respx.MockRouter) -> None:
    mock.post(LLM).respond(json=answer("hello"))
    assert complete(model()) == ModelReply("hello", [], {})


def test_only_the_two_usage_counts_are_kept(mock: respx.MockRouter) -> None:
    usage = {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8, "cost": 0.5}
    mock.post(LLM).respond(json=answer("ok", usage))
    assert complete(model()).usage == {"prompt_tokens": 7, "completion_tokens": 1}


def test_an_object_for_arguments_becomes_json_text(mock: respx.MockRouter) -> None:
    mock.post(LLM).respond(json=answer(None, None, [call({"rule_url": "u"})]))
    reply = complete(model(), TOOLS)
    assert reply.content is None
    assert json.loads(reply.tool_calls[0].arguments) == {"rule_url": "u"}


def test_a_call_with_no_arguments_gets_an_empty_object(mock: respx.MockRouter) -> None:
    mock.post(LLM).respond(json=answer(None, None, [call(None)]))
    assert complete(model(), TOOLS).tool_calls[0].arguments == "{}"


def test_the_request_carries_the_key_tools_and_limit(mock: respx.MockRouter) -> None:
    route = mock.post(LLM).respond(json=ANSWER)
    complete(model(max_completion_tokens=512), TOOLS)
    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer sk-LLMKEY-canary"
    body = request_body(route)
    assert body["tools"] == TOOLS and body["tool_choice"] == "auto"
    assert body["max_completion_tokens"] == 512 and body["model"] == "test-model"
    assert body["messages"] == MSGS


def test_no_tools_and_no_limit_are_left_out(mock: respx.MockRouter) -> None:
    route = mock.post(LLM).respond(json=ANSWER)
    complete(model(max_completion_tokens=0), None)
    body = request_body(route)
    assert "tools" not in body and "tool_choice" not in body
    assert "max_completion_tokens" not in body


def test_no_key_still_sends_a_placeholder(mock: respx.MockRouter) -> None:
    route = mock.post(LLM).respond(json=ANSWER)
    complete(model(env={k: v for k, v in ASSISTANT_ENV.items() if k != "LLM_API_KEY"}))
    assert route.calls.last.request.headers["authorization"] == "Bearer not-used"


def test_the_call_timeout_is_the_one_asked_for(mock: respx.MockRouter) -> None:
    route = mock.post(LLM).respond(json=ANSWER)
    complete(model(), timeout_s=7)
    assert route.calls.last.request.extensions["timeout"] == {
        "connect": 7,
        "read": 7,
        "write": 7,
        "pool": 7,
    }


def test_a_failed_call_is_not_retried(mock: respx.MockRouter) -> None:
    route = mock.post(LLM).respond(500, text="sk-BODY-canary")
    with pytest.raises(ModelError, match="HTTP 500") as info:
        complete(model())
    assert route.call_count == 1
    # What the model's error said is not carried, as text or as a cause.
    assert "sk-BODY-canary" not in str(info.value)
    assert info.value.__cause__ is None


def test_a_timeout_is_a_model_timeout(mock: respx.MockRouter) -> None:
    mock.post(LLM).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ModelTimeoutError, match="did not answer within 5s"):
        complete(model(), timeout_s=5)


def test_an_unreachable_model_is_a_model_error(mock: respx.MockRouter) -> None:
    route = mock.post(LLM).mock(side_effect=httpx.ConnectError("sk-ERR-canary"))
    with pytest.raises(ModelError, match="Could not reach the model") as info:
        complete(model())
    assert not isinstance(info.value, ModelTimeoutError)
    assert route.call_count == 1
    assert "sk-ERR-canary" not in str(info.value)


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(httpx.Response(200, json={"choices": []}), id="no choice"),
        pytest.param(httpx.Response(200, json={}), id="no choices at all"),
        pytest.param(httpx.Response(200, json={"choices": [{}]}), id="no message"),
        pytest.param(httpx.Response(200, json={"choices": [{"message": None}]}), id="null message"),
        pytest.param(httpx.Response(200, json=[1, 2]), id="a list"),
        pytest.param(
            httpx.Response(200, json={"choices": [{"message": {"tool_calls": [{}]}}]}),
            id="empty call",
        ),
        pytest.param(httpx.Response(200, text="<html>not json</html>"), id="html"),
        pytest.param(
            httpx.Response(200, text="{not json", headers={"content-type": "application/json"}),
            id="broken json",
        ),
        pytest.param(httpx.Response(200, content=b""), id="empty body"),
    ],
)
def test_an_unreadable_answer_is_a_model_error(
    mock: respx.MockRouter, response: httpx.Response
) -> None:
    mock.post(LLM).mock(return_value=response)
    with pytest.raises(ModelError, match="answer could not be read"):
        complete(model(), TOOLS)


def test_an_unreadable_answer_is_logged_by_type_only(
    mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    mock.post(LLM).mock(
        return_value=httpx.Response(
            200, text="{sk-BODY-canary", headers={"content-type": "application/json"}
        )
    )
    caplog.set_level(logging.WARNING)
    with pytest.raises(ModelError, match="answer could not be read"):
        complete(model(), TOOLS)
    records = [r for r in caplog.records if r.name == "icecream.assistant.llm"]
    assert [r.levelno for r in records] == [logging.WARNING]
    assert "JSONDecodeError" in records[0].getMessage()
    assert "sk-BODY-canary" not in caplog.text


def test_a_request_building_bug_is_not_an_unreadable_answer(mock: respx.MockRouter) -> None:
    # Not JSON-serialisable: the SDK fails before anything is sent.
    route = mock.post(LLM).respond(json=ANSWER)
    with pytest.raises(TypeError):
        asyncio.run(
            model().complete([{"role": "user", "content": object()}], tools=None, timeout_s=5)
        )
    assert route.call_count == 0


def test_the_runtime_holds_the_model_and_closes_its_client(app: FastAPI) -> None:
    runtime: AssistantRuntime = app.state.assistant
    assert isinstance(runtime.model, ChatModel)
    assert not runtime.client.is_closed()
    with TestClient(app):
        pass
    assert runtime.client.is_closed()


def test_the_client_uses_the_settings(app: FastAPI) -> None:
    runtime: AssistantRuntime = app.state.assistant
    assert str(runtime.client.base_url) == "http://llm.test/v1/"
    assert runtime.client.max_retries == 0
    assert runtime.client.timeout == 120
    assert "sk-LLMKEY-canary" not in repr(runtime)


def test_debug_logs_carry_no_chat_or_key(
    mock: respx.MockRouter, caplog: pytest.LogCaptureFixture, app: FastAPI
) -> None:
    # Through the mounted app, so mount's logger setting is in force.
    caplog.set_level(logging.DEBUG)
    mock.post(LLM).respond(json=answer("sk-ANSWER-canary"))
    runtime: AssistantRuntime = app.state.assistant
    asyncio.run(
        runtime.model.complete(
            [{"role": "user", "content": "sk-MESSAGE-canary"}], tools=None, timeout_s=5
        )
    )
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert not any(c in text for c in ("sk-MESSAGE-canary", "sk-ANSWER-canary", "sk-LLMKEY-canary"))


def test_the_sdk_would_log_the_chat_at_debug(
    mock: respx.MockRouter, caplog: pytest.LogCaptureFixture, app: FastAPI
) -> None:
    # The control for the test above: the setting `mount` makes is what keeps the chat out.
    caplog.set_level(logging.DEBUG, logger="openai")
    mock.post(LLM).respond(json=ANSWER)
    runtime: AssistantRuntime = app.state.assistant
    asyncio.run(
        runtime.model.complete(
            [{"role": "user", "content": "sk-MESSAGE-canary"}], tools=None, timeout_s=5
        )
    )
    assert "sk-MESSAGE-canary" in "\n".join(r.getMessage() for r in caplog.records)


def test_mount_quiets_the_sdk_logger(settings: Settings) -> None:
    logging.getLogger("openai").setLevel(logging.NOTSET)
    memory_app(settings)
    assert logging.getLogger("openai").level == logging.WARNING
