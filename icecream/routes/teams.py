"""Teams, their Rules screen and the notification policies (stage 2; ICE-8 builds them)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from datetime import date
from functools import partial
from typing import Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from icecream.aio import gather_limited
from icecream.contract import errors
from icecream.contract.models import Policy, RulesPage, State, Team, TeamIn, TeamSummary
from icecream.deps import Caller, CallerDep, Services, ServicesDep, require_session
from icecream.errors import (
    COMPLIANCE_FAILED,
    ApiError,
    compliance_error,
    error_response,
    grafana_error,
)
from icecream.grafana.access import FolderAccess, may_view
from icecream.grafana.client import GRAFANA_UNREACHABLE
from icecream.grafana.errors import GrafanaAdminAuthError, failure
from icecream.grafana.rule_cache import GrafanaUnavailable
from icecream.registry.live import live_migrations
from icecream.rules import TeamRules, rules_page, team_uids
from icecream.standard import OPERATOR_LABEL_PREFIX
from icecream.teams import (
    INVALID,
    NO_FOLDER_ACCESS,
    TEAM_NOT_FOUND,
    VERSION_CHANGED,
    TeamRecord,
    validate_team,
)
from icecream.urls import quote_component

log = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(require_session)])


async def _folder_titles(services: Services) -> Mapping[str, str]:
    """Grafana's folder titles; with no list at all a folder shows its UID, not an error."""
    try:
        return (await services.rule_cache.snapshot()).folders
    except GrafanaUnavailable:
        return {}


class _Views:
    """Which folders the caller may View, each asked of Grafana at most once per request.

    An org Admin is never asked (`check_folder_permission` lets them through).
    """

    def __init__(self, services: Services, caller: Caller) -> None:
        self._services = services
        self._caller = caller
        self._answers: dict[str, bool] = {}

    async def _ask(self, uid: str) -> bool:
        return await may_view(self._services.admin, uid, self._caller)

    async def may_view(self, uids: Sequence[str]) -> dict[str, bool]:
        """Any other failure raises: the caller decides what an unknown answer means."""
        ask = [uid for uid in dict.fromkeys(uids) if uid not in self._answers]
        answers = await gather_limited(partial(self._ask, uid) for uid in ask)
        self._answers.update(zip(ask, answers, strict=True))
        return {uid: self._answers[uid] for uid in uids}


async def _answer(services: Services, views: _Views, record: TeamRecord) -> Team:
    """The team, with a folder's title only for a caller who may View the folder (else its UID)."""
    titles = await _folder_titles(services)
    listed = [uid for uid in record.folder_uids if uid in titles]
    try:
        may = await views.may_view(listed)
    except Exception as exc:
        # Fail closed: no titles, the team itself is still answered.
        log.warning("[teams] folder permission check failed: %s", failure(exc))
        may = {}
    return record.titled({uid: titles[uid] for uid in listed if may.get(uid)})


async def _refuse_unviewable(views: _Views, uids: Sequence[str]) -> JSONResponse | None:
    """422 under `folders` when the caller can't View one of the folders just added (Grafana
    says no, 403 or 404, counts); when it can't be told, 502 and nothing is saved."""
    try:
        may = await views.may_view(uids)
    except Exception as exc:
        log.error("[teams] folder permission check failed: %s", failure(exc))
        if isinstance(exc, GrafanaAdminAuthError):  # 401: the service account is misconfigured
            return grafana_error(exc)
        # Unreachable, 5xx or any other answer: never Grafana's own status or text.
        return error_response(502, "grafana_error", GRAFANA_UNREACHABLE)
    if not all(may.values()):
        raise ApiError(422, "invalid_request", INVALID, {"folders": NO_FOLDER_ACCESS})
    return None


@router.get("/api/teams", responses=errors())
async def list_teams(services: ServicesDep) -> list[TeamSummary]:
    return await run_in_threadpool(services.teams.list)


@router.get("/api/teams/{team_id}", responses=errors(404))
async def get_team(team_id: str, caller: CallerDep, services: ServicesDep) -> Team:
    record = await run_in_threadpool(services.teams.get, team_id)
    if record is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    return await _answer(services, _Views(services, caller), record)


