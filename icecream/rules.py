"""A team's rules and the Rules screen (ICE-8; RU-1 to RU-4, RS-6, GR-2, LM-3).

`TeamRules` joins what the screens need of one team: the team's folders in Grafana (the team
cache's snapshot), the registry's migrations, Icecream's own deletes (`rule_changes`) and the
team's latest published week. It decides which rules are the team's and their today's state,
through `states.py`, so every screen reads the same state. A rule that fired from outside the
team's folders is named from its newest alert (`label_of`), with no read of Grafana. `rules_page`
and `rule_page` are the Rules screen's and the rule page's answers, pure: the routes gather their
inputs (`load_team_rules`).

A list has no View filter (Yarin, 2026-12-05): every row shows its title (`NO_VIEW_CHECK`). An
opened rule keeps it, as an allow-list (GR-2): its title, a `copy_of` and any title the registry
holds are shown only when `may_view` says True for the rule's folder. A folder that is unknown
(None), missing from `may_view` or answered False shows its UID, never its title, and a rule that
is a copy of, or copied to, such a rule shows that rule by its UID (or not at all, for `copy_of`).
An org Admin may View every folder, so for them a folder that is unknown (None) is viewable too.
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import TYPE_CHECKING, Literal

from starlette.concurrency import run_in_threadpool

from icecream.contract.models import (
    FolderRef,
    FolderSection,
    MigrationInfo,
    NameValue,
    RuleAlert,
    RulePage,
    RuleRef,
    RuleRow,
    RulesPage,
    State,
    TeamSummary,
)
from icecream.errors import ApiError
from icecream.grafana.access import FolderViews
from icecream.grafana.rule_cache import LiveRule, Snapshot
from icecream.links import LinkedTeam, rule_owner
from icecream.registry.live import LiveMigrations, live_migrations, migration_ref
from icecream.registry.store import MigrationRow
from icecream.standard import v2_operator
from icecream.states import (
    PROBLEM_OF,
    PROBLEM_ORDER,
    STATE_ORDER,
    V2_STATE_OF,
    AlertFacts,
    RuleFacts,
    alert_lane,
    elsewhere,
    rule_state,
    shown_rule,
    v2_category,
)
from icecream.teams import TeamRecord
from icecream.urls import folder_url, rule_view_url
from icecream.weekly import AlertRecord, RuleGroup, RuleLabel, Week, label_of

if TYPE_CHECKING:
    from icecream.deps import Services

RULE_NOT_FOUND = "Rule not found."
RULE_DELETED = "This rule was deleted."
FOLDER_ACCESS = "Some details require Grafana folder access."
# What a list passes for the caller's View: every folder (a list has no View filter).
NO_VIEW_CHECK = FolderViews({}, admin=True)


@dataclass(frozen=True)
class RuleView:
    """One of the team's rules. `rule` is None for a rule the team's folders don't hold (it lives
    elsewhere, or is gone); `folder_uid` is then the registry's, when the record says where the
    original was (`_original_folder`), else None."""

    rule: LiveRule | None
    uid: str
    facts: RuleFacts
    state: State
    in_team_folder: bool
    folder_uid: str | None = None


def viewable(may_view: Mapping[str, bool], folder_uid: str | None) -> bool:
    """Only a folder that is known and that Grafana said yes to: fail closed. An org Admin may
    View every folder, so for them one that is unknown (None) counts as viewable too."""
    if isinstance(may_view, FolderViews) and may_view.admin:
        return True
    return folder_uid is not None and may_view.get(folder_uid) is True


# A registry row's `folder_uid` is the original's folder for a clone-and-delete (its source) and a
# seed (the folder scanned), but the copy's for a plain clone, a create and an assistant clone
# (the destination).
_ORIGINAL_FOLDER_VIA = ("clone-and-delete", "seed")


def _original_folder(record: MigrationRow) -> str | None:
    """Where the original of this record was, when the record says: else unknown (None)."""
    return record.folder_uid if record.created_via in _ORIGINAL_FOLDER_VIA else None


def gone_uids(
    team: TeamRecord, snapshot: Snapshot, rows: Collection[MigrationRow], deleted: Collection[str]
) -> set[str]:
    """The rules that are Deleted when the snapshot doesn't hold them: those Icecream deleted
    (`deleted`, from `rule_changes`, and the originals of a clone-and-delete), and, unless the
    snapshot is stale, those the registry places in one of the team's folders. Any other rule the
    snapshot doesn't hold may live in another folder: it is not Deleted."""
    gone = set(deleted) | {r.original_uid for r in rows if r.deleted_original and r.original_uid}
    if not snapshot.stale:
        folders = set(team.folder_uids)
        for row in rows:
            if row.folder_uid not in folders:
                continue
            # The record's folder is its copy's for a clone or a create. For a clone-and-delete
            # and a seed it is the original's, and the copy's too: a seed pairs one folder's
            # rules, and migrate's default destination is the original's folder.
            # shortcut: a clone-and-delete into another chosen folder is placed in its source's
            # too, as no record keeps its destination; record it if teams choose one.
            if row.created_uid:
                gone.add(row.created_uid)
            if row.created_via in _ORIGINAL_FOLDER_VIA and row.original_uid:
                gone.add(row.original_uid)
    return gone - snapshot.rules.keys()


