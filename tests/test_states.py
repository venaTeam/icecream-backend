"""Lanes, states and categories: the rules of icecream/states.py, and the mock's Checkout team."""

from __future__ import annotations

from typing import get_args

import pytest

from icecream.contract.models import Problem, State
from icecream.states import (
    LANES,
    PROBLEM_OF,
    PROBLEM_ORDER,
    STATE_ORDER,
    AlertFacts,
    Bit,
    MaskGroup,
    PlanCandidate,
    ProblemCount,
    RuleFacts,
    alert_lane,
    elsewhere,
    group_letters,
    problems_this_week,
    review_lane,
    rule_state,
    shown_rule,
    start_here,
    to_fix,
    todo,
    v1_alerts_migrated,
    v2_category,
)
from tests.fixtures.mock_checkout import ALERTS, RULES

QUIET_V1 = RuleFacts("v1", migrated=False, deleted=False)
V2_RULE = RuleFacts("v2", migrated=False, deleted=False)


def v1(mask: int = 0, checked: bool = True) -> AlertFacts:
    return AlertFacts("v1", mask, checked)


def v2(mask: int = 0, checked: bool = True) -> AlertFacts:
    return AlertFacts("v2", mask, checked)


def test_bits_match_admin_migration_024() -> None:
    assert {b.name: b.value for b in Bit} == {
        "HEARTBEAT": 1,
        "GENERIC_MESSAGE": 2,
        "CRITICAL_NO_RUNBOOK": 4,
        "STUCK": 8,
        "FLAPPING": 16,
        "HIDDEN_IN_PANEL": 32,
        "CANT_FIRE": 1 << 16,  # Icecream's own, from the rule's query: never an alert's bit
    }


def test_names_agree_with_the_contract() -> None:
    assert set(PROBLEM_OF.values()) == set(get_args(Problem.__value__))
    assert set(PROBLEM_ORDER) == set(Bit)
    # Every state of the contract but `deleted` has its place in STATE_ORDER.
    assert set(STATE_ORDER) | {"deleted"} == set(get_args(State.__value__))
    assert (
        STATE_ORDER[:4]
        == LANES
        == (
            "delete_first",
            "fix_noise_first",
            "review_first",
            "ready_to_migrate",
        )
    )


# The lane of each mask, written out by hand for no bit, each single bit and the pairs that decide
# which bit wins.
HAND_LANES = [
    (0, "ready_to_migrate"),
    (Bit.HEARTBEAT, "delete_first"),
    (Bit.HIDDEN_IN_PANEL, "delete_first"),
    (Bit.CANT_FIRE, "delete_first"),
    (Bit.STUCK, "fix_noise_first"),
    (Bit.FLAPPING, "fix_noise_first"),
    (Bit.GENERIC_MESSAGE, "review_first"),
    (Bit.CRITICAL_NO_RUNBOOK, "review_first"),
    (Bit.HEARTBEAT | Bit.STUCK, "delete_first"),
    (Bit.STUCK | Bit.GENERIC_MESSAGE, "fix_noise_first"),
    (Bit.GENERIC_MESSAGE | Bit.CRITICAL_NO_RUNBOOK, "review_first"),
]


@pytest.mark.parametrize(("mask", "lane"), HAND_LANES)
def test_review_lane_by_hand(mask: int, lane: State) -> None:
    assert review_lane(mask) == lane


def test_review_lane_every_mask() -> None:
    # The first of these that the mask holds decides; written as a list so it does not repeat the code.
    priority: list[tuple[Bit, State]] = [
        (Bit.HEARTBEAT, "delete_first"),
        (Bit.HIDDEN_IN_PANEL, "delete_first"),
        (Bit.STUCK, "fix_noise_first"),
        (Bit.FLAPPING, "fix_noise_first"),
        (Bit.GENERIC_MESSAGE, "review_first"),
        (Bit.CRITICAL_NO_RUNBOOK, "review_first"),
    ]
    for mask in range(64):
        expected = next((lane for bit, lane in priority if mask & bit), "ready_to_migrate")
        assert review_lane(mask) == expected, mask


