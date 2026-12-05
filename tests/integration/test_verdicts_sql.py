"""V2-9 on a real SQL Server: the weekly review's verdicts on one rule's alerts (`VERDICTS_SQL`),
as `get_rule_definition` gives them. Rows, prefix and clean-up are those of test_rules_route.py.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

import pytest
from alerts_bi_shared.db.connection import WebDatabasePool

from icecream.weekly import WeeklyReader
from tests.integration.test_rules_route import (
    API,
    PREFIX,
    WEEK_2,
    alert,
    make_team,
    pool,  # noqa: F401 (a fixture)
    publish,
    sql_settings,  # noqa: F401 (a fixture)
)

pytestmark = pytest.mark.integration

HEARTBEAT, GENERIC_MESSAGE, FLAPPING = 1, 2, 16


def test_verdicts_count_one_rules_alerts_by_problem(pool: WebDatabasePool) -> None:
    team_id = make_team(pool, "Icecream IT Verdicts SQL", API)
    publish(
        pool,
        team_id,
        "verdicts",
        WEEK_2,
        [
            *alert("orders-consumer-lag", GENERIC_MESSAGE | FLAPPING, n=3),
            *alert("orders-consumer-lag", GENERIC_MESSAGE, checked=False, n=2),
            *alert("orders-consumer-lag", 0, n=4, schema="v2"),  # clean
            *alert("kafka-broker-down", HEARTBEAT, n=5),  # another rule
            *alert(None, HEARTBEAT),  # no rule
        ],
    )
    reader = WeeklyReader(pool)

    found = reader.verdicts(f"{PREFIX}verdicts", f"{PREFIX}orders-consumer-lag")

    assert found == {
        "alerts": 9,
        "checked": 7,
        "problems": {"generic_message": 5, "flapping": 3},
    }
    assert reader.verdicts(f"{PREFIX}verdicts", f"{PREFIX}payments-api") == {
        "alerts": 0,
        "checked": 0,
        "problems": {},
    }