def team_uids(
    team: TeamRecord,
    snapshot: Snapshot,
    latest: Sequence[RuleGroup],
    made_here: Collection[str],
    extra: Collection[str] = (),
) -> list[str]:
    """The uids of the team's rules (RU-1, RU-2): the rules in its folders (quiet ones too), those
    that fired in its latest week or are in `extra`, and those recorded with its id (also before
    they fire); last, sorted, those of them that the snapshot doesn't hold.
    An alert without a rule uid has no rule (WK-11). `load_team_rules` puts the chosen week's fired
    uids, the opened rules and the originals of the team's live migrations in `extra`; the states
    still come from the latest week only."""
    folders = set(team.folder_uids)
    named = {g.rule_uid for g in latest if g.rule_uid is not None} | set(extra) | set(made_here)
    uids = [
        uid for uid, rule in snapshot.rules.items() if rule.folder_uid in folders or uid in named
    ]
    return [*uids, *sorted(uid for uid in named if uid not in snapshot.rules)]


def _alerts(facts: RuleFacts, groups: Sequence[RuleGroup]) -> list[AlertFacts]:
    # A v1 rule has lanes only for its v1 alerts; a v2 rule's alerts all have categories.
    return [
        AlertFacts(g.schema, g.mask, g.checked)
        for g in groups
        if facts.schema == "v2" or g.schema == "v1"
    ]


def _alert_state(schema: Literal["v1", "v2"], mask: int, checked: bool, facts: RuleFacts) -> State:
    """The lane (v1) or category (v2) of an alert, as a state."""
    if schema == "v1":
        return alert_lane(AlertFacts("v1", mask, checked), facts)
    return V2_STATE_OF[v2_category(mask & ~facts.fixed_mask, checked)]


