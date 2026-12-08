"""What the screens read before an action: a pasted URL, a folder's rules and a rule's form.

Nothing here changes Grafana (GR-1). A rule's title, labels and alerts leave only for a caller who
may View its folder (GR-2); that check comes before anything is built from the rule. Every read
names the team first: an unknown team is a 404 before any check or read (A4).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from starlette.concurrency import run_in_threadpool

from icecream.contract.models import (
    AlertRef,
    FolderRef,
    FolderRules,
    Resolved,
    RuleForm,
    RuleRow,
)
from icecream.errors import ADMIN_ERROR, COMPLIANCE_FAILED, ApiError
from icecream.grafana import rule_cache
from icecream.grafana.access import FolderAccess
from icecream.grafana.client import GRAFANA_UNREACHABLE, GrafanaClient
from icecream.grafana.errors import GrafanaAdminAuthError, RuleNotFoundError, failure
from icecream.grafana.rule_cache import LiveRule
from icecream.links import copy_operator, operator_team
from icecream.registry.store import MigrationRow
from icecream.rules import RULE_DELETED, load_team_rules
from icecream.standard import StandardSchema, resolve_field_value, v2_operator
from icecream.states import STATE_ORDER
from icecream.teams import TEAM_NOT_FOUND, TeamRecord
from icecream.urls import folder_url, parse_folder_uid, parse_folder_url, parse_rule_uid
from icecream.weekly import RuleGroup

if TYPE_CHECKING:
    from icecream.deps import Caller, Services

log = logging.getLogger(__name__)

EMPTY = "Paste the URL of a rule or a folder from Grafana."
NOT_GRAFANA = (
    "That isn't a Grafana alert rule or folder URL. Copy it from the rule's page in Grafana."
)
FOLDER_NEEDS_ACCESS = "This folder requires Grafana folder access."
RULE_NEEDS_ACCESS = "This rule requires Grafana folder access."
FOLDER_NOT_FOUND = "Folder not found."

# The mock's `FOLDER_ORDER` for the v1 lane: what can migrate first, the migrated ones last.
FOLDER_ORDER = ("ready_to_migrate", "review_first", "fix_noise_first", "delete_first", "migrated")


def unavailable(exc: Exception) -> ApiError:
    """A Grafana read failed for a reason other than a missing rule: never its text (NF-5)."""
    if isinstance(exc, GrafanaAdminAuthError):
        return ApiError(502, ADMIN_ERROR, str(exc))
    log.warning("[reads] Grafana read failed: %s", failure(exc))
    return ApiError(502, "grafana_unavailable", GRAFANA_UNREACHABLE)


async def copy_exists(admin: GrafanaClient, uid: str) -> bool:
    """Only a 404 means the copy is gone; other failures propagate."""
    try:
        await admin.get_rule(uid)
    except RuleNotFoundError:
        return False
    return True


async def live_copy(
    services: Services, uid: str, missing: set[str] | None = None
) -> MigrationRow | None:
    """The registry row of the newest copy of this original that Grafana has now, else None.

    Each candidate is confirmed fresh with `get_rule`, never from a cached read: a copy made a
    moment ago by another process counts (GR-4). Only a 404 means a copy is
    gone; any other failure blocks, as 502, instead of answering "not migrated" (A5). A copy in
    `missing` is not asked about, and each copy found gone is added to it.
    """
    rows = await run_in_threadpool(services.registry.migrations_for, [uid])
    newest_first = sorted(
        (row for row in rows if row.original_uid == uid),
        key=lambda row: (row.migrated_at, row.id),
        reverse=True,
    )
    for row in newest_first:
        if not row.created_uid or (missing is not None and row.created_uid in missing):
            continue  # a row of the old tool whose copy is not known, or one known gone
        try:
            if await copy_exists(services.admin, row.created_uid):
                return row
        except Exception as exc:
            raise unavailable(exc) from exc
        if missing is not None:
            missing.add(row.created_uid)
    return None


def already_migrated(title: str, copy: MigrationRow) -> ApiError:
    """409: the rule has a live copy, made on that day (GR-4; no names on pages)."""
    day = copy.migrated_at
    return ApiError(
        409, "already_migrated", f"“{title}” was already migrated on {day.day} {day:%b} {day.year}."
    )


async def _may_view(access: FolderAccess, folder_uid: str) -> bool:
    """Whether the caller may View the folder. A check that can't be made is 502, not a refusal:
    "no access" must mean Grafana said so."""
    try:
        return await access.check_view(folder_uid)
    except Exception as exc:
        raise unavailable(exc) from exc


async def open_rule(
    services: Services, caller: Caller, uid: str, *, refused: str = RULE_NEEDS_ACCESS
) -> tuple[LiveRule, Mapping[str, Any]]:
    """A rule a person opens: one `get_rule`, then the View check on the folder it is in
    (GR-2), before anything of it is used. 404 `rule_deleted` when Grafana has none; 403
    `folder_access` (`refused`, the page's text) without View. It goes into the team caches
    (NF-2), and one Grafana no longer has goes out of them."""
    try:
        raw = await services.admin.get_rule(uid)
    except RuleNotFoundError:
        services.rule_cache.drop(uid)
        raise ApiError(404, "rule_deleted", RULE_DELETED) from None
    except Exception as exc:
        raise unavailable(exc) from exc
    rule = services.rule_cache.put(raw)
    access = FolderAccess(services.admin, caller, services.view_cache)
    if not await _may_view(access, rule.folder_uid):
        raise ApiError(403, "folder_access", refused)
    return rule, raw


async def get_team(services: Services, team_id: str) -> TeamRecord:
    record = await run_in_threadpool(services.teams.get, team_id)
    if record is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    return record


def team_operator(team: TeamRecord) -> str | None:
    """G-2: the operator a v2 rule of the team gets: the first the admins mapped (by position)."""
    return next(iter(team.v2_operators), None)


def _by_title(row: RuleRow) -> tuple[str, str, str]:
    return row.title.casefold(), row.title, row.uid


async def resolve(services: Services, caller: Caller, url: str) -> Resolved:
    """MG-2: what a pasted rule URL, UID or folder URL names, once the caller may View it. A v2
    rule opens Edit (ED-1); a v1 rule that is migrated is refused with the day."""
    value = url.strip()
    if not value:
        raise ApiError(400, "empty", EMPTY)
    if folder := parse_folder_url(value, services.settings.grafana_url):
        access = FolderAccess(services.admin, caller, services.view_cache)
        if not await _may_view(access, folder):
            raise ApiError(403, "folder_access", FOLDER_NEEDS_ACCESS)
        return Resolved(kind="folder", uid=folder, schema=None, migrated=None)
    # A URL shaped like a folder's that `parse_folder_url` refused (another host, user info, a dot
    # segment) is no rule's: its last segment must not be read as a rule UID. A bare UID has no slash.
    folder_shaped = ("/" in value or "\\" in value) and parse_folder_uid(value) is not None
    uid = None if folder_shaped else parse_rule_uid(value)
    if uid is None:
        raise ApiError(400, "not_grafana", NOT_GRAFANA)
    rule, _raw = await open_rule(services, caller, uid)
    if rule.schema == "v1" and (copy := await live_copy(services, uid)) is not None:
        raise already_migrated(rule.title, copy)
    return Resolved(kind="rule", uid=uid, schema=rule.schema, migrated=None)


async def folder_rules(
    services: Services, caller: Caller, team_id: str, folder_uid: str
) -> FolderRules:
    """MG-9: the folder's rules in two lanes, with the team's states. The folder may be any
    folder, not only the team's: a team folder is read from the team's snapshot, another with one
    `get_folder_rules` and one `get_folder`."""
    team = await get_team(services, team_id)
    # The View check first: for a caller who may not, an unknown folder and a hidden one answer
    # alike (no hint which UIDs exist).
    access = FolderAccess(services.admin, caller, services.view_cache)
    if not await _may_view(access, folder_uid):
        raise ApiError(403, "folder_access", FOLDER_NEEDS_ACCESS)
    others: list[LiveRule] = []
    title: str | None = None
    if folder_uid not in team.folder_uids:
        try:
            others = [
                rule_cache._live_rule(raw)
                for raw in await services.admin.get_folder_rules(folder_uid)
            ]
            title = await services.admin.get_folder(folder_uid)
        except Exception as exc:
            raise unavailable(exc) from exc
    rules, snapshot, latest, _week = await load_team_rules(
        services, team, None, opened_folder=others
    )
    in_folder = [uid for uid, rule in snapshot.rules.items() if rule.folder_uid == folder_uid]
    title = title or snapshot.folders.get(folder_uid)
    if title is None and not in_folder:
        raise ApiError(404, "not_found", FOLDER_NOT_FOUND)
    may_view = await access.can_view_all(
        {folder_uid}.union(*(rules.folders_of(uid) for uid in in_folder))
    )
    groups: defaultdict[str, list[RuleGroup]] = defaultdict(list)
    for group in latest:
        if group.rule_uid is not None:
            groups[group.rule_uid].append(group)
    rows = [rules.row(uid, groups[uid], may_view=may_view) for uid in in_folder]
    v1 = sorted(
        (row for row in rows if row.schema_ == "v1"),
        key=lambda row: (FOLDER_ORDER.index(row.state), *_by_title(row)),
    )
    v2 = sorted(
        (row for row in rows if row.schema_ == "v2"),
        key=lambda row: (STATE_ORDER.index(row.state), *_by_title(row)),
    )
    left = sum(row.state != "migrated" for row in v1)
    return FolderRules(
        # The caller may View it: its title, else its UID.
        folder=FolderRef(
            uid=folder_uid,
            title=title or folder_uid,
            url=folder_url(services.settings.grafana_url, folder_uid),
        ),
        v1=v1,
        v2=v2,
        as_of=snapshot.as_of,
        v1_left=left,
        v1_migrated=len(v1) - left,
    )


async def get_standard(services: Services) -> StandardSchema:
    """The standard, the cached one when the compliance service is down."""
    try:
        return await services.standard_schema.get()
    except ApiError:
        raise
    except Exception as exc:
        log.warning("[reads] the standard failed to load: %s", failure(exc))
        raise ApiError(502, "compliance_error", COMPLIANCE_FAILED) from exc


def _values(rule: LiveRule, schema: StandardSchema) -> dict[str, str | None]:
    """Each field of the standard with the rule's value, None when it has none. A v1 rule's
    `component` is its `object` label (MG-6), and None without one."""
    values: dict[str, str | None] = {}
    for field in schema["fields"]:
        name = field["name"]
        if name == "component" and rule.schema == "v1":
            value = rule.labels.get("object")
        else:
            value = resolve_field_value(field, rule.labels, rule.annotations)
        values[name] = value or None
    return values


async def rule_form(
    services: Services,
    caller: Caller,
    team_id: str,
    uid: str,
    *,
    opened: LiveRule | None = None,
    team: TeamRecord | None = None,
) -> RuleForm:
    """What the form of one rule starts from: its live values (read fresh, so `updated` is
    Grafana's now), the week's alerts of the rule (MG-4) and the operator the server will use
    (MG-5). `opened` is the rule when the caller has just opened it (`open_rule`) and `team` the
    record of `team_id` when the caller has just read it: neither is read again."""
    team = team or await get_team(services, team_id)
    rule = opened or (await open_rule(services, caller, uid))[0]

    schema = await get_standard(services)
    rules, _snapshot, groups, week = await load_team_rules(services, team, None, opened=rule)
    access = FolderAccess(services.admin, caller, services.view_cache)
    may_view = await access.can_view_all({rule.folder_uid, *rules.folders_of(uid)})
    alerts = (
        []
        if week is None
        else await run_in_threadpool(services.weekly.rule_alerts, week.run_id, uid)
    )
    values = _values(rule, schema)
    owner: TeamRecord | None = None
    v1_operator = None
    # A v2 rule has its own operator; a v1 rule's copy gets the one migrate gives it, none when
    # migrate would refuse it (TX-3).
    if rule.schema == "v2":
        policy = v2_operator(rule.labels) or team_operator(team)
    else:
        v1_operator = (rule.labels.get("operator") or "").strip() or None
        # For an LVL2 team and a rule a linked LVL3 team owns, the owner's mapping decides, as
        # in migrate and in the owner's approval (`operator_team`).
        served = (
            await run_in_threadpool(services.teams.linked_l3, team.team_id)
            if team.level == "L2" and team.links
            else []
        )
        acting = operator_team(team, rule.folder_uid, rule.labels, served)
        owner = acting if acting.team_id != team.team_id else None
        l2 = (
            await run_in_threadpool(services.teams.linked_l2, acting.team_id)
            if acting.links
            else []
        )
        try:
            policy = copy_operator(acting, rule.labels, l2)
        except ApiError:
            policy = None
    return RuleForm(
        rule=rules.row(uid, groups, may_view=may_view),
        folder=rules.folder_ref(rule.folder_uid, may_view),
        values=values,
        carried=[name for name, value in values.items() if value],
        updated=rule.updated,
        alerts=[AlertRef(alert_id=a.alert_id, message=a.message or "") for a in alerts],
        policy=policy,
        owner=owner.summary() if owner else None,
        v1_operator=v1_operator,
    )
