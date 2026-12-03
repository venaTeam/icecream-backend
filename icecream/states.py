"""Lanes, states and categories of alerts and rules, in one place.

Pure: no I/O, no SQL, no web framework. The routes and the SQL layer give it facts (a bit mask of
the problems an alert has, whether the model checked it, what its rule is) and take back the
lane, state, category or ordering. The rules are the mock's (`app.js`: `reviewLane`, `ruleState`,
`v2Cat`, `toFix`, `todo`, `groupLetter`), with the tie-breaks the spec adds.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import IntFlag
from typing import Literal

from icecream.contract.models import Category, Problem, State, Todo


class Bit(IntFlag):
    """One problem of an alert. The values are admin migration 024's `problem_mask`."""

    HEARTBEAT = 1
    GENERIC_MESSAGE = 2
    CRITICAL_NO_RUNBOOK = 4
    STUCK = 8
    FLAPPING = 16
    HIDDEN_IN_PANEL = 32
    # Icecream's own, never in an alert's mask: the rule's query can never fire
    # (`cant_fire.py`), from the rule itself. Far from admin's bits, which may grow.
    CANT_FIRE = 1 << 16


PROBLEM_OF: dict[Bit, Problem] = {
    Bit.HEARTBEAT: "heartbeat",
    Bit.GENERIC_MESSAGE: "generic_message",
    Bit.CRITICAL_NO_RUNBOOK: "critical_no_runbook",
    Bit.STUCK: "stuck",
    Bit.FLAPPING: "flapping",
    Bit.HIDDEN_IN_PANEL: "hidden_in_panel",
    Bit.CANT_FIRE: "cant_fire",
}
# The order the problems are listed in (the mock's `PROBLEM_FILTERS`); it also breaks count ties.
PROBLEM_ORDER: tuple[Bit, ...] = (
    Bit.CANT_FIRE,
    Bit.HEARTBEAT,
    Bit.HIDDEN_IN_PANEL,
    Bit.STUCK,
    Bit.FLAPPING,
    Bit.GENERIC_MESSAGE,
    Bit.CRITICAL_NO_RUNBOOK,
)
# The tag each problem shows (the mock's `PROBLEM_FILTERS`): what the Alerts search finds it by.
PROBLEM_TAG: dict[Bit, str] = {
    Bit.HEARTBEAT: "Heartbeat",
    Bit.GENERIC_MESSAGE: "Generic message",
    Bit.CRITICAL_NO_RUNBOOK: "Critical, no runbook",
    Bit.STUCK: "Stuck",
    Bit.FLAPPING: "Flapping",
    Bit.HIDDEN_IN_PANEL: "Hidden in panel",
    Bit.CANT_FIRE: "Can't fire",
}

LANES: tuple[State, ...] = ("delete_first", "fix_noise_first", "review_first", "ready_to_migrate")
# The mock's `STATE_ORDER`: the most urgent first. `deleted` has no place in it.
STATE_ORDER: tuple[State, ...] = (
    *LANES,
    "migrated",
    "v2_delete",
    "v2_better_message",
    "v2_not_checked",
    "v2",
)
V2_STATE_OF: dict[Category, State] = {
    "should_delete": "v2_delete",
    "better_message": "v2_better_message",
    "not_checked": "v2_not_checked",
    "meets_standard": "v2",
}

# The bits each lane looks at; `lane_sql.py` builds the SQL from these same masks.
DELETE_MASK = Bit.CANT_FIRE | Bit.HEARTBEAT | Bit.HIDDEN_IN_PANEL
NOISE_MASK = Bit.STUCK | Bit.FLAPPING
REVIEW_MASK = Bit.GENERIC_MESSAGE | Bit.CRITICAL_NO_RUNBOOK
# Stuck and Flapping are patterns of the week, not a defect of the alert, so To fix ignores them.
TO_FIX_MASK = DELETE_MASK | REVIEW_MASK
_START_PER_LANE = 2
_START_TOTAL = 5


