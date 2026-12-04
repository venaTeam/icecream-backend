"""The Action plan, pure: the mock's Checkout Platform team (13 alerts) through `build_plan`.

The lanes, the Start here list and the cards in `test_checkout_plan_equals_mock` are what the mock's
`planPage` shows for that team (app.js, alerts-bi-design branch backup/icecream-spec), read by
running it.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, timedelta

from icecream.contract.models import Plan, PlanRow
from icecream.grafana.access import FolderViews
from icecream.overview import build_overview
from icecream.plan import build_plan
from icecream.rules import TeamRules, rule_page, rules_page, team_uids
from icecream.states import LANES, Bit
from icecream.weekly import RuleGroup, Week
from tests.fixtures.mock_checkout import RULES
from tests.test_team_rules import (
    GRAFANA,
    MAY,
    TEAM_FOLDERS,
    build,
    groups,
    live_of,
    live_rule,
    snapshot,
    team,
)

END = datetime(2026, 11, 30, tzinfo=UTC)
WEEK = Week("run-1", END - timedelta(days=7), END, date(2026, 11, 30))
APPS = ["api-gw", "payments-db"]


def plan(rules=None, week_groups=None, may_view=MAY, **kw) -> Plan:  # type: ignore[no-untyped-def]
    args = {"week": WEEK, "latest": True, "applications": APPS, **kw}
    return build_plan(
        rules or build(),
        args.pop("week"),
        groups() if week_groups is None else week_groups,
        args.pop("latest"),
        may_view,
        **args,
    )


def titles(rows: list[PlanRow]) -> list[str]:
    return [row.rule.title for row in rows]


def lane_titles(result: Plan) -> dict[str, list[str]]:
    return {column.lane: titles(column.rules) for column in result.lanes}


def numbers(row: PlanRow) -> tuple[int, int | None, int, str]:
    return (row.rule.alerts, row.cycles, row.events, row.todo)


def title(key: str) -> str:
    return RULES[key].title


def group(
    uid: str,
    alerts: int = 1,
    mask: int = 0,
    cycles: int | None = 1,
    *,
    schema: str = "v1",
    checked: bool = True,
    events: int = 1,
) -> RuleGroup:
    return RuleGroup(uid, schema, mask, checked, alerts, cycles, events)  # type: ignore[arg-type]


def test_checkout_plan_equals_mock() -> None:
    result = plan()

    assert result.alerts == 13
    assert result.week is not None and result.week.key == date(2026, 11, 30) and result.week.latest
    assert result.applications == APPS
    # "Start here": two a lane, five in all, the lanes in order.
    assert titles(result.start) == [
        title("disk"),
        title("restarts"),
        "Worker crash loop",
        title("lat"),
        title("queue"),
    ]
    assert [(c.lane, c.total) for c in result.lanes] == [
        ("delete_first", 1),
        ("fix_noise_first", 2),
        ("review_first", 2),
        ("ready_to_migrate", 1),
    ]
    assert lane_titles(result) == {
        "delete_first": [title("disk")],
        "fix_noise_first": [title("restarts"), "Worker crash loop"],
        "review_first": [title("lat"), title("queue")],
        "ready_to_migrate": [title("nodemem")],
    }
    cards = {row.rule.title: row for column in result.lanes for row in column.rules}
    # alerts, cycles, events, To do
    assert numbers(cards[title("disk")]) == (3, 5, 555, "delete_rule")
    assert numbers(cards[title("restarts")]) == (1, 28, 140, "fix_noise")
    assert numbers(cards["Worker crash loop"]) == (1, 19, 96, "fix_noise")
    assert numbers(cards[title("lat")]) == (2, 20, 182, "fix_message")
    assert numbers(cards[title("queue")]) == (2, 10, 88, "fix_message")
    assert numbers(cards[title("nodemem")]) == (2, 8, 70, "migrate")
    # Appchi V2: `cpu` meets the standard, so nothing to fix; its one alert is the one that meets.
    assert (result.v2, result.v2_alerts, result.v2_meeting) == ([], 1, 1)
    assert result.start[0] == cards[title("disk")]  # the same card in the list and in its lane
    # The section head: "6 rules that fired this week, 11 alerts" (3 + 1 + 1 + 2 + 2 + 2).
    assert (result.lane_rules, result.lane_alerts) == (6, 11)


def test_rule_once_in_most_urgent_lane() -> None:
    """AP-1, AP-2: `disk` has alerts in Delete first and in Ready to migrate; it is in the first."""
    result = plan()

    once = [row.rule.uid for column in result.lanes for row in column.rules]
    assert once.count(RULES["disk"].uid) == 1
    assert len(once) == len(set(once)) == 6
    assert [c.total for c in result.lanes] == [1, 2, 2, 1]
    assert [row.rule.uid for row in result.start].count(RULES["disk"].uid) == 1
    # Not the migrated rule, not the v2 ones, not the alert with no rule.
    assert RULES["err"].uid not in once and RULES["cpu"].uid not in once


def test_elsewhere_excludes_own_lane() -> None:
    """AP-3: the alert of `disk` that is Ready to migrate is noted; its three own are not."""
    disk = plan().lanes[0].rules[0]

    assert disk.rule.state == "delete_first"
    assert disk.rule.elsewhere == {"ready_to_migrate": 1}
    assert all(not row.rule.elsewhere for row in plan().lanes[2].rules)


def test_nine_cards_eight_shown_total_nine() -> None:
    """AP-2: most alerts, then most cycles, then title; 8 in a column, the total all of them."""
    rows = [  # title, alerts, cycles
        ("Kilo", 3, 1),
        ("Juliet", 3, 7),
        ("India", 2, 4),
        ("Hotel", 2, 4),
        ("Golf", 2, 2),
        ("Foxtrot", 1, 9),
        ("Echo", 1, 3),
        ("Delta", 1, 3),
        ("Charlie", 1, 0),
    ]
    extra = [live_rule(f"nine-{name}", name, "ckt-api") for name, _, _ in rows]
    fired = [
        group(f"nine-{name}", alerts, Bit.GENERIC_MESSAGE, cycles, events=alerts * 2)
        for name, alerts, cycles in rows
    ]
    result = plan(build(snapshot(*extra), latest=fired), fired)

    review = result.lanes[2]
    assert (review.lane, review.total) == ("review_first", 9)
    assert titles(review.rules) == [
        "Juliet",
        "Kilo",
        "Hotel",
        "India",
        "Golf",
        "Foxtrot",
        "Delta",
        "Echo",
    ]
    assert [c.total for c in result.lanes] == [0, 0, 9, 0]
    assert titles(result.start) == ["Juliet", "Kilo"]  # two a lane


def test_a_rule_with_no_cycles_orders_as_zero_and_shows_none() -> None:
    """WK-3, W23: a NULL week has no cycles; the card says so, the order counts it as 0."""
    extra = [live_rule("c-none", "None", "ckt-api"), live_rule("c-some", "Some", "ckt-api")]
    fired = [group("c-none", cycles=None), group("c-some", cycles=2)]

    result = plan(build(snapshot(*extra), latest=fired), fired)

    ready = result.lanes[3].rules
    assert titles(ready) == ["Some", "None"]
    assert [row.cycles for row in ready] == [2, None]


def test_the_lane_is_the_state_of_today() -> None:
    """RS-6, W16: this week's problems are old news (the rule is quiet in the latest week), so
    every card is in Ready to migrate and says Migrate; Start here still orders by what this
    week's alerts show."""
    snap = snapshot()
    chosen = groups()
    # What `load_team_rules` does: the chosen week's rules are the team's though they are quiet now.
    uids = team_uids(team(*TEAM_FOLDERS), snap, [], (), {g.rule_uid for g in chosen if g.rule_uid})
    quiet = TeamRules.build(
        team(*TEAM_FOLDERS), snap, live_of(snap), [], (), grafana_url=GRAFANA, uids=uids
    )

    result = plan(quiet)

    assert [(c.total, len(c.rules)) for c in result.lanes] == [(0, 0), (0, 0), (0, 0), (6, 6)]
    assert {row.todo for row in result.lanes[3].rules} == {"migrate"}
    assert titles(result.start) == [
        title("disk"),
        title("restarts"),
        "Worker crash loop",
        title("lat"),
        title("queue"),
    ]
    assert result.lanes[3].rules[0].rule.state == "ready_to_migrate"


