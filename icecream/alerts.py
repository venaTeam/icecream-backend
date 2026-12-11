"""The Alerts screen (ICE-16; AL-1 to AL-4, WK-10, WK-11, GR-2): the chosen week's alerts, filtered,
searched and paged in SQL (`WeeklyReader.alerts_page`), with today's lanes (`lane_sql.py`), and the
alert page (PG-1 to PG-4), which opens one of them.

A list has no View filter: every listed rule (`named_rules`) is named, as a row's rule, a letter, a
search hit on a title, or a choice of the Rule filter. An alert whose rule is Deleted is shown
like one with no rule, and without its rule (WK-10). The alert page keeps the View check on its
rule's folder (GR-2).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, cast

from starlette.concurrency import run_in_threadpool

from icecream.actions.reads import open_rule
from icecream.contract.models import (
    AlertPage,
    AlertRef,
    AlertRow,
    AlertsPage,
    Category,
    FieldValue,
    RuleAlerts,
    RuleAlertsItem,
    RuleChoice,
    RuleRef,
    RuleRow,
    State,
)
from icecream.errors import ApiError
from icecream.grafana.access import FolderAccess
from icecream.grafana.rule_cache import LiveRule
from icecream.lane_sql import facts_json
from icecream.rules import FOLDER_ACCESS, TeamRules, listed, viewable
from icecream.states import PROBLEM_OF, PROBLEM_ORDER, PROBLEM_TAG, group_letters, shown_rule
from icecream.weekly import AlertFilters, AlertRecord, FiredRule, RuleGroup, Week, WeeklyReader

if TYPE_CHECKING:
    from icecream.deps import Caller, Services

ALERT_NOT_FOUND = "Alert not found."
# What one answer shows of a rule's alerts: enough to see a pattern, bounded for a page and the
# assistant's prompt alike.
RULE_ALERT_LIMIT = 20
ALERT_MESSAGE_CHARS = 300


async def rule_alerts(weekly: WeeklyReader, team_id: str, uid: str) -> RuleAlerts:
    """The rule's alerts in the team's newest published week, most events first (RP-2): the
    weekly run's, never live. The caller has made the View check on the rule's folder."""
    week = await run_in_threadpool(weekly.week, team_id, None)
    records = [] if week is None else await run_in_threadpool(weekly.rule_alerts, week.run_id, uid)
    return RuleAlerts(
        week_end=week.key if week else None,
        alerts=len(records),
        events=sum(r.events for r in records),
        shown=[
            RuleAlertsItem(
                alert_id=r.alert_id,
                # The text is the rule author's: cut, and data to the model like the rule itself.
                message=(r.message or "")[:ALERT_MESSAGE_CHARS],
                node_name=r.node_name,
                application=r.application,
                component=r.component,
                severity=r.severity,
                events=r.events,
                cycles=r.cycles,
                active_minutes=None if r.active_seconds is None else r.active_seconds // 60,
                first_seen=r.first_seen,
                last_seen=r.last_seen,
                problems=[name for bit, name in PROBLEM_OF.items() if r.problem_mask & bit],
                checked_by_weekly_review=r.checked,
            )
            for r in records[:RULE_ALERT_LIMIT]
        ],
    )


def named_rules(rules: TeamRules) -> set[str]:
    """The rules a row, a letter, a filter choice or a title search may name: the listed ones."""
    return {view.uid for view in listed(rules)}


def _letters(
    fired: Sequence[FiredRule], named: set[str]
) -> tuple[list[FiredRule], dict[str, tuple[str, int]]]:
    """The named rules that fired, loudest first, and the letter of each with several alerts with
    its alerts in the whole week (every application and filter: `fired` is the week's)."""
    lettered = sorted((r for r in fired if r.uid in named), key=lambda r: (-r.loudest, r.uid))
    counts = {r.uid: r.alerts for r in lettered}
    return lettered, {uid: (letter, counts[uid]) for uid, letter in group_letters(counts).items()}


def _row(
    alert: AlertRecord, bucket: str, rules: TeamRules, letters: Mapping[str, tuple[str, int]]
) -> AlertRow:
    """A row of the week; a rule that is not listed (Deleted) is not named."""
    uid = alert.rule_uid
    facts = rules.facts(uid) if uid is not None else None
    named = uid is not None and shown_rule(facts)  # a Deleted rule is shown without it (WK-10)
    letter, rule_alerts = (
        letters.get(uid, (None, None)) if named and uid is not None else (None, None)
    )
    v1 = alert.alert_schema == "v1"
    open_bits = alert.problem_mask & ~(facts.fixed_mask if facts else 0)
    return AlertRow(
        alert_id=alert.alert_id,
        message=alert.message or "",
        application=alert.application,
        node_name=alert.node_name,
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
        letter=letter,
        # AL-3: a v1 alert of a v1 rule that is not migrated or deleted.
        migratable=v1
        and facts is not None
        and facts.schema == "v1"
        and not facts.migrated
        and not facts.deleted,
        rule_alerts=rule_alerts,
    )


def alerts_page(
    weekly: WeeklyReader,
    rules: TeamRules,
    week: Week,
    filters: AlertFilters,
    applications: Sequence[str] = (),
) -> AlertsPage:
    """The page of the week's alerts. `filters.q` is trimmed here."""
    names = named_rules(rules)
    filters = replace(
        filters,
        q=(filters.q or "").strip() or None,
        # A rule not named (Deleted or unknown) is no choice: it matches no alert. A uid is never
        # empty (WK-11: an alert without one has no rule), so "" matches nothing.
        rule=filters.rule if filters.rule is None or filters.rule in names else "",
    )
    q = (filters.q or "").casefold()
    title_uids = [uid for uid in names if q and q in rules.title(uid).casefold()]
    problem_bits = sum(int(bit) for bit, tag in PROBLEM_TAG.items() if q and q in tag.casefold())
    rows, shown, found, fired, week_alerts = weekly.alerts_page(
        week.run_id,
        filters,
        facts_json(rules),
        json.dumps(title_uids),
        problem_bits,
    )
    lettered, letters = _letters(fired, names)
    fired_uids = {r.uid for r in lettered}
    choices = sorted(
        (
            RuleChoice(uid=v.uid, title=rules.title(v.uid), schema=v.facts.schema)
            for v in rules.views()
            if v.uid in fired_uids
        ),
        key=lambda ref: (ref.title.casefold(), ref.title, ref.uid),
    )
    return AlertsPage(
        week=week.ref(week.latest),
        applications=list(applications),
        rows=[_row(alert, bucket, rules, letters) for alert, bucket in rows],
        page=filters.page,
        visible=shown,
        found=found,
        rules=choices,
        week_alerts=week_alerts,
    )


def _set(value: str | None) -> str | None:
    """A value as it was set, verbatim; one that is blank is not set."""
    return value if value and value.strip() else None


def _fields(alert: AlertRecord, rule: LiveRule | None) -> list[FieldValue]:
    """The mock's `ALERT_FIELDS` (PG-3), in order. Severity is the live rule's, else the alert's;
    environment, impact and Runbook_url are the live rule's only, and unset for a rule that is
    gone or that the page doesn't name."""
    labels, notes = (rule.labels, rule.annotations) if rule else ({}, {})
    values = {
        "application": alert.application,
        "component": alert.component,
        "message": alert.message,
        "severity": _set(labels.get("severity")) or alert.severity,
        "node_name": alert.node_name,
        "environment": labels.get("environment"),
        "impact": notes.get("impact"),
        "Runbook_url": notes.get("Runbook_url"),
    }
    return [FieldValue(name=name, value=_set(value)) for name, value in values.items()]


async def alert_page(
    services: Services,
    caller: Caller,
    rules: TeamRules,
    groups: Sequence[RuleGroup],
    week: Week | None,
    alert_id: str,
) -> AlertPage:
    """One alert of the chosen week (PG-1 to PG-4); `groups` are that week's.

    404 `not_found` for an alert the week doesn't have, whoever's it is, and for an id that is not
    64 lowercase hex: one answer, so nothing tells another team's alert from an unknown one. 403
    `folder_access` for an alert whose rule the caller may not View in the folder Grafana has it in
    now (`open_rule`, one read), or one the team doesn't have (allow-list, GR-2), before anything of
    the alert but its rule's uid is used. An alert with no rule, whose rule is Deleted or that
    Grafana no longer has (but a Migrated original), is open to the team and has no rule, no
    siblings (PG-2) and none of the rule's fields (WK-10)."""
    if week is None:
        raise ApiError(404, "not_found", ALERT_NOT_FOUND)
    weekly = services.weekly
    found = await run_in_threadpool(weekly.alert, week.run_id, alert_id, facts_json(rules))
    if found is None:
        raise ApiError(404, "not_found", ALERT_NOT_FOUND)
    record, bucket = found
    uid = record.rule_uid
    view = None if uid is None else rules.view(uid)
    if uid is not None and view is None:
        raise ApiError(403, "folder_access", FOLDER_ACCESS)
    names: set[str] = set()
    siblings: list[AlertRef] = []
    fired: list[FiredRule] = []
    rule_row: RuleRow | None = None
    live: LiveRule | None = None
    if uid is not None and view is not None and shown_rule(view.facts):
        try:
            live, _raw = await open_rule(services, caller, uid, refused=FOLDER_ACCESS)
        except ApiError as exc:
            if exc.error != "rule_deleted":
                raise  # a Grafana 404 is no rule; a 403 or a failure is answered
    # Grafana has no rule, but a Migrated original keeps it, from the registry (WK-10, RS-3).
    if uid is not None and view is not None and (live is not None or view.state == "migrated"):
        folders = rules.folders_of(uid) | ({live.folder_uid} if live else set())
        may_view = await FolderAccess(services.admin, caller, services.view_cache).can_view_all(
            folders
        )
        if live is None and not viewable(may_view, view.folder_uid):
            raise ApiError(403, "folder_access", FOLDER_ACCESS)
        names = named_rules(rules)
        siblings, fired = await asyncio.gather(
            run_in_threadpool(weekly.siblings, week.run_id, record.alert_id, uid),
            run_in_threadpool(weekly.fired, week.run_id),
        )
        # The rule as it was just read: a rule outside the team's folders has its title and
        # folder only from that read.
        rule_row = rules.row(uid, groups, may_view=may_view)
        if live is not None:
            rule_row = rule_row.model_copy(
                update={"title": live.title, "folder": rules.folder_ref(live.folder_uid, may_view)}
            )
    row = _row(record, bucket, rules, _letters(fired, names)[1])
    return AlertPage(
        week=week.ref(week.latest),
        alert=row,
        active_seconds=record.active_seconds,
        first_seen=record.first_seen,
        last_seen=record.last_seen,
        node_name=record.node_name,
        severity=record.severity,
        key=record.key_field,
        rule=rule_row,
        siblings=siblings,
        fields=_fields(record, live),
        what_to_fix=row.problems,
    )
