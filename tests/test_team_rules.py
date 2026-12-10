"""A team's rules and the Rules screen's answer, pure: the mock's Checkout Platform team, with its
rules in Grafana's snapshot, its registry rows and its 13 alerts as the latest week's groups."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.contract.models import FolderRef
from icecream.deps import Services
from icecream.errors import ApiError
from icecream.grafana.access import FolderViews
from icecream.grafana.rule_cache import LiveRule, Snapshot
from icecream.registry.live import LiveMigrations, live_migrations
from icecream.registry.store import MigrationRow
from icecream.rules import (
    TeamRules,
    gone_uids,
    load_team_rules,
    rule_page,
    rules_page,
    team_uids,
)
from icecream.standard import sends_to_v2
from icecream.states import STATE_ORDER, Bit, shown_rule
from icecream.teams import TeamRecord
from icecream.weekly import AlertRecord, RuleGroup, RuleLabel, Week, WeekNotFound
from tests.conftest import GRAFANA as GRAFANA_HOST
from tests.conftest import RULES as RULES_URL
from tests.conftest import FakeClock, grafana_rule, mock_permissions, mock_ruler
from tests.fakes import MemoryRegistry
from tests.fixtures.mock_checkout import ALERTS, RULES
from tests.test_permissions import grant

GRAFANA = GRAFANA_HOST
VIEWABLE = [grant("View", builtInRole="Viewer")]
AS_OF = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
# The mock's folders of the Checkout rules (app.js seedTeams); the rest are in `ckt-api`, and a copy
# is in its original's folder.
FOLDER_OF = {
    "disk": "ckt-db",
    "queue": "ckt-workers",
    "restarts": "ckt-workers",
    "nodemem": "shared-infra",
    "q7": "ckt-db",
    "q8": "ckt-db",
    "q9": "ckt-db",
    "q10": "ckt-db",
    "q11": "ckt-workers",
    "q12": "ckt-workers",
    "q13": "ckt-workers",
    "q14": "ckt-workers",
}
TEAM_FOLDERS = ["ckt-api", "ckt-db", "ckt-workers"]
FOLDER_TITLES = {
    "ckt-api": "Checkout / API",
    "ckt-db": "Checkout / Databases",
    "ckt-workers": "Checkout / Workers",
    "shared-infra": "Shared / Infrastructure",
    "pay-core": "Payments / Core",
}
MAY = dict.fromkeys(FOLDER_TITLES, True)  # the caller may View every folder
EXPECTED = {
    "disk": "delete_first",
    "restarts": "fix_noise_first",
    "lat": "review_first",
    "queue": "review_first",
    "nodemem": "ready_to_migrate",
    "err": "migrated",
    "cpu": "v2",
    "q1": "ready_to_migrate",
    "q4": "migrated",
}


def team(*folders: str) -> TeamRecord:
    return TeamRecord(
        team_id="checkout",
        name="Checkout Platform",
        v1_operators=[],
        v2_operators=[],
        folders=[FolderRef(uid=f, title=f, url=f"{GRAFANA}/dashboards/f/{f}/") for f in folders],
        version=1,
        level=None,
        links=[],
        folder_uids=list(folders),
    )


def live_rule(uid: str, title: str, folder: str, schema: str = "v1") -> LiveRule:
    return LiveRule(uid, title, folder, {}, {}, "", schema)  # type: ignore[arg-type]


def snapshot(*extra: LiveRule, stale: bool = False, without: tuple[str, ...] = ()) -> Snapshot:
    rules = {
        mock.uid: live_rule(
            mock.uid,
            mock.title,
            FOLDER_OF.get(key.removesuffix("-v2"), "ckt-api"),
            mock.facts.schema,
        )
        for key, mock in RULES.items()
        if mock.uid not in without
    }
    rules.update({rule.uid: rule for rule in extra})
    return Snapshot(rules, dict(FOLDER_TITLES), AS_OF, stale)


def record(
    row_id: int, original: str | None, created: str | None, **fields: object
) -> MigrationRow:
    return dataclasses.replace(
        MigrationRow(
            id=row_id,
            original_uid=original,
            original_title=None if original is None else f"{original} (registry)",
            created_uid=created,
            created_title=None if created is None else f"{created} (registry)",
            folder_uid="ckt-api",
            deleted_original=False,
            created_via="clone",
            migrated_by="alice",
            migrated_at=datetime(2026, 11, 12, 9, 30),
            team_id="checkout",
            source="icecream",
        ),
        **fields,
    )


# The mock's migrated rules, each with its live copy.
CHECKOUT_ROWS = [
    record(1, RULES["err"].uid, RULES["err-v2"].uid),
    *(
        record(10 + i, RULES[key].uid, RULES[f"{key}-v2"].uid)
        for i, key in enumerate(["q4", "q8", "q13"])
    ),
]


def clone_and_delete_rows() -> list[MigrationRow]:
    """The mock's rows, with the record of `err` a clone-and-delete (it holds the original's folder)."""
    first = dataclasses.replace(CHECKOUT_ROWS[0], created_via="clone-and-delete")
    return [first, *CHECKOUT_ROWS[1:]]


def groups(*, only: tuple[str, ...] | None = None) -> list[RuleGroup]:
    """The mock's alerts, one group each."""
    return [
        RuleGroup(
            RULES[a.rule].uid,
            a.facts.schema,
            a.facts.mask,
            a.facts.checked,
            1,
            a.cycles,
            a.events,
        )
        for a in ALERTS
        if only is None or a.rule in only
    ]


def live_of(
    snap: Snapshot, rows: list[MigrationRow] | None = None, deleted: tuple[str, ...] = ()
) -> LiveMigrations:
    """As `load_team_rules` decides it: a copy lives unless it is gone (`gone_uids`)."""
    rows = CHECKOUT_ROWS if rows is None else rows
    gone = gone_uids(team(*TEAM_FOLDERS), snap, rows, deleted)
    return live_migrations(rows, {row.created_uid for row in rows if row.created_uid} - gone)


