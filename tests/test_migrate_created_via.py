"""`migrate(created_via=...)`: a named surface makes a plain clone and never deletes the original.
The rows it writes are tests/integration/test_migrate.py's."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest

from icecream.actions.migrate import migrate
from icecream.contract.models import MigrateIn


@pytest.mark.parametrize("via", ["assistant", "request"])
def test_a_named_surface_never_deletes_the_original(via: str) -> None:
    body = MigrateIn(team="t1", values={}, delete_original=True, updated="x")
    # Services and caller are None: the refusal comes before any read.
    with pytest.raises(ValueError):
        asyncio.run(
            migrate(cast(Any, None), cast(Any, None), "u1", body, created_via=cast(Any, via))
        )


@pytest.mark.parametrize("via", ["assistant", "request"])
def test_a_named_surface_is_accepted(via: str) -> None:
    """Past the check: the next step reads the team, which None services can't answer."""
    body = MigrateIn(team="t1", values={}, delete_original=False, updated="x")
    with pytest.raises(AttributeError):
        asyncio.run(
            migrate(cast(Any, None), cast(Any, None), "u1", body, created_via=cast(Any, via))
        )


@pytest.mark.parametrize("via", ["assitant", "clone-and-delete", "create", "clone", ""])
def test_only_a_named_surface_may_be_given(via: str) -> None:
    body = MigrateIn(team="t1", values={}, delete_original=False, updated="x")
    with pytest.raises(ValueError):
        asyncio.run(
            migrate(cast(Any, None), cast(Any, None), "u1", body, created_via=cast(Any, via))
        )
