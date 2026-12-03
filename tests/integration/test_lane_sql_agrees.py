"""The lanes in SQL (`lane_sql.py`) equal `states.py`, for every combination of an alert and its rule.

The alerts are a temp table of this test's own connection, so no shared row is touched. Run with
`pytest -m integration -rs tests/integration/test_lane_sql_agrees.py`.
"""

from __future__ import annotations

import json
from itertools import product

import pytest
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import connect

from icecream.lane_sql import BUCKET_SQL, FACTS_JOIN, TO_FIX_SQL, facts_json
from icecream.states import AlertFacts, RuleFacts, alert_lane, to_fix, v2_category
from tests.test_lane_sql import RULE_FACTS, UIDS, rules_of_the_week

pytestmark = pytest.mark.integration

# Each choice of rule: the uid on the alert, and the facts `states.py` is given for it.
RULE_OF_ALERT: dict[str, tuple[str | None, RuleFacts | None]] = {
    # A NULL uid has no facts to vary, so it is one choice, not eleven.
    "no rule": (None, None),
    **{name: (UIDS[name], facts) for name, facts in RULE_FACTS.items()},
    # Upper-cased: another rule by the binary collation, so the facts of "migrated" don't match.
    "other case": (UIDS["migrated"].upper(), None),
}
# The test's own table: the view's types (admin migration 024), the rule uid's binary collation too.
CREATE = """CREATE TABLE #alerts (
    n            INT           NOT NULL,
    alert_schema NVARCHAR(2)   NOT NULL,
    problem_mask INT           NOT NULL,
    checked      BIT           NOT NULL,
    rule_uid     NVARCHAR(64)  COLLATE Latin1_General_100_BIN2 NULL
)"""
INSERT = """INSERT INTO #alerts (n, alert_schema, problem_mask, checked, rule_uid)
SELECT n, alert_schema, problem_mask, checked, rule_uid FROM OPENJSON(:rows) WITH (
    n INT '$.n', alert_schema NVARCHAR(2) '$.alert_schema', problem_mask INT '$.problem_mask',
    checked BIT '$.checked', rule_uid NVARCHAR(64) '$.rule_uid')"""
SELECT = f"""SELECT a.n, {BUCKET_SQL} AS bucket, {TO_FIX_SQL} AS to_fix
FROM #alerts AS a
{FACTS_JOIN}
ORDER BY a.n"""


def test_sql_equals_states_every_combination() -> None:
    combos = list(product(("v1", "v2"), range(64), (False, True), RULE_OF_ALERT))
    rows = [
        {
            "n": n,
            "alert_schema": schema,
            "problem_mask": mask,
            "checked": checked,
            "rule_uid": RULE_OF_ALERT[choice][0],
        }
        for n, (schema, mask, checked, choice) in enumerate(combos)
    ]
    config = load_sql_config()
    with connect(config, config.test_database) as db:
        db.execute(CREATE)
        db.execute(INSERT, {"rows": json.dumps(rows)})
        found = db.query(SELECT, {"facts": facts_json(rules_of_the_week())})

    assert [row["n"] for row in found] == list(range(len(combos)))
    disagree, buckets = [], set()
    for (schema, mask, checked, choice), row in zip(combos, found, strict=True):
        rule = RULE_OF_ALERT[choice][1]
        alert = AlertFacts(schema, mask, checked)  # type: ignore[arg-type]
        bucket = (
            alert_lane(alert, rule)
            if schema == "v1"
            else v2_category(mask & ~(rule.fixed_mask if rule else 0), checked)
        )
        buckets.add(bucket)
        if (row["bucket"], bool(row["to_fix"])) != (bucket, to_fix(alert, rule)):
            disagree.append((schema, mask, checked, choice, row["bucket"], row["to_fix"]))

    assert disagree == []
    assert len(found) == 2 * 64 * 2 * len(RULE_OF_ALERT)  # the table was whole
    assert buckets == {  # and every answer was given at least once
        "delete_first",
        "fix_noise_first",
        "review_first",
        "ready_to_migrate",
        "migrated",
        "deleted",
        "should_delete",
        "better_message",
        "meets_standard",
        "not_checked",
    }