@dataclass(frozen=True)
class RuleFacts:
    """What the lanes need of a rule. `deleted` means not in Grafana (any more).

    `ready` and `fixed_mask` stay False and 0 until Check fixed exists (ICE-19).
    """

    schema: Literal["v1", "v2"]
    migrated: bool
    deleted: bool
    ready: bool = False
    fixed_mask: int = 0
    # The rule's query can never fire (`cant_fire.py`): the Delete lane, whatever its alerts.
    cant_fire: bool = False

    @property
    def bits(self) -> int:
        """The rule's own problems, which no alert carries."""
        return Bit.CANT_FIRE if self.cant_fire else 0


@dataclass(frozen=True)
class AlertFacts:
    """What the lanes need of an alert: its problem bits and whether the model checked it."""

    schema: Literal["v1", "v2"]
    mask: int
    checked: bool


def review_lane(mask: int) -> State:
    """The first of Delete, Fix the noise, Review that the mask's bits call for, else Ready (RS-1)."""
    if mask & DELETE_MASK:
        return "delete_first"
    if mask & NOISE_MASK:
        return "fix_noise_first"
    if mask & REVIEW_MASK:
        return "review_first"
    return "ready_to_migrate"


def v1_alerts_migrated(rule: RuleFacts) -> bool:
    """Whether the v1 alerts of this rule are Already migrated: the rule was migrated, or it
    sends to Appchi V2 now (ST-1); a v2 rule that is gone is Deleted, as `rule_state` says. The SQL
    facts of the Alerts filter use this one rule too."""
    return rule.migrated or (rule.schema == "v2" and not rule.deleted)


def alert_lane(alert: AlertFacts, rule: RuleFacts | None) -> State:
    """The lane of a v1 alert. A v2 alert has categories, not lanes, and raises `ValueError`."""
    if alert.schema != "v1":
        raise ValueError("only a v1 alert has a lane; use v2_category for a v2 alert")
    mask = alert.mask
    if rule is not None:
        if v1_alerts_migrated(rule):
            return "migrated"
        if rule.deleted:
            return "deleted"
        if rule.ready:  # ready only ever moves an alert into the last lane
            return "ready_to_migrate"
        mask &= ~rule.fixed_mask
    return review_lane(mask)


def v2_category(mask: int, checked: bool) -> Category:
    """The category of a v2 alert; `mask` holds its open bits.

    Critical no runbook, Stuck and Flapping change nothing here (RS-4, WK-7).
    """
    if mask & DELETE_MASK:
        return "should_delete"
    if mask & Bit.GENERIC_MESSAGE:
        return "better_message"
    return "meets_standard" if checked else "not_checked"


def _most_urgent(states: Iterable[State], default: State) -> State:
    return min(states, key=STATE_ORDER.index, default=default)


def rule_state(rule: RuleFacts, alerts: Iterable[AlertFacts]) -> State:
    """The state of a rule: migrated or deleted, else its most urgent alert's lane (RS-2, RS-3)."""
    if rule.schema == "v1":
        if rule.migrated:
            return "migrated"
        if rule.deleted:
            return "deleted"
        # A v1 rule with no alerts this week is quiet, so nothing stops its migration (OQ-4).
        lanes = [alert_lane(a, rule) for a in alerts]
        if rule.bits:
            lanes.append(review_lane(rule.bits))
        return _most_urgent(lanes, "ready_to_migrate")
    if rule.deleted:
        return "deleted"
    # A fixed problem is in no count, lane or filter (WK-8), so the open bits decide.
    states = [V2_STATE_OF[v2_category(a.mask & ~rule.fixed_mask, a.checked)] for a in alerts]
    if rule.bits:
        states.append(V2_STATE_OF[v2_category(rule.bits, False)])
    return _most_urgent(states, "v2")


def to_fix(alert: AlertFacts, rule: RuleFacts | None) -> bool:
    """Whether the alert counts in To fix (FR-5): its rule is not deleted, and it has an open
    Heartbeat, Hidden in panel, Generic message or Critical no runbook, or it is a v1 alert of
    a rule not migrated (one that is v2 now counts as migrated, ST-1)."""
    if rule is not None and rule.deleted:
        return False
    open_bits = alert.mask & ~(rule.fixed_mask if rule else 0)
    return bool(open_bits & TO_FIX_MASK) or (
        alert.schema == "v1" and not (rule and v1_alerts_migrated(rule))
    )