def build(
    snap: Snapshot | None = None,
    *,
    latest: list[RuleGroup] | None = None,
    rows: list[MigrationRow] | None = None,
    made_here: tuple[str, ...] = (),
    deleted: tuple[str, ...] = (),
    labels: dict[str, RuleLabel] | None = None,
) -> TeamRules:
    """`deleted` are the rules Icecream deleted (`rule_changes`)."""
    snap = snap or snapshot()
    rows = CHECKOUT_ROWS if rows is None else rows
    return TeamRules.build(
        team(*TEAM_FOLDERS),
        snap,
        live_of(snap, rows, deleted),
        groups() if latest is None else latest,
        made_here,
        grafana_url=GRAFANA,
        gone=gone_uids(team(*TEAM_FOLDERS), snap, rows, deleted),
        labels=labels,
    )


def test_the_states_and_facts_are_the_mocks() -> None:
    rules = build()
    for key, state in EXPECTED.items():
        assert rules.state(RULES[key].uid) == state, key
    for key, mock in RULES.items():
        # Every rule of the mock, with the facts it has there (the copy is not migrated).
        assert rules.facts(mock.uid) == mock.facts, key


def test_nodemem_is_outside_the_folders() -> None:
    views = {view.uid: view for view in build().views()}
    assert not views[RULES["nodemem"].uid].in_team_folder
    assert views[RULES["nodemem"].uid].folder_uid == "shared-infra"
    assert {uid for uid, view in views.items() if not view.in_team_folder} == {RULES["nodemem"].uid}
    assert len(views) == len(RULES)  # every rule of the mock is the team's


def test_a_rule_that_fired_is_the_teams_though_in_no_folder() -> None:
    elsewhere = live_rule("kafka-lag", "Kafka lag", "kafka")
    snap = snapshot(elsewhere)
    fired = [*groups(), RuleGroup("kafka-lag", "v1", int(Bit.STUCK), True, 2, 3, 40)]
    quiet = build(snap)
    rules = build(snap, latest=fired)
    assert rules.facts("kafka-lag") is not None and quiet.facts("kafka-lag") is None
    assert rules.state("kafka-lag") == "fix_noise_first"


def test_a_new_rule_made_here_is_outside_before_it_fires() -> None:
    new = live_rule("new-v2", "Brand new", "pay-core", "v2")
    snap = snapshot(new)
    rows = [*CHECKOUT_ROWS, record(99, None, "new-v2", created_via="create")]

    without = build(snap, rows=rows)
    rules = build(snap, rows=rows, made_here=("new-v2",))

    assert without.facts("new-v2") is None  # not recorded with this team, not in its folders
    (view,) = (v for v in rules.views() if v.uid == "new-v2")
    assert (view.in_team_folder, view.folder_uid, view.state) == (False, "pay-core", "v2")
    assert rules.row("new-v2", [], may_view=MAY).new is True
    # The registry read the route makes asks for it, too.
    assert "new-v2" in team_uids(team(*TEAM_FOLDERS), snap, groups(), ["new-v2"])


def test_a_fired_rule_icecream_deleted_is_deleted() -> None:
    uid = RULES["lat"].uid
    rules = build(snapshot(without=(uid,)), deleted=(uid,))
    assert rules.state(uid) == "deleted"
    (view,) = (v for v in rules.views() if v.uid == uid)
    assert view.rule is None and view.facts.deleted and not shown_rule(view.facts)


# The Kafka team: folders kafka-ops and orders; its rules elsewhere are named from their alerts.
KAFKA_FOLDERS = ("kafka-ops", "orders")
BROKER_DOWN = RuleLabel("kafka-broker-down", "payments-api", "broker", " Broker down ", "v1")


def kafka(
    *held: LiveRule,
    latest: list[RuleGroup],
    rows: list[MigrationRow] = (),  # type: ignore[assignment]
    deleted: tuple[str, ...] = (),
    labels: dict[str, RuleLabel] | None = None,
    made_here: tuple[str, ...] = (),
) -> TeamRules:
    """As `load_team_rules` builds it from what it read."""
    kafka_team = team(*KAFKA_FOLDERS)
    snap = Snapshot({rule.uid: rule for rule in held}, {"kafka-ops": "Kafka Ops"}, AS_OF, False)
    gone = gone_uids(kafka_team, snap, rows, deleted)
    return TeamRules.build(
        kafka_team,
        snap,
        live_migrations(rows, {row.created_uid for row in rows if row.created_uid} - gone),
        latest,
        made_here,
        grafana_url=GRAFANA,
        gone=gone,
        labels=labels,
    )


def test_fired_rule_outside_the_folders_is_named_from_its_alert() -> None:
    """Review Focus 1: listed once, under Not in your folders, by its newest alert's message, with
    its application and component; never Deleted, as it may live in a folder the team didn't add."""
    fired = [RuleGroup("kafka-broker-down", "v1", int(Bit.HEARTBEAT), True, 2, 1, 9)]
    quiet = live_rule("orders-consumer-lag", "Orders consumer lag", "orders")
    rules = kafka(quiet, latest=fired, labels={"kafka-broker-down": BROKER_DOWN})

    page = rules_page(team(*KAFKA_FOLDERS), rules, fired, rules._snapshot)
    outside, kafka_ops, orders = page.sections
    (row,) = outside.rules
    assert (row.title, row.folder, row.application, row.component) == (
        "Broker down",
        None,
        "payments-api",
        "broker",
    )
    assert row.state != "deleted" and outside.folder is None
    assert (kafka_ops.rules, [r.uid for r in orders.rules]) == ([], ["orders-consumer-lag"])
    assert kafka_ops.folder is not None and kafka_ops.folder.title == "Kafka Ops"
    # With an empty message the rule is named by its uid.
    blank = kafka(latest=fired, labels={"kafka-broker-down": replace(BROKER_DOWN, message=" ")})
    assert blank.title("kafka-broker-down") == "kafka-broker-down"