class TeamRules:
    """The team's rules, each with its facts and today's state (RS-6)."""

    def __init__(
        self,
        views: Mapping[str, RuleView],
        snapshot: Snapshot,
        live: LiveMigrations,
        grafana_url: str,
        labels: Mapping[str, RuleLabel],
    ) -> None:
        self._views = views
        self._snapshot = snapshot
        self._live = live
        self._grafana_url = grafana_url
        self._labels = labels

    @classmethod
    def build(
        cls,
        team: TeamRecord,
        snapshot: Snapshot,
        live: LiveMigrations,
        latest: Sequence[RuleGroup],
        made_here: Collection[str],
        *,
        grafana_url: str,
        uids: Sequence[str] | None = None,
        gone: Collection[str] = (),
        labels: Mapping[str, RuleLabel] | None = None,
    ) -> TeamRules:
        """`latest` is the latest published week's groups: they decide the state (none: no alerts).
        `grafana_url` makes the rules' and folders' links. `uids` is `team_uids(...)` when the
        caller has it already. `gone` is `gone_uids(...)`, `labels` the chosen week's
        `rule_labels` of the fired rules the snapshot doesn't hold."""
        fired: defaultdict[str, list[RuleGroup]] = defaultdict(list)
        for group in latest:
            if group.rule_uid is not None:
                fired[group.rule_uid].append(group)
        folders = set(team.folder_uids)
        views: dict[str, RuleView] = {}
        for uid in team_uids(team, snapshot, latest, made_here) if uids is None else uids:
            rule, registry, groups = snapshot.rules.get(uid), live.migrated.get(uid), fired[uid]
            facts = RuleFacts(
                # What Icecream made is v2 (a copy or a new rule), wherever it is.
                schema=rule.schema if rule else "v2" if uid in made_here else _schema_of(groups),
                migrated=registry is not None,
                deleted=rule is None and uid in gone,
                cant_fire=bool(rule and rule.cant_fire),
            )
            folder_uid = (
                rule.folder_uid if rule else _original_folder(registry) if registry else None
            )
            views[uid] = RuleView(
                rule,
                uid,
                facts,
                rule_state(facts, _alerts(facts, groups)),
                folder_uid in folders,
                folder_uid,
            )
        return cls(views, snapshot, live, grafana_url, labels or {})

    def facts(self, uid: str) -> RuleFacts | None:
        view = self._views.get(uid)
        return view.facts if view else None

    def state(self, uid: str) -> State:
        """Today's state of one of the team's rules; a uid that isn't one raises `KeyError`."""
        return self._views[uid].state

    def views(self) -> list[RuleView]:
        """Every rule of the team, deleted ones too (`shown_rule` tells which are listed)."""
        return list(self._views.values())

    def view(self, uid: str) -> RuleView | None:
        """One of the team's rules, deleted or not; None for a uid that isn't one."""
        return self._views.get(uid)

    def in_folders(self) -> set[str]:
        """The rules in the team's folders with their originals and live copies: none that is the
        team's only because it fired in its week from another team's folder."""
        own = {view.uid for view in self._views.values() if view.in_team_folder}
        records = [
            r
            for uid in own
            for r in (self._live.copy_of.get(uid), self._live.migrated.get(uid))
            if r
        ]
        return own | {uid for r in records for uid in (r.original_uid, r.created_uid) if uid}

    def is_copy(self, uid: str) -> bool:
        """A live copy made from another rule: the Rules tab number leaves it out."""
        return uid in self._live.copy_of

    def folder_ref(self, uid: str, may_view: Mapping[str, bool]) -> FolderRef:
        """The folder; its title only when the caller may View it, else its UID."""
        title = self._snapshot.folders.get(uid, uid) if viewable(may_view, uid) else uid
        return FolderRef(uid=uid, title=title, url=folder_url(self._grafana_url, uid))

    def _title(self, uid: str, registry_title: str | None) -> str:
        """The live rule's title, else the registry's (Grafana's title when it was migrated),
        else its newest alert's (`label_of`), else the uid: never blank."""
        rule, label = self._snapshot.rules.get(uid), self._labels.get(uid)
        return (
            (rule.title if rule else None)
            or registry_title
            or (label_of(label) if label else None)
            or uid
        )

    def title(self, uid: str) -> str:
        """The rule's shown title: the live one, else the registry's (a migrated original's, or
        a copy's or made rule's), else its newest alert's, else the uid."""
        if record := self._live.migrated.get(uid):
            return self._title(uid, record.original_title)
        made = self._live.copy_of.get(uid) or self._live.made.get(uid)
        return self._title(uid, made.created_title if made else None)

    def _original(self, uid: str) -> tuple[str, str, str | None] | None:
        """For a copy: its original's uid, title and folder."""
        record = self._live.copy_of.get(uid)
        if record is None or record.original_uid is None:
            return None
        original = record.original_uid
        rule = self._snapshot.rules.get(original)
        return (
            original,
            self._title(original, record.original_title),
            rule.folder_uid if rule else _original_folder(record),
        )

    def _copy(self, record: MigrationRow) -> tuple[str, str, str | None]:
        """For a migrated rule: its live copy's uid, title and folder."""
        copy = record.created_uid or ""  # a record `live_migrations` kept has a live copy
        rule = self._snapshot.rules.get(copy)
        return copy, self._title(copy, record.created_title), rule.folder_uid if rule else None

    def folders_of(self, uid: str) -> set[str]:
        """The folders whose View decides what one listed rule shows: its own, its original's and
        its copy's. Empty for a rule that isn't the team's or is deleted."""
        view = self._views.get(uid)
        if view is None or view.state == "deleted":
            return set()
        found = [view.folder_uid]
        if original := self._original(uid):
            found.append(original[2])
        if record := self._live.migrated.get(uid):
            found.append(self._copy(record)[2])
        return {folder for folder in found if folder}

    def row(
        self,
        uid: str,
        groups: Sequence[RuleGroup],
        *,
        may_view: Mapping[str, bool],
        owner: TeamSummary | None = None,
    ) -> RuleRow:
        """The rule as a row. Alerts and problems are those of `groups` (any week's); the state
        is today's whatever the week (RS-6). A title, here or in a reference to another rule, is
        given only for a rule whose folder `may_view` allows; else it is the rule's UID. `owner` is
        the linked LVL3 team that owns the rule, when the page says so."""
        view = self._views[uid]
        facts = view.facts
        mine = [g for g in groups if g.rule_uid == uid]
        open_bits = facts.bits
        for g in mine:
            open_bits |= g.mask & ~facts.fixed_mask
        lanes = [
            state
            for g in mine
            for state in [_alert_state(g.schema, g.mask, g.checked, facts)] * g.alerts
        ]

        record = self._live.migrated.get(uid)
        migrated = None
        if record is not None and view.state == "migrated":
            copy, title, folder = self._copy(record)
            migrated = migration_ref(record, title if viewable(may_view, folder) else copy)
        original = self._original(uid)
        copy_of = None
        if original and viewable(may_view, original[2]):
            copy_of = RuleRef(uid=original[0], title=original[1])

        label = self._labels.get(uid)
        return RuleRow(
            uid=uid,
            title=self.title(uid) if viewable(may_view, view.folder_uid) else uid,
            schema=facts.schema,
            state=view.state,
            problems=[PROBLEM_OF[bit] for bit in PROBLEM_ORDER if open_bits & bit],
            alerts=sum(g.alerts for g in mine),
            url=rule_view_url(self._grafana_url, uid),
            migrated=migrated,
            folder=self.folder_ref(view.folder_uid, may_view) if view.folder_uid else None,
            copy_of=copy_of,
            new=uid in self._live.created_new,
            elsewhere=elsewhere(view.state, lanes),
            checked=all(g.checked for g in mine),
            application=label.application if label else None,
            component=label.component if label else None,
            owner=owner,
        )


