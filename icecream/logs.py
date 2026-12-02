"""Logging through alerts_bi_shared: every record of this process goes to the `icecream` stream."""

from __future__ import annotations

from alerts_bi_shared.logging_setup import configure_logging

from icecream.config import Settings

PROCESS_NAME = "icecream"


def configure(settings: Settings) -> None:
    """Name the process (which also picks the log stream) and set the level; once at startup."""
    configure_logging(PROCESS_NAME, level=settings.log_level)
