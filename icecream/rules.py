"""A team's rules and the Rules screen (ICE-8; RU-1 to RU-4, RS-6, GR-2, LM-3).

`TeamRules` joins what the screens need of one team: Grafana's rules (the rule cache's snapshot),
the registry's live migrations and the team's latest published week. It decides which rules are
the team's and their today's state, through `states.py`, so every screen reads the same state.
`rules_page` is the Rules screen's answer, pure: the route gathers its inputs.

A folder the caller can't View shows its UID, never its title, and its rules are left out of the
rows (and a rule that is a copy of, or copied to, a rule behind such a folder shows that rule by
its UID): `hidden` names those folders.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from icecream.contract.models import (
    FolderRef,
    FolderSection,
    RuleRef,
    RuleRow,
    RulesPage,
    State,
)
from icecream.grafana.rule_cache import LiveRule, Snapshot
from icecream.registry.live import LiveMigrations, migration_ref
from icecream.registry.store import MigrationRow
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
    v2_category,
)
from icecream.teams import TeamRecord
from icecream.urls import folder_url, rule_view_url
from icecream.weekly import RuleGroup


@dataclass(frozen=True)
class RuleView:
    """One of the team's rules. `rule` is None for a rule Grafana no longer has (or, with a stale
    snapshot, doesn't list); `folder_uid` is then the registry's, if it has one."""

    rule: LiveRule | None
    uid: str
    facts: RuleFacts
    state: State
    in_team_folder: bool
    folder_uid: str | None = None


def team_uids(
    team: TeamRecord,
    snapshot: Snapshot,
    latest: Sequence[RuleGroup],
    made_here: Collection[str],
) -> list[str]:
    """The uids of the team's rules (RU-1, RU-2): the live rules in its folders, those that fired
    in its latest week, those recorded with its id (also before they fire), and the rules that
    fired and are gone. An alert without a rule uid has no rule (WK-11)."""
    folders = set(team.folder_uids)
    fired = {g.rule_uid for g in latest if g.rule_uid is not None}
    uids = [
        uid
        for uid, rule in snapshot.rules.items()
        if rule.folder_uid in folders or uid in fired or uid in made_here
    ]
    return [*uids, *sorted(uid for uid in fired if uid not in snapshot.rules)]


def _alerts(facts: RuleFacts, groups: Sequence[RuleGroup]) -> list[AlertFacts]:
    # A v1 rule has lanes only for its v1 alerts; a v2 rule's alerts all have categories.
    return [
        AlertFacts(g.schema, g.mask, g.checked)
        for g in groups
        if facts.schema == "v2" or g.schema == "v1"
    ]


def _alert_state(group: RuleGroup, facts: RuleFacts) -> State:
    """The lane (v1) or category (v2) of each alert of the group."""
    if group.schema == "v1":
        return alert_lane(AlertFacts("v1", group.mask, group.checked), facts)
    category = v2_category(group.mask & ~facts.fixed_mask, group.checked)
    return V2_STATE_OF[category]


class TeamRules:
    """The team's rules, each with its facts and today's state (RS-6)."""

    def __init__(
        self,
        views: Mapping[str, RuleView],
        team: TeamRecord,
        snapshot: Snapshot,
        live: LiveMigrations,
        grafana_url: str,
    ) -> None:
        self._views = views
        self._team = team
        self._snapshot = snapshot
        self._live = live
        self._grafana_url = grafana_url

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
    ) -> TeamRules:
        """`latest` is the latest published week's groups: they decide the state (none: no alerts).
        `grafana_url` makes the rules' and folders' links."""
        fired: defaultdict[str, list[RuleGroup]] = defaultdict(list)
        for group in latest:
            if group.rule_uid is not None:
                fired[group.rule_uid].append(group)
        folders = set(team.folder_uids)
        views: dict[str, RuleView] = {}
        for uid in team_uids(team, snapshot, latest, made_here):
            rule, registry, groups = snapshot.rules.get(uid), live.migrated.get(uid), fired[uid]
            facts = RuleFacts(
                schema=rule.schema if rule else _schema_of(groups),
                migrated=registry is not None,
                # With the list stale, a missing rule may just be newer than it (LM-3).
                deleted=rule is None and not snapshot.stale,
            )
            folder_uid = rule.folder_uid if rule else registry.folder_uid if registry else None
            views[uid] = RuleView(
                rule,
                uid,
                facts,
                rule_state(facts, _alerts(facts, groups)),
                folder_uid in folders,
                folder_uid,
            )
        return cls(views, team, snapshot, live, grafana_url)

    def facts(self, uid: str) -> RuleFacts | None:
        view = self._views.get(uid)
        return view.facts if view else None

    def state(self, uid: str) -> State:
        """Today's state of one of the team's rules; a uid that isn't one raises `KeyError`."""
        return self._views[uid].state

    def views(self) -> list[RuleView]:
        """Every rule of the team, deleted ones too (`shown_rule` tells which are listed)."""
        return list(self._views.values())

    def is_copy(self, uid: str) -> bool:
        """A live copy made from another rule: the Rules tab number leaves it out."""
        return uid in self._live.copy_of

    def folder_ref(self, uid: str, hidden: Collection[str] = ()) -> FolderRef:
        title = uid if uid in hidden else self._snapshot.folders.get(uid, uid)
        return FolderRef(uid=uid, title=title, url=folder_url(self._grafana_url, uid))

    def _title(self, uid: str, registry_title: str | None) -> str:
        """The live rule's title, else the registry's, else the uid: never blank."""
        rule = self._snapshot.rules.get(uid)
        return (rule.title if rule else None) or registry_title or uid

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
            rule.folder_uid if rule else record.folder_uid,
        )

    def _copy(self, record: MigrationRow) -> tuple[str, str, str | None]:
        """For a migrated rule: its live copy's uid, title and folder."""
        copy = record.created_uid or ""  # a record `live_migrations` kept has a live copy
        rule = self._snapshot.rules.get(copy)
        return copy, self._title(copy, record.created_title), rule.folder_uid if rule else None

    @property
    def folders(self) -> set[str]:
        """Every folder whose View decides something in the page: the team's, those of its listed
        rules, and those of the rules these refer to."""
        found: list[str | None] = [*self._team.folder_uids]
        for view in self._views.values():
            if view.state == "deleted":
                continue
            found.append(view.folder_uid)
            if original := self._original(view.uid):
                found.append(original[2])
            if record := self._live.migrated.get(view.uid):
                found.append(self._copy(record)[2])
        return {uid for uid in found if uid}

    def row(
        self, uid: str, groups: Sequence[RuleGroup], *, hidden: Collection[str] = ()
    ) -> RuleRow:
        """The rule as a row. Alerts and problems are those of `groups` (any week's); the state
        is today's whatever the week (RS-6)."""
        view = self._views[uid]
        facts = view.facts
        mine = [g for g in groups if g.rule_uid == uid]
        open_bits = 0
        for g in mine:
            open_bits |= g.mask & ~facts.fixed_mask
        lanes = [state for g in mine for state in [_alert_state(g, facts)] * g.alerts]

        record = self._live.migrated.get(uid)
        migrated = None
        if record is not None and view.state == "migrated":
            copy, title, folder = self._copy(record)
            migrated = migration_ref(record, copy if folder in hidden else title)
        original = self._original(uid)
        copy_of = None
        if original and original[2] not in hidden:
            copy_of = RuleRef(uid=original[0], title=original[1])

        return RuleRow(
            uid=uid,
            title=self._title(uid, record.original_title if record else None),
            schema=facts.schema,
            state=view.state,
            problems=[PROBLEM_OF[bit] for bit in PROBLEM_ORDER if open_bits & bit],
            alerts=sum(g.alerts for g in mine),
            url=rule_view_url(self._grafana_url, uid),
            migrated=migrated,
            folder=self.folder_ref(view.folder_uid, hidden) if view.folder_uid else None,
            copy_of=copy_of,
            new=uid in self._live.created_new,
            elsewhere=elsewhere(view.state, lanes),
            checked=all(g.checked for g in mine),
        )