def test_outside_rows_sort_by_application_then_title() -> None:
    fired = [RuleGroup(uid, "v1", 0, True, 1, 1, 1) for uid in ("a", "b", "c")]
    labels = {
        "a": RuleLabel("a", "payments-api", "broker", "Zookeeper lost", "v1"),
        "b": RuleLabel("b", "orders-consumer", "consumer", "Lag high", "v1"),
        "c": RuleLabel("c", "payments-api", "broker", "Broker down", "v1"),
    }
    rules = kafka(latest=fired, labels=labels)

    page = rules_page(team(*KAFKA_FOLDERS), rules, fired, rules._snapshot)

    assert [r.title for r in page.sections[0].rules] == [
        "Lag high",
        "Broker down",
        "Zookeeper lost",
    ]


def test_recorded_copy_outside_the_folders_is_migrated_unless_icecream_deleted_it() -> None:
    """The copy is in `payments`, a folder the team didn't add: no read of it. It counts while
    Icecream didn't delete it; a copy recorded in a team folder that no longer holds it doesn't."""
    original = live_rule("kafka-broker-down", "Kafka broker down", "kafka-ops")
    outside = [record(1, original.uid, "kafka-broker-down-v2", folder_uid="payments")]
    inside = [record(1, original.uid, "kafka-broker-down-v2", folder_uid="orders")]

    assert kafka(original, latest=[], rows=outside).state(original.uid) == "migrated"
    deleted = kafka(original, latest=[], rows=outside, deleted=("kafka-broker-down-v2",))
    assert deleted.state(original.uid) == "ready_to_migrate"
    assert kafka(original, latest=[], rows=inside).state(original.uid) == "ready_to_migrate"


def test_in_place_copy_deleted_in_grafana_is_deleted_and_its_original_not_migrated() -> None:
    """I1: a clone-and-delete row records the original's folder, where migrate puts the copy unless
    another is chosen: a fresh snapshot of that team folder without the copy means it is gone.
    Recorded outside the team's folders, it still counts unless Icecream deleted it."""
    original = live_rule("kafka-broker-down", "Kafka broker down", "kafka-ops")
    copy = "kafka-broker-down-v2"
    row = record(1, original.uid, copy, folder_uid="kafka-ops", created_via="clone-and-delete")

    kept = kafka(original, latest=[], rows=[row], made_here=(copy,))
    assert (kept.state(copy), kept.state(original.uid)) == ("deleted", "ready_to_migrate")
    both = kafka(
        latest=[], rows=[dataclasses.replace(row, deleted_original=True)], made_here=(copy,)
    )
    # The original is the team's only through its copy, gone: not listed, so not Migrated.
    assert both.state(copy) == "deleted"
    assert original.uid not in {view.uid for view in both.views()}
    outside = [dataclasses.replace(row, folder_uid="payments")]
    assert kafka(original, latest=[], rows=outside).state(original.uid) == "migrated"


def test_with_the_snapshot_stale_a_missing_rule_is_not_called_deleted() -> None:
    snap = snapshot(without=(RULES["lat"].uid,), stale=True)
    rules = build(snap)
    uid = RULES["lat"].uid
    facts = rules.facts(uid)
    assert facts is not None and not facts.deleted
    assert rules.state(uid) == "review_first"  # from its alerts, as if it were there


def test_a_deleted_original_with_a_live_copy_is_migrated_and_not_listed() -> None:
    gone = RULES["err"].uid
    snap = snapshot(without=(gone,))
    rules = build(snap, rows=clone_and_delete_rows())
    (view,) = (v for v in rules.views() if v.uid == gone)
    assert (view.rule, view.state, shown_rule(view.facts)) == (None, "migrated", False)
    # The registry's folder, as the live rule is gone and the record says it was the original's.
    assert view.folder_uid == "ckt-api" and view.in_team_folder
    row = rules.row(gone, groups(), may_view=MAY)
    assert (row.title, row.state, row.alerts) == (f"{gone} (registry)", "migrated", 1)
    assert row.migrated is not None and row.migrated.copy_uid == RULES["err-v2"].uid


def test_a_deleted_original_with_its_copy_gone_too_is_deleted() -> None:
    gone, copy = RULES["err"].uid, RULES["err-v2"].uid
    rows = clone_and_delete_rows()
    rules = build(snapshot(without=(gone, copy)), rows=rows, deleted=(copy,))
    assert rules.state(gone) == "deleted"


def test_a_gone_rule_without_a_known_folder_has_none() -> None:
    gone = RULES["err"].uid
    # An old-tool row: no folder at all.
    rows = [
        record(
            1,
            gone,
            RULES["err-v2"].uid,
            folder_uid=None,
            created_via="clone-and-delete",
            source="old tool",
            team_id=None,
        )
    ]
    rules = build(snapshot(without=(gone,)), rows=rows)
    row = rules.row(gone, groups(), may_view=MAY)
    assert row.folder is None
    (view,) = (v for v in rules.views() if v.uid == gone)
    assert (view.folder_uid, view.in_team_folder) == (None, False)


@pytest.mark.parametrize(
    ("via", "known"),
    [("clone-and-delete", True), ("seed", True), ("clone", False), ("create", False), ("x", False)],
)
def test_only_some_records_say_where_the_original_was(via: str, known: bool) -> None:
    """`folder_uid` is the original's for a clone-and-delete and a seed, the copy's otherwise."""
    gone = RULES["err"].uid
    rows = [record(1, gone, RULES["err-v2"].uid, folder_uid="ckt-api", created_via=via)]
    (view,) = (v for v in build(snapshot(without=(gone,)), rows=rows).views() if v.uid == gone)
    assert view.folder_uid == ("ckt-api" if known else None)


def test_an_alert_without_a_rule_makes_no_rule() -> None:
    plain = build(latest=[])
    with_stray = build(latest=[RuleGroup(None, "v1", int(Bit.HEARTBEAT), False, 5, None, 90)])
    assert [v.uid for v in with_stray.views()] == [v.uid for v in plain.views()]


def test_a_team_without_a_week_has_states_from_no_alerts() -> None:
    rules = build(latest=[])
    states = {v.uid: v.state for v in rules.views()}
    assert states[RULES["disk"].uid] == "ready_to_migrate"
    assert states[RULES["cpu"].uid] == "v2"
    assert states[RULES["err"].uid] == "migrated"


