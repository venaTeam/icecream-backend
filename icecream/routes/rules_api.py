"""A rule, a folder and the rule actions (stage 2 reads; stage 4 actions, ICE-17).

Every read names the team: states are the team's (RS-6).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool

from icecream.actions import reads
from icecream.actions.create import create_rule as create_new_rule
from icecream.actions.delete import delete_rule as remove_rule
from icecream.actions.edit import edit_rule as save_rule
from icecream.actions.migrate import migrate as migrate_rule
from icecream.actions.query import preview as preview_query
from icecream.actions.write import fresh
from icecream.alerts import rule_alerts as alerts_of_rule
from icecream.contract import errors
from icecream.contract.models import (
    Created,
    CreateIn,
    Deleted,
    EditIn,
    FolderRules,
    Migrated,
    MigrateIn,
    PreviewIn,
    QueryPreview,
    Replay,
    ReplayIn,
    Resolved,
    ResolveIn,
    RuleAlerts,
    RuleForm,
    RulePage,
    Saved,
)
from icecream.deps import CallerDep, ServicesDep, require_session
from icecream.errors import ApiError
from icecream.fixes import rule_fixes
from icecream.grafana.access import FolderAccess
from icecream.grafana.errors import failure
from icecream.grafana.rule_cache import LiveRule
from icecream.replay import replay_rule
from icecream.rules import FOLDER_ACCESS, RULE_DELETED, load_team_rules
from icecream.rules import rule_page as build_page
from icecream.teams import TEAM_NOT_FOUND
from icecream.weekly import AlertRecord, Week, WeeklyReader

log = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_session)])

# The `error` codes of each action's answers (ErrorBody.error), by status, for the frontend.
_DB = "`database_unavailable`, `schema_missing`"
_GRAFANA = "`grafana_unavailable`, `grafana_admin_error`, `compliance_error`"
_TEAM = "`not_found` (an unknown team)"
MIGRATE_CODES = {
    400: "`missing_fields`, `no_operator` (the team has no v2 operator mapped), `invalid_values`, "
    "`folder_url`; the last two come with `fields`.",
    403: "`folder_access`: no View on the rule's folder (Edit when the original is deleted), or no "
    "Edit on the destination.",
    404: f"{_TEAM}, or a destination folder Grafana no longer has.",
    409: "`changed` (the rule changed since the form was loaded: offer to load it again), "
    "`already_migrated`, `unavailable` (the rule is gone or is not v1), `title_exists` (the "
    "destination has a rule of that title), `migration_running` (the rule is being migrated).",
    502: f"{_GRAFANA}, `create_failed` (nothing was made), `create_and_undo_failed` (the copy "
    "may exist in Grafana).",
    503: f"{_DB}, `record_failed` (the copy was removed again), `record_and_undo_failed` (the copy "
    "exists in Grafana, unrecorded).",
}
CREATE_CODES = {
    400: "`folder_url`, `title`, `invalid_values` (each with `fields`), `missing_fields`, "
    "`no_operator` (the team has no v2 operator mapped); with a query, `for` and `datasource` "
    "(each with `fields`).",
    403: "`folder_access`: no Edit on the folder; `query_access`: the caller may not query the "
    "query's data source.",
    404: f"{_TEAM}, or a folder Grafana no longer has.",
    409: "`title_exists`: the folder has a rule of that title.",
    502: f"{_GRAFANA}, `create_failed` (nothing was made), `create_and_undo_failed` (the rule may "
    "exist in Grafana).",
    503: f"{_DB}, `record_failed` (the rule was removed again), `record_and_undo_failed` (the rule "
    "exists in Grafana, unrecorded).",
}
EDIT_CODES = {
    400: "`unknown_field`, `message`, `for`, `invalid_values` (each with `fields`), "
    "`missing_fields`, `would_be_v2`.",
    403: "`folder_access`: no Edit on the rule's folder.",
    404: f"{_TEAM}, `rule_deleted`.",
    409: "`changed`: the rule changed in Grafana since the form was loaded; offer to load it again.",
    502: f"{_GRAFANA}, `save_failed` (the save was not confirmed: load the rule again).",
    503: f"{_DB}, `saved_not_shown` (saved in Grafana: load the rule again).",
}
DELETE_CODES = {
    403: "`folder_access`: no Edit on the rule's folder.",
    404: f"{_TEAM}, `rule_deleted`.",
    409: "`migration_running`: the rule is being migrated.",
    502: "`grafana_unavailable`, `grafana_admin_error`, `delete_failed` (nothing changed).",
    503: _DB + ", `backup_failed` (the rule's backup was not saved: nothing changed).",
}


REPLAY_CODES = {
    400: "`pending`: a pending period Grafana does not take (with `fields`).",
    403: "`folder_access`: no View on the rule's folder; `not_team_rule`: the rule is not in one "
    "of the team's folders; `query_access`: the caller may not query one of its data sources.",
    404: f"{_TEAM}, `rule_deleted`.",
    409: "`replay_unavailable`: Grafana's backtest is switched off: hide the replay.",
    429: "`busy` (a replay of the caller's is running: try again when it ends), `replay_limit` "
    "(the team, or the caller, replayed 30 rules in the last hour).",
    502: f"{_GRAFANA}.",
}
PREVIEW_CODES = {
    400: "`datasource` (with `fields`), `query_failed` (Grafana could not run the query).",
    403: "`query_access`: the caller may not query the data source.",
    404: _TEAM + ".",
    429: "`busy`: a query test of the caller's is running.",
    502: f"{_GRAFANA}, `query_failed` (it took too long).",
}


async def _alerts_of(weekly: WeeklyReader, chosen: Week | None, uid: str) -> list[AlertRecord]:
    """The rule's alerts of the very week the page was built from; none for a team with no week."""
    return [] if chosen is None else await run_in_threadpool(weekly.rule_alerts, chosen.run_id, uid)


