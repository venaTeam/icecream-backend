"""Pace, pure (V2-5; R-12, R-B16): the numbers of the Overview's side column. Its route's SQL is in
tests/integration/test_overview_route.py and test_history.py.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

from icecream.contract.models import Side, WeekRef
from icecream.overview import build_overview
from icecream.progress import PACE_WEEKS, pace, steps, team_progress, v1_left
from icecream.weekly import MigratedWeek, Week
from tests.test_team_rules import TEAM_FOLDERS, build, groups, team


def d(month: int, day: int, year: int = 2026) -> date:
    return date(year, month, day)


def row(end: date, migrated: int) -> MigratedWeek:
    stamp = datetime(end.year, end.month, end.day, tzinfo=UTC)
    return MigratedWeek(
        WeekRef(key=end, window_start=stamp - timedelta(days=7), window_end=stamp, latest=False),
        migrated,
    )


def weeks(*migrated: int) -> list[MigratedWeek]:
    """Newest first, a week apart, the newest ending 2026-11-30."""
    return [row(d(11, 30) - timedelta(weeks=i), n) for i, n in enumerate(migrated)]


def test_pace_from_the_newest_four_weeks() -> None:
    hist = [*weeks(10, 10, 10, 10), row(d(11, 2), 99)]

    assert PACE_WEEKS == 4
    assert pace(hist, 60) == (10, d(1, 11, 2027))  # 6 weeks after 11-30


def test_no_done_by_without_progress() -> None:  # TX-29 on screen
    assert pace(weeks(0, 0, 0, 0), 10) == (0, None)


def test_team_without_history_gives_zero_and_none() -> None:  # Review Focus 5
    assert pace([], 60) == (0, None)


def test_no_done_by_when_nothing_is_left() -> None:  # R-B16: a finished team is not "no progress"
    assert pace(weeks(3, 1, 0, 0), 0)[1] is None
    assert pace(weeks(10, 10, 10, 10), 0) == (10, None)


def test_the_mean_is_of_the_weeks_there_are() -> None:
    assert pace(weeks(10, 20), 45) == (15, d(11, 30) + timedelta(weeks=3))


def test_a_part_of_a_migration_a_week_still_gives_a_date() -> None:
    # 1 in 4 weeks is 0.25 a week: 2 left take 8 weeks.
    assert pace(weeks(1, 0, 0, 0), 2) == (0, d(11, 30) + timedelta(weeks=8))


def test_the_week_after_a_quiet_one_does_not_hide_the_pace() -> None:
    assert pace(weeks(0, 8, 8, 8), 12) == (6, d(11, 30) + timedelta(weeks=2))


def test_pace_rounds_half_up() -> None:  # 10 in 4 weeks is 2.5 a week: 3, not round()'s even 2
    assert pace(weeks(3, 2, 3, 2), 0) == (3, None)
    assert pace(weeks(1, 0, 0, 1), 0) == (1, None)  # 0.5: round() says 0
    assert pace(weeks(1, 1, 1, 0), 0) == (1, None)  # 0.75
    assert pace(weeks(1, 0, 0, 0), 0) == (0, None)  # 0.25 stays down


WEEK = Week(
    "run-1", datetime(2026, 11, 23, tzinfo=UTC), datetime(2026, 11, 30, tzinfo=UTC), d(11, 30)
)


def side(history: list[MigratedWeek]) -> Side:
    args = (team(*TEAM_FOLDERS), build(), WEEK, groups(), "phase_1", None, True)
    return build_overview(*args, history=history).side


def test_overview_side_has_pace() -> None:
    found = side(weeks(4, 4, 4, 4))

    assert (found.v1_left, found.migrated_this_week) == (12, 4)
    assert found.done_by == d(11, 30) + timedelta(weeks=3)  # 12 left at 4 a week
    # No history (a team with no week, or the route not asked): zero and no date.
    quiet = side([])
    assert (quiet.migrated_this_week, quiet.done_by) == (0, None)


def test_v1_left_is_the_side_columns_number() -> None:
    """The v1 rules not migrated yet, copies aside: the Overview says what `v1_left` says."""
    rules = build()

    assert v1_left(rules) == 12 == side([]).v1_left


# The assistant's `team_progress` (V2-5): the Overview's numbers and the next step, in one answer.


def test_team_progress_says_what_the_side_column_says() -> None:
    found = team_progress(build(), [*weeks(4, 4, 4, 4), row(d(11, 2), 99)])

    assert found == {
        "migrated_this_week": 4,
        "done_by": "2026-12-21",  # 12 left at 4 a week, as the side column
        "v1_left": 12,
        "recent_weeks": [
            {"week_end": end, "rules_migrated": 4}
            for end in ("2026-11-30", "2026-11-23", "2026-11-16", "2026-11-09")  # PACE_WEEKS
        ],
        "steps": [{"kind": "delete_lane", "count": 1}],  # `disk`, the week's one Delete rule
    }
    assert not any(uid in json.dumps(found) for uid in TEAM_FOLDERS)  # no folder is named


def test_team_progress_without_a_week_has_no_pace_and_no_step() -> None:  # R-B16
    found = team_progress(build(), [])

    assert (found["migrated_this_week"], found["done_by"], found["steps"]) == (0, None, [])
    assert found["recent_weeks"] == [] and found["v1_left"] == 12


def test_steps_has_only_the_delete_lane() -> None:
    assert steps(3) == [{"kind": "delete_lane", "count": 3}] and steps(0) == []