def _schema_of(groups: Sequence[RuleGroup]) -> Literal["v1", "v2"]:
    """A gone rule has no schema but its alerts'."""
    return "v2" if groups and all(g.schema == "v2" for g in groups) else "v1"


def listed(rules: TeamRules) -> list[RuleView]:
    """The rules a screen lists: a deleted rule is not (WK-10), a v2 rule whose copy lives too."""
    return [view for view in rules.views() if shown_rule(view.facts)]


def rule_count(rules: TeamRules) -> int:
    """The Rules tab number: every listed rule but the copies."""
    return sum(not rules.is_copy(view.uid) for view in listed(rules))


def state_counts(rules: TeamRules) -> dict[State, int]:
    """How many listed rules are in each state today: the Rules counts and the Overview's
    "rules in this state now". Copies are counted, as the mock does."""
    return dict(Counter(view.state for view in listed(rules)))


def rules_page(
    team: TeamRecord,
    rules: TeamRules,
    groups: Sequence[RuleGroup],
    snapshot: Snapshot,
    state: State | Literal["all"] | None = None,
    l3: Sequence[LinkedTeam] = (),
) -> RulesPage:
    """The Rules screen: **Not in your folders** first, when it has rules (RU-1), by application
    then title, then a section for each of the team's folders in its order, even one with no rules
    (RU-7), by state then title. `groups` are the chosen week's. No View filter: only `state`
    leaves rows out. Copies are listed but not counted in the tab number or the section numbers.
    `l3` are the team's linked LVL3 teams: a row in a folder one of them also lists names it as
    its owner (`rule_owner`: the first by name, and only when its link covers the rule)."""
    shown = listed(rules)

    by_rule: defaultdict[str, list[RuleGroup]] = defaultdict(list)  # one pass, not one a row
    for group in groups:
        if group.rule_uid is not None:
            by_rule[group.rule_uid].append(group)

    def section(folder: FolderRef | None, members: list[RuleView]) -> FolderSection:
        board = [view for view in members if not rules.is_copy(view.uid)]

        def owner(view: RuleView) -> TeamSummary | None:
            if folder is None or view.rule is None:
                return None
            found = rule_owner(folder.uid, view.rule.labels, l3)
            return found.team.summary() if found else None

        rows = [
            rules.row(view.uid, by_rule[view.uid], may_view=NO_VIEW_CHECK, owner=owner(view))
            for view in members
            if state in (None, "all", view.state)
        ]
        if folder is None:
            rows.sort(key=lambda r: (r.application or "", r.title.casefold(), r.title, r.uid))
        else:
            rows.sort(
                key=lambda r: (STATE_ORDER.index(r.state), r.title.casefold(), r.title, r.uid)
            )
        return FolderSection(
            folder=folder,
            v1_left=sum(v.facts.schema == "v1" and not v.facts.migrated for v in board),
            migrated=sum(v.state == "migrated" for v in board),
            v2=sum(v.facts.schema == "v2" for v in board),
            rules=rows,
        )

    outside = [view for view in shown if not view.in_team_folder]
    sections = [section(None, outside)] if outside else []
    sections += [
        section(
            rules.folder_ref(folder.uid, NO_VIEW_CHECK),
            [view for view in shown if view.folder_uid == folder.uid],
        )
        for folder in team.folders
    ]
    return RulesPage(
        as_of=snapshot.as_of,
        stale=snapshot.stale,
        counts=state_counts(rules),
        sections=sections,
        rule_count=rule_count(rules),
    )