@router.get("/api/rules/{uid}", responses=errors(404))
async def rule_page(
    uid: str, team: str, caller: CallerDep, services: ServicesDep, week: date | None = None
) -> RulePage:
    """One of the team's rules: its alerts of the week and its live labels (RP-1 to RP-4)."""
    record = await run_in_threadpool(services.teams.get, team)
    if record is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    # Read once, then its folder's View (`open_rule`); its copies are asked of Grafana
    # (`live_copy`). One Grafana has no more is 404 `rule_deleted`, but a Migrated original keeps
    # its page, from the registry (WK-10, RS-3).
    rule: LiveRule | None = None
    raw: Mapping[str, Any] | None = None
    try:
        rule, raw = await reads.open_rule(services, caller, uid, refused=FOLDER_ACCESS)
    except ApiError as exc:
        if exc.error != "rule_deleted":
            raise
    missing: set[str] = set()
    await reads.live_copy(services, uid, missing)
    rules, snapshot, chosen, chosen_week = await load_team_rules(
        services, record, week, opened=rule, missing=missing
    )
    view = rules.view(uid)
    if rule is None and (view is None or view.state != "migrated"):
        raise ApiError(404, "rule_deleted", RULE_DELETED)
    access = FolderAccess(services.admin, caller, services.view_cache)

    async def folder_title() -> str | None:
        """The team's read has it, else one `get_folder`."""
        if rule is None:
            return None
        known = snapshot.folders.get(rule.folder_uid)
        return known or await fresh(services.admin.get_folder(rule.folder_uid))

    # The alerts are read beside the check, and only answered once it has passed.
    viewable, alerts, title = await asyncio.gather(
        access.can_view_all(rules.folders_of(uid)),
        _alerts_of(services.weekly, chosen_week, uid),
        folder_title(),
    )
    page = build_page(rules, uid, chosen, alerts, snapshot, viewable)
    if page.rule.folder is not None and title:
        page.rule.folder.title = title  # the caller may View it (`open_rule`)
    if raw is not None and chosen_week is not None:  # a flapping or stuck problem is of the week
        try:
            page.fixes = await rule_fixes(services, raw, page.what_to_fix, chosen_week.run_id)
        except Exception as exc:
            # The page never needed the flapping read or the group's interval: it answers without.
            log.warning("[rules] the fixes of %s were left out: %s", uid, failure(exc))
    return page


