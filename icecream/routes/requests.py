"""Migration requests (docs: dev/mockups/lvl2-lvl3-requests-design.md, "API").

The rules of one linked LVL3 team are what an LVL2 team's block shows when it is opened.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from functools import partial

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool

from icecream.actions import reads
from icecream.aio import gather_limited
from icecream.contract import errors
from icecream.contract.models import LinkedRuleRow, LinkedRules, RequestRef, TeamSummary
from icecream.deps import Caller, CallerDep, Services, ServicesDep, require_session
from icecream.errors import ApiError
from icecream.grafana.access import FolderAccess
from icecream.grafana.rule_cache import LiveRule
from icecream.links import rule_owner
from icecream.registry.live import live_migrations, migration_ref
from icecream.requests import MigrationRequest
from icecream.rules import gone_uids
from icecream.standard import v2_operator
from icecream.teams import TEAM_NOT_FOUND
from icecream.urls import rule_view_url

router = APIRouter(dependencies=[Depends(require_session)])

LINKED_RULES_CODES = {
    403: "`folder_access`: the caller may View none of the LVL3 team's folders.",
    404: "`not_found`: an unknown team, or an LVL3 team the team does not serve. Nothing is said "
    "of which.",
    502: "`grafana_unavailable`, `grafana_admin_error`: a View check could not be made.",
    503: "`grafana_unavailable` (no rules read yet), `database_unavailable`, `schema_missing`.",
}


async def _viewable(services: Services, caller: Caller, folder_uids: Collection[str]) -> set[str]:
    """The folders the caller may View, each asked once (kept 30 s). A check that can't be made is
    502, not a refusal: "no access" must mean Grafana said so, as for an opened rule."""
    access = FolderAccess(services.admin, caller, services.view_cache)
    uids = list(folder_uids)
    try:
        answers = await gather_limited(partial(access.check_view, uid) for uid in uids)
    except Exception as exc:
        raise reads.unavailable(exc) from exc
    return {uid for uid, may in zip(uids, answers, strict=True) if may}


def _request_ref(request: MigrationRequest, teams: Mapping[str, TeamSummary]) -> RequestRef:
    # A request outlives its team: one the store no longer lists is named by its id.
    sender = teams.get(request.from_team_id) or TeamSummary(
        team_id=request.from_team_id, name=request.from_team_id, level=None, links=[]
    )
    return RequestRef(
        id=request.id, state=request.state, from_team=sender, requested_at=request.requested_at
    )


@router.get(
    "/api/teams/{team_id}/linked-rules/{l3_team_id}",
    responses=errors(404, codes=LINKED_RULES_CODES),
)
async def linked_rules(
    team_id: str, l3_team_id: str, caller: CallerDep, services: ServicesDep
) -> LinkedRules:
    """The rules of one LVL3 team that the LVL2 team's link covers, V1 not migrated first, then
    by title. Only that team's folders are read (its 60 s snapshot), and only those the caller may
    View are listed. The registry and the open requests are one read each, whatever the count."""
    team = await reads.get_team(services, team_id)
    served = (
        await run_in_threadpool(services.teams.linked_l3, team_id) if team.level == "L2" else []
    )
    # The same 404 for a team that is unknown and one that is not served: no hint which exist.
    linked = next((s for s in served if s.team.team_id == l3_team_id), None)
    if linked is None:
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    owner = linked.team
    viewable = await _viewable(services, caller, owner.folder_uids)
    if owner.folder_uids and not viewable:
        raise ApiError(403, "folder_access", reads.FOLDER_NEEDS_ACCESS)
    snapshot = await services.rule_cache.snapshot(owner)
    # A folder two linked LVL3 teams list is the first's by name: its rules are listed once.
    listed = [
        rule
        for rule in snapshot.rules.values()
        if rule.folder_uid in viewable
        and (found := rule_owner(rule.folder_uid, rule.labels, served)) is not None
        and found.team.team_id == l3_team_id
    ]

    # The copy-exists rule, as every screen decides it (`load_team_rules`): a copy the snapshot
    # doesn't hold may live in another folder, unless it is gone.
    records = await run_in_threadpool(
        services.registry.migrations_for, [rule.uid for rule in listed if rule.schema == "v1"]
    )
    copies = {r.created_uid for r in records if r.created_uid}
    unheld = copies - snapshot.rules.keys()
    deleted = (
        await run_in_threadpool(services.rule_changes.deleted_uids, unheld) if unheld else set()
    )
    live = live_migrations(records, copies - gone_uids(owner, snapshot, records, deleted))
    open_requests = await run_in_threadpool(
        services.requests.open_for, [rule.uid for rule in listed]
    )
    # The senders by name: one read, only when a rule has an open request.
    teams = (
        {t.team_id: t for t in await run_in_threadpool(services.teams.list)}
        if open_requests
        else {}
    )

    def row(rule: LiveRule) -> LinkedRuleRow:
        migrated = None
        if record := live.migrated.get(rule.uid):
            # The copy's title only from a folder the caller may View; a copy in none the team
            # lists is shown by its uid.
            copy = snapshot.rules.get(record.created_uid or "")
            title = copy.title if copy and copy.folder_uid in viewable else record.created_uid
            migrated = migration_ref(record, title)
        request = open_requests.get(rule.uid)
        return LinkedRuleRow(
            uid=rule.uid,
            title=rule.title,
            application=rule.labels.get("application"),
            operator=v2_operator(rule.labels)
            if rule.schema == "v2"
            else rule.labels.get("operator"),
            schema=rule.schema,
            migrated=migrated,
            request=_request_ref(request, teams) if request else None,
            url=rule_view_url(services.settings.grafana_url, rule.uid),
        )

    rows = sorted(
        (row(rule) for rule in listed),
        # V1 rules that can still be migrated first.
        key=lambda r: (
            r.schema_ != "v1" or r.migrated is not None,
            r.title.casefold(),
            r.title,
            r.uid,
        ),
    )
    return LinkedRules(
        team=owner.summary(),
        applications=list(linked.applications),
        rules=rows,
        as_of=snapshot.as_of,
        stale=snapshot.stale,
    )
