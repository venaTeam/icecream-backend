"""Pace (V2-5; R-12): how fast a team migrates and when its v1 rules are done.

Pure: the Overview reads `WeeklyReader.migrated_weeks` and passes it here with `v1_left`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from math import ceil

from icecream.rules import TeamRules, listed
from icecream.weekly import MigratedWeek

PACE_WEEKS = 4  # R-12: the mean of the last four published weeks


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