@router.get("/api/rules/{uid}/alerts", responses=errors(404))
async def rule_alerts(
    uid: str, team_id: str, caller: CallerDep, services: ServicesDep
) -> RuleAlerts:
    """The rule's alerts in the team's newest published week, most events first, once the caller
    may View its folder: the assistant's `rule_alerts`, for the rule page."""
    await reads.get_team(services, team_id)
    await reads.open_rule(services, caller, uid, refused=FOLDER_ACCESS)
    return await alerts_of_rule(services.weekly, team_id, uid)


@router.post("/api/rules/{uid}/replay", responses=errors(400, 404, 409, 429, codes=REPLAY_CODES))
async def replay(uid: str, body: ReplayIn, caller: CallerDep, services: ServicesDep) -> Replay:
    """The rule's last 7 days in Grafana's backtest: its incidents with its own pending period and
    with each one asked (one backtest, kept for the rule's version that day)."""
    return await replay_rule(services, caller, uid, body.team_id, body.pending)


@router.post("/api/rules/preview", responses=errors(400, 404, 429, codes=PREVIEW_CODES))
async def preview(body: PreviewIn, caller: CallerDep, services: ServicesDep) -> QueryPreview:
    """Test a new rule's query: the series it returns now, through Grafana's rule preview."""
    return await preview_query(services, caller, body)


@router.post("/api/rules/resolve", responses=errors(400, 404, 409))
async def resolve(body: ResolveIn, caller: CallerDep, services: ServicesDep) -> Resolved:
    """What a pasted rule URL, UID or folder URL names (MG-2, ED-1)."""
    return await reads.resolve(services, caller, body.url)


@router.get("/api/folders/{uid}/rules", responses=errors(404))
async def folder_rules(
    uid: str, team: str, caller: CallerDep, services: ServicesDep
) -> FolderRules:
    """One folder's v1 and v2 rules with the team's states (MG-9)."""
    return await reads.folder_rules(services, caller, team, uid)


@router.get("/api/rules/{uid}/form", responses=errors(404))
async def rule_form(uid: str, team: str, caller: CallerDep, services: ServicesDep) -> RuleForm:
    """The values a rule's form starts from, and the alerts of its week (MG-4 to MG-6, ED-2)."""
    return await reads.rule_form(services, caller, team, uid)


@router.post("/api/rules/{uid}/migrate", responses=errors(400, 404, 409, codes=MIGRATE_CODES))
async def migrate(uid: str, body: MigrateIn, caller: CallerDep, services: ServicesDep) -> Migrated:
    """Copy a v1 rule as its v2 rule, once, after every check (GR-1 to GR-6)."""
    return await migrate_rule(services, caller, uid, body)


@router.post("/api/rules", responses=errors(400, 404, 409, codes=CREATE_CODES))
async def create_rule(body: CreateIn, caller: CallerDep, services: ServicesDep) -> Created:
    """Make a new v2 rule in a folder the caller may Edit, after every check (NW-1)."""
    return await create_new_rule(services, caller, body)


@router.put("/api/rules/{uid}", responses=errors(400, 404, 409, codes=EDIT_CODES))
async def edit_rule(uid: str, body: EditIn, caller: CallerDep, services: ServicesDep) -> Saved:
    """Save a rule's edit, v1 or v2, after every check (ED-2, ED-3, GR-6)."""
    return await save_rule(services, caller, uid, body)


@router.delete("/api/rules/{uid}", responses=errors(404, 409, codes=DELETE_CODES))
async def delete_rule(uid: str, team: str, caller: CallerDep, services: ServicesDep) -> Deleted:
    """Delete a rule in Grafana after the confirmation the screen asked, with its audit (ED-7)."""
    return await remove_rule(services, caller, uid, team)