def test_a_deleted_or_migrated_rule_is_in_no_lane() -> None:
    """AP-2: not migrated, not deleted. `lat` is gone from Grafana; `err` was migrated."""
    result = plan(build(snapshot(without=(RULES["lat"].uid,))))

    names = [name for rows in lane_titles(result).values() for name in rows]
    assert title("lat") not in names and title("err") not in names
    assert [c.total for c in result.lanes] == [1, 2, 1, 1]
    assert (result.lane_rules, result.lane_alerts) == (5, 9)  # `lat`'s two alerts are in no lane


def test_the_section_head_counts_every_rule_and_alert_of_the_lanes() -> None:
    """AP-2: the head says how many rules fired in the four lanes and their alerts: the cards past
    the eighth, the rules the caller may not View, and the other applications' filter (the groups
    given are the chosen application's) all count; v2 rules and alerts with no rule do not."""
    rows = [
        ("a", 3),
        ("b", 3),
        ("c", 2),
        ("d", 2),
        ("e", 2),
        ("f", 1),
        ("g", 1),
        ("h", 1),
        ("i", 1),
    ]
    extra = [live_rule(f"head-{name}", name, "ckt-api") for name, _ in rows]
    fired = [group(f"head-{name}", n, Bit.GENERIC_MESSAGE) for name, n in rows]
    fired += [group("head-b", 4, Bit.STUCK), RuleGroup(None, "v1", Bit.STUCK, True, 7, 1, 9)]
    rules = build(snapshot(*extra), latest=fired)

    result = plan(rules, fired)
    hidden = plan(rules, fired, may_view={})

    assert sum(c.total for c in result.lanes) == result.lane_rules == 9
    assert len(result.lanes[2].rules) == 8  # the ninth card is not shown, and is counted
    assert result.lane_alerts == 16 + 4  # not the 7 of no rule
    assert (hidden.lane_rules, hidden.lane_alerts) == (9, 20)  # View decides the cards only
    assert plan(rules, []).lane_rules == plan(rules, []).lane_alerts == 0