def test_a_row_counts_the_given_week_and_keeps_todays_state() -> None:
    rules = build()
    uid = RULES["disk"].uid
    older = [RuleGroup(uid, "v1", 0, True, 4, 8, 100)]
    # Other rules' groups are ignored.
    row = rules.row(uid, [*older, *groups(only=("lat",))], may_view=MAY)
    assert (row.alerts, row.problems, row.checked) == (4, [], True)
    assert row.state == "delete_first"  # today's, whatever the week shows
    current = rules.row(uid, groups(), may_view=MAY)
    assert (current.alerts, current.problems, current.checked) == (
        3,
        ["heartbeat", "hidden_in_panel", "stuck"],
        False,  # the model did not check c1, c2 and c8
    )
    assert current.url == f"{GRAFANA}/alerting/grafana/{uid}/view"
    assert current.folder == FolderRef(
        uid="ckt-db", title="Checkout / Databases", url=f"{GRAFANA}/dashboards/f/ckt-db/"
    )


def test_elsewhere_counts_the_alerts_in_other_lanes() -> None:
    rules = build()
    # `disk` has alerts c1, c2 (Delete first) and c8 (Ready to migrate); c1 also Stuck.
    assert rules.row(RULES["disk"].uid, groups(), may_view=MAY).elsewhere == {"ready_to_migrate": 1}
    assert rules.row(RULES["lat"].uid, groups(), may_view=MAY).elsewhere == {}


def test_copy_of_and_migrated_and_titles_never_blank() -> None:
    rules = build()
    copy = rules.row(RULES["err-v2"].uid, [], may_view=MAY)
    assert copy.copy_of is not None
    assert (copy.copy_of.uid, copy.copy_of.title) == (RULES["err"].uid, "Payment error rate")
    original = rules.row(RULES["err"].uid, [], may_view=MAY)
    assert original.migrated is not None
    assert original.migrated.copy_title == "Payment error rate-v2"  # the live rule's title
    assert original.migrated.migrated_at == datetime(2026, 11, 12, 9, 30, tzinfo=UTC)

    # The live copy gone from the snapshot's titles: the registry's, then the uid.
    blank = record(1, RULES["err"].uid, RULES["err-v2"].uid, created_title=None)
    assert blank.created_title is None
    only = build(rows=[blank]).row(RULES["err"].uid, [], may_view=MAY)
    assert only.migrated is not None and only.migrated.copy_title == "Payment error rate-v2"
    snap = snapshot()
    snap.rules[RULES["err-v2"].uid] = live_rule(RULES["err-v2"].uid, "", "ckt-api", "v2")
    assert (
        build(snap, rows=[blank]).row(RULES["err"].uid, [], may_view=MAY).migrated.copy_title
        == RULES["err-v2"].uid  # type: ignore[union-attr]
    )


def test_a_copy_of_a_rule_behind_a_hidden_folder_names_it_by_uid_only() -> None:
    rules = build()
    # The original of `err-v2` is in ckt-api; hide it: no "copy of <title>" and no copy title.
    assert rules.row(RULES["err-v2"].uid, [], may_view=MAY | {"ckt-api": False}).copy_of is None
    hidden_copy = rules.row(RULES["err"].uid, [], may_view=MAY | {"ckt-api": False})
    assert hidden_copy.migrated is not None
    assert hidden_copy.migrated.copy_title == RULES["err-v2"].uid


@pytest.mark.parametrize(
    "may_view", [{}, {"ckt-api": False}, {"ckt-api": None}], ids=["no answer", "no", "unknown"]
)
def test_only_a_yes_shows_a_title_or_a_copy_of(may_view: dict[str, Any]) -> None:
    """An allow-list: a folder with no answer is as hidden as one that was refused."""
    rules = build()
    copy = rules.row(RULES["err-v2"].uid, [], may_view=may_view)
    assert (copy.title, copy.copy_of) == (RULES["err-v2"].uid, None)
    assert copy.folder is not None and copy.folder.title == "ckt-api"  # the UID, not the title
    original = rules.row(RULES["err"].uid, [], may_view=may_view)
    assert original.title == RULES["err"].uid
    assert original.migrated is not None and original.migrated.copy_title == RULES["err-v2"].uid


# The page.


def page(
    state: str | None = None,
    *,
    rules: TeamRules | None = None,
    snap: Snapshot | None = None,
    week: list[RuleGroup] | None = None,
    folders: tuple[str, ...] = tuple(TEAM_FOLDERS),
):
    snap = snap or snapshot()
    rules = rules or build(snap)
    return rules_page(
        team(*folders),
        rules,
        groups() if week is None else week,
        snap,
        state,  # type: ignore[arg-type]
    )


def test_sections_outside_first_then_the_teams_folders_in_order() -> None:
    result = page()
    assert [s.folder.uid if s.folder else None for s in result.sections] == [
        None,
        "ckt-api",
        "ckt-db",
        "ckt-workers",
    ]
    outside = result.sections[0]
    assert [r.uid for r in outside.rules] == [RULES["nodemem"].uid]


def test_no_outside_section_without_outside_rules() -> None:
    snap = snapshot(without=(RULES["nodemem"].uid,))
    result = page(snap=snap, rules=build(snap, latest=groups(only=("disk", "lat"))))
    first = result.sections[0].folder
    assert first is not None and first.uid == "ckt-api"


def test_a_folder_with_no_rules_still_has_its_section() -> None:
    snap = snapshot()
    rules = TeamRules.build(
        team("empty", "ckt-api"), snap, live_of(snap), [], [], grafana_url=GRAFANA
    )
    result = rules_page(team("empty", "ckt-api"), rules, [], snap)
    empty = next(s for s in result.sections if s.folder and s.folder.uid == "empty")
    assert (empty.rules, empty.v1_left, empty.migrated, empty.v2) == ([], 0, 0, 0)
    assert empty.folder is not None and empty.folder.title == "empty"  # Grafana lists no title


