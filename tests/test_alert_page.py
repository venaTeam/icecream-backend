"""The alert page's decisions with no SQL: the weekly reader is a stub, the rules are the mock's
Checkout team. The page itself on a real database is tests/integration/test_alert_page.py."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest

from icecream.alerts import _fields, alert_page
from icecream.contract.models import AlertPage, AlertRef
from icecream.deps import Caller, Services
from icecream.errors import ApiError
from icecream.grafana.access import ViewCache
from icecream.grafana.rule_cache import LiveRule, _live_rule
from icecream.rules import TeamRules
from icecream.states import Bit
from icecream.weekly import ALERT_ID, AlertRecord, FiredRule, Week, WeeklyReader
from tests.conftest import grafana_rule
from tests.fixtures.mock_checkout import RULES
from tests.test_permissions import grant
from tests.test_team_rules import FOLDER_OF, build, groups, snapshot

END = datetime(2026, 11, 30, tzinfo=UTC)
WEEK = Week("run-1", END - timedelta(days=7), END, date(2026, 11, 30), latest=True)
ID = "ab" * 32
SIBLINGS = [AlertRef(alert_id="cd" * 32, message="next")]
VIEW = [grant("View", builtInRole="Viewer")]
LAT, DISK = RULES["lat"].uid, RULES["disk"].uid  # in ckt-api and ckt-db


def record(rule_uid: str | None, **fields: Any) -> AlertRecord:
    return AlertRecord(
        **{
            "window_start": END,
            "window_end": END,
            "run_id": WEEK.run_id,
            "alert_id": ID,
            "alert_schema": "v1",
            "application": "shop",
            "key_field": "shop/k",
            "component": "gateway",
            "node_name": None,
            "message": "slow",
            "severity": "high",
            "rule_uid": rule_uid,
            "rule_url": None,
            "problem_mask": int(Bit.GENERIC_MESSAGE),
            "checked": True,
            "cycles": 2,
            "events": 5,
            "active_seconds": None,
            "first_seen": END,
            "last_seen": END,
            **fields,
        }
    )


class Grants:
    """Grafana's answers: each rule of the mock in its folder (`FOLDER_OF`), and only `viewable`
    folders have a View grant."""

    def __init__(self, *viewable: str) -> None:
        self.viewable = viewable

    async def get_rule(self, uid: str) -> dict[str, Any]:
        [(key, rule)] = [(key, rule) for key, rule in RULES.items() if rule.uid == uid]
        return grafana_rule(uid, rule.title, folder=FOLDER_OF.get(key, "ckt-api"))

    async def get_folder_permissions(self, folder_uid: str) -> list[dict[str, Any]]:
        return VIEW if folder_uid in self.viewable else []


def open_page(
    found: AlertRecord | None,
    rules: TeamRules | None = None,
    *,
    viewable: tuple[str, ...] = ("ckt-api", "ckt-db", "ckt-workers", "shared-infra"),
    role: str = "Viewer",
    week: Week | None = WEEK,
    seen: list[str] | None = None,
) -> AlertPage:
    """The page for the alert `found`, which the stub answers; `seen` collects the stub's reads."""
    reads = [] if seen is None else seen

    def siblings(*args: object) -> list[AlertRef]:
        reads.append("siblings")
        return SIBLINGS

    weekly = SimpleNamespace(
        alert=lambda run_id, alert_id, facts: None if found is None else (found, "review_first"),
        siblings=siblings,
        fired=lambda run_id: [FiredRule(LAT, 2, 9)],
    )
    services = SimpleNamespace(
        weekly=weekly,
        admin=Grants(*viewable),
        view_cache=ViewCache(lambda: 0.0),
        rule_cache=SimpleNamespace(put=_live_rule, drop=lambda uid: None),
    )
    caller = SimpleNamespace(login="alice", data=SimpleNamespace(org_role=role, teams=[]))
    return asyncio.run(
        alert_page(
            cast(Services, services), cast(Caller, caller), rules or build(), groups(), week, ID
        )
    )


def live(labels: dict[str, str], notes: dict[str, str]) -> LiveRule:
    return LiveRule("r", "Rule", "f", labels, notes, "", "v1")


def test_fields_in_the_mocks_order_with_the_live_rules_values() -> None:
    rule = live(
        {"severity": "critical", "environment": "production"},
        {"impact": "Down", "Runbook_url": "https://wiki"},
    )

    fields = _fields(record(LAT, node_name="n1"), rule)

    assert [(f.name, f.value) for f in fields] == [
        ("application", "shop"),
        ("component", "gateway"),
        ("message", "slow"),
        ("severity", "critical"),
        ("node_name", "n1"),
        ("environment", "production"),
        ("impact", "Down"),
        ("Runbook_url", "https://wiki"),
    ]


