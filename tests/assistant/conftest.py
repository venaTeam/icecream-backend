"""Every test here runs with the assistant on and its settings in the environment."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi import FastAPI

from icecream.config import Settings
from icecream.teams import TeamRecord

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


class MappedTeams:
    """The team store with one team, t1, which the admins mapped to "Appchi - ops"."""

    def get(self, team_id: str) -> TeamRecord | None:
        if team_id != "t1":
            return None
        return TeamRecord(
            team_id="t1",
            name="Kafka",
            v1_operators=[],
            v2_operators=["Appchi - ops"],
            folders=[],
            version=1,
            folder_uids=[],
        )


@pytest.fixture
def app(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """The root fixture, with team t1 in its team store."""
    monkeypatch.setattr(app.state.services, "teams", MappedTeams())
    return app
