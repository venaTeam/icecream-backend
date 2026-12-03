"""The lanes of `states.py` as SQL, so a count over thousands of alerts runs in the database.

`facts_json` gives SQL the few rules that are not plain, `FACTS_JOIN` joins them to the alerts as
`f`, and `BUCKET_SQL` and `TO_FIX_SQL` are `alert_lane` / `v2_category` and `to_fix` over `a` (the
alerts, as `icecream_alerts`) and `f`. A rule with no facts row has all-default facts, as does an
alert with no rule: `f` is NULL for both. `tests/integration/test_lane_sql_agrees.py` pins every
`CASE` here to `states.py` over every combination; change the two together.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from icecream.states import Bit, v1_alerts_migrated

if TYPE_CHECKING:
    from icecream.rules import TeamRules

# `states.py` keeps these private; the test is what says they are the same bits.
_DELETE = int(Bit.HEARTBEAT | Bit.HIDDEN_IN_PANEL)
_NOISE = int(Bit.STUCK | Bit.FLAPPING)
_REVIEW = int(Bit.GENERIC_MESSAGE | Bit.CRITICAL_NO_RUNBOOK)
_TO_FIX = _DELETE | _REVIEW
# The bits of the alert still open: a problem the rule's check fixed is in no lane (WK-8).
_OPEN = "(a.problem_mask & ~ISNULL(f.fixed_mask, 0))"


def facts_json(rules: TeamRules) -> str:
    """The rules whose facts are not all default, as a JSON array for `FACTS_JOIN`'s `:facts`.

    `migrated` is `v1_alerts_migrated`, so a v2 rule that is live counts as migrated (ST-1) and the
    SQL needs no second copy of that rule. Bind it as a parameter; never put it in the SQL text.
    """
    found = (
        {
            "uid": view.uid,
            "migrated": v1_alerts_migrated(view.facts),
            "deleted": view.facts.deleted,
            "ready": view.facts.ready,
            "fixed_mask": view.facts.fixed_mask,
        }
        for view in rules.views()
    )
    rows = [row for row in found if any(value for key, value in row.items() if key != "uid")]
    return json.dumps(rows, separators=(",", ":"))


# `a` is `icecream_alerts` (or any rows with alert_schema, rule_uid, problem_mask, checked). The
# uid is the alerts' binary collation (migration 024), so "Abc" and "abc" are two rules. OPENJSON
# cuts a value to its declared width: the width is more than the column's 64, so a uid that is too
# long for the column matches nothing instead of its first 64 characters.
FACTS_JOIN = """LEFT JOIN OPENJSON(:facts) WITH (
    uid NVARCHAR(256) COLLATE Latin1_General_100_BIN2 '$.uid',
    migrated BIT '$.migrated',
    deleted BIT '$.deleted',
    ready BIT '$.ready',
    fixed_mask INT '$.fixed_mask'
) AS f ON f.uid = a.rule_uid"""

# alert_lane (v1) and v2_category (v2), in their order: for a v1 alert migrated, deleted and ready
# come before its bits.
BUCKET_SQL = f"""CASE
    WHEN a.alert_schema = N'v2' THEN
        CASE
            WHEN ({_OPEN} & {_DELETE}) <> 0 THEN 'should_delete'
            WHEN ({_OPEN} & {int(Bit.GENERIC_MESSAGE)}) <> 0 THEN 'better_message'
            WHEN a.checked = 1 THEN 'meets_standard'
            ELSE 'not_checked'
        END
    WHEN f.migrated = 1 THEN 'migrated'
    WHEN f.deleted = 1 THEN 'deleted'
    WHEN f.ready = 1 THEN 'ready_to_migrate'
    WHEN ({_OPEN} & {_DELETE}) <> 0 THEN 'delete_first'
    WHEN ({_OPEN} & {_NOISE}) <> 0 THEN 'fix_noise_first'
    WHEN ({_OPEN} & {_REVIEW}) <> 0 THEN 'review_first'
    ELSE 'ready_to_migrate'
END"""

# to_fix: 1 or 0 (SUM it, or compare it to 1).
TO_FIX_SQL = f"""CASE
    WHEN f.deleted = 1 THEN 0
    WHEN ({_OPEN} & {_TO_FIX}) <> 0 THEN 1
    WHEN a.alert_schema = N'v1' AND ISNULL(f.migrated, 0) = 0 THEN 1
    ELSE 0
END"""
