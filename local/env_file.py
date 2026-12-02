"""Updating a dotenv file without touching the lines that are not ours."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

PRIVATE_MODE = 0o600


def update_env_file(path: Path, values: Mapping[str, str]) -> None:
    """Set `values` in the file, in place; other lines are kept. The file ends up 0o600."""
    lines = path.read_text().splitlines() if path.exists() else []
    pending = dict(values)
    updated: list[str] = []
    for line in lines:
        key = line.partition("=")[0].strip()
        if key in values:
            # Every occurrence: dotenv keeps the last one, and a stale copy would win.
            updated.append(f"{key}={values[key]}")
            pending.pop(key, None)
        else:
            updated.append(line)
    updated.extend(f"{key}={value}" for key, value in pending.items())

    # Created private, so the token is never readable by others, not even briefly.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_MODE)
    with os.fdopen(descriptor, "w") as file:
        file.write("\n".join(updated) + "\n")
    path.chmod(PRIVATE_MODE)
