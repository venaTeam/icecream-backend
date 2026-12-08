"""The weekly screens (stage 3; ICE-14 and ICE-16 build them; the contract has their models)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from starlette.concurrency import run_in_threadpool

from icecream.alerts import alert_page, alerts_page
from icecream.contract import errors
from icecream.contract.models import (
    AlertPage,
    AlertsPage,
    LinkedAlerts,
    Overview,
    Plan,
    Problem,
    SchemaVersion,
    State,
    TabCounts,
    Totals,
    Weeks,
)
from icecream.deps import CallerDep, ServicesDep, require_session
from icecream.errors import ApiError
from icecream.lane_sql import facts_json
from icecream.overview import build_overview
from icecream.plan import build_plan
from icecream.progress import PACE_WEEKS
from icecream.rules import load_team_rules, rule_count
from icecream.teams import TEAM_NOT_FOUND
from icecream.weekly import AlertFilters, WeekNotFound

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/teams/{team_id}", dependencies=[Depends(require_session)])


@router.get("/weeks", responses=errors(404))
async def weeks(team_id: str, services: ServicesDep) -> Weeks:
    """The team's published weeks with their History numbers, newest first (HI-1)."""
    if await run_in_threadpool(services.teams.get, team_id) is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rows = await run_in_threadpool(services.weekly.history, team_id)
    return Weeks(weeks=rows, phase=rows[0].phase if rows else "no_data")


@router.get("/overview", responses=errors(404))
async def overview(
    team_id: str,
    services: ServicesDep,
    week: date | None = None,
    app: str | None = None,
) -> Overview:
    """Where every alert of the week stands (OV-1 to OV-6): the chosen week's alerts, the rules'
    states of today. No week and no key is the empty form (`week` None); an unknown key is 404
    `week_not_found`."""
    team = await run_in_threadpool(services.teams.get, team_id)
    if team is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rules, _, groups, chosen = await load_team_rules(services, team, week, app)
    if chosen is None:
        return build_overview(team, rules, None, [], "no_data", None, False)
    weekly = services.weekly
    applications, phase, found, history = await asyncio.gather(
        run_in_threadpool(weekly.applications, chosen.run_id),
        run_in_threadpool(weekly.phase, team_id, chosen.run_id),
        run_in_threadpool(weekly.loudest, chosen.run_id, app),
        run_in_threadpool(weekly.migrated_weeks, team_id, PACE_WEEKS),
    )
    answer = build_overview(
        team, rules, chosen, groups, phase, found, chosen.latest, applications, history
    )
    log.info("[overview] team %s, week %s: %d alert(s)", team_id, chosen.key, answer.alerts)
    return answer


@router.get("/plan", responses=errors(404))
async def plan(
    team_id: str,
    services: ServicesDep,
    week: date | None = None,
    app: str | None = None,
) -> Plan:
    """What to do first, every v1 rule that fired in its lane, the v2 rules that need work (AP-1
    to AP-5): the chosen week's alerts, the rules' states of today. No week and no key is the
    empty form (`week` None); an unknown key is 404 `week_not_found`."""
    team = await run_in_threadpool(services.teams.get, team_id)
    if team is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rules, _, groups, chosen = await load_team_rules(services, team, week, app)
    if chosen is None:
        return build_plan(rules, None, [], False)
    applications = await run_in_threadpool(services.weekly.applications, chosen.run_id)
    answer = build_plan(rules, chosen, groups, chosen.latest, applications, app)
    log.info("[plan] team %s, week %s: %d alert(s)", team_id, chosen.key, answer.alerts)
    return answer