def shown_rule(rule: RuleFacts | None) -> bool:
    """False when there is no rule, or it was deleted and not migrated (WK-10). A v2 rule that is
    gone is `deleted` whatever its copy (as in `rule_state`); a v1 original with a copy is not."""
    return rule is not None and (not rule.deleted or (rule.migrated and rule.schema == "v1"))


@dataclass(frozen=True)
class PlanCandidate:
    """A rule that fired, with its lane as the review found it, for the Start here list."""

    uid: str
    title: str
    review_state: State
    alerts: int
    cycles: int


def start_here(rules: Sequence[PlanCandidate]) -> list[PlanCandidate]:
    """The lanes in order, two a lane, five in all (AP-1).

    Inside a lane: most alerts, then most cycles, then title (case-folded), then UID.
    """
    picked: list[PlanCandidate] = []
    for lane in LANES:
        in_lane = [r for r in rules if r.review_state == lane]
        in_lane.sort(key=lambda r: (-r.alerts, -r.cycles, r.title.casefold(), r.title, r.uid))
        picked += in_lane[:_START_PER_LANE]
    return picked[:_START_TOTAL]


def todo(mask: int, lane: State, verified: bool) -> Todo:
    """What to do next on a rule, from the open bits of its alerts and its lane (mock `todo`)."""
    if verified:
        return "verified"
    if lane == "delete_first":
        return "delete_rule"
    if lane == "fix_noise_first":
        return "fix_noise"
    if lane == "review_first":
        message, runbook = mask & Bit.GENERIC_MESSAGE, mask & Bit.CRITICAL_NO_RUNBOOK
        if message and runbook:
            return "fix_message_add_runbook"
        # With neither bit the mock still says to fix the message.
        return "add_runbook" if runbook else "fix_message"
    return "migrate"


@dataclass(frozen=True)
class MaskGroup:
    """`alerts` alerts of one rule (None: no rule) that share a problem mask."""

    rule_uid: str | None
    mask: int
    alerts: int
    fixed_mask: int = 0


@dataclass(frozen=True)
class ProblemCount:
    problem: Problem
    alerts: int
    rules: int


def problems_this_week(groups: Iterable[MaskGroup]) -> list[ProblemCount]:
    """How many alerts and rules each open problem touches: most alerts first, no zero rows,
    ties in `PROBLEM_ORDER` (OV-4)."""
    alerts: Counter[Bit] = Counter()
    rules: defaultdict[Bit, set[str]] = defaultdict(set)
    for g in groups:
        open_bits = g.mask & ~g.fixed_mask
        for bit in PROBLEM_ORDER:
            if open_bits & bit and g.alerts:
                alerts[bit] += g.alerts
                if g.rule_uid is not None:
                    rules[bit].add(g.rule_uid)
    rows = [
        ProblemCount(PROBLEM_OF[b], alerts[b], len(rules[b])) for b in PROBLEM_ORDER if alerts[b]
    ]
    return sorted(rows, key=lambda row: -row.alerts)  # stable: ties stay in PROBLEM_ORDER


def _letters(i: int) -> str:
    """0 is A, 25 is Z, 26 is AA, 27 is AB, 702 is AAA (the mock's `groupLetter`, which stops at ZZ)."""
    out = ""
    i += 1
    while i:
        i, rest = divmod(i - 1, 26)
        out = chr(65 + rest) + out
    return out


def group_letters(counts: Mapping[str, int]) -> dict[str, str]:
    """A letter for each rule with more than one alert, in the mapping's order (AL-4).

    The caller orders the rules by their loudest alert and leaves out the ones `shown_rule` hides.
    """
    return {uid: _letters(i) for i, uid in enumerate(uid for uid, n in counts.items() if n > 1)}


def elsewhere(own: State, lanes: Iterable[State]) -> dict[State, int]:
    """How many of a rule's alerts sit in a lane other than its own, without `v2` (AP-3)."""
    return dict(Counter(lane for lane in lanes if lane != own and lane != "v2"))