def test_a_v2_alert_of_a_v1_lane_rule_is_in_no_lane_alert() -> None:
    """AP-2: `lane_alerts` is the v1 alerts of the rules in the lanes, so that with the alerts with
    no rule it is what Alerts finds in the four lane buckets, where a v2 alert is in its category's."""
    rules = build(snapshot(live_rule("head-x", "x", "ckt-api")), latest=[])
    fired = [
        group("head-x", 3, Bit.GENERIC_MESSAGE),
        group("head-x", 2, Bit.HEARTBEAT, schema="v2"),  # the rule sends to Appchi V2 now
    ]

    result = plan(rules, fired)

    assert (result.lane_rules, result.lane_alerts) == (1, 3)  # not 5
    assert (result.alerts, result.v2_alerts) == (5, 2)


def test_v2_delete_before_message() -> None:
    """AP-4: the v2 rules to delete, then those that need a better message, each once, most
    alerts first; a rule with both is where its state puts it."""
    extra = [live_rule(f"v2-{n}", n, "ckt-api", "v2") for n in ("msg-a", "msg-b", "del", "both")]
    fired = [
        group("v2-msg-a", 1, Bit.GENERIC_MESSAGE, schema="v2"),
        group("v2-msg-b", 3, Bit.GENERIC_MESSAGE, schema="v2"),
        group("v2-del", 1, Bit.HEARTBEAT, schema="v2"),
        group("v2-both", 1, Bit.GENERIC_MESSAGE, schema="v2"),
        group("v2-both", 1, Bit.HIDDEN_IN_PANEL, schema="v2"),
        group("v2-both", 5, 0, schema="v2"),  # meets the standard
    ]

    result = plan(build(snapshot(*extra), latest=fired), fired)

    assert titles(result.v2) == ["both", "del", "msg-b", "msg-a"]
    assert [row.rule.state for row in result.v2] == [
        "v2_delete",
        "v2_delete",
        "v2_better_message",
        "v2_better_message",
    ]
    assert len(set(titles(result.v2))) == 4
    # The v2 alerts and those that meet the standard, as the Overview counts them.
    assert (result.v2_alerts, result.v2_meeting) == (12, 5)
    assert not any(column.rules for column in result.lanes)


def test_v2_numbers_are_the_overviews() -> None:
    result, overview = (
        plan(),
        build_overview(team(*TEAM_FOLDERS), build(), WEEK, groups(), "phase_1", None, True),
    )

    v2 = next(p for p in overview.panels if p.schema_ == "v2")
    assert (result.v2_alerts, result.v2_meeting, result.alerts) == (
        v2.totals.alerts,
        v2.meeting,
        overview.alerts,
    )


def test_app_filter_no_alerts() -> None:
    """AP-5: an application with no alerts this week: no cards, no totals, no alerts."""
    result = plan(week_groups=[])

    assert result.alerts == 0 and result.start == [] and result.v2 == []
    assert (result.v2_alerts, result.v2_meeting) == (0, 0)
    assert [(c.lane, c.total, c.rules) for c in result.lanes] == [(lane, 0, []) for lane in LANES]
    assert result.week is not None and result.applications == APPS