@router.post("/api/teams", response_model=Team, responses=errors(409))
async def create_team(
    body: TeamIn, caller: CallerDep, services: ServicesDep
) -> Team | JSONResponse:
    clean = validate_team(body, services.settings.grafana_url)
    views = _Views(services, caller)
    if (refusal := await _refuse_unviewable(views, clean.folder_uids)) is not None:
        return refusal
    record = await run_in_threadpool(services.teams.create, body, caller.login)
    return await _answer(services, views, record)


@router.put("/api/teams/{team_id}", response_model=Team, responses=errors(404, 409))
async def update_team(
    team_id: str, body: TeamIn, caller: CallerDep, services: ServicesDep
) -> Team | JSONResponse:
    clean = validate_team(body, services.settings.grafana_url, saving=True)
    current = await run_in_threadpool(services.teams.get, team_id)
    if current is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    # The write checks this version under a lock, so the folders checked below are the ones
    # compared with what is written.
    if body.version != current.version:
        raise ApiError(409, "version_changed", VERSION_CHANGED)
    views = _Views(services, caller)
    # Folders the team already has are not asked about again.
    added = [uid for uid in clean.folder_uids if uid not in current.folder_uids]
    if (refusal := await _refuse_unviewable(views, added)) is not None:
        return refusal
    record = await run_in_threadpool(services.teams.update, team_id, body, caller.login)
    return await _answer(services, views, record)


@router.get("/api/teams/{team_id}/rules", responses=errors(404))
async def team_rules(
    team_id: str,
    caller: CallerDep,
    services: ServicesDep,
    state: State | Literal["all"] | None = None,
    week: date | None = None,
) -> RulesPage:
    """The team's rules by folder, with today's states (RS-6) and the chosen week's numbers."""
    record = await run_in_threadpool(services.teams.get, team_id)
    if record is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    # Grafana, the weeks' groups and the registry's own rules at once.
    snapshot, (latest, chosen), made_here = await asyncio.gather(
        services.rule_cache.snapshot(),
        run_in_threadpool(services.weekly.latest_and_chosen_groups, team_id, week),
        run_in_threadpool(services.registry.created_by_team, team_id),
    )
    made = frozenset(made_here)
    uids = team_uids(record, snapshot, latest, made)  # once for the registry read and the build
    rows = await run_in_threadpool(services.registry.migrations_for, uids)
    rules = TeamRules.build(
        record,
        snapshot,
        live_migrations(rows, snapshot.rules.keys()),
        latest,
        made,
        grafana_url=services.settings.grafana_url,
        uids=uids,
    )
    access = FolderAccess(services.admin, caller, services.view_cache)
    viewable = await access.can_view_all(rules.folders)
    log.info("[rules] team page: %d rule(s), %d folder(s)", len(uids), len(viewable))
    return rules_page(record, rules, chosen, snapshot, viewable, state)


def _policy_names(answer: Any) -> list[str]:
    """`policies`, as the frontend's `fetchNotificationPolicies` reads it: a list of names."""
    names = answer.get("policies") or []
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise TypeError("The compliance service answered policies in another shape")
    return names


@router.get("/api/policies", response_model=list[Policy], responses=errors())
async def list_policies(services: ServicesDep) -> list[Policy] | JSONResponse:
    try:
        response = await services.compliance.request(
            "GET", f"/notification-policies?prefix={quote_component(OPERATOR_LABEL_PREFIX)}"
        )
        if not response.is_success:
            # The status only: what compliance answered is neither logged nor passed on.
            log.warning("[policies] load failed: HTTP %s", response.status_code)
            raise ApiError(502, "compliance_error", COMPLIANCE_FAILED)
        # Compliance filters by the prefix already; the route does not rely on it.
        names = [n for n in _policy_names(response.json()) if n.startswith(OPERATOR_LABEL_PREFIX)]
    except Exception as exc:
        return compliance_error(exc)
    used_by = await run_in_threadpool(services.teams.v2_users)
    return [Policy(name=name, used_by=used_by.get(name, [])) for name in names]
