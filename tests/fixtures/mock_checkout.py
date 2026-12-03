"""The Icecream mock's Checkout Platform team: its rules and 13 alerts, as the facts the lanes use.

Copied from `seedTeams()` in the mock's app.js (alerts-bi-design, branch backup/icecream-spec,
docs/mockups/icecream/app.js, lines 260-310). The mock's numbers for it: 13 alerts, 12 to fix,
107 cycles, 1,164 events. Only what the lanes read is kept; folders, labels and the like are not.
"""

from __future__ import annotations

import re
from typing import Literal, NamedTuple

from icecream.states import AlertFacts, Bit, RuleFacts

type Schema = Literal["v1", "v2"]


class MockRule(NamedTuple):
    uid: str
    title: str
    facts: RuleFacts


class MockAlert(NamedTuple):
    id: str
    rule: str  # the mock's rule id, a key of RULES
    facts: AlertFacts
    cycles: int
    events: int


def _rule(uid: str, title: str, schema: Schema = "v1", migrated: bool = False) -> MockRule:
    # No Checkout rule is deleted. The mock's `fixedDemo` on `restarts` only drives its Check fixed
    # demo, so `ready` and `fixed_mask` stay False and 0 (they wait for ICE-19).
    return MockRule(uid, title, RuleFacts(schema, migrated=migrated, deleted=False))


_BIT = {
    "Heartbeat": Bit.HEARTBEAT,
    "Hidden in panel": Bit.HIDDEN_IN_PANEL,
    "Generic message": Bit.GENERIC_MESSAGE,
    "Critical, no runbook": Bit.CRITICAL_NO_RUNBOOK,
    "Stuck": Bit.STUCK,
    "Flapping": Bit.FLAPPING,
}


def _alert(
    id: str,
    schema: Schema,
    problems: list[str],
    events: int,
    rule: str,
    cycles: int,
    pattern: str | None = None,
    checked: bool | None = None,
) -> MockAlert:
    # The mock keeps Stuck and Flapping in `pattern`, apart from `problems`; both are mask bits here.
    mask = 0
    for name in [*problems, *([pattern] if pattern else [])]:
        mask |= _BIT[name]
    # The mock marks only the unchecked alerts (`checked: false`); one without the key was checked.
    return MockAlert(id, rule, AlertFacts(schema, mask, checked is not False), cycles, events)


def _quiet(uid_title: str, kind: str) -> dict[str, MockRule]:
    # The mock's `quietRules`: rules that fired nothing. Its uid is the title, lowercased and hyphenated.
    uid = re.sub(r"[^a-z0-9]+", "-", uid_title.lower())
    if kind == "v2":
        return {"": _rule(uid, uid_title, "v2")}
    out = {"": _rule(uid, uid_title, migrated=kind == "migrated")}
    if kind == "migrated":  # a migrated rule also has its v2 copy, `<id>-v2`
        out["-v2"] = _rule(f"{uid}-v2", f"{uid_title}-v2", "v2")
    return out


_QUIET = [
    ("q1", "Checkout 5xx ratio", "v1"), ("q2", "Coupon service errors", "v1"),
    ("q3", "Cart abandon spike", "v1"), ("q4", "Checkout p50 latency", "migrated"),
    ("q5", "Refund failures", "v2"), ("q6", "API saturation", "v2"),
    ("q7", "Postgres replication lag", "v1"), ("q8", "Postgres connections", "migrated"),
    ("q9", "Redis memory", "v2"), ("q10", "Redis evictions", "v1"),
    ("q11", "Worker crash loop", "v1"), ("q12", "Job retries", "v2"),
    ("q13", "Dead letter queue", "migrated"), ("q14", "Payout delay", "v1"),
]  # fmt: skip

RULES: dict[str, MockRule] = {
    "lat": _rule("ckt-lat-p99", "Checkout latency p99"),
    "disk": _rule("pg-disk-usage", "Postgres disk usage > 90%"),
    "queue": _rule("settle-queue", "Settlement queue backlog"),
    "nodemem": _rule(
        "node-mem-pressure", "Node memory pressure"
    ),  # in a folder the team never added
    "restarts": _rule("cart-restarts", "Cart service restarts"),
    "err": _rule("pay-err-rate", "Payment error rate", migrated=True),
    "err-v2": _rule("pay-err-rate-v2", "Payment error rate-v2", "v2"),
    "cpu": _rule("apigw-cpu", "API gateway CPU", "v2"),
    **{
        f"{rid}{suffix}": rule
        for rid, title, kind in _QUIET
        for suffix, rule in _quiet(title, kind).items()
    },
}

ALERTS: list[MockAlert] = [
    _alert("c1", "v1", ["Heartbeat", "Hidden in panel"], 342, "disk", 1, "Stuck", checked=False),
    _alert("c2", "v1", ["Hidden in panel"], 201, "disk", 2, checked=False),
    _alert("c3", "v1", ["Generic message"], 118, "lat", 11),
    _alert("c4", "v1", ["Generic message"], 64, "lat", 9),
    _alert("c5", "v1", ["Generic message"], 57, "queue", 6),
    _alert("c11", "v1", ["Generic message"], 31, "queue", 4),
    _alert("c6", "v1", [], 140, "restarts", 28, "Flapping"),
    _alert("c14", "v1", [], 96, "q11", 19, "Flapping"),
    _alert("c12", "v1", [], 48, "nodemem", 5),
    _alert("c13", "v1", [], 22, "nodemem", 3),
    _alert("c7", "v1", [], 21, "err", 3),
    _alert("c8", "v1", [], 12, "disk", 2, checked=False),
    _alert("c9", "v2", ["Critical, no runbook"], 12, "cpu", 14, "Flapping"),
]
