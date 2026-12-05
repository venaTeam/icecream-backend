"""`facts_json` (no SQL), and the rules `tests/integration/test_lane_sql_agrees.py` runs through it."""

from __future__ import annotations

import json

from icecream.lane_sql import facts_json
from icecream.rules import RuleView, TeamRules
from icecream.states import RuleFacts, rule_state
from tests.test_team_rules import GRAFANA, live_of, snapshot, team

# What an alert's rule is. "default" is a rule that `facts_json` leaves out, as it leaves out no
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


def rules_of_the_week() -> TeamRules:
    """Real `TeamRules`, with the facts of RULE_FACTS (a build from Grafana can't make `ready` or
    `fixed_mask` yet, so the views are given)."""
    views = {
        UIDS[name]: RuleView(None, UIDS[name], facts, rule_state(facts, []), True)
        for name, facts in RULE_FACTS.items()
    }
    return TeamRules(views, team(), snapshot(), live_of(snapshot()), GRAFANA, {})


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