def test_alert_lane_follows_the_rule() -> None:
    stuck = v1(Bit.STUCK)
    assert alert_lane(stuck, None) == "fix_noise_first"
    assert alert_lane(stuck, QUIET_V1) == "fix_noise_first"
    assert alert_lane(stuck, RuleFacts("v1", migrated=True, deleted=False)) == "migrated"
    assert alert_lane(stuck, RuleFacts("v1", migrated=False, deleted=True)) == "deleted"
    # Migrated beats deleted: the original is gone from Grafana but its copy lives (WK-10).
    assert alert_lane(stuck, RuleFacts("v1", migrated=True, deleted=True)) == "migrated"
    # Check fixed (ICE-19): fixed bits stop counting, and a rule marked ready moves to the last lane.
    fixed = RuleFacts("v1", migrated=False, deleted=False, fixed_mask=Bit.STUCK)
    assert alert_lane(v1(Bit.STUCK | Bit.GENERIC_MESSAGE), fixed) == "review_first"
    ready = RuleFacts("v1", migrated=False, deleted=False, ready=True)
    assert alert_lane(v1(Bit.HEARTBEAT), ready) == "ready_to_migrate"


def test_v1_alerts_of_a_rule_that_is_v2_now_are_migrated() -> None:
    """ST-1: one rule for the lane and for To fix (and for the SQL facts of Alerts, which call it)."""
    now_v2 = RuleFacts("v2", migrated=False, deleted=False)
    assert v1_alerts_migrated(now_v2) and v1_alerts_migrated(RuleFacts("v1", True, False))
    assert not v1_alerts_migrated(QUIET_V1)
    heartbeat = v1(Bit.HEARTBEAT)
    assert alert_lane(heartbeat, now_v2) == "migrated"
    assert alert_lane(heartbeat, QUIET_V1) == "delete_first"
    # Not in To fix for want of a v1 rule to migrate; a v1 alert of a v1 rule is.
    assert not to_fix(v1(), now_v2) and to_fix(v1(), QUIET_V1)
    # A v2 rule that is gone is Deleted, as `rule_state` says; a deleted original with a copy is
    # still Migrated.
    gone_v2 = RuleFacts("v2", migrated=False, deleted=True)
    assert not v1_alerts_migrated(gone_v2) and alert_lane(heartbeat, gone_v2) == "deleted"
    assert v1_alerts_migrated(RuleFacts("v1", migrated=True, deleted=True))


def test_a_v2_alert_has_no_lane() -> None:
    with pytest.raises(ValueError, match="v1"):
        alert_lane(v2(), V2_RULE)


def test_rule_takes_most_urgent() -> None:
    alerts = [v1(Bit.GENERIC_MESSAGE)] + [v1() for _ in range(9)]
    assert rule_state(QUIET_V1, alerts) == "review_first"
    assert rule_state(QUIET_V1, [*alerts, v1(Bit.FLAPPING)]) == "fix_noise_first"
    assert rule_state(QUIET_V1, [*alerts, v1(Bit.HIDDEN_IN_PANEL)]) == "delete_first"


def test_quiet_v1_rule_is_ready() -> None:
    assert rule_state(QUIET_V1, []) == "ready_to_migrate"


def test_a_rule_that_cant_fire_is_in_the_delete_lane() -> None:
    """A rule-level problem: the Delete lane (v1) or V2 delete, with or without alerts."""
    dead_v1 = RuleFacts("v1", migrated=False, deleted=False, cant_fire=True)
    dead_v2 = RuleFacts("v2", migrated=False, deleted=False, cant_fire=True)
    assert rule_state(dead_v1, []) == "delete_first"
    assert rule_state(dead_v1, [v1(Bit.FLAPPING)]) == "delete_first"
    assert rule_state(dead_v2, []) == "v2_delete"
    assert rule_state(dead_v2, [v2(Bit.GENERIC_MESSAGE)]) == "v2_delete"
    # Migrated and deleted still come first.
    assert rule_state(RuleFacts("v1", migrated=True, deleted=False, cant_fire=True), []) == (
        "migrated"
    )
    assert todo(dead_v1.bits, "delete_first", verified=False) == "delete_rule"
    assert PROBLEM_ORDER[0] == Bit.CANT_FIRE


def test_deleted_original_with_copy_is_migrated_and_not_listed() -> None:
    original = RuleFacts("v1", migrated=True, deleted=True)
    assert rule_state(original, [v1(Bit.HEARTBEAT)]) == "migrated"
    assert not shown_rule(original)  # no original left to delete: its copy is listed


