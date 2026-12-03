"""Every test here runs with the assistant on and its settings in the environment."""

from __future__ import annotations

from dataclasses import replace

import pytest

from icecream.config import Settings

ASSISTANT_ENV = {
    "LLM_BASE_URL": "http://llm.test/v1",
    "LLM_MODEL": "test-model",
    "LLM_API_KEY": "sk-LLMKEY-canary",
    "ASSISTANT_METRICS_TOKEN": "metrics-token-0123",
}


@pytest.fixture(autouse=True)
def assistant_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in ASSISTANT_ENV.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The root fixture, with the assistant turned on."""
    return replace(settings, assistant_enabled=True)