def test_a_team_with_no_folders_and_no_rules_has_no_section() -> None:
    snap = Snapshot({}, {}, AS_OF, False)
    rules = TeamRules.build(team(), snap, live_of(snap), [], [], grafana_url=GRAFANA)
    result = rules_page(team(), rules, [], snap)
    assert (result.sections, result.counts, result.rule_count) == ([], {}, 0)


def test_rows_by_state_then_title() -> None:
    result = page()
    for section in result.sections:
        keys = [(STATE_ORDER.index(r.state), r.title.casefold()) for r in section.rules]
        assert keys == sorted(keys)
    api = next(s for s in result.sections if s.folder and s.folder.uid == "ckt-api")
    assert [r.state for r in api.rules][:3] == [
        "review_first",
        "ready_to_migrate",
        "ready_to_migrate",
    ]


def test_counts_and_numbers() -> None:
    result = page()
    # Every listed rule once per state, copies too; the Rules tab number leaves the copies out.
    assert sum(result.counts.values()) == len(RULES)
    assert result.counts["migrated"] == 4 and result.counts["delete_first"] == 1
    assert result.rule_count == len(RULES) - 4  # `err-v2`, `q4-v2`, `q8-v2`, `q13-v2`
    db = next(s for s in result.sections if s.folder and s.folder.uid == "ckt-db")
    # disk, q7, q10 are v1 and left; q8 is migrated; q9 is v2; q8's copy is not counted.
    assert (db.v1_left, db.migrated, db.v2) == (3, 1, 1)
    assert [r.uid for r in db.rules if r.copy_of]  # the copy is listed, though not counted
    assert (result.as_of, result.stale) == (AS_OF, False)


def test_the_state_filter_leaves_the_numbers_alone() -> None:
    everything, only = page(), page(state="delete_first")
    assert only.counts == everything.counts and only.rule_count == everything.rule_count
    assert [r.uid for s in only.sections for r in s.rules] == [RULES["disk"].uid]
    assert [(s.v1_left, s.migrated, s.v2) for s in only.sections] == [
        (s.v1_left, s.migrated, s.v2) for s in everything.sections
    ]
    assert page(state="all") == everything
    assert [r for s in page(state="deleted").sections for r in s.rules] == []


def test_a_stale_snapshot_says_so() -> None:
    snap = snapshot(stale=True)
    result = page(snap=snap, rules=build(snap))
    assert result.stale is True
    assert result.counts["migrated"] == 4  # nothing is reported not migrated


def test_a_row_is_checked_when_every_group_was() -> None:
    rows = {r.uid: r for s in page().sections for r in s.rules}
    assert rows[RULES["disk"].uid].checked is False
    assert rows[RULES["lat"].uid].checked is True
    assert rows[RULES["q1"].uid].checked is True  # no alerts, nothing unchecked


def test_a_deleted_original_has_no_row_and_no_count() -> None:
    """v3: Migrated originals are the ones left to delete, so one already gone is neither."""
    gone = RULES["err"].uid
    snap = snapshot(without=(gone,))
    result = page(snap=snap, rules=build(snap, rows=clone_and_delete_rows()))
    assert gone not in {r.uid for s in result.sections for r in s.rules}
    assert result.counts["migrated"] == 3


def test_a_migrated_original_icecream_deleted_leaves_the_list_and_the_count() -> None:
    """v3's Delete migrated originals: once deleted, the original is no task left; the team's
    count of Migrated originals drops, and its copy stays listed."""
    gone = RULES["err"].uid
    snap = snapshot(without=(gone,))
    result = page(snap=snap, rules=build(snap, rows=CHECKOUT_ROWS, deleted=(gone,)))
    uids = {r.uid for s in result.sections for r in s.rules}
    assert gone not in uids and RULES["err-v2"].uid in uids
    assert result.counts["migrated"] == 3


def test_a_plain_clone_original_the_folders_dont_hold_is_listed_outside() -> None:
    """A was in a folder X the team didn't add; it was cloned (plain) into Y, the team's. The
    record's folder is Y, the copy's: it says nothing of where A is, so A is outside, and
    migrated. A list has no View filter: its title and the copy's `copy_of` show."""
    gone = RULES["err"].uid
    snap = snapshot(without=(gone,))
    plain = [dataclasses.replace(CHECKOUT_ROWS[0], created_via="clone", folder_uid="ckt-api")]
    result = page(snap=snap, rules=build(snap, rows=[*plain, *CHECKOUT_ROWS[1:]]))

    outside = {r.uid: r for r in result.sections[0].rules}
    assert result.sections[0].folder is None
    assert (outside[gone].title, outside[gone].state) == (f"{gone} (registry)", "migrated")
    api = next(s for s in result.sections if s.folder and s.folder.uid == "ckt-api")
    copy = next(r for r in api.rules if r.uid == RULES["err-v2"].uid)
    assert copy.copy_of is not None and copy.copy_of.title == f"{gone} (registry)"
    assert result.counts["migrated"] == 4


def test_a_rule_with_no_known_folder_is_listed_outside() -> None:
    gone = RULES["err"].uid
    snap = snapshot(without=(gone,))
    old_tool = [
        dataclasses.replace(
            CHECKOUT_ROWS[0],
            folder_uid=None,
            created_via="clone-and-delete",
            source="old tool",
            team_id=None,
        )
    ]
    result = page(snap=snap, rules=build(snap, rows=[*old_tool, *CHECKOUT_ROWS[1:]]))
    assert result.counts["migrated"] == 4
    assert result.sections[0].folder is None
    outside = {r.uid: r for r in result.sections[0].rules}
    assert set(outside) == {gone, RULES["nodemem"].uid}
    assert (outside[gone].title, outside[gone].folder) == (f"{gone} (registry)", None)