@router.get("/alerts", responses=errors(404))
async def alerts(
    team_id: str,
    services: ServicesDep,
    week: date | None = None,
    app: str | None = None,
    fix: bool = True,
    schema: SchemaVersion | None = None,
    bucket: State | None = None,
    problem: Problem | None = None,
    rule: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> AlertsPage:
    """The week's alerts, 25 a page, filtered and searched in SQL (AL-1 to AL-4). No week and no
    key is the empty form (`week` None); an unknown key is 404 `week_not_found`."""
    team = await run_in_threadpool(services.teams.get, team_id)
    if team is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rules, _, _, chosen = await load_team_rules(services, team, week)
    if chosen is None:
        return AlertsPage(
            week=None,
            applications=[],
            rows=[],
            page=page,
            visible=0,
            found=Totals(alerts=0, cycles=0, events=0),
            rules=[],
            week_alerts=0,
        )
    filters = AlertFilters(
        app=app, fix=fix, schema=schema, bucket=bucket, problem=problem, rule=rule, q=q, page=page
    )
    applications = await run_in_threadpool(services.weekly.applications, chosen.run_id)
    answer = await run_in_threadpool(
        alerts_page, services.weekly, rules, chosen, filters, applications
    )
    log.info("[alerts] team %s, week %s: %d shown", team_id, chosen.key, answer.visible)
    return answer


@router.get("/linked-alerts/{l2_team_id}", responses=errors(404))
async def linked_alerts(
    team_id: str,
    l2_team_id: str,
    services: ServicesDep,
    week: date | None = None,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
) -> LinkedAlerts:
    """The alerts an LVL3 team sends on a linked LVL2 team's operator: those of the LVL2 team's
    week with the page's key (no key: the LVL3 team's latest, else the LVL2 team's latest) that
    one of the LVL3 team's rules fired, To fix or not, 25 a page, named by those rules. The team's
    rules here are the rules in the team's folders today, V1 and V2 (`TeamRules.in_folders`): never
    one that is the team's only because it fired in its week or through a migration record. An
    application cannot tell two LVL3 teams sharing the operator apart, a folder can. An alert
    with no rule is never listed; a team with no rules lists none. The link's applications are
    answered for the screen only. 404 `not_found` for a team that is unknown, not LVL3 or not
    linked to that LVL2 team; an unknown key is 404 `week_not_found`."""
    team = await run_in_threadpool(services.teams.get, team_id)
    linked = (
        await run_in_threadpool(services.teams.linked_l2, team_id)
        if team is not None and team.level == "L3"
        else []
    )
    link = next((lt for lt in linked if lt.team.team_id == l2_team_id), None)
    if team is None or link is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rules, _, _, chosen = await load_team_rules(services, team, week)
    try:
        l2_week = await run_in_threadpool(
            services.weekly.week, l2_team_id, chosen.key if chosen else None
        )
    except WeekNotFound:
        l2_week = None
    if l2_week is not None and not l2_week.latest:  # found by its key: is it the newest?
        newest = await run_in_threadpool(services.weekly.week, l2_team_id, None)
        l2_week = replace(l2_week, latest=newest is not None and newest.run_id == l2_week.run_id)
    l2, applications = link.team.summary(), list(link.applications)
    if l2_week is None:
        return LinkedAlerts(
            team=l2,
            applications=applications,
            week=None,
            rows=[],
            page=page,
            visible=0,
            found=Totals(alerts=0, cycles=0, events=0),
            hidden=0,
        )
    filters = AlertFilters(fix=False, rule_uids=tuple(rules.in_folders()), page=page)
    shown = await run_in_threadpool(alerts_page, services.weekly, rules, l2_week, filters)
    log.info("[linked-alerts] team %s, %s: %d shown", team_id, l2_team_id, shown.visible)
    return LinkedAlerts(
        team=l2,
        applications=applications,
        week=shown.week,
        rows=shown.rows,
        page=shown.page,
        visible=shown.visible,
        found=shown.found,
        hidden=max(0, shown.week_alerts - shown.visible),  # `week_alerts`: the whole week
    )


@router.get("/alerts/{alert_id}", responses=errors(404))
async def alert(
    team_id: str, alert_id: str, caller: CallerDep, services: ServicesDep, week: date | None = None
) -> AlertPage:
    """One alert of the week with its rule, the others of that rule and its fields against the
    standard (PG-1 to PG-4). An alert the week doesn't have, or an id that is not 64 lowercase hex,
    is 404 `not_found`; one whose rule's folder the caller may not View is 403 `folder_access`
    (GR-2); an unknown key is 404 `week_not_found`."""
    team = await run_in_threadpool(services.teams.get, team_id)
    if team is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rules, _, groups, chosen = await load_team_rules(services, team, week)
    answer = await alert_page(services, caller, rules, groups, chosen, alert_id)
    log.info("[alert] team %s, week %s", team_id, answer.week.key)
    return answer


@router.get("/tabs", responses=errors(404))
async def tabs(team_id: str, services: ServicesDep, week: date | None = None) -> TabCounts:
    """The numbers of the Alerts, Rules and Requests tabs (FR-5): the week's alerts in To fix,
    every application, the listed rules but the copies, and the requests waiting for the team.
    A team with no week has nothing in To fix and still its rules; an unknown key is 404
    `week_not_found`."""
    team = await run_in_threadpool(services.teams.get, team_id)
    if team is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rules, _, _, chosen = await load_team_rules(services, team, week)
    to_fix = (
        0
        if chosen is None
        else await run_in_threadpool(services.weekly.to_fix_count, chosen.run_id, facts_json(rules))
    )
    requests = await run_in_threadpool(services.requests.waiting_for, team_id)
    return TabCounts(to_fix=to_fix, rules=rule_count(rules), requests=requests)
