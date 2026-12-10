"""Pace and the next step (V2-5; R-12): how fast a team migrates and when its v1 rules are done.

Pure: the Overview reads `WeeklyReader.migrated_weeks` and passes it here with `v1_left`; the
assistant's `team_progress` uses the same functions, so every screen says the same numbers.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta
from math import ceil
from typing import Any

from icecream.contract.models import Phase, State, TeamProgress
from icecream.rules import TeamRules, listed, state_counts
from icecream.states import LANES, AlertFacts, RuleFacts, rule_state
from icecream.weekly import MigratedWeek, WeekRule

PACE_WEEKS = 4  # R-12: the mean of the last four published weeks
# The next step of each phase, most pressing first (the mock's ORDER, in the rules page's states).
NEXT_ORDER: dict[Phase, tuple[State, ...]] = {
    "phase_0": ("delete_first", "fix_noise_first", "ready_to_migrate", "review_first"),
    "phase_1": ("ready_to_migrate", "review_first", "migrated", "delete_first", "fix_noise_first"),
    "phase_2": ("v2_delete", "v2_better_message"),
}


def v1_left(rules: TeamRules) -> int:
    """The team's v1 rules not migrated yet, copies aside: the side column's number."""
    return sum(
        view.facts.schema == "v1" and not view.facts.migrated
        for view in listed(rules)
        if not rules.is_copy(view.uid)
    )


def pace(history: Sequence[MigratedWeek], v1_left: int) -> tuple[int, date | None]:
    """(rules migrated a week, done by) from `history`, newest first: the mean of the newest
    PACE_WEEKS weeks (all there are, when fewer), rounded half up for display only, and the end of
    the newest week plus ceil(`v1_left` / the exact mean) weeks (R-12), so a pace shown as 0 still
    has a date. No date only when nothing was migrated in those weeks or nothing is left (R-B16).

    shortcut: pace counts migrations only (R-12); upgrade to a weekly v1-left snapshot when
    deletions matter for the date."""
    recent = history[:PACE_WEEKS]
    migrated = sum(week.rules_migrated for week in recent)
    if not migrated:
        return 0, None
    # Half up (2.5 is 3), not round()'s half to even.
    mean = (2 * migrated + len(recent)) // (2 * len(recent))
    if not v1_left:
        return mean, None
    # ceil(v1_left / (migrated / weeks)), the division last so a whole number of weeks stays whole.
    weeks = ceil(v1_left * len(recent) / migrated)
    return mean, recent[0].week.key + timedelta(weeks=weeks)


def steps(delete_lane: int) -> list[dict[str, Any]]:
    """The biggest next step: the Delete lane's rules, the only step there is (the thin MVP has no
    drafts or folder steps), or none."""
    return [{"kind": "delete_lane", "count": delete_lane}] if delete_lane else []


def fired_progress(phase: Phase, fired: Sequence[WeekRule]) -> TeamProgress:
    """The Teams list's progress of one team from its newest week's fired rules (no Grafana): each
    rule's state is `rule_state` over its alerts, with the facts SQL holds (migrated: it has a
    migration; deleted: Icecream deleted it as an original). A rule Grafana alone knows of, quiet
    that week or gone by other means, is not counted."""
    states = Counter(
        rule_state(
            RuleFacts(rule.schema, rule.migrated, rule.deleted),
            [AlertFacts(rule.schema, mask, checked) for mask, checked in rule.alerts],
        )
        for rule in fired
    )
    next_state = next((s for s in NEXT_ORDER.get(phase, ()) if states[s]), None)
    return TeamProgress(
        phase=phase,
        v1_left=sum(states[lane] for lane in LANES),
        on_v2=sum(n for s, n in states.items() if s.startswith("v2")),
        next_state=next_state,
        next_count=states[next_state] if next_state else 0,
    )


def team_progress(rules: TeamRules, history: Sequence[MigratedWeek]) -> dict[str, Any]:
    """The assistant's `team_progress` (V2-5): the side column's pace and the next step. The Delete
    lane is today's (RS-6), and none without a published week: `history` has a row for each."""
    left = v1_left(rules)
    migrated, done_by = pace(history, left)
    delete_lane = state_counts(rules).get("delete_first", 0) if history else 0
    return {
        "migrated_this_week": migrated,
        "done_by": done_by.isoformat() if done_by else None,
        "v1_left": left,
        "recent_weeks": [
            {"week_end": week.week.key.isoformat(), "rules_migrated": week.rules_migrated}
            for week in history[:PACE_WEEKS]
        ],
        "steps": steps(delete_lane),
    }