def test_deleted_rule_is_deleted_and_hidden() -> None:
    gone_v1 = RuleFacts("v1", migrated=False, deleted=True)
    gone_v2 = RuleFacts("v2", migrated=False, deleted=True)
    assert rule_state(gone_v1, [v1(Bit.HEARTBEAT)]) == "deleted"
    assert rule_state(gone_v2, [v2(Bit.HEARTBEAT)]) == "deleted"
    assert not shown_rule(gone_v1)
    gone_v2_with_copy = RuleFacts("v2", migrated=True, deleted=True)  # its copy lives
    assert rule_state(gone_v2_with_copy, [v2(Bit.HEARTBEAT)]) == "deleted"
    assert not shown_rule(gone_v2_with_copy)
    assert shown_rule(QUIET_V1)
    # The mock hides a rule it does not have, too.
    assert not shown_rule(None)


def test_v2_unchecked_stuck_not_meeting() -> None:
    assert v2_category(Bit.STUCK, checked=False) == "not_checked"
    assert v2_category(Bit.CRITICAL_NO_RUNBOOK, checked=True) == "meets_standard"  # OQ-14


@pytest.mark.parametrize(
    ("mask", "checked", "category"),
    [
        (0, True, "meets_standard"),
        (0, False, "not_checked"),
        (Bit.STUCK | Bit.FLAPPING | Bit.CRITICAL_NO_RUNBOOK, True, "meets_standard"),
        (Bit.GENERIC_MESSAGE, True, "better_message"),
        (Bit.GENERIC_MESSAGE, False, "better_message"),  # a finding outranks "not checked"
        (Bit.HEARTBEAT, True, "should_delete"),
        (Bit.HIDDEN_IN_PANEL | Bit.GENERIC_MESSAGE, False, "should_delete"),
    ],
)
def test_v2_category(mask: int, checked: bool, category: str) -> None:
    assert v2_category(mask, checked) == category


def test_v2_rule_takes_the_worst_category() -> None:
    assert rule_state(V2_RULE, []) == "v2"
    assert rule_state(V2_RULE, [v2(), v2(Bit.STUCK)]) == "v2"
    assert rule_state(V2_RULE, [v2(), v2(checked=False)]) == "v2_not_checked"
    assert rule_state(V2_RULE, [v2(checked=False), v2(Bit.GENERIC_MESSAGE)]) == "v2_better_message"
    assert rule_state(V2_RULE, [v2(Bit.GENERIC_MESSAGE), v2(Bit.HEARTBEAT)]) == "v2_delete"


def test_v2_rule_state_ignores_fixed_problems() -> None:
    # The mock's `v2Cat` reads open problems; a fixed one is in no count, lane or filter (WK-8).
    fixed = RuleFacts("v2", migrated=False, deleted=False, fixed_mask=Bit.HEARTBEAT)
    assert rule_state(fixed, [v2(Bit.HEARTBEAT)]) == "v2"
    assert rule_state(fixed, [v2(Bit.HEARTBEAT | Bit.GENERIC_MESSAGE)]) == "v2_better_message"
    assert rule_state(V2_RULE, [v2(Bit.HEARTBEAT)]) == "v2_delete"


# The mock's own answer (`ruleState` of app.js, run on seedTeams()[0]) for every Checkout rule.
MOCK_CHECKOUT_STATES: dict[str, State] = {
    "disk": "delete_first",
    "restarts": "fix_noise_first",
    "q11": "fix_noise_first",  # the worker crash loop's Flapping alert
    "lat": "review_first",
    "queue": "review_first",
    "nodemem": "ready_to_migrate",
    "q1": "ready_to_migrate",  # no alerts
    "q2": "ready_to_migrate",
    "q3": "ready_to_migrate",
    "q7": "ready_to_migrate",
    "q10": "ready_to_migrate",
    "q14": "ready_to_migrate",
    "err": "migrated",
    "q4": "migrated",
    "q8": "migrated",
    "q13": "migrated",
    "err-v2": "v2",
    "q4-v2": "v2",
    "q8-v2": "v2",
    "q13-v2": "v2",
    "cpu": "v2",  # its Flapping alert was checked
    "q5": "v2",
    "q6": "v2",
    "q9": "v2",
    "q12": "v2",
}