def test_a_gone_v2_rule_whose_copy_lives_is_not_listed() -> None:
    middle, last = RULES["err-v2"].uid, "pay-err-rate-v2-v2"
    snap = snapshot(live_rule(last, "Payment error rate-v2-v2", "ckt-api", "v2"), without=(middle,))
    rows = [*CHECKOUT_ROWS, record(50, middle, last)]
    fired = [*groups(), RuleGroup(middle, "v2", 0, True, 1, 1, 1)]

    rules = build(snap, latest=fired, rows=rows)
    result = page(snap=snap, rules=rules)

    assert middle not in {r.uid for s in result.sections for r in s.rules}
    assert "deleted" not in result.counts
    # `shown_rule` says the same as the screen, as `rule_state` does: gone, so deleted, copy or not.
    facts = rules.facts(middle)
    assert facts is not None and (facts.schema, facts.migrated) == ("v2", True)
    assert rules.state(middle) == "deleted" and not shown_rule(facts)
    assert all(shown_rule(v.facts) == (v.state != "deleted") for v in rules.views())


# The rule page, pure.


def labelled(
    uid: str, labels: dict[str, str], annotations: dict[str, str] | None = None
) -> LiveRule:
    folder = FOLDER_OF.get(uid, "ckt-api")
    schema = "v2" if sends_to_v2(labels) else "v1"
    return LiveRule(uid, RULES["lat"].title, folder, labels, annotations or {}, "", schema)  # type: ignore[arg-type]


def alert_record(**fields: Any) -> AlertRecord:
    return AlertRecord(
        **{
            "window_start": datetime(2026, 11, 23),
            "window_end": datetime(2026, 11, 30),
            "run_id": "run",
            "alert_id": "ab" * 32,
            "alert_schema": "v1",
            "application": "shop",
            "key_field": "k",
            "component": None,
            "node_name": None,
            "message": None,
            "severity": None,
            "rule_uid": RULES["lat"].uid,
            "rule_url": None,
            "problem_mask": 0,
            "checked": True,
            "cycles": 2,
            "events": 5,
            "active_seconds": None,
            "first_seen": datetime(2026, 11, 24),
            "last_seen": datetime(2026, 11, 25),
            **fields,
        }
    )


def page_of(
    uid: str,
    may: Any = MAY,
    *,
    snap: Snapshot | None = None,
    alerts: Any = (),
    deleted: tuple[str, ...] = (),
) -> Any:
    snap = snap or snapshot()
    return rule_page(build(snap, deleted=deleted), uid, groups(), list(alerts), snap, may)


def refusal(
    uid: str, may: Any = MAY, *, snap: Snapshot | None = None, deleted: tuple[str, ...] = ()
) -> tuple[int, str]:
    with pytest.raises(ApiError) as caught:
        page_of(uid, may, snap=snap, deleted=deleted)
    return caught.value.status, caught.value.error


def test_the_rule_page_answers_the_rule_row_and_its_migration() -> None:
    page = page_of(RULES["err"].uid)
    assert page.rule == build().row(RULES["err"].uid, groups(), may_view=MAY)
    assert (page.as_of, page.stale) == (AS_OF, False)
    assert page.migration.migrated is not None and page.migration.original is None
    assert page.migration.migrated.copy_uid == RULES["err-v2"].uid
    copy = page_of(RULES["err-v2"].uid)
    assert copy.migration.original is not None and copy.migration.migrated is None
    assert page_of(RULES["lat"].uid).what_to_fix == page_of(RULES["lat"].uid).rule.problems


def test_the_404s_and_the_403_come_in_this_order() -> None:
    gone = RULES["disk"].uid  # it fired, and Icecream deleted it
    snap = snapshot(without=(gone,))
    assert refusal("nothing") == (404, "not_found")
    assert refusal(gone, snap=snap, deleted=(gone,)) == (404, "rule_deleted")
    # A deleted rule has no folder.
    assert refusal(gone, {}, snap=snap, deleted=(gone,)) == (404, "rule_deleted")
    lat = RULES["lat"].uid
    for may in ({}, {"ckt-api": False}, {"ckt-api": None}):
        assert refusal(lat, may) == (403, "folder_access")  # the folder is not confirmed viewable
    # Not deleted by Icecream, a rule the folders don't hold is not Deleted; its folder is
    # unknown, so only an org Admin may open it.
    stale = dataclasses.replace(snap, stale=True)
    assert refusal(gone, snap=stale) == (403, "folder_access")
    page = page_of(gone, FolderViews(MAY, admin=True), snap=stale)
    assert (page.rule.state, page.stale) == ("delete_first", True)


def test_an_org_admin_opens_a_rule_whose_folder_is_unknown() -> None:
    gone = RULES["err"].uid
    snap = snapshot(without=(gone,))
    old_tool = [
        dataclasses.replace(CHECKOUT_ROWS[0], folder_uid=None, team_id=None),
        *CHECKOUT_ROWS[1:],
    ]
    rules = build(snap, rows=old_tool)
    for admin, status in ((False, 403), (True, 200)):
        answers = FolderViews(dict.fromkeys(rules.folders_of(gone), True), admin=admin)
        if admin:
            assert rule_page(rules, gone, groups(), [], snap, answers).rule.title
        else:
            with pytest.raises(ApiError) as caught:
                rule_page(rules, gone, groups(), [], snap, answers)
            assert caught.value.status == status


def test_the_labels_are_the_live_rules_in_order_and_only_those_set() -> None:
    lat = RULES["lat"].uid
    v1 = labelled(
        lat,
        {
            "operator": "ops",
            "environment": "",
            "site": " \t",  # blank, not set
            "object": "gw",
            "application": " Shop ",  # kept verbatim
            "x": "y",
        },
        {"message": '<b>{{ $labels.x }}</b> "quoted"', "runbook": "r"},
    )
    page = page_of(lat, snap=snapshot(v1))
    assert [(label.name, label.value) for label in page.labels] == [
        ("application", " Shop "),
        ("object", "gw"),
        ("message", '<b>{{ $labels.x }}</b> "quoted"'),
        ("operator", "ops"),
    ]
    cpu = RULES["cpu"].uid
    v2 = labelled(
        cpu, {"Appchi - a": "false", "Appchi - b": "true", "component": "c", "object": "o"}
    )
    page = page_of(cpu, snap=snapshot(v2))
    assert [(label.name, label.value) for label in page.labels] == [
        ("component", "c"),
        ("operator", "Appchi - b"),
    ]
    assert page_of(lat).labels == []  # no label set


