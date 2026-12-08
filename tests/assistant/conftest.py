"""Every test here runs with the assistant on and its settings in the environment."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace

import pytest
from fastapi import FastAPI

from icecream.config import Settings
from icecream.contract.models import TeamLink
from icecream.links import LinkedTeam
from icecream.teams import TeamRecord
from icecream.weekly import RuleLabel, Week

ASSISTANT_ENV = {
    "LLM_BASE_URL": "http://llm.test/v1",
    "LLM_MODEL": "test-model",
    "LLM_API_KEY": "sk-LLMKEY-canary",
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
    """The team store with one team, t1, which the admins mapped to "Appchi - ops". A test gives
    it folders with `folders`, and LVL2 teams with `l2`."""

    def __init__(self) -> None:
        self.folders: list[str] = []
        self.l2: list[LinkedTeam] = []

    def linked_l2(self, team_id: str) -> list[LinkedTeam]:
        return list(self.l2) if team_id == "t1" else []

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
            level="L3" if self.l2 else None,
            links=[
                TeamLink(team_id=t.team.team_id, name=t.team.name, level="L2", applications=[])
                for t in self.l2
            ],
            folder_uids=list(self.folders),
        )


class Weeks:
    """The weekly reader: no published week unless a test sets `latest`, with the rules that
    fired in it (`labels`, by uid)."""

    def __init__(self) -> None:
        self.latest: Week | None = None
        self.labels: dict[str, RuleLabel] = {}

    def week(self, team_id: str, key: object) -> Week | None:
        return self.latest

    def rule_uids(self, run_id: str) -> list[str]:
        return list(self.labels)

    def rule_labels(self, run_id: str, uids: Collection[str]) -> dict[str, RuleLabel]:
        return {uid: label for uid, label in self.labels.items() if uid in uids}


@pytest.fixture
def app(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """The root fixture, with team t1 in its team store and no published week."""
    monkeypatch.setattr(app.state.services, "teams", MappedTeams())
    monkeypatch.setattr(app.state.services, "weekly", Weeks())
    return app