def checkout_alerts(rule_id: str) -> list[AlertFacts]:
    return [a.facts for a in ALERTS if a.rule == rule_id]


def test_mock_checkout_states() -> None:
    assert set(MOCK_CHECKOUT_STATES) == set(RULES)
    got = {rid: rule_state(r.facts, checkout_alerts(rid)) for rid, r in RULES.items()}
    assert got == MOCK_CHECKOUT_STATES


def test_mock_checkout_alert_lanes() -> None:
    # The mock's `laneOf` for the v1 alerts and `v2Cat` for c9.
    expected = {
        "c1": "delete_first",
        "c2": "delete_first",
        "c3": "review_first",
        "c4": "review_first",
        "c5": "review_first",
        "c11": "review_first",
        "c6": "fix_noise_first",
        "c14": "fix_noise_first",
        "c12": "ready_to_migrate",
        "c13": "ready_to_migrate",
        "c7": "migrated",
        "c8": "ready_to_migrate",
    }
    got = {a.id: alert_lane(a.facts, RULES[a.rule].facts) for a in ALERTS if a.facts.schema == "v1"}
    assert got == expected
    c9 = next(a for a in ALERTS if a.id == "c9")
    assert v2_category(c9.facts.mask, c9.facts.checked) == "meets_standard"


def test_mock_checkout_totals() -> None:
    assert len(ALERTS) == 13
    assert sum(a.cycles for a in ALERTS) == 107
    assert sum(a.events for a in ALERTS) == 1164


def test_to_fix_matches_mock() -> None:
    # 13 alerts minus the migrated rule's one alert (c7).
    flagged = {a.id for a in ALERTS if to_fix(a.facts, RULES[a.rule].facts)}
    assert len(flagged) == 12
    assert "c7" not in flagged
    assert "c9" in flagged  # a v2 alert with an open Critical no runbook


def test_to_fix_rules() -> None:
    migrated = RuleFacts("v1", migrated=True, deleted=False)
    deleted = RuleFacts("v1", migrated=False, deleted=True)
    assert to_fix(v1(), None)  # a v1 alert of an unknown rule is still unmigrated
    assert to_fix(v1(), QUIET_V1)
    assert not to_fix(v1(), migrated)
    assert not to_fix(v1(Bit.HEARTBEAT), deleted)
    assert to_fix(v1(Bit.HEARTBEAT), migrated)
    # Stuck and Flapping alone do not count (FR-5); on a v2 alert nothing else is left.
    assert not to_fix(v1(Bit.STUCK | Bit.FLAPPING), migrated)
    assert not to_fix(v2(Bit.STUCK | Bit.FLAPPING), V2_RULE)
    assert not to_fix(v2(), V2_RULE)
    for bit in (Bit.HEARTBEAT, Bit.HIDDEN_IN_PANEL, Bit.GENERIC_MESSAGE, Bit.CRITICAL_NO_RUNBOOK):
        assert to_fix(v2(bit), V2_RULE)
    # A fixed bit is no longer open.
    fixed = RuleFacts("v1", migrated=True, deleted=False, fixed_mask=Bit.HEARTBEAT)
    assert not to_fix(v1(Bit.HEARTBEAT), fixed)


def candidate(
    title: str, state: State, alerts: int = 1, cycles: int = 0, uid: str = ""
) -> PlanCandidate:
    return PlanCandidate(uid or title, title, state, alerts, cycles)


def test_start_here_limits() -> None:
    deletes = [candidate(f"del {i}", "delete_first") for i in range(7)]
    reviews = [candidate(f"rev {i}", "review_first") for i in range(3)]
    got = start_here([*reviews, *deletes])
    assert [r.title for r in got] == ["del 0", "del 1", "rev 0", "rev 1"]  # ties order by title


def test_start_here_caps_at_five() -> None:
    rules = [candidate(f"{lane}{i}", lane) for lane in LANES for i in range(3)]
    got = start_here(rules)
    assert [r.title for r in got] == [
        "delete_first0",
        "delete_first1",
        "fix_noise_first0",
        "fix_noise_first1",
        "review_first0",
    ]