def _schema_of(groups: Sequence[RuleGroup]) -> Literal["v1", "v2"]:
    """A gone rule has no schema but its alerts'."""
    return "v2" if groups and all(g.schema == "v2" for g in groups) else "v1"


def rules_page(
    team: TeamRecord,
    rules: TeamRules,
    groups: Sequence[RuleGroup],
    snapshot: Snapshot,
    may_view: Mapping[str, bool],
    state: State | Literal["all"] | None = None,
) -> RulesPage:
    """The Rules screen: **Not in your folders** first, when it has rules (RU-1), then a section
    for each of the team's folders in its order, even one with no rules (RU-7). `groups` are the
    chosen week's; `may_view` has an answer for each of `rules.folders`.

    The counts, the tab number and the section numbers cover every listed rule, the ones behind a
    folder the caller can't View too (GR-2); only the rows leave out that folder and the `state`
    filter. Copies are listed but not counted in the tab number or the section numbers."""
    hidden = {uid for uid, viewable in may_view.items() if not viewable}
    # A deleted rule is not listed (WK-10); its state says so, for a v2 rule too.
    listed = [view for view in rules.views() if view.state != "deleted"]

    by_rule: defaultdict[str, list[RuleGroup]] = defaultdict(list)  # one pass, not one a row
    for group in groups:
        if group.rule_uid is not None:
            by_rule[group.rule_uid].append(group)

    def section(folder: FolderRef | None, members: list[RuleView]) -> FolderSection:
        board = [view for view in members if not rules.is_copy(view.uid)]
        rows = [
            rules.row(view.uid, by_rule[view.uid], hidden=hidden)
            for view in members
            if view.folder_uid not in hidden and state in (None, "all", view.state)
        ]
        rows.sort(
            key=lambda row: (STATE_ORDER.index(row.state), row.title.casefold(), row.title, row.uid)
        )
        return FolderSection(
            folder=folder,
            v1_left=sum(v.facts.schema == "v1" and not v.facts.migrated for v in board),
            migrated=sum(v.state == "migrated" for v in board),
            v2=sum(v.facts.schema == "v2" for v in board),
            rules=rows,
        )

    outside = [view for view in listed if not view.in_team_folder]
    sections = [section(None, outside)] if outside else []
    sections += [
        section(
            rules.folder_ref(folder.uid, hidden),
            [view for view in listed if view.folder_uid == folder.uid],
        )
        for folder in team.folders
    ]
    return RulesPage(
        as_of=snapshot.as_of,
        stale=snapshot.stale,
        counts=dict(Counter(view.state for view in listed)),
        omitted_folders=len({view.folder_uid for view in listed if view.folder_uid in hidden}),
        sections=sections,
        rule_count=sum(not rules.is_copy(view.uid) for view in listed),
    )
