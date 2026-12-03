"""The Overview, pure: the mock's Checkout Platform team (13 alerts) through `build_overview`.

The numbers in `test_checkout_overview_equals_mock` are what the mock's `overviewPage` shows for
that team (app.js, alerts-bi-design branch backup/icecream-spec), read by running it.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from icecream.contract.models import Loudest, Overview, Panel
from icecream.grafana.access import FolderViews
from icecream.overview import build_overview
from icecream.registry.live import live_migrations
from icecream.rules import TeamRules, listed, rule_count, state_counts, viewable_uids
from icecream.states import Bit
from icecream.weekly import RuleGroup, Week
from tests.fixtures.mock_checkout import RULES
from tests.test_team_rules import (
    CHECKOUT_ROWS,
    GRAFANA,
    TEAM_FOLDERS,
    build,
    groups,
    live_rule,
    record,
    snapshot,
    team,
)

END = datetime(2026, 11, 30, tzinfo=UTC)
WEEK = Week("run-1", END - timedelta(days=7), END, date(2026, 11, 30))
DISK = Loudest(
    alert_id="ab" * 32,
    application="payments-db",
    component="postgres",
    events=342,
    message="Disk is full",
)


def overview(
    rules: TeamRules | None = None,
    week_groups: list[RuleGroup] | None = None,
    **kw: object,
) -> Overview:
    args: dict[str, object] = {
        "week": WEEK,
        "phase": "phase_1",
        "loudest": DISK,
        "latest": True,
        "applications": ["api-gw", "payments-db"],
        **kw,
    }
    return build_overview(
        team(*TEAM_FOLDERS),
        rules or build(),
        args.pop("week"),  # type: ignore[arg-type]
        groups() if week_groups is None else week_groups,
        **args,  # type: ignore[arg-type]
    )


def panel(result: Overview, schema: str) -> Panel:
    return next(p for p in result.panels if p.schema_ == schema)


def boxes(p: Panel) -> list[tuple[str, int, int | None]]:
    return [(b.key, b.alerts, b.rules_now) for b in p.boxes]


def test_checkout_overview_equals_mock() -> None:
    result = overview()

    assert result.alerts == 13  # "13 Appchi alerts fired this week"
    assert [p.schema_ for p in result.panels] == ["v1", "v2"]
    v1, v2 = panel(result, "v1"), panel(result, "v2")
    # "7 rules, 12 alerts, 93 cycles, 1,152 events"
    assert (v1.rules, v1.totals.alerts, v1.totals.cycles, v1.totals.events) == (7, 12, 93, 1152)
    assert v1.meeting is None
    # Delete 2 (1 rule now), Fix the noise 2 (2), Review 4 (2), Ready to migrate 3 (7), Already
    # migrated 1 (4 rules in this state now); no Rule deleted box.
    assert boxes(v1) == [
        ("delete_first", 2, 1),
        ("fix_noise_first", 2, 2),
        ("review_first", 4, 2),
        ("ready_to_migrate", 3, 7),
        ("migrated", 1, 4),
    ]
    # "1 rule, 1 alert, 14 cycles, 12 events · 1 of 1 meet the phase 1 standard"
    assert (v2.rules, v2.totals.alerts, v2.totals.cycles, v2.totals.events) == (1, 1, 14, 12)
    assert v2.meeting == 1
    assert boxes(v2) == [("v2", 1, 9)]
    # Most alerts first, ties in the mock's order of problems.
    assert [(p.problem, p.alerts, p.rules) for p in result.problems] == [
        ("generic_message", 4, 2),
        ("flapping", 3, 3),
        ("hidden_in_panel", 2, 1),
        ("heartbeat", 1, 1),
        ("stuck", 1, 1),
        ("critical_no_runbook", 1, 1),
    ]
    assert (result.side.v1_left, result.side.migrated_all_time) == (12, 4)
    assert result.side.loudest == DISK and result.side.phase == "phase_1"
    assert result.has_rules and result.applications == ["api-gw", "payments-db"]
    assert result.week is not None
    assert (result.week.key, result.week.latest) == (date(2026, 11, 30), True)


def test_old_week_today_state() -> None:
    """RS-6: the week's alerts, today's states. `lat` fired in the old week and was migrated
    since, so its two alerts are Already migrated."""
    lat = RULES["lat"]
    copy = live_rule("ckt-lat-p99-v2", "Checkout latency p99-v2", "ckt-api", "v2")
    snap = snapshot(copy)
    rows = [*CHECKOUT_ROWS, record(50, lat.uid, copy.uid)]
    rules = build(snap, rows=rows, latest=groups(only=("disk",)))
    old = groups(only=("lat",))

    result = overview(rules, old, week=WEEK)

    assert rules.state(lat.uid) == "migrated"
    assert boxes(panel(result, "v1")) == [("migrated", 2, 5)]  # 5 now: err, q4, q8, q13 and lat
    assert result.alerts == 2


def test_v2_deleted_rule_keeps_category() -> None:
    """WK-10: the V2 alerts of a deleted v2 rule stay in their category; a v1 alert of a deleted
    v1 rule is Rule deleted, with no rules now. Both stay in the numbers."""
    snap = snapshot(without=(RULES["cpu"].uid, RULES["lat"].uid))
    rules = build(snap)
    assert rules.state(RULES["cpu"].uid) == rules.state(RULES["lat"].uid) == "deleted"

    result = overview(rules)

    assert boxes(panel(result, "v2")) == [("v2", 1, 8)]  # the deleted rule is in no count
    v1 = panel(result, "v1")
    assert ("deleted", 2, None) in boxes(v1)
    assert result.alerts == 13
    # W10: the deleted rules' alerts are still in Problems this week.
    assert (result.problems[0].problem, result.problems[0].alerts) == ("generic_message", 4)


def test_no_alerts_no_panels() -> None:
    result = overview(week_groups=[])

    assert (result.alerts, result.panels, result.problems) == (0, [], [])
    assert result.has_rules and result.side.v1_left == 12  # the numbers of rules are live
    # A panel with no alerts is left out, while the other stays.
    v2_only = overview(week_groups=groups(only=("cpu",)))
    assert [p.schema_ for p in v2_only.panels] == ["v2"] and v2_only.alerts == 1


def test_no_week_is_the_empty_form() -> None:
    result = overview(week=None, week_groups=[], phase="no_data", loudest=None, applications=[])

    assert result.week is None and result.panels == [] and result.applications == []
    assert result.side.phase == "no_data" and result.side.loudest is None


def test_a_team_with_no_rule_has_no_rules() -> None:
    empty = TeamRules.build(
        team(),
        snapshot(without=tuple(r.uid for r in RULES.values())),
        live_migrations([], []),
        [],
        [],
        grafana_url=GRAFANA,
    )

    result = build_overview(team(), empty, None, [], "no_data", None, False)

    assert not result.has_rules
    assert (result.side.v1_left, result.side.migrated_all_time) == (0, 0)


def test_a_v1_alert_of_a_rule_that_is_v2_now_is_migrated() -> None:
    """ST-1: it counts in Already migrated, not in a lane."""
    old_alert = [RuleGroup(RULES["cpu"].uid, "v1", int(Bit.HEARTBEAT), True, 3, 6, 30)]

    result = overview(week_groups=old_alert)

    assert boxes(panel(result, "v1")) == [("migrated", 3, 4)]
    assert result.problems[0].problem == "heartbeat"  # the problems are the alerts' own


def test_a_v1_alert_of_a_deleted_v2_rule_is_rule_deleted() -> None:
    """The ST-1 clause is for a v2 rule that lives: a gone one is Deleted (WK-10, RS-6)."""
    cpu = RULES["cpu"].uid
    rules = build(snapshot(without=(cpu,)), latest=groups(only=("cpu",)))
    assert rules.state(cpu) == "deleted" and rules.facts(cpu).schema == "v2"  # type: ignore[union-attr]
    old_alert = [RuleGroup(cpu, "v1", int(Bit.HEARTBEAT), True, 3, 6, 30)]

    result = overview(rules, old_alert)

    assert boxes(panel(result, "v1")) == [("deleted", 3, None)]


def test_problems_count_distinct_rules_and_every_group() -> None:
    both = [
        RuleGroup("a", "v1", int(Bit.STUCK), True, 2, 1, 5),
        RuleGroup("a", "v1", int(Bit.STUCK | Bit.FLAPPING), False, 3, 1, 5),
        RuleGroup(None, "v1", int(Bit.STUCK), True, 1, 1, 5),  # no rule: an alert, not a rule
        RuleGroup("b", "v2", int(Bit.STUCK), True, 1, 1, 5),
    ]

    result = overview(week_groups=both)

    assert [(p.problem, p.alerts, p.rules) for p in result.problems] == [
        ("stuck", 7, 2),
        ("flapping", 3, 1),
    ]


def test_cycles_are_none_when_an_alert_has_none() -> None:
    mixed = [
        RuleGroup(RULES["lat"].uid, "v1", 0, True, 2, 4, 10),
        RuleGroup(RULES["queue"].uid, "v1", 0, True, 1, None, 10),
    ]

    v1 = panel(overview(week_groups=mixed), "v1")

    assert (v1.totals.alerts, v1.totals.cycles, v1.totals.events) == (3, None, 20)


def test_an_older_week_is_not_the_latest() -> None:
    assert overview(latest=False).week is not None
    assert overview(latest=False).week.latest is False  # type: ignore[union-attr]


def test_the_loudest_alert_is_for_rules_the_caller_may_view() -> None:
    """GR-2: an allow-list. A folder that is unknown, unasked or refused leaves its rules out of
    the loudest read; an org Admin may View every folder."""
    rules = build()
    every = viewable_uids(
        rules,
        FolderViews(
            dict.fromkeys(["ckt-api", "ckt-db", "ckt-workers", "shared-infra"], True), admin=False
        ),
    )
    only_api = viewable_uids(rules, FolderViews({"ckt-api": True, "ckt-db": False}, admin=False))
    admin = viewable_uids(rules, FolderViews({}, admin=True))

    assert set(admin) == set(every) == {view.uid for view in rules.views()}
    assert RULES["lat"].uid in only_api and RULES["disk"].uid not in only_api  # ckt-db: refused
    assert RULES["queue"].uid not in only_api  # ckt-workers: not asked
    assert RULES["nodemem"].uid not in only_api  # shared-infra: not asked
    assert viewable_uids(rules, FolderViews({}, admin=False)) == []


def test_state_counts_and_rule_count_are_the_rules_page_numbers() -> None:
    rules = build()
    assert state_counts(rules) == {
        "review_first": 2,
        "delete_first": 1,
        "ready_to_migrate": 7,
        "fix_noise_first": 2,
        "migrated": 4,
        "v2": 9,
    }
    # Four copies are listed and counted by state, but not in the tab number.
    assert len(listed(rules)) == len(RULES) and rule_count(rules) == len(RULES) - 4