def test_start_here_orders_inside_a_lane() -> None:
    a = candidate("zeta", "review_first", alerts=5, cycles=1)
    b = candidate("alpha", "review_first", alerts=4, cycles=99)
    c = candidate("beta", "review_first", alerts=4, cycles=50)
    assert start_here([c, b, a]) == [a, b]  # most alerts, then most cycles
    assert start_here([a, c])[1] is c
    # The brief breaks a full tie by title, then UID. The mock's stable sort kept the input order.
    x = candidate("same", "delete_first", uid="b")
    y = candidate("same", "delete_first", uid="a")
    z = candidate("aaa", "delete_first", uid="z")
    assert start_here([x, y, z]) == [z, y]
    assert start_here([z, x, y]) == [z, y]
    # A rule not in a lane (migrated, v2) never starts the plan.
    assert start_here([candidate("m", "migrated"), candidate("v", "v2")]) == []


def test_start_here_title_ties_ignore_case() -> None:
    upper = candidate("Beta", "delete_first", uid="1")
    lower = candidate("alpha", "delete_first", uid="2")
    # Plain string order puts "Beta" before "alpha"; casefold puts "alpha" first.
    assert start_here([upper, lower]) == [lower, upper]
    # Titles equal once folded fall back to the exact title, then the UID.
    a, b = candidate("ALPHA", "delete_first", uid="9"), candidate("alpha", "delete_first", uid="1")
    assert start_here([b, a]) == [a, b]
    assert start_here([a, candidate("ALPHA", "delete_first", uid="3")])[0].uid == "3"


def test_mock_checkout_start_here() -> None:
    candidates = []
    for rid, state in MOCK_CHECKOUT_STATES.items():
        alerts = [a for a in ALERTS if a.rule == rid]
        if alerts and RULES[rid].facts.schema == "v1" and state != "migrated":
            title, uid = RULES[rid].title, RULES[rid].uid
            candidates.append(
                PlanCandidate(uid, title, state, len(alerts), sum(a.cycles for a in alerts))
            )
    got = [c.uid for c in start_here(candidates)]
    # The mock's Start here for Checkout: disk, restarts and the crash loop (1 alert each, 28 vs 19
    # cycles), latency, queue. Node memory is the sixth and does not fit.
    assert got == [RULES[r].uid for r in ("disk", "restarts", "q11", "lat", "queue")]


@pytest.mark.parametrize(
    ("mask", "lane", "verified", "expected"),
    [
        (Bit.HEARTBEAT, "delete_first", False, "delete_rule"),
        (Bit.STUCK, "fix_noise_first", False, "fix_noise"),
        (Bit.GENERIC_MESSAGE, "review_first", False, "fix_message"),
        (Bit.CRITICAL_NO_RUNBOOK, "review_first", False, "add_runbook"),
        (
            Bit.GENERIC_MESSAGE | Bit.CRITICAL_NO_RUNBOOK,
            "review_first",
            False,
            "fix_message_add_runbook",
        ),
        (0, "review_first", False, "fix_message"),  # the mock's fallback
        (0, "ready_to_migrate", False, "migrate"),
        (Bit.GENERIC_MESSAGE, "ready_to_migrate", False, "migrate"),
        (Bit.HEARTBEAT, "delete_first", True, "verified"),
        (0, "ready_to_migrate", True, "verified"),
    ],
)
def test_todo(mask: int, lane: State, verified: bool, expected: str) -> None:
    assert todo(mask, lane, verified) == expected


def test_problems_this_week_order() -> None:
    groups = [
        MaskGroup("a", Bit.HEARTBEAT | Bit.HIDDEN_IN_PANEL | Bit.STUCK, 1),
        MaskGroup("a", Bit.HIDDEN_IN_PANEL, 1),
        MaskGroup("b", Bit.GENERIC_MESSAGE, 2),
        MaskGroup("c", Bit.GENERIC_MESSAGE | Bit.FLAPPING, 2),
        MaskGroup("c", Bit.CRITICAL_NO_RUNBOOK, 1),
        MaskGroup(None, Bit.FLAPPING, 3),
        MaskGroup("d", 0, 9),
    ]
    assert problems_this_week(groups) == [
        ProblemCount("flapping", 5, 1),  # the alert with no rule counts as an alert, not a rule
        ProblemCount("generic_message", 4, 2),
        ProblemCount("hidden_in_panel", 2, 1),
        # The three that tie at 1 follow PROBLEM_ORDER: Heartbeat, Stuck, Critical no runbook.
        ProblemCount("heartbeat", 1, 1),
        ProblemCount("stuck", 1, 1),
        ProblemCount("critical_no_runbook", 1, 1),
    ]


