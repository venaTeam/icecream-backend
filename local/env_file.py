"""Updating a dotenv file without touching the lines that are not ours."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

PRIVATE_MODE = 0o600


def update_env_file(path: Path, values: Mapping[str, str]) -> None:
    """Set `values` in the file; other lines are kept. The file ends up 0o600, replaced atomically."""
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

    # A new file beside it, private before a byte is written and swapped in whole: an existing
    # 0644 .env is never rewritten in place (the new token would sit in a readable file), and a
    # failed write leaves the old file as it was.
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.")
    try:
        with os.fdopen(descriptor, "w") as file:
            os.fchmod(file.fileno(), PRIVATE_MODE)
            file.write("\n".join(updated) + "\n")
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