async def load_team_rules(
    services: Services,
    team: TeamRecord,
    week: date | None,
    app: str | None = None,
    *,
    opened: LiveRule | None = None,
    opened_folder: Sequence[LiveRule] = (),
    missing: Collection[str] = (),
) -> tuple[TeamRules, Snapshot, list[RuleGroup], Week | None]:
    """What the Rules screen, the rule page and the Overview all start from: the team's rules with
    today's states, the team's snapshot, and the groups of the chosen week with that week (None
    when the team has none), so a page reads the week it was built from and no other.

    `app` filters the chosen week's groups only: the states stay those of the unfiltered latest
    week (RS-6), and so do the team's rules. A rule of the chosen week is the team's though it
    fired in no later week or sits in no folder of the team, and so is the original of one of its
    live migrations, even deleted with it (WK-10, RS-3). `opened` is a rule a page opened, and
    `opened_folder` the rules of another folder the folder page opened: the team's with the team's
    state today, though they may not be the team's (A12). The returned snapshot holds them too.
    `missing` are copies Grafana just answered 404 for (`live_copy`): their originals are not
    Migrated, wherever the copies were."""
    # Grafana (the team's folders), the weeks' groups and the registry's own rules at once.
    snapshot, (latest, chosen, chosen_week), made_here, migrations = await asyncio.gather(
        services.rule_cache.snapshot(team),
        run_in_threadpool(services.weekly.latest_and_chosen_groups, team.team_id, week, app),
        run_in_threadpool(services.registry.created_by_team, team.team_id),
        run_in_threadpool(services.registry.originals_of_team, team.team_id, team.folder_uids),
    )
    shown = [*opened_folder, *([opened] if opened else [])]
    if shown:
        snapshot = replace(snapshot, rules={**snapshot.rules, **{r.uid: r for r in shown}})
    made = frozenset(made_here)
    # The numbers of rules are live (OV-5), so the filter does not decide which rules there are:
    # with one, `chosen` holds one application's rules only, and the week's own are read again.
    fired = (
        await run_in_threadpool(services.weekly.rule_uids, chosen_week.run_id)
        if app is not None and chosen_week is not None
        else [g.rule_uid for g in chosen if g.rule_uid is not None]
    )
    named = {*fired, *(rule.uid for rule in shown)}
    # Only a fired rule the snapshot doesn't hold is named from its alerts, read beside the
    # registry's reads below. shortcut: the chosen week's labels only, so on an older week a rule
    # that fired only in the latest one is named by its uid; read the latest's too if teams open
    # old weeks' Rules screen.
    unnamed = {uid for uid in fired if uid not in snapshot.rules}
    labels_read = asyncio.ensure_future(
        run_in_threadpool(services.weekly.rule_labels, chosen_week.run_id, unnamed)
        if chosen_week is not None and unnamed
        else asyncio.sleep(0, {})
    )
    # The originals of the team's migrations whose copy may live: Icecream's deletes are read below.
    maybe_gone = gone_uids(team, snapshot, migrations, ())
    originals = {
        row.original_uid
        for row in migrations
        if row.original_uid is not None and row.created_uid not in maybe_gone
    }
    uids = team_uids(team, snapshot, latest, made, named | originals)
    rows = await run_in_threadpool(services.registry.migrations_for, uids)
    unheld = {
        uid
        for uid in (*uids, *(row.created_uid for row in rows))
        if uid is not None and uid not in snapshot.rules
    }
    deleted = (
        await run_in_threadpool(services.rule_changes.deleted_uids, unheld) if unheld else set()
    )
    gone = gone_uids(team, snapshot, rows, deleted) | set(missing)
    # A copy the snapshot holds is live; one it doesn't may live in another folder, unless gone.
    live = live_migrations(rows, {row.created_uid for row in rows if row.created_uid} - gone)
    # An original that is the team's only through a copy that turned out gone is not.
    others = originals - named - {g.rule_uid for g in latest} - snapshot.rules.keys()
    uids = [uid for uid in uids if uid not in others or uid in live.migrated]
    labels: Mapping[str, RuleLabel] = await labels_read
    rules = TeamRules.build(
        team,
        snapshot,
        live,
        latest,
        made,
        grafana_url=services.settings.grafana_url,
        uids=uids,
        gone=gone,
        labels=labels,
    )
    return rules, snapshot, chosen, chosen_week


