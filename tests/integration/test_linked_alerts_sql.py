"""The linked-alerts filter of `ALERTS_SQL` (`AlertFilters.rule_uids`) on a real SQL Server
(`SQL_TEST_DATABASE`): an LVL2 team's week read for one LVL3 team's rules, and the count of the
others (the route's `hidden`). Rows are written and cleaned as test_alerts_route.py does (ids
start `icecream-it-al-`). Run with `pytest -m integration -rs tests/integration/test_linked_alerts_sql.py`.
"""

# The fixtures are imported, then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

import pytest
from alerts_bi_shared.db.connection import WebDatabasePool

from icecream.weekly import AlertFilters, WeeklyReader
from tests.integration.test_alerts_route import (
    alert,
    alert_id,
    pool,  # noqa: F401 (a fixture)
    publish,
    rule,
    team,
    uid,
)
from tests.integration.test_rules_route import sql_settings  # noqa: F401 (a fixture)

pytestmark = pytest.mark.integration

# Cloud OPs' week, every alert on application s3 (the operator's alerts land in it): Object
# Storage's rule, Compute's, a rule whose uid differs from Object Storage's by case only, and an
# alert with no rule.
WEEK = [
    *alert(rule("objs-put"), app="s3", n=3),
    *alert(rule("comp-put"), app="s3", n=2),
    *alert(rule("OBJS-PUT"), app="s3"),
    *alert(None, app="s3"),
]


def read(pool: WebDatabasePool, run_id: str, uids: tuple[str, ...] | None) -> list[str]:
    """The rules of the alerts the filter keeps, and checks that the totals and `hidden` (the
    week's alerts less those kept) agree with them."""
    filters = AlertFilters(fix=False, rule_uids=uids)
    rows, shown, found, _, whole = WeeklyReader(pool).alerts_page(run_id, filters, "[]", "[]", 0)
    assert shown == found.alerts == len(rows)
    assert whole == len(WEEK)  # `hidden` is `whole - shown`
    return sorted(record.rule_uid or "" for record, _ in rows)


@pytest.fixture
def run_id(pool: WebDatabasePool) -> str:
    return publish(pool, team(pool, "Cloud OPs"), "linked", WEEK)


def test_each_team_keeps_its_own_rules_on_one_application(
    pool: WebDatabasePool, run_id: str
) -> None:
    assert read(pool, run_id, (uid("objs-put"), uid("objs-other"))) == [uid("objs-put")] * 3
    assert read(pool, run_id, (uid("comp-put"),)) == [uid("comp-put")] * 2


def test_the_uid_compares_binary(pool: WebDatabasePool, run_id: str) -> None:
    """The column's collation: a uid that differs by case is another rule."""
    assert read(pool, run_id, (uid("OBJS-PUT"),)) == [uid("OBJS-PUT")]
    assert read(pool, run_id, (uid("Objs-Put"),)) == []  # ignoring case it would keep 4


def test_an_empty_list_keeps_none_and_no_list_every_one(pool: WebDatabasePool, run_id: str) -> None:
    assert read(pool, run_id, ()) == []
    assert len(read(pool, run_id, None)) == len(WEEK)  # the alert with no rule too


def test_an_alert_with_no_rule_is_in_no_list(pool: WebDatabasePool, run_id: str) -> None:
    every = tuple(uid(name) for name in ("objs-put", "comp-put", "OBJS-PUT"))

    assert len(read(pool, run_id, every)) == len(WEEK) - 1


def test_the_page_order_is_the_alerts_pages(pool: WebDatabasePool) -> None:
    """Most cycles first, then most events, as the Alerts page orders (AL-1)."""
    run_id = publish(
        pool,
        team(pool, "Cloud OPs Order"),
        "linked-order",
        [
            *alert(rule("a"), cycles=1, events=50),
            *alert(rule("a"), cycles=3, events=1),
            *alert(rule("a"), cycles=3, events=9),
            *alert(rule("b"), cycles=9, events=99),
        ],
    )
    filters = AlertFilters(fix=False, rule_uids=(uid("a"),))
    rows, *_ = WeeklyReader(pool).alerts_page(run_id, filters, "[]", "[]", 0)

    assert [record.alert_id for record, _ in rows] == [alert_id(run_id, i) for i in (2, 1, 0)]
