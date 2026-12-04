"""The Action plan screen (ICE-14; AP-1 to AP-5): what to do first, every v1 rule that fired (or can
never fire, `cant_fire.py`) in its lane, and the v2 rules that need work.

Pure: `build_plan` takes what the route reads. The alerts are the chosen week's, filtered by
application (AP-5); a rule's lane, To do and state are today's (RS-6), so a rule that fired in an
old week sits in the lane it is in now. Only Start here orders by the lane the week's own alerts
call for (`review_lane`), which is the same until ICE-19. The caller's View (GR-2) decides the
cards only: every total counts every rule, as the Rules screen does.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence

from icecream.contract.models import LaneColumn, Plan, PlanRow, State, Todo
from icecream.rules import TeamRules, listed, viewable_uids
from icecream.states import (
    LANES,
    PlanCandidate,
    review_lane,
    start_here,
    todo,
    v2_category,
)
from icecream.weekly import RuleGroup, Week

PAGE_LANE = 8  # AP-2: cards in a column; the column's total says how many there are
# AP-4: the v2 states that have something to do, in the order they are listed, and what to do.
V2_TODO: dict[State, Todo] = {"v2_delete": "delete_rule", "v2_better_message": "fix_message"}


def _order(row: PlanRow) -> tuple[int, int, str, str, str]:
    """Most alerts, then most cycles (none counts as 0, WK-3), then title (AP-1, AP-2)."""
    rule = row.rule
    return (-rule.alerts, -(row.cycles or 0), rule.title.casefold(), rule.title, rule.uid)


def build_plan(
    rules: TeamRules,
    week: Week | None,
    groups: Sequence[RuleGroup],
    latest: bool,
    may_view: Mapping[str, bool],
    applications: Sequence[str] = (),
    app: str | None = None,
) -> Plan:
    """`groups` are the chosen week's (already filtered by `app`, the application), `week` None
    the empty form for a team with no week, `may_view` has an answer for each of
    `rules.folders`."""
    alerts = v2_alerts = v2_meeting = 0
    fired: defaultdict[str, list[RuleGroup]] = defaultdict(list)  # one pass, not one a rule
    for group in groups:
        alerts += group.alerts
        if group.rule_uid is not None:
            fired[group.rule_uid].append(group)
        if group.schema == "v2":
            facts = rules.facts(group.rule_uid) if group.rule_uid is not None else None
            fixed = facts.fixed_mask if facts else 0
            v2_alerts += group.alerts
            if v2_category(group.mask & ~fixed, group.checked) == "meets_standard":
                v2_meeting += group.alerts

    # A rule whose query can never fire never fires, yet it is in the Delete lane today: under the
    # same application filter as the alerts, and not in the empty form (no week, no cards).
    for dead in listed(rules) if week is not None else []:
        application = dead.rule.labels.get("application") if dead.rule else None
        if dead.facts.cant_fire and (app is None or application == app):
            fired.setdefault(dead.uid, [])

    visible = set(viewable_uids(rules, may_view))
    total: Counter[State] = Counter()  # rules in each lane or v2 state, the hidden ones too
    lane_alerts = 0  # their v1 alerts (a v2 alert is in its category's bucket), hidden rules' too
    cards: defaultdict[State, list[PlanRow]] = defaultdict(list)
    review: list[PlanCandidate] = []
    for uid, mine in fired.items():
        view = rules.view(uid)
        # The lane is the rule's state today: a v1 rule that is migrated or deleted has none.
        if view is None or (view.state not in LANES and view.state not in V2_TODO):
            continue
        total[view.state] += 1
        if view.state in LANES:
            lane_alerts += sum(group.alerts for group in mine if group.schema == "v1")
        if uid not in visible:
            continue
        open_bits = view.facts.bits
        for group in mine:
            open_bits |= group.mask & ~view.facts.fixed_mask
        row = PlanRow(
            rule=rules.row(uid, mine, may_view=may_view),
            # A fix is verified only once Check fixed exists (ICE-19).
            todo=V2_TODO.get(view.state) or todo(open_bits, view.state, verified=False),
            cycles=None
            if any(group.cycles is None for group in mine)
            else sum(group.cycles or 0 for group in mine),
            events=sum(group.events for group in mine),
        )
        cards[view.state].append(row)
        if view.state in LANES:
            review.append(
                PlanCandidate(
                    uid, row.rule.title, review_lane(open_bits), row.rule.alerts, row.cycles or 0
                )
            )

    for rows in cards.values():
        rows.sort(key=_order)
    by_uid = {row.rule.uid: row for lane in LANES for row in cards[lane]}
    return Plan(
        week=week.ref(latest) if week else None,
        applications=list(applications),
        alerts=alerts,
        start=[by_uid[candidate.uid] for candidate in start_here(review)],
        lanes=[
            LaneColumn(lane=lane, total=total[lane], rules=cards[lane][:PAGE_LANE])
            for lane in LANES
        ],
        # shortcut: the v2 list has no cap (the mock has none), upgrade when a team has hundreds
        v2=[row for state in V2_TODO for row in cards[state]],
        v2_alerts=v2_alerts,
        v2_meeting=v2_meeting,
        lane_rules=sum(total[lane] for lane in LANES),
        lane_alerts=lane_alerts,
    )