def test_the_labels_of_a_rule_that_is_gone_are_none() -> None:
    gone = RULES["err"].uid
    snap = snapshot(without=(gone,))
    rules = build(snap, rows=clone_and_delete_rows())
    assert rule_page(rules, gone, groups(), [], snap, MAY).labels == []


def test_a_v1_alert_has_a_lane_and_a_v2_alert_a_category() -> None:
    alerts = [
        alert_record(
            alert_schema="v1", problem_mask=int(Bit.HEARTBEAT), message="m", component="c"
        ),
        alert_record(alert_schema="v2", problem_mask=int(Bit.GENERIC_MESSAGE)),
        alert_record(alert_schema="v2", checked=False),
    ]
    page = page_of(RULES["lat"].uid, alerts=alerts)
    assert [(a.lane, a.category) for a in page.alerts] == [
        ("delete_first", None),
        (None, "better_message"),
        (None, "not_checked"),
    ]
    first = page.alerts[0]
    assert (first.alert_id, first.message, first.component, first.application) == (
        "ab" * 32,
        "m",
        "c",
        "shop",
    )
    assert page.alerts[1].message == "" and page.alerts[1].component == ""  # NULL: not None


# The route, with the store and the weekly reader faked (the SQL half is in the integration tests).


class FakeTeams:
    def __init__(self, current: TeamRecord | None) -> None:
        self.current = current

    def get(self, team_id: str) -> TeamRecord | None:
        return self.current


class FakeWeekly:
    def __init__(self, groups: list[RuleGroup], error: Exception | None = None) -> None:
        self.groups, self.error, self.asked = groups, error, []
        self.week_asked = 0
        self.alerts_of: list[tuple[str, str]] = []

    def latest_and_chosen_groups(
        self, team_id: str, key: date | None, app: str | None = None
    ) -> tuple[list[RuleGroup], list[RuleGroup], Week | None]:
        self.asked.append((team_id, key))
        if self.error:
            raise self.error
        return self.groups, self.groups, Week("run-chosen", AS_OF, AS_OF, AS_OF.date())

    def week(self, team_id: str, key: date | None) -> Week:
        """What a second lookup would answer: another week, as a newer run published meanwhile."""
        self.week_asked += 1
        return Week("run-newer", AS_OF, AS_OF, AS_OF.date())

    def rule_labels(self, run_id: str, uids: Collection[str]) -> dict[str, RuleLabel]:
        return {}

    def rule_alerts(self, run_id: str, rule_uid: str) -> list[AlertRecord]:
        self.alerts_of.append((run_id, rule_uid))
        return [alert_record(run_id=run_id, rule_uid=rule_uid, message=f"of {run_id}")]


