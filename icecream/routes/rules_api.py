"""A rule, a folder and the rule actions (stage 2 reads; stage 4 actions, ICE-17).

Every read names the team: states are the team's (RS-6).
"""

from __future__ import annotations

import asyncio
from datetime import date

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool

from icecream.actions import reads
from icecream.actions.create import create_rule as create_new_rule
from icecream.actions.delete import delete_rule as remove_rule
from icecream.actions.edit import edit_rule as save_rule
from icecream.actions.migrate import migrate as migrate_rule
from icecream.contract import errors
from icecream.contract.models import (
    Created,
    CreateIn,
    Deleted,
    EditIn,
    FolderRules,
    Migrated,
    MigrateIn,
    Resolved,
    ResolveIn,
    RuleForm,
    RulePage,
    Saved,
)
from icecream.deps import CallerDep, ServicesDep, require_session
from icecream.errors import ApiError
from icecream.grafana.access import FolderAccess
from icecream.rules import load_team_rules
from icecream.rules import rule_page as build_page
from icecream.teams import TEAM_NOT_FOUND
from icecream.weekly import AlertRecord, Week, WeeklyReader

router = APIRouter(dependencies=[Depends(require_session)])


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
    rules, snapshot, chosen, chosen_week = await load_team_rules(services, record, week)
    access = FolderAccess(services.admin, caller, services.view_cache)
    # The alerts are read beside the check, and only answered once it has passed.
    viewable, alerts = await asyncio.gather(
        access.can_view_all(rules.folders_of(uid)),
        _alerts_of(services.weekly, chosen_week, uid),
    )
    return build_page(rules, uid, chosen, alerts, snapshot, viewable)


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


@router.post("/api/rules/{uid}/migrate", responses=errors(400, 404, 409))
async def migrate(uid: str, body: MigrateIn, caller: CallerDep, services: ServicesDep) -> Migrated:
    """Copy a v1 rule as its v2 rule, once, after every check (GR-1 to GR-6)."""
    return await migrate_rule(services, caller, uid, body)


@router.post("/api/rules", responses=errors(400, 404, 409))
async def create_rule(body: CreateIn, caller: CallerDep, services: ServicesDep) -> Created:
    """Make a new v2 rule in a folder the caller may Edit, after every check (NW-1)."""
    return await create_new_rule(services, caller, body)


@router.put("/api/rules/{uid}", responses=errors(400, 404, 409))
async def edit_rule(uid: str, body: EditIn, caller: CallerDep, services: ServicesDep) -> Saved:
    """Save a rule's edit, v1 or v2, after every check (ED-2, ED-3, GR-6)."""
    return await save_rule(services, caller, uid, body)


@router.delete("/api/rules/{uid}", responses=errors(404, 409))
async def delete_rule(uid: str, team: str, caller: CallerDep, services: ServicesDep) -> Deleted:
    """Delete a rule in Grafana after the confirmation the screen asked, with its audit (ED-7)."""
    return await remove_rule(services, caller, uid, team)