def _labels(rule: LiveRule | None) -> list[NameValue]:
    """The live rule's labels of the page, the set ones only, in this order (RP-4). A rule that is
    gone has none. Verbatim: the page escapes them."""
    if rule is None:
        return []
    v2 = rule.schema == "v2"
    kind = "component" if v2 else "object"
    shown = [
        ("application", rule.labels.get("application")),
        (kind, rule.labels.get(kind)),
        ("severity", rule.labels.get("severity")),
        ("site", rule.labels.get("site")),
        ("environment", rule.labels.get("environment")),
        ("message", rule.annotations.get("message")),
        ("operator", v2_operator(rule.labels) if v2 else rule.labels.get("operator")),
    ]
    return [NameValue(name=name, value=value) for name, value in shown if value and value.strip()]


def _rule_alert(alert: AlertRecord, facts: RuleFacts) -> RuleAlert:
    """A v1 alert carries its lane, a v2 alert its category."""
    v1, mask = alert.alert_schema == "v1", alert.problem_mask
    return RuleAlert(
        alert_id=alert.alert_id,
        message=alert.message or "",
        application=alert.application,
        component=alert.component or "",
        lane=alert_lane(AlertFacts("v1", mask, alert.checked), facts) if v1 else None,
        category=None if v1 else v2_category(mask & ~facts.fixed_mask, alert.checked),
        cycles=alert.cycles,
        events=alert.events,
    )


def rule_page(
    rules: TeamRules,
    uid: str,
    groups: Sequence[RuleGroup],
    alerts: Sequence[AlertRecord],
    snapshot: Snapshot,
    may_view: Mapping[str, bool],
) -> RulePage:
    """The page of one of the team's rules. `groups` and `alerts` are the chosen week's, `alerts`
    those of this rule, most events first; `may_view` has an answer for `rules.folders_of(uid)`.

    404 `not_found` for a rule that is not the team's, 404 `rule_deleted` for one that fired and is
    Deleted, 403 `folder_access` unless the caller may View the rule's folder (GR-2). Nothing of
    the rule, its labels least of all, is read before that check."""
    view = rules.view(uid)
    if view is None:
        raise ApiError(404, "not_found", RULE_NOT_FOUND)
    if view.state == "deleted":
        raise ApiError(404, "rule_deleted", RULE_DELETED)
    if not viewable(may_view, view.folder_uid):
        raise ApiError(403, "folder_access", FOLDER_ACCESS)
    row = rules.row(uid, groups, may_view=may_view)
    return RulePage(
        rule=row,
        labels=_labels(view.rule),
        alerts=[_rule_alert(alert, view.facts) for alert in alerts],
        what_to_fix=row.problems,
        migration=MigrationInfo(migrated=row.migrated, original=row.copy_of, new=row.new),
        as_of=snapshot.as_of,
        stale=snapshot.stale,
    )
