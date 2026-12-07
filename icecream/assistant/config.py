"""The assistant's settings (the model and its limits), read only when the assistant is on."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import SecretStr

from icecream.urls import parse_absolute_url

MIN_TURN_DEADLINE_MS = 30000
# A model that must answer within a second never will; a blank or 0 would fail every call.
MIN_LLM_TIMEOUT_MS = 1000
# The request field that carries LLM_MAX_COMPLETION_TOKENS. `max_tokens` is the one every
# OpenAI-compatible server reads; OpenAI's reasoning models take only `max_completion_tokens`.
MAX_TOKENS_FIELDS = ("max_tokens", "max_completion_tokens")


@dataclass(frozen=True)
class AssistantSettings:
    # Any OpenAI-compatible /chat/completions endpoint.
    llm_base_url: str
    llm_model: str
    # SecretStr: neither this nor the metrics token shows in a repr or a log line.
    llm_api_key: SecretStr | None = None
    llm_timeout_ms: float = 120000
    # A cap on each model reply (EA-4): it bounds a steered one. A reasoning model counts its
    # hidden reasoning in it: in production one reply needed about 17k tokens and 4096 left
    # every answer empty; a model that does not reason stops far below either.
    # Sent as LLM_MAX_TOKENS_FIELD. 0 = not sent.
    llm_max_completion_tokens: int = 16384
    llm_max_tokens_field: str = "max_tokens"
    max_tool_steps: int = 6
    # Tool calls per turn, across all rounds (EA-4): the eval's busiest turn made 10 (a folder
    # review); a migration with one retry makes about 8. 16 leaves room for both and caps the
    # tool text a steered turn can pile into the prompt at 16 x 12k characters.
    max_tool_calls: int = 16
    max_concurrency: int = 4
    # Must stay under the Route and nginx timeouts.
    turn_deadline_ms: float = 240000
    # The Grafana backtest ("dry run") tool.
    dry_run_enabled: bool = False
    # Bearer token for /api/assistant/metrics; the route is off when unset.
    metrics_token: SecretStr | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> AssistantSettings:
        """Read and validate the environment; raises ValueError listing every problem."""
        errors: list[str] = []

        def number(name: str, default: float) -> float:
            raw = env.get(name)
            if raw is None:
                return default
            # A blank string is 0, as Icecream's own settings read it.
            try:
                value = float(raw) if raw.strip() else 0.0
            except ValueError:
                value = math.nan
            if not math.isfinite(value):
                errors.append(f"{name} must be a number")
                return default
            return value

        def whole(name: str, default: int) -> int:
            value = float(number(name, default))
            if not value.is_integer():
                # 2.5 is not quietly 2.
                errors.append(f"{name} must be a whole number")
                return default
            return int(value)

        def secret(name: str) -> SecretStr | None:
            return SecretStr(env[name]) if env.get(name) else None

        base_url = env.get("LLM_BASE_URL", "")
        model = env.get("LLM_MODEL", "")
        settings = cls(
            llm_base_url=base_url,
            llm_model=model,
            llm_api_key=secret("LLM_API_KEY"),
            llm_timeout_ms=number("LLM_TIMEOUT_MS", cls.llm_timeout_ms),
            llm_max_completion_tokens=whole(
                "LLM_MAX_COMPLETION_TOKENS", cls.llm_max_completion_tokens
            ),
            llm_max_tokens_field=env.get("LLM_MAX_TOKENS_FIELD") or cls.llm_max_tokens_field,
            max_tool_steps=whole("ASSISTANT_MAX_TOOL_STEPS", cls.max_tool_steps),
            max_tool_calls=whole("ASSISTANT_MAX_TOOL_CALLS", cls.max_tool_calls),
            max_concurrency=whole("ASSISTANT_MAX_CONCURRENCY", cls.max_concurrency),
            turn_deadline_ms=number("ASSISTANT_TURN_DEADLINE_MS", cls.turn_deadline_ms),
            dry_run_enabled=env.get("ASSISTANT_DRY_RUN_ENABLED") == "true",
            metrics_token=secret("ASSISTANT_METRICS_TOKEN"),
        )
        if parse_absolute_url(base_url) is None:
            errors.append("LLM_BASE_URL must be a URL")
        if not model:
            errors.append("LLM_MODEL must be set when ASSISTANT_ENABLED is true")
        if settings.llm_timeout_ms < MIN_LLM_TIMEOUT_MS:
            errors.append(f"LLM_TIMEOUT_MS must be at least {MIN_LLM_TIMEOUT_MS}")
        if settings.llm_max_tokens_field not in MAX_TOKENS_FIELDS:
            errors.append("LLM_MAX_TOKENS_FIELD must be max_tokens or max_completion_tokens")
        if settings.max_tool_steps < 1:
            errors.append("ASSISTANT_MAX_TOOL_STEPS must be at least 1")
        if settings.max_tool_calls < 1:
            errors.append("ASSISTANT_MAX_TOOL_CALLS must be at least 1")
        if settings.max_concurrency < 1:
            errors.append("ASSISTANT_MAX_CONCURRENCY must be at least 1")
        if settings.turn_deadline_ms < MIN_TURN_DEADLINE_MS:
            errors.append(f"ASSISTANT_TURN_DEADLINE_MS must be at least {MIN_TURN_DEADLINE_MS}")
        if errors:
            raise ValueError("Invalid assistant configuration: " + "; ".join(errors))
        return settings
