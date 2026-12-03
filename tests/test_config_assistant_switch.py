"""The assistant's switch in Icecream's settings. No assistant import: see tests/assistant/test_boundary.py."""

from __future__ import annotations

import pytest

from icecream.config import Settings

BASE_ENV = {"GRAFANA_ADMIN_TOKEN": "glsa_x", "SESSION_SECRET": "test-secret-0123456789"}


def test_assistant_is_off_by_default() -> None:
    assert Settings.from_env(BASE_ENV).assistant_enabled is False


@pytest.mark.parametrize("value", ["", "1", "True", "yes", "on"])
def test_only_the_word_true_turns_it_on(value: str) -> None:
    assert Settings.from_env({**BASE_ENV, "ASSISTANT_ENABLED": value}).assistant_enabled is False


def test_true_turns_it_on() -> None:
    assert Settings.from_env({**BASE_ENV, "ASSISTANT_ENABLED": "true"}).assistant_enabled is True