@pytest.mark.parametrize("rule", [None, live({}, {}), live({"severity": "  "}, {})])
def test_severity_is_the_alerts_without_a_live_one_and_the_rest_is_not_set(
    rule: LiveRule | None,
) -> None:
    fields = {f.name: f.value for f in _fields(record(LAT), rule)}

    assert fields["severity"] == "high"
    assert [fields[n] for n in ("node_name", "environment", "impact", "Runbook_url")] == [None] * 4


def test_a_blank_value_is_not_set_and_a_padded_one_is_kept_whole() -> None:
    rule = live({"environment": " "}, {"impact": "", "Runbook_url": " <a> "})

    fields = {f.name: f.value for f in _fields(record(LAT, component="", message="\n"), rule)}

    assert (fields["component"], fields["message"], fields["environment"]) == (None, None, None)
    assert (fields["impact"], fields["Runbook_url"]) == (None, " <a> ")


def test_a_rule_the_caller_may_view_opens_with_its_siblings_and_live_fields() -> None:
    seen: list[str] = []
    page = open_page(record(LAT), seen=seen)

    assert page.rule is not None and page.rule.uid == LAT
    assert page.siblings == SIBLINGS and seen == ["siblings"]
    assert page.alert.rule is not None and page.alert.letter == "A"
    assert page.alert.rule_alerts == 2  # the week's count of the rule, as the letters have it
    assert page.what_to_fix == page.alert.problems == ["generic_message"]
    assert page.week.key == date(2026, 11, 30) and page.week.latest is True


def test_a_rule_in_a_folder_without_view_is_403_and_reads_no_siblings() -> None:
    seen: list[str] = []
    with pytest.raises(ApiError) as refused:
        open_page(record(DISK), viewable=("ckt-api",), seen=seen)  # DISK is in ckt-db

    assert (refused.value.status, refused.value.error) == (403, "folder_access")
    assert refused.value.message == "Some details require Grafana folder access."
    assert seen == []


def test_an_org_admin_may_view_every_folder() -> None:
    page = open_page(record(DISK), viewable=(), role="Admin")

    assert page.rule is not None and page.rule.uid == DISK


def test_a_rule_the_team_does_not_have_fails_closed() -> None:
    with pytest.raises(ApiError) as refused:
        open_page(record("not-a-rule-of-the-team"), role="Admin")

    assert (refused.value.status, refused.value.error) == (403, "folder_access")


def test_an_alert_of_a_deleted_rule_opens_without_its_rule_or_siblings() -> None:
    gone = build(snapshot(without=(LAT,)), deleted=(LAT,))  # Icecream deleted it

    seen: list[str] = []
    page = open_page(record(LAT), gone, viewable=(), seen=seen)

    assert (page.rule, page.siblings, seen) == (None, [], [])
    assert (page.alert.rule, page.alert.rule_deleted, page.alert.letter) == (None, True, None)
    assert page.alert.rule_alerts is None
    assert {f.name: f.value for f in page.fields}["severity"] == "high"


def test_an_alert_with_no_rule_opens_for_the_team() -> None:
    seen: list[str] = []
    page = open_page(record(None, severity=None), viewable=(), seen=seen)

    assert (page.rule, page.siblings, seen) == (None, [], [])
    assert (page.alert.no_rule, page.alert.rule_deleted) == (True, False)
    assert page.alert.rule_alerts is None


def test_no_alert_is_a_404_whatever_the_reason() -> None:
    for found, week in ((None, WEEK), (record(None), None)):
        with pytest.raises(ApiError) as missing:
            open_page(found, week=week)
        assert (missing.value.status, missing.value.error) == (404, "not_found")
        assert missing.value.message == "Alert not found."


@pytest.mark.parametrize("good", ["ab" * 32, "0" * 64, "0123456789abcdef" * 4])
def test_an_alert_id_is_64_lowercase_hex(good: str) -> None:
    assert ALERT_ID.fullmatch(good)


@pytest.mark.parametrize(
    "bad", ["", "x", "AB" * 32, "ab" * 31, "ab" * 33, "ab" * 32 + "\n", "é" * 64]
)
def test_anything_else_is_no_alert_and_asks_no_database(bad: str) -> None:
    assert not ALERT_ID.fullmatch(bad)
    # Not a pool: a malformed id never reaches it.
    assert WeeklyReader(cast(Any, None)).alert("run", bad, "[]") is None
