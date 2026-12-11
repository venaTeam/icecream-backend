"""The Overview screen (ICE-14; OV-1 to OV-6): where every alert of the week stands.

Pure: `build_overview` takes what the routes read. The alerts are the chosen week's, the rules'
states and counts are today's (RS-6), so a group of an old week lands in the lane its rule is in
now. A list has no View filter: every alert counts, and the loudest is the week's own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from icecream.contract.models import (
    Box,
    Category,
    Loudest,
    Overview,
    Panel,
    Phase,
    ProblemRow,
    SchemaVersion,
    Side,
    State,
    Totals,
)
from icecream.progress import pace, v1_left
from icecream.rules import TeamRules, listed, state_counts
from icecream.states import (
    LANES,
    V2_STATE_OF,
    AlertFacts,
    MaskGroup,
    alert_lane,
    problems_this_week,
    v2_category,
)
from icecream.teams import TeamRecord
from icecream.weekly import MigratedWeek, RuleGroup, Week

# The rectangles of each panel, in the mock's order (a box with no alerts is left out).
V1_BOXES: tuple[State, ...] = (*LANES, "migrated", "deleted")
V2_CATEGORIES: tuple[Category, ...] = (
    "meets_standard",
    "better_message",
    "should_delete",
    "not_checked",
)
V2_BOXES: tuple[State, ...] = tuple(V2_STATE_OF[category] for category in V2_CATEGORIES)
PANELS: tuple[tuple[SchemaVersion, tuple[State, ...]], ...] = (("v1", V1_BOXES), ("v2", V2_BOXES))


@dataclass
class _Volume:
    """What a panel adds up."""

    alerts: int = 0
    events: int = 0
    cycles: int | None = 0  # None once a group has none (WK-3)
    meeting: int = 0

    def add(self, group: RuleGroup) -> None:
        self.alerts += group.alerts
        self.events += group.events
        self.cycles = (
            None if self.cycles is None or group.cycles is None else self.cycles + group.cycles
        )


def _panel(
    schema: SchemaVersion,
    boxes: dict[State, int],
    volume: _Volume,
    rules: set[str],
    keys: tuple[State, ...],
    now: dict[State, int],
) -> Panel:
    return Panel(
        schema=schema,
        rules=len(rules),
        totals=Totals(alerts=volume.alerts, cycles=volume.cycles, events=volume.events),
        meeting=volume.meeting if schema == "v2" else None,
        boxes=[
            # The rules of a deleted alert are gone: no "in this state now" (WK-10).
            Box(key=key, alerts=boxes[key], rules_now=None if key == "deleted" else now.get(key, 0))
            for key in keys
            if boxes.get(key)
        ],
    )


def build_overview(
    team: TeamRecord,
    rules: TeamRules,
    week: Week | None,
    groups: Sequence[RuleGroup],
    phase: Phase,
    loudest: Loudest | None,
    latest: bool,
    applications: Sequence[str] = (),
    history: Sequence[MigratedWeek] = (),
) -> Overview:
    """`groups` are the chosen week's (already filtered by application), `week` None the empty
    form for a team with no week, `loudest` the week's loudest alert, `history` the team's weeks
    newest first (V2-5: the side column's pace)."""
    now = state_counts(rules)
    board = [view for view in listed(rules) if not rules.is_copy(view.uid)]

    boxes: dict[SchemaVersion, dict[State, int]] = {"v1": {}, "v2": {}}
    volumes: dict[SchemaVersion, _Volume] = {"v1": _Volume(), "v2": _Volume()}
    fired: dict[SchemaVersion, set[str]] = {"v1": set(), "v2": set()}
    masks: list[MaskGroup] = []
    for group in groups:
        facts = rules.facts(group.rule_uid) if group.rule_uid is not None else None
        fixed = facts.fixed_mask if facts else 0
        if group.schema == "v1":
            # A rule that is v2 now or was migrated, or is gone, holds its alerts (ST-1, WK-10).
            key = alert_lane(AlertFacts("v1", group.mask, group.checked), facts)
        else:
            category = v2_category(group.mask & ~fixed, group.checked)
            key = V2_STATE_OF[category]
            if category == "meets_standard":
                volumes["v2"].meeting += group.alerts
        boxes[group.schema][key] = boxes[group.schema].get(key, 0) + group.alerts
        volumes[group.schema].add(group)
        if group.rule_uid is not None:
            fired[group.schema].add(group.rule_uid)
        # A deleted rule's alerts stay in Problems this week (WK-10).
        masks.append(MaskGroup(group.rule_uid, group.mask, group.alerts, fixed))

    left = v1_left(rules)
    migrated_this_week, done_by = pace(history, left)
    panels = [
        _panel(schema, boxes[schema], volumes[schema], fired[schema], keys, now)
        for schema, keys in PANELS
        if volumes[schema].alerts
    ]
    return Overview(
        week=week.ref(latest) if week else None,
        applications=list(applications),
        alerts=sum(panel.totals.alerts for panel in panels),
        panels=panels,
        problems=[
            ProblemRow(problem=row.problem, alerts=row.alerts, rules=row.rules)
            for row in problems_this_week(masks)
        ],
        side=Side(
            phase=phase,
            v1_left=left,
            # the copies, as Next step counts: a deleted original is not listed, its copy is
            migrated_all_time=sum(rules.is_copy(view.uid) for view in listed(rules)),
            v1_operators=team.v1_operators,
            v2_operators=team.v2_operators,
            loudest=loudest,
            migrated_this_week=migrated_this_week,
            done_by=done_by,
        ),
        has_rules=bool(board),
    )
