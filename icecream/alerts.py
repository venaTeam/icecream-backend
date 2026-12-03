"""The Alerts screen (ICE-16; AL-1 to AL-4, WK-10, WK-11, GR-2): the chosen week's alerts, filtered,
searched and paged in SQL (`WeeklyReader.alerts_page`), with today's lanes (`lane_sql.py`).

Visibility is an allow-list: only the rules the caller may View (`viewable_uids`) are named
anywhere, as a row's rule, a letter, a search hit on a title, or a choice of the Rule filter. The
letters are given over those rules only, so their sequence doesn't tell a hidden rule is there.
An alert whose rule is Deleted is shown to everyone, like one with no rule, and without its rule
(WK-10): the Overview's "Rule deleted" box has rows behind it whatever the caller may View.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import cast

from icecream.contract.models import AlertRow, AlertsPage, Category, RuleRef, State
from icecream.lane_sql import facts_json
from icecream.rules import TeamRules, omitted_folders, viewable_uids
from icecream.states import PROBLEM_OF, PROBLEM_ORDER, PROBLEM_TAG, group_letters, shown_rule
from icecream.teams import TeamRecord
from icecream.weekly import AlertFilters, AlertRecord, Week, WeeklyReader


def _row(alert: AlertRecord, bucket: str, rules: TeamRules, letters: Mapping[str, str]) -> AlertRow:
    """A row the SQL let through: its rule, if any, is one the caller may View."""
    uid = alert.rule_uid
    facts = rules.facts(uid) if uid is not None else None
    named = uid is not None and shown_rule(facts)  # a Deleted rule is shown without it (WK-10)
    v1 = alert.alert_schema == "v1"
    open_bits = alert.problem_mask & ~(facts.fixed_mask if facts else 0)
    return AlertRow(
        alert_id=alert.alert_id,
        message=alert.message or "",
        application=alert.application,
        component=alert.component or "",
        schema=alert.alert_schema,
        lane=cast(State, bucket) if v1 else None,
        category=None if v1 else cast(Category, bucket),
        problems=[PROBLEM_OF[bit] for bit in PROBLEM_ORDER if open_bits & bit],
        checked=alert.checked,
        cycles=alert.cycles,
        events=alert.events,
        rule=RuleRef(uid=uid, title=rules.title(uid)) if named and uid is not None else None,
        no_rule=uid is None,
        rule_migrated=bool(facts and facts.migrated),
        rule_deleted=facts is not None and not named,
        letter=letters.get(uid) if named and uid is not None else None,
        # AL-3: a v1 alert of a v1 rule that is not migrated or deleted.
        migratable=v1
        and facts is not None
        and facts.schema == "v1"
        and not facts.migrated
        and not facts.deleted,
    )


def alerts_page(
    weekly: WeeklyReader,
    team: TeamRecord,
    rules: TeamRules,
    week: Week,
    filters: AlertFilters,
    may_view: Mapping[str, bool],
    applications: Sequence[str] = (),
) -> AlertsPage:
    """The page of the week's alerts. `may_view` has an answer for each of `rules.folders`;
    `filters.q` is trimmed here."""
    viewable = viewable_uids(rules, may_view)
    # The rules a row, a letter, a filter choice or a title search may name: viewable, not Deleted.
    named = {uid for uid in viewable if shown_rule(rules.facts(uid))}
    # The rows shown: those of the rules named, and those of Deleted rules, shown without them.
    visible = sorted(named | {v.uid for v in rules.views() if not shown_rule(v.facts)})
    filters = replace(
        filters,
        q=(filters.q or "").strip() or None,
        # A rule not named (hidden, Deleted or unknown) is no choice: it matches no alert. A uid
        # is never empty (WK-11: an alert without one has no rule), so "" matches nothing.
        rule=filters.rule if filters.rule is None or filters.rule in named else "",
    )
    q = (filters.q or "").casefold()
    title_uids = [uid for uid in named if q and q in rules.title(uid).casefold()]
    problem_bits = sum(int(bit) for bit, tag in PROBLEM_TAG.items() if q and q in tag.casefold())
    rows, shown, found, fired = weekly.alerts_page(
        week.run_id,
        filters,
        facts_json(rules),
        json.dumps(visible),
        json.dumps(title_uids),
        problem_bits,
    )
    lettered = sorted((r for r in fired if r.uid in named), key=lambda r: (-r.loudest, r.uid))
    letters = group_letters({r.uid: r.alerts for r in lettered})
    choices = sorted(
        (RuleRef(uid=r.uid, title=rules.title(r.uid)) for r in lettered),
        key=lambda ref: (ref.title.casefold(), ref.title, ref.uid),
    )
    return AlertsPage(
        week=week.ref(week.latest),
        applications=list(applications),
        rows=[_row(alert, bucket, rules, letters) for alert, bucket in rows],
        page=filters.page,
        visible=shown,
        found=found,
        omitted_folders=omitted_folders(team, rules, may_view),
        rules=choices,
    )
