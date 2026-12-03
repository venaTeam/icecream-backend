"""Updating .env: private from the first byte, and replaced whole."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

import env_file
from env_file import update_env_file


def test_an_open_file_is_replaced_by_a_private_one_never_loosened_in_place(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("KEEP=1\nTOKEN=old\n")
    path.chmod(0o644)
    before = path.stat().st_ino

    update_env_file(path, {"TOKEN": "glsa_new"})

    assert path.read_text().splitlines() == ["KEEP=1", "TOKEN=glsa_new"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    # A new file, not the 0644 one rewritten: the new value was never in a readable file.
    assert path.stat().st_ino != before


def test_what_is_swapped_in_is_already_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / ".env"
    path.write_text("A=1\n")
    path.chmod(0o644)
    seen: list[tuple[str, int, str]] = []
    real = os.replace

    def look(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        seen.append((str(target), stat.S_IMODE(os.stat(source).st_mode), Path(source).read_text()))
        real(source, target)

    monkeypatch.setattr(env_file.os, "replace", look)

    update_env_file(path, {"SECRET": "pw"})

    assert seen == [(str(path), 0o600, "A=1\nSECRET=pw\n")]


def test_a_failed_write_leaves_the_old_file_whole_and_no_stray_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / ".env"
    path.write_text("A=1\n")

    def fail(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(env_file.os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        update_env_file(path, {"A": "2"})

    assert path.read_text() == "A=1\n"
    assert list(tmp_path.iterdir()) == [path]


def test_a_new_file_is_private(tmp_path: Path) -> None:
    path = tmp_path / ".env"

    update_env_file(path, {"A": "1"})

    assert path.read_text() == "A=1\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [path]
