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
from icecream.rules import RuleView, TeamRules
from icecream.states import AlertFacts, RuleFacts, alert_lane, rule_state, to_fix, v2_category
from tests.test_team_rules import GRAFANA, live_of, snapshot, team

pytestmark = pytest.mark.integration

# What the alert's rule is. "default" is a rule that `facts_json` leaves out, as it leaves out no
# rule at all; the two v2 rules are ST-1 (a live one counts as migrated, a deleted one is deleted).
RULE_FACTS = {
    "default": RuleFacts("v1", migrated=False, deleted=False),
    "migrated": RuleFacts("v1", migrated=True, deleted=False),
    "deleted": RuleFacts("v1", migrated=False, deleted=True),
    "ready": RuleFacts("v1", migrated=False, deleted=False, ready=True),
    "fixed 1": RuleFacts("v1", migrated=False, deleted=False, fixed_mask=1),
    "fixed 8": RuleFacts("v1", migrated=False, deleted=False, fixed_mask=8),
    "fixed 33": RuleFacts("v1", migrated=False, deleted=False, fixed_mask=33),
    "v2 live": RuleFacts("v2", migrated=False, deleted=False),
    "v2 deleted": RuleFacts("v2", migrated=False, deleted=True),
    # The order of the CASE: migrated before deleted, deleted before ready.
    "migrated and deleted": RuleFacts("v1", migrated=True, deleted=True),
    "deleted and ready": RuleFacts("v1", migrated=False, deleted=True, ready=True),
}
UIDS = {name: f"icecream-it-lane-{i}" for i, name in enumerate(RULE_FACTS)}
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


def rules_of_the_week() -> TeamRules:
    """Real `TeamRules`, with the facts of RULE_FACTS (a build from Grafana can't make `ready` or
    `fixed_mask` yet, so the views are given)."""
    views = {
        UIDS[name]: RuleView(None, UIDS[name], facts, rule_state(facts, []), True)
        for name, facts in RULE_FACTS.items()
    }
    return TeamRules(views, team(), snapshot(), live_of(snapshot()), GRAFANA)


def test_facts_json_leaves_out_default_rules() -> None:
    sent = {row["uid"]: row for row in json.loads(facts_json(rules_of_the_week()))}

    assert set(sent) == {UIDS[name] for name in RULE_FACTS if name != "default"}
    # migrated is the helper's: true for a live v2 rule, false for a deleted one.
    assert sent[UIDS["v2 live"]]["migrated"] is True
    assert sent[UIDS["v2 deleted"]] == {
        "uid": UIDS["v2 deleted"],
        "migrated": False,
        "deleted": True,
        "ready": False,
        "fixed_mask": 0,
    }


def test_sql_equals_states_every_combination() -> None:
    # A NULL rule_uid has no facts to vary, so it is one rule choice (None), not eleven.
    rule_choices = [None, *RULE_FACTS]
    combos = list(product(("v1", "v2"), range(64), (False, True), rule_choices))
    rows = [
        {
            "n": n,
            "alert_schema": schema,
            "problem_mask": mask,
            "checked": checked,
            "rule_uid": UIDS[name] if name else None,
        }
        for n, (schema, mask, checked, name) in enumerate(combos)
    ]
    config = load_sql_config()
    with connect(config, config.test_database) as db:
        db.execute(CREATE)
        db.execute(INSERT, {"rows": json.dumps(rows)})
        found = db.query(SELECT, {"facts": facts_json(rules_of_the_week())})

    assert [row["n"] for row in found] == list(range(len(combos)))
    disagree, buckets = [], set()
    for (schema, mask, checked, name), row in zip(combos, found, strict=True):
        rule = RULE_FACTS[name] if name else None
        alert = AlertFacts(schema, mask, checked)  # type: ignore[arg-type]
        bucket = (
            alert_lane(alert, rule)
            if schema == "v1"
            else v2_category(mask & ~(rule.fixed_mask if rule else 0), checked)
        )
        buckets.add(bucket)
        if (row["bucket"], bool(row["to_fix"])) != (bucket, to_fix(alert, rule)):
            disagree.append((schema, mask, checked, name, row["bucket"], row["to_fix"]))

    assert disagree == []
    assert len(found) == 2 * 64 * 2 * 12  # the table was whole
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
