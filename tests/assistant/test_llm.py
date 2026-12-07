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


def model(
    max_completion_tokens: int = 0, env: dict[str, str] = ASSISTANT_ENV, **options: str
) -> ChatModel:
    client = build_client(AssistantSettings.from_env(env))
    return ChatModel(client, "test-model", max_completion_tokens=max_completion_tokens, **options)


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
    # `max_tokens` by default: the field every OpenAI-compatible server reads.
    assert body["max_tokens"] == 512 and "max_completion_tokens" not in body
    assert body["model"] == "test-model"
    assert body["messages"] == MSGS
    # Standard /v1 fields only: nothing a compatible server could reject as unknown.
    assert set(body) == {"model", "messages", "tools", "tool_choice", "max_tokens"}


def test_the_limit_can_go_in_max_completion_tokens(mock: respx.MockRouter) -> None:
    # For OpenAI's reasoning models, which reject `max_tokens`.
    route = mock.post(LLM).respond(json=ANSWER)
    complete(model(512, max_tokens_field="max_completion_tokens"), TOOLS)
    body = request_body(route)
    assert body["max_completion_tokens"] == 512 and "max_tokens" not in body


@pytest.mark.parametrize("field", ["max_tokens", "max_completion_tokens"])
def test_no_tools_and_no_limit_are_left_out(mock: respx.MockRouter, field: str) -> None:
    route = mock.post(LLM).respond(json=ANSWER)
    complete(model(max_completion_tokens=0, max_tokens_field=field), None)
    assert set(request_body(route)) == {"model", "messages"}


@pytest.mark.parametrize("field", ["max_tokens", "max_completion_tokens"])
def test_the_mounted_model_uses_the_field_setting(
    mock: respx.MockRouter, settings: Settings, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    monkeypatch.setenv("LLM_MAX_COMPLETION_TOKENS", "64")
    monkeypatch.setenv("LLM_MAX_TOKENS_FIELD", field)
    route = mock.post(LLM).respond(json=ANSWER)
    runtime: AssistantRuntime = memory_app(settings).state.assistant
    asyncio.run(runtime.model.complete(MSGS, tools=None, timeout_s=5))
    assert set(request_body(route)) == {"model", "messages", field}


def test_several_tool_calls_keep_their_order_and_ids(mock: respx.MockRouter) -> None:
    calls = [{**call("{}", name), "id": f"call_{name}"} for name in ("check_rule", "get_rule")]
    mock.post(LLM).respond(json=answer(None, None, calls))
    assert complete(model(), TOOLS).tool_calls == [
        ToolCall("call_check_rule", "check_rule", "{}"),
        ToolCall("call_get_rule", "get_rule", "{}"),
    ]


def test_missing_and_repeated_call_ids_are_replaced(mock: respx.MockRouter) -> None:
    # A tool message names its call by id: a missing or repeated one would be ambiguous.
    calls = [
        {k: v for k, v in call("{}").items() if k != "id"},
        {**call("{}"), "id": ""},
        {**call("{}"), "id": "same"},
        {**call("{}"), "id": "same"},
    ]
    mock.post(LLM).respond(json=answer(None, None, calls))
    ids = [c.id for c in complete(model(), TOOLS).tool_calls]
    assert ids == ["icecream_call_0", "icecream_call_1", "same", "icecream_call_3"]


def test_invalid_json_arguments_are_passed_on_raw(mock: respx.MockRouter) -> None:
    # The tool runner answers BAD_ARGUMENTS; the agent echoes "{}" in the history.
    mock.post(LLM).respond(json=answer(None, None, [call('{"rule_url": "o')]))
    assert complete(model(), TOOLS).tool_calls[0].arguments == '{"rule_url": "o'


@pytest.mark.parametrize("reason", ["stop", "tool_calls", None])
def test_a_normal_finish_reason_logs_nothing(
    mock: respx.MockRouter, caplog: pytest.LogCaptureFixture, reason: str | None
) -> None:
    body = answer("ok")
    body["choices"][0]["finish_reason"] = reason
    mock.post(LLM).respond(json=body)
    caplog.set_level(logging.WARNING)
    assert complete(model()).content == "ok"
    assert not [r for r in caplog.records if r.name == "icecream.assistant.llm"]


def test_an_answer_cut_at_the_token_limit_is_kept_and_logged(
    mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    body = answer("1, 2,")
    body["choices"][0]["finish_reason"] = "length"
    mock.post(LLM).respond(json=body)
    caplog.set_level(logging.WARNING)
    assert complete(model()).content == "1, 2,"
    records = [r for r in caplog.records if r.name == "icecream.assistant.llm"]
    assert [r.getMessage() for r in records] == ["[assistant] model answer cut at its token limit"]


def test_an_empty_answer_at_the_limit_is_asked_again_with_twice_the_room(
    mock: respx.MockRouter,
) -> None:
    # A reasoning model spent the whole limit on hidden reasoning.
    empty = answer(None, {"prompt_tokens": 5, "completion_tokens": 512})
    empty["choices"][0]["finish_reason"] = "length"
    route = mock.post(LLM).mock(
        side_effect=[
            httpx.Response(200, json=empty),
            httpx.Response(200, json=answer("ok", {"prompt_tokens": 5, "completion_tokens": 9})),
        ]
    )
    reply = complete(model(512))
    assert (reply.content, reply.cut) == ("ok", False)
    assert reply.usage == {"prompt_tokens": 10, "completion_tokens": 521}
    assert [json.loads(c.request.content)["max_tokens"] for c in route.calls] == [512, 1024]


def test_a_second_empty_answer_is_not_asked_again(mock: respx.MockRouter) -> None:
    empty = answer(None)
    empty["choices"][0]["finish_reason"] = "length"
    route = mock.post(LLM).respond(json=empty)
    assert complete(model(512)).content is None
    assert route.call_count == 2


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
