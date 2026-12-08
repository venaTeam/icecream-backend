"""The assistant's operator for a rule in context (the card, list_operators, validate_draft) is
the one the form and a direct migrate give the copy (`operator_team`), in the requests' world."""

# ruff: noqa: F811

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from icecream.assistant.backend import IcecreamBackend
from icecream.deps import Caller, Services
from tests.assistant.test_backend import caller, services  # noqa: F401 (fixtures)
from tests.conftest import GRAFANA
from tests.test_requests_routes import (
    ONE_OPERATOR,
    World,
    without_v2_operator,
    world,  # noqa: F401 (a fixture: ops serves strm, kafka)
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def card_operators(services: Services, caller: Caller, uid: str, team_id: str) -> list[str]:
    backend = IcecreamBackend(services, caller, None)  # type: ignore[arg-type]  # no Grafana read
    return await backend.team_operators(team_id, f"{GRAFANA}/alerting/grafana/{uid}/view")


@pytest.mark.parametrize(("uid", "team_id", "ops_has_v2", "operator"), ONE_OPERATOR)
async def test_the_card_gives_the_copys_operator(
    logged_in: TestClient,
    world: World,
    services: Services,
    caller: Caller,
    uid: str,
    team_id: str,
    ops_has_v2: bool,
    operator: str,
) -> None:
    if not ops_has_v2:
        without_v2_operator(world, "ops")
    assert await card_operators(services, caller, uid, team_id) == [operator]


async def test_the_owners_refusal_leaves_no_card_operator(
    world: World, services: Services, caller: Caller
) -> None:
    without_v2_operator(world, "strm")
    assert await card_operators(services, caller, "kafka-down", "ops") == []