def test_problems_this_week_counts_open_bits_only() -> None:
    groups = [
        MaskGroup("a", Bit.HEARTBEAT | Bit.GENERIC_MESSAGE, 3, fixed_mask=Bit.HEARTBEAT),
        MaskGroup("b", Bit.HEARTBEAT, 2, fixed_mask=Bit.HEARTBEAT),
        MaskGroup("c", Bit.STUCK, 0),
    ]
    assert problems_this_week(groups) == [ProblemCount("generic_message", 3, 1)]
    assert problems_this_week([]) == []


def test_mock_checkout_problems_this_week() -> None:
    # The mock's "Problems this week" table for Checkout, v2 alert included.
    counts: dict[tuple[str, int], int] = {}
    for a in ALERTS:
        key = (RULES[a.rule].uid, a.facts.mask)
        counts[key] = counts.get(key, 0) + 1
    groups = [MaskGroup(uid, mask, n) for (uid, mask), n in counts.items()]
    assert problems_this_week(groups) == [
        ProblemCount("generic_message", 4, 2),
        ProblemCount("flapping", 3, 3),
        ProblemCount("hidden_in_panel", 2, 1),
        ProblemCount("heartbeat", 1, 1),
        ProblemCount("stuck", 1, 1),
        ProblemCount("critical_no_runbook", 1, 1),
    ]


def test_group_letters_order_and_wrap() -> None:
    counts = {f"rule{i}": 2 for i in range(28)}
    letters = group_letters(counts)
    assert letters["rule0"] == "A"
    assert letters["rule25"] == "Z"
    assert letters["rule26"] == "AA"
    assert letters["rule27"] == "AB"
    assert len(set(letters.values())) == 28


def test_group_letters_skip_single_alert_rules() -> None:
    letters = group_letters({"solo": 1, "pair": 2, "none": 0, "trio": 3})
    assert letters == {"pair": "A", "trio": "B"}  # letters follow the rules that have one


def test_group_letters_past_zz() -> None:
    letters = group_letters({f"r{i}": 2 for i in range(704)})
    assert letters["r51"] == "AZ"
    assert letters["r52"] == "BA"
    assert letters["r701"] == "ZZ"
    # The mock's groupLetter turns 702 into "[A"; the letters go on instead.
    assert letters["r702"] == "AAA"
    assert letters["r703"] == "AAB"


def test_mock_checkout_group_letters() -> None:
    # The caller orders the rules by their loudest alert and skips the hidden ones (the mock's
    # `groupLetters`).
    loudest: dict[str, int] = {}
    counts: dict[str, int] = {}
    for a in ALERTS:
        if shown_rule(RULES[a.rule].facts):
            loudest[a.rule] = max(loudest.get(a.rule, 0), a.events)
            counts[a.rule] = counts.get(a.rule, 0) + 1
    ordered = {rid: counts[rid] for rid in sorted(counts, key=lambda r: -loudest[r])}
    assert group_letters(ordered) == {"disk": "A", "lat": "B", "queue": "C", "nodemem": "D"}


def test_elsewhere() -> None:
    lanes: list[State] = ["delete_first", "delete_first", "ready_to_migrate", "review_first", "v2"]
    assert elsewhere("delete_first", lanes) == {"ready_to_migrate": 1, "review_first": 1}
    assert elsewhere("delete_first", ["delete_first"]) == {}
    assert elsewhere("review_first", ["v2", "v2"]) == {}
    assert elsewhere("v2_delete", ["v2_delete", "v2_better_message", "v2"]) == {
        "v2_better_message": 1
    }


def test_mock_checkout_elsewhere() -> None:
    # The mock notes only one rule's alerts outside its own lane: disk's c8 sits in Ready.
    got = {}
    for rid, rule in RULES.items():
        alerts = [a for a in ALERTS if a.rule == rid and a.facts.schema == "v1"]
        lanes = [alert_lane(a.facts, rule.facts) for a in alerts]
        other = elsewhere(MOCK_CHECKOUT_STATES[rid], lanes)
        if other:
            got[rid] = other
    assert got == {"disk": {"ready_to_migrate": 1}}