@pytest.fixture
def route(
    app: FastAPI, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> tuple[FakeWeekly, FakeTeams, respx.Route]:
    weekly, teams = FakeWeekly(groups()), FakeTeams(team(*TEAM_FOLDERS))
    monkeypatch.setattr(app.state.services, "weekly", weekly)
    monkeypatch.setattr(app.state.services, "teams", teams)
    rules = [
        {**grafana_rule(m.uid, m.title, folder=FOLDER_OF.get(k.removesuffix("-v2"), "ckt-api"))}
        | ({"labels": {"Appchi - x": "true"}} if m.facts.schema == "v2" else {})
        for k, m in RULES.items()
    ]
    ruler, _ = mock_ruler(mock, rules, FOLDER_TITLES)
    for rule in rules:  # a rule page reads its rule (`open_rule`)
        mock.get(f"{RULES_URL}/{rule['uid']}").respond(json=rule)
    return weekly, teams, ruler


def test_the_route_answers_the_page(
    logged_in: TestClient, route: tuple[Any, Any], mock: respx.MockRouter
) -> None:
    for folder in FOLDER_TITLES:
        mock_permissions(mock, VIEWABLE, folder)
    response = logged_in.get("/api/teams/checkout/rules?state=delete_first&week=2026-11-30")
    assert response.status_code == 200
    page = response.json()
    assert [r["uid"] for s in page["sections"] for r in s["rules"]] == [RULES["disk"].uid]
    # The registry is empty here: nothing is migrated, so no rule is a copy.
    assert page["rule_count"] == len(RULES)
    assert route[0].asked == [("checkout", date(2026, 11, 30))]


def test_the_rule_page_reads_the_alerts_of_the_week_it_chose(
    logged_in: TestClient, route: tuple[Any, Any], mock: respx.MockRouter
) -> None:
    """One lookup of the week: the alerts come from the run the groups came from, though a second
    lookup of the week would answer another."""
    mock_permissions(mock, VIEWABLE, "ckt-api")
    uid = RULES["lat"].uid
    response = logged_in.get(f"/api/rules/{uid}?team=checkout&week=2026-11-30")
    assert response.status_code == 200
    assert [a["message"] for a in response.json()["alerts"]] == ["of run-chosen"]
    assert route[0].alerts_of == [("run-chosen", uid)] and route[0].week_asked == 0


def test_the_route_works_out_the_teams_rules_once_from_a_set(
    logged_in: TestClient,
    route: tuple[Any, Any],
    mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once for the registry read and the build, and `made_here` a set (one lookup a rule)."""
    import icecream.rules as rules

    for folder in FOLDER_TITLES:
        mock_permissions(mock, VIEWABLE, folder)
    seen: list[Any] = []
    real = rules.team_uids

    def counting(team_: Any, snap: Any, latest: Any, made_here: Any, extra: Any) -> list[str]:
        seen.append(made_here)
        return real(team_, snap, latest, made_here, extra)

    monkeypatch.setattr(rules, "team_uids", counting)

    assert logged_in.get("/api/teams/checkout/rules").status_code == 200

    assert len(seen) == 1 and isinstance(seen[0], (set, frozenset))


def test_the_route_404s_an_unknown_team_or_week(
    logged_in: TestClient, route: tuple[Any, Any]
) -> None:
    route[1].current = None
    assert logged_in.get("/api/teams/nobody/rules").json()["error"] == "not_found"
    route[1].current = team(*TEAM_FOLDERS)
    route[0].error = WeekNotFound()
    response = logged_in.get("/api/teams/checkout/rules?week=2020-01-05")
    assert (response.status_code, response.json()["error"]) == (404, "week_not_found")


def test_the_route_is_503_with_no_read_from_grafana(
    logged_in: TestClient, route: tuple[Any, Any, respx.Route]
) -> None:
    route[2].mock(side_effect=None, return_value=httpx.Response(500))
    response = logged_in.get("/api/teams/checkout/rules")
    assert (response.status_code, response.json()["error"]) == (503, "grafana_unavailable")


# The rules a week or a migration makes the team's (W6, X5), and the application filter (W7).


def test_extra_uids_are_the_teams_whether_live_or_gone() -> None:
    elsewhere = live_rule("kafka-lag", "Kafka lag", "kafka")
    snap = snapshot(elsewhere)

    plain = team_uids(team(*TEAM_FOLDERS), snap, groups(), [])
    more = team_uids(team(*TEAM_FOLDERS), snap, groups(), [], ["kafka-lag", "gone-b", "gone-a"])

    assert "kafka-lag" not in plain and "kafka-lag" in more
    assert more[-2:] == ["gone-a", "gone-b"]  # gone rules last, sorted
    assert set(more) - set(plain) == {"kafka-lag", "gone-a", "gone-b"}


class TwoWeeks:
    """The latest week and an older chosen one, cut to the application asked for, and the rules
    of that older week whatever the application."""

    def __init__(self, latest: list[RuleGroup], chosen: list[RuleGroup], uids: list[str]) -> None:
        self.latest, self.chosen, self.uids, self.asked, self.uids_of = latest, chosen, uids, [], []

    def latest_and_chosen_groups(
        self, team_id: str, key: date | None, app: str | None = None
    ) -> tuple[list[RuleGroup], list[RuleGroup], Week | None]:
        self.asked.append((key, app))
        return self.latest, self.chosen, Week("run-old", AS_OF, AS_OF, AS_OF.date())

    def rule_uids(self, run_id: str) -> list[str]:
        self.uids_of.append(run_id)
        return self.uids

    def rule_labels(self, run_id: str, uids: Collection[str]) -> dict[str, RuleLabel]:
        return {}


def test_the_chosen_weeks_rules_and_live_originals_are_the_teams() -> None:
    """A rule that fired only in the chosen week is the team's (wherever it is); the
    original of a live migration is, though its rule is gone and it fired in no week (WK-10, RS-3):
    a row of the team's (any folder), or a clone-and-delete from one of its folders. States come
    from the latest week, which the chosen week's groups do not touch. With an application the
    chosen groups are cut to it, so the week's rules are asked for again: the filter does not
    change which rules the team has (OV-5)."""
    registry = MemoryRegistry(FakeClock())

    def migrated(original: str, copy: str, via: str, folder: str, team_id: str | None) -> None:
        registry.record_migration(
            original_uid=original,
            original_title=original,
            created_uid=copy,
            created_title=copy,
            folder_uid=folder,
            deleted_original=via == "clone-and-delete",
            created_via=via,
            migrated_by="alice",
            team_id=team_id,
        )

    migrated("old-tool-orig", "old-tool-copy", "clone-and-delete", "ckt-api", None)  # its folder
    migrated("team-orig", "team-copy", "clone", "elsewhere", "checkout")  # its own row
    migrated("other-orig", "other-copy", "clone", "elsewhere", "payments")  # another team's
    migrated(
        "dead-orig", "dead-copy", "clone-and-delete", "ckt-api", None
    )  # Icecream deleted the copy
    snap = snapshot(
        live_rule("old-tool-copy", "Copy", "ckt-api", "v2"),
        live_rule("team-orig", "Original", "elsewhere"),
        live_rule("team-copy", "Copy", "elsewhere", "v2"),
        live_rule("other-orig", "Not ours", "elsewhere"),
        live_rule("other-copy", "Not ours", "elsewhere", "v2"),
        live_rule("older", "Fired once", "elsewhere"),
    )
    old = [
        RuleGroup("older", "v1", int(Bit.HEARTBEAT), True, 1, 1, 9),
        RuleGroup("lost", "v1", int(Bit.HEARTBEAT), True, 2, 1, 9),
    ]
    weekly = TwoWeeks(groups(only=("cpu",)), old[:1], ["older", "lost"])  # `lost`: another app
    services = SimpleNamespace(
        rule_cache=SimpleNamespace(snapshot=lambda _team: _done(snap)),
        rule_changes=SimpleNamespace(deleted_uids=lambda uids: {"dead-copy"} & set(uids)),
        weekly=weekly,
        registry=registry,
        settings=SimpleNamespace(grafana_url=GRAFANA),
    )

    def load(app: str | None) -> TeamRules:
        rules, _, chosen, week = asyncio.run(
            load_team_rules(cast(Services, services), team(*TEAM_FOLDERS), date(2026, 11, 23), app)
        )
        assert (chosen, week) == (old[:1], Week("run-old", AS_OF, AS_OF, AS_OF.date()))
        return rules

    rules = load("shop")

    assert weekly.asked == [(date(2026, 11, 23), "shop")] and weekly.uids_of == ["run-old"]
    # The state is the latest week's: no alerts there for `older` or `lost`, so they are quiet;
    # `lost`, in no team folder, may live elsewhere: it is not Deleted.
    assert (rules.state("older"), rules.state("lost")) == ("ready_to_migrate", "ready_to_migrate")
    assert rules.state("old-tool-orig") == "migrated" and rules.view("old-tool-orig").rule is None  # type: ignore[union-attr]
    assert rules.state("team-orig") == "migrated"
    assert rules.view("other-orig") is None and rules.view("dead-orig") is None
    # Without an application the chosen groups are the whole week: no second read.
    weekly.uids_of.clear()
    load(None)
    assert weekly.uids_of == []


async def _done(snap: Snapshot) -> Snapshot:
    return snap