def test_a_team_with_no_week_is_the_empty_form() -> None:
    result = plan(week=None, week_groups=[], applications=[])

    assert result.week is None and result.alerts == 0 and result.applications == []
    assert result.start == [] and [c.total for c in result.lanes] == [0, 0, 0, 0]


def test_the_cards_leave_out_a_rule_the_caller_cannot_view() -> None:
    """GR-2, W4: `disk` is in a folder the caller may not View: it is on no card and not in Start
    here, but the lane's total counts it, and nothing of it is in the answer."""
    result = plan(may_view={**MAY, "ckt-db": False})

    assert [(c.lane, c.total, len(c.rules)) for c in result.lanes] == [
        ("delete_first", 1, 0),
        ("fix_noise_first", 2, 2),
        ("review_first", 2, 2),
        ("ready_to_migrate", 1, 1),
    ]
    assert titles(result.start) == [
        title("restarts"),
        "Worker crash loop",
        title("lat"),
        title("queue"),
        title("nodemem"),
    ]
    assert "Postgres" not in result.model_dump_json() and RULES["disk"].uid not in str(result)
    assert result.alerts == 13


def test_a_folder_that_is_unknown_or_unasked_hides_its_rules_but_not_from_an_admin() -> None:
    nobody = plan(may_view={})
    admin = plan(may_view=FolderViews({}, admin=True))

    assert [(c.total, len(c.rules)) for c in nobody.lanes] == [(1, 0), (2, 0), (2, 0), (1, 0)]
    assert nobody.start == [] and nobody.alerts == 13
    assert [(c.total, len(c.rules)) for c in admin.lanes] == [(1, 1), (2, 2), (2, 2), (1, 1)]
    assert len(admin.start) == 5


def test_an_alert_with_no_rule_is_in_the_total_and_on_no_card() -> None:
    fired = [*groups(), RuleGroup(None, "v1", Bit.STUCK, True, 4, 1, 9)]

    result = plan(week_groups=fired)

    assert result.alerts == 17
    assert [c.total for c in result.lanes] == [1, 2, 2, 1]


def test_a_rule_that_cant_fire_is_in_the_delete_lane_on_every_screen() -> None:
    """A quiet rule whose query can never fire: Delete lane in the plan, the rules list, the
    counts and the rule page, with the Can't fire problem first."""
    dead = dataclasses.replace(live_rule("dead", "Dead rule", "ckt-api"), cant_fire=True)
    rules = build(snapshot(dead))
    assert rules.state("dead") == "delete_first"
    result = plan(rules)
    column = next(c for c in result.lanes if c.lane == "delete_first")
    card = next(row for row in column.rules if row.rule.uid == "dead")
    assert (card.todo, card.rule.problems, card.rule.alerts) == ("delete_rule", ["cant_fire"], 0)
    assert column.total == 2  # `disk` and the dead rule
    page = rules_page(team(*TEAM_FOLDERS), rules, groups(), snapshot(dead), MAY)
    assert page.counts["delete_first"] == 2
    row = next(r for s in page.sections for r in s.rules if r.uid == "dead")
    assert (row.state, row.problems) == ("delete_first", ["cant_fire"])
    found = rule_page(rules, "dead", groups(), [], snapshot(dead), MAY)
    assert found.what_to_fix == ["cant_fire"]


def _dead(application: str) -> TeamRules:
    rule = live_rule("dead", "Dead rule", "ckt-api")
    return build(
        snapshot(dataclasses.replace(rule, labels={"application": application}, cant_fire=True))
    )


def _delete_lane(result: Plan) -> tuple[int, list[str]]:
    column = next(c for c in result.lanes if c.lane == "delete_first")
    return column.total, [row.rule.uid for row in column.rules]


def test_the_application_filter_applies_to_a_rule_that_cant_fire() -> None:
    """AP-5: a filtered plan's Delete lane holds only that application's dead rules."""
    rules = _dead("coupons")
    assert "dead" in _delete_lane(plan(rules, app="coupons"))[1]
    total, uids = _delete_lane(plan(rules, week_groups=[], app="payments"))
    assert "dead" not in uids and total == 0
    assert "dead" in _delete_lane(plan(rules))[1]  # no filter


def test_with_no_week_the_lane_totals_and_cards_agree() -> None:
    """The empty form (a team with no week): no card, so no rule counted either."""
    result = plan(_dead("coupons"), week=None, week_groups=[], may_view={})
    assert all((column.total, column.rules) == (0, []) for column in result.lanes)
