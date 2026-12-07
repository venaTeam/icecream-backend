"""AssistantSettings: read from the environment, every problem reported at once."""

from __future__ import annotations

import asyncio

import pytest

from icecream.assistant.config import AssistantSettings
from icecream.config import Settings
from tests.assistant.conftest import ASSISTANT_ENV
from tests.conftest import memory_app


def test_reads_all_values() -> None:
    settings = AssistantSettings.from_env(
        {
            **ASSISTANT_ENV,
            "LLM_TIMEOUT_MS": "5000",
            "LLM_MAX_COMPLETION_TOKENS": "4096",
            "LLM_MAX_TOKENS_FIELD": "max_completion_tokens",
            "ASSISTANT_MAX_TOOL_STEPS": "3",
            "ASSISTANT_MAX_CONCURRENCY": "2",
            "ASSISTANT_TURN_DEADLINE_MS": "60000",
        }
    )
    assert settings.llm_base_url == "http://llm.test/v1"
    assert settings.llm_model == "test-model"
    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "sk-LLMKEY-canary"
    assert settings.metrics_token is not None
    assert settings.metrics_token.get_secret_value() == "metrics-token-0123"
    assert settings.llm_timeout_ms == 5000
    assert settings.llm_max_completion_tokens == 4096
    assert settings.llm_max_tokens_field == "max_completion_tokens"
    assert settings.max_tool_steps == 3
    assert settings.max_concurrency == 2
    assert settings.turn_deadline_ms == 60000


def test_defaults() -> None:
    settings = AssistantSettings.from_env(
        {"LLM_BASE_URL": "http://llm.test/v1", "LLM_MODEL": "test-model"}
    )
    assert settings.llm_api_key is None
    assert settings.metrics_token is None
    assert (settings.llm_timeout_ms, settings.llm_max_completion_tokens) == (120000, 16384)
    assert settings.max_tool_calls == 16
    assert settings.llm_max_tokens_field == "max_tokens"
    assert (settings.max_tool_steps, settings.max_concurrency) == (6, 4)
    assert settings.turn_deadline_ms == 240000
    assert settings.dry_run_enabled is False


def test_requires_url_and_model() -> None:
    with pytest.raises(ValueError) as info:
        AssistantSettings.from_env({})
    assert str(info.value).startswith("Invalid assistant configuration: ")
    assert "LLM_BASE_URL must be a URL" in str(info.value)
    assert "LLM_MODEL must be set when ASSISTANT_ENABLED is true" in str(info.value)


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("ASSISTANT_MAX_TOOL_STEPS", "0", "ASSISTANT_MAX_TOOL_STEPS must be at least 1"),
        ("ASSISTANT_MAX_CONCURRENCY", "0", "ASSISTANT_MAX_CONCURRENCY must be at least 1"),
        ("ASSISTANT_TURN_DEADLINE_MS", "1000", "ASSISTANT_TURN_DEADLINE_MS must be at least 30000"),
        ("LLM_TIMEOUT_MS", "soon", "LLM_TIMEOUT_MS must be a number"),
        ("LLM_TIMEOUT_MS", "0", "LLM_TIMEOUT_MS must be at least 1000"),
        ("LLM_TIMEOUT_MS", "", "LLM_TIMEOUT_MS must be at least 1000"),
        ("LLM_TIMEOUT_MS", "999", "LLM_TIMEOUT_MS must be at least 1000"),
        ("ASSISTANT_MAX_TOOL_STEPS", "2.5", "ASSISTANT_MAX_TOOL_STEPS must be a whole number"),
        ("ASSISTANT_MAX_CONCURRENCY", "1.5", "ASSISTANT_MAX_CONCURRENCY must be a whole number"),
        ("LLM_MAX_COMPLETION_TOKENS", "10.5", "LLM_MAX_COMPLETION_TOKENS must be a whole number"),
        (
            "LLM_MAX_TOKENS_FIELD",
            "max_new_tokens",
            "LLM_MAX_TOKENS_FIELD must be max_tokens or max_completion_tokens",
        ),
    ],
)
def test_limits_are_checked(name: str, value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        AssistantSettings.from_env({**ASSISTANT_ENV, name: value})


def test_the_smallest_timeout_and_whole_numbers_in_other_spellings_pass() -> None:
    settings = AssistantSettings.from_env(
        {**ASSISTANT_ENV, "LLM_TIMEOUT_MS": "1000", "ASSISTANT_MAX_TOOL_STEPS": "3.0"}
    )
    assert (settings.llm_timeout_ms, settings.max_tool_steps) == (1000, 3)


def test_one_bad_number_is_reported_once() -> None:
    with pytest.raises(ValueError) as info:
        AssistantSettings.from_env({**ASSISTANT_ENV, "ASSISTANT_MAX_TOOL_STEPS": "many"})
    assert str(info.value).count("ASSISTANT_MAX_TOOL_STEPS") == 1


def test_dry_run_flag() -> None:
    assert AssistantSettings.from_env(ASSISTANT_ENV).dry_run_enabled is False
    on = AssistantSettings.from_env({**ASSISTANT_ENV, "ASSISTANT_DRY_RUN_ENABLED": "true"})
    assert on.dry_run_enabled is True


def test_a_misconfigured_assistant_stops_the_app(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LLM_MODEL")
    with pytest.raises(ValueError, match="LLM_MODEL must be set"):
        memory_app(settings)


def test_the_key_and_token_never_show_in_repr() -> None:
    shown = repr(AssistantSettings.from_env(ASSISTANT_ENV))
    assert "sk-LLMKEY-canary" not in shown
    assert "metrics-token-0123" not in shown


def test_the_runtime_allows_max_concurrency_turns(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASSISTANT_MAX_CONCURRENCY", "2")
    runtime = memory_app(settings).state.assistant

    async def holders() -> int:
        count = 0
        while not runtime.semaphore.locked():
            await runtime.semaphore.acquire()
            count += 1
        return count

    assert asyncio.run(holders()) == 2
