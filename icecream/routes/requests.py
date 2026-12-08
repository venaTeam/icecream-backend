"""Migration requests (docs: dev/mockups/lvl2-lvl3-requests-design.md, "The request" to "API").

The rules of one linked LVL3 team are what an LVL2 team's block shows when it is opened. An LVL2
team sends a request for one of them; the LVL3 team that owns it approves (Icecream's `migrate()`,
as the reviewer), or declines; the LVL2 team may withdraw it while it waits. The server finds the
rule's title, folder and owner itself, from Grafana with the caller's session: never from the body.

A request is closed once (`RequestStore.close`, one guarded UPDATE): of two decisions, the second is
409 `not_waiting`. Approve migrates before it closes, so a copy never exists without a decision
having been tried; a close that lands while migrate runs (a decline, a withdraw, a system
withdraw that saw the new copy) is overridden: the copy exists and this request made it, so the
request ends approved with it. A request is withdrawn by the system when it is opened and its rule
is gone or has a live copy another migration made; one its own approval made ends approved. A list
reads nothing of Grafana but View answers.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from functools import partial
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path
from starlette.concurrency import run_in_threadpool

from icecream.actions import reads
from icecream.actions.migrate import UNAVAILABLE, migrate
from icecream.actions.payloads import check_values
from icecream.actions.write import allowed
from icecream.aio import gather_limited
from icecream.contract import errors
from icecream.contract.models import (
    ApproveIn,
    DeclineIn,
    DraftOut,
    LinkedRuleRow,
    LinkedRules,
    Migrated,
    MigrateIn,
    RequestIn,
    RequestPage,
    RequestRef,
    RequestRow,
    RequestsPage,
    RuleForm,
    RuleRef,
    Status,
    TeamSummary,
)
from icecream.deps import Caller, CallerDep, Services, ServicesDep, require_session
from icecream.errors import INVALID, ApiError
from icecream.grafana.access import FolderAccess
from icecream.grafana.errors import failure
from icecream.grafana.rule_cache import LiveRule
from icecream.links import rule_owner
from icecream.permissions import FolderPermission
from icecream.registry.live import live_migrations, migration_ref
from icecream.requests import SYSTEM, Draft, MigrationRequest, Source
from icecream.routes.rules_api import MIGRATE_CODES
from icecream.rules import gone_uids
from icecream.standard import v2_operator
from icecream.teams import TEAM_NOT_FOUND, TeamRecord
from icecream.urls import rule_view_url

log = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_session)])

# The texts of the answers.
NOT_WAITING = "This request is no longer waiting."
MIGRATED_ELSEWHERE = "The rule was migrated outside this request."
GONE = "The rule no longer exists."
NOT_FOUND = "Not found."  # the text of every other 404
# A request's id: a BIGINT, so a wider one is 422 rather than SQL's overflow.
RequestId = Annotated[int, Path(ge=1, le=2**63 - 1)]
# The widths of `migration_requests` (admin's migration 028), in UTF-16 units as SQL Server counts.
TITLE_MAX, UID_MAX = 512, 64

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


def _team(teams: Mapping[str, TeamSummary], team_id: str) -> TeamSummary:
    # A request outlives its team: one the store no longer lists is named by its id.
    return teams.get(team_id) or TeamSummary(team_id=team_id, name=team_id, level=None, links=[])


def _request_ref(request: MigrationRequest, teams: Mapping[str, TeamSummary]) -> RequestRef:
    return RequestRef(
        id=request.id,
        state=request.state,
        from_team=_team(teams, request.from_team_id),
        requested_at=request.requested_at,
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


SEND_CODES = {
    400: "`missing_fields`, `invalid_values` (the standard refuses the draft, as for migrate).",
    403: "`folder_access`: no View on the rule's folder.",
    404: "`not_found`: an unknown team, a team that is not LVL2, or a rule no linked LVL3 team "
    "owns or whose application the link does not cover; `rule_deleted`.",
    409: "`unavailable` (the rule is not V1), `already_migrated`, `already_requested`.",
    422: "`invalid_request`: a value wider than its column.",
}
READ_CODES = {
    403: "`folder_access`: no View on the rule's folder.",
    404: "`not_found`: no such request, or (withdraw) not one the team sent.",
}
DECIDE_CODES = {
    **READ_CODES,
    403: "`folder_access`: no Edit (decline) or View (withdraw) on the rule's folder.",
    409: "`not_waiting`: the request was approved, declined or withdrawn already.",
}
# Migrate's own, and the request's.
APPROVE_CODES = {
    **MIGRATE_CODES,
    404: "`not_found`: no such request; " + MIGRATE_CODES[404],
    409: "`not_waiting`, or " + MIGRATE_CODES[409],
}


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _cut(text: str, limit: int) -> str:
    """At most `limit` UTF-16 units; a character cut in half is dropped."""
    return text.encode("utf-16-le", "surrogatepass")[: 2 * limit].decode("utf-16-le", "ignore")


def _row(request: MigrationRequest, teams: Mapping[str, TeamSummary], may_view: bool) -> RequestRow:
    # The title, note and reason say what the rule is: only for a caller who may View its folder
    # (GR-2). Another sees its uid.
    return RequestRow(
        id=request.id,
        rule=RuleRef(
            uid=request.rule_uid, title=request.rule_title if may_view else request.rule_uid
        ),
        from_team=_team(teams, request.from_team_id),
        to_team=_team(teams, request.to_team_id),
        state=request.state,
        note=request.note if may_view else None,
        requested_at=request.requested_at,
        decided_at=request.decided_at,
        reason=request.reason if may_view else None,
        copy_uid=request.copy_uid,
        hidden=not may_view,
    )


def _draft(draft: Draft) -> DraftOut:
    return DraftOut(values=draft.values, sources=draft.sources)


async def _get(services: Services, request_id: int) -> MigrationRequest:
    request = await run_in_threadpool(services.requests.get, request_id)
    if request is None:
        raise ApiError(404, "not_found", NOT_FOUND)
    return request


async def _close(
    services: Services,
    request_id: int,
    state: Literal["approved", "declined", "withdrawn"],
    *,
    by: str,
    reason: str | None = None,
    final: Draft | None = None,
    copy_uid: str | None = None,
) -> bool:
    close = partial(services.requests.close, by=by, reason=reason, final=final, copy_uid=copy_uid)
    return await run_in_threadpool(close, request_id, state)


async def _teams(services: Services) -> dict[str, TeamSummary]:
    return {t.team_id: t for t in await run_in_threadpool(services.teams.list)}


async def _may_edit(services: Services, caller: Caller, folder_uid: str) -> bool:
    return await allowed(services, caller, folder_uid, FolderPermission.EDIT)


def _page(
    request: MigrationRequest,
    teams: Mapping[str, TeamSummary],
    form: RuleForm | None,
    may_edit: bool,
) -> RequestPage:
    """The request with its form, for a caller who may View the rule's folder."""
    return RequestPage(
        request=_row(request, teams, may_view=True),
        asked=_draft(request.asked),
        final=_draft(request.final) if request.final else None,
        form=form,
        may_decide=request.state == "requested" and may_edit,
    )


@router.post("/api/teams/{team_id}/requests", responses=errors(400, 404, 409, codes=SEND_CODES))
async def send_request(
    team_id: str, body: RequestIn, caller: CallerDep, services: ServicesDep
) -> RequestPage:
    """Ask the LVL3 team that owns a V1 rule to migrate it with this draft. The team must be LVL2
    and linked to the owner (the first by name of the linked teams that list the rule's folder),
    for the rule's application. The draft is checked against the standard now, as migrate checks
    it, so the owner never receives one that cannot be made."""
    team = await reads.get_team(services, team_id)
    served = (
        await run_in_threadpool(services.teams.linked_l3, team_id) if team.level == "L2" else []
    )
    if not served:  # before anything of Grafana is read
        raise ApiError(404, "not_found", TEAM_NOT_FOUND)
    rule, _raw = await reads.open_rule(services, caller, body.rule_uid)
    owner = rule_owner(rule.folder_uid, rule.labels, served)
    if owner is None:
        raise ApiError(404, "not_found", NOT_FOUND)
    if rule.schema != "v1":
        raise ApiError(409, "unavailable", UNAVAILABLE)
    if (copy := await reads.live_copy(services, rule.uid)) is not None:
        raise reads.already_migrated(rule.title, copy)
    check_values(await reads.get_standard(services), body.values, v2=True)
    if _units(rule.folder_uid) > UID_MAX:  # Grafana's uids are shorter: refused, never cut
        raise ApiError(422, "invalid_request", INVALID, {"rule_uid": INVALID})
    # Every read that can fail comes before the store: a stored request is always answered, so a
    # retry never meets `already_requested`.
    form = await reads.rule_form(services, caller, owner.team.team_id, rule.uid, opened=rule)
    teams = await _teams(services)
    may_edit = await _may_edit(services, caller, rule.folder_uid)
    sources: dict[str, Source] = {name: body.sources.get(name, "ops") for name in body.values}
    request = await run_in_threadpool(
        partial(
            services.requests.send,
            rule_uid=rule.uid,
            rule_title=_cut(rule.title, TITLE_MAX),  # only shown: cut, not refused
            folder_uid=rule.folder_uid,
            from_team_id=team.team_id,
            to_team_id=owner.team.team_id,
            asked=Draft(values=dict(body.values), sources=sources),
            note=(body.note or "").strip() or None,
            by=caller.login,
        )
    )
    log.info("[requests] %s sent request %s for %s", team.team_id, request.id, rule.uid)
    return _page(request, teams, form, may_edit)


@router.get("/api/teams/{team_id}/requests", responses=errors(404))
async def team_requests(team_id: str, caller: CallerDep, services: ServicesDep) -> RequestsPage:
    """What an LVL2 team sent, or what an LVL3 team received, waiting first, then newest first. A
    level change never hides a request still waiting: a team any request waits for lists what it
    received (those need a person), whatever its level; else a team that sent one still waiting
    lists what it sent. A team with neither lists by its level. One read of the requests (two for
    a team not LVL2 that nothing waits for) and one of the teams; of Grafana only the View answers
    of their folders, each once."""
    team = await reads.get_team(services, team_id)
    waiting = await run_in_threadpool(services.requests.waiting_for, team_id)
    sent = (
        await run_in_threadpool(services.requests.sent_by, team_id)
        if not waiting and team.level != "L2"
        else None
    )
    side: Literal["sent", "received"] | None = (
        "received"
        if waiting
        else "sent"
        if team.level == "L2" or any(r.state == "requested" for r in sent or [])
        else "received"
        if team.level == "L3"
        else None
    )
    found: list[MigrationRequest] = []
    if side == "sent":
        found = (
            sent
            if sent is not None
            else await run_in_threadpool(services.requests.sent_by, team_id)
        )
    elif side == "received":
        found = await run_in_threadpool(services.requests.received_by, team_id)
    teams = {t.team_id: t for t in await run_in_threadpool(services.teams.list)} if found else {}
    viewable = await _viewable(services, caller, {r.folder_uid for r in found})
    return RequestsPage(
        side=side,
        waiting=waiting,
        requests=[_row(r, teams, r.folder_uid in viewable) for r in found],
    )


async def open_request(
    services: Services, caller: Caller, request: MigrationRequest
) -> tuple[TeamRecord, LiveRule | None]:
    """Who may read a request: the one decision, made by `GET /api/requests/{id}`, by approve
    before it says whether the request waits, and by the assistant before it tells the model
    anything of the request. The owner team must exist (404); the caller must View the folder the
    rule is in now (`open_rule`: 403 `folder_access`); of a rule that is gone (None) the folder as
    it was sent decides (GR-2). A check that can't be made is 502."""
    team = await reads.get_team(services, request.to_team_id)
    try:
        rule, _raw = await reads.open_rule(services, caller, request.rule_uid)
    except ApiError as exc:
        if exc.error != "rule_deleted":
            raise
        if request.folder_uid not in await _viewable(services, caller, [request.folder_uid]):
            raise ApiError(403, "folder_access", reads.RULE_NEEDS_ACCESS) from None
        return team, None
    return team, rule


@router.get("/api/requests/{request_id}", responses=errors(404, codes=READ_CODES))
async def read_request(
    request_id: RequestId, caller: CallerDep, services: ServicesDep
) -> RequestPage:
    """One request with the rule's form, read fresh with the owner's operator. A request still
    waiting whose rule is gone, or has a live copy made outside it, is withdrawn by the system
    now; one whose own approval made the copy is approved with it."""
    request = await _get(services, request_id)
    team, rule = await open_request(services, caller, request)
    form = (
        await reads.rule_form(
            services, caller, team.team_id, request.rule_uid, opened=rule, team=team
        )
        if rule
        else None
    )
    if request.state == "requested":
        reason = None
        if form is None:
            reason = GONE
        # Grafana is asked only about the copies the registry records, as migrate asks.
        elif (copy := await reads.live_copy(services, request.rule_uid)) is not None:
            if copy.created_via == "request" and copy.team_id == request.to_team_id:
                # This request's approval made it and its close failed: approved, not withdrawn.
                # Guarded (still `requested`), so a decision taken since the read stands.
                if await _close(
                    services, request.id, "approved", by=SYSTEM, copy_uid=copy.created_uid
                ):
                    log.info("[requests] request %s approved by the system", request.id)
                request = await _get(services, request_id)
            else:
                reason = MIGRATED_ELSEWHERE
        if reason and await _close(services, request.id, "withdrawn", by=SYSTEM, reason=reason):
            log.info("[requests] request %s withdrawn by the system", request.id)
            request = await _get(services, request_id)
    may_edit = request.state == "requested" and await _may_edit(
        services, caller, request.folder_uid
    )
    return _page(request, await _teams(services), form, may_edit)


@router.post(
    "/api/requests/{request_id}/approve", responses=errors(400, 404, 409, codes=APPROVE_CODES)
)
async def approve_request(
    request_id: RequestId, body: ApproveIn, caller: CallerDep, services: ServicesDep
) -> Migrated:
    """Migrate the rule as the reviewer, with the reviewer's values: into the rule's own folder,
    keeping the V1 rule, with the operator `migrate()` gives it. Every refusal of migrate is
    answered as it is and leaves the request waiting."""
    request = await _get(services, request_id)
    # Who may read it first: its state is not told to a caller who may not.
    await open_request(services, caller, request)
    if request.state != "requested":
        raise ApiError(409, "not_waiting", NOT_WAITING)
    migrated = await migrate(
        services,
        caller,
        request.rule_uid,
        MigrateIn(
            team=request.to_team_id,
            values=body.values,
            folder_url=None,
            delete_original=False,
            updated=body.updated,
        ),
        created_via="request",
    )
    asked = request.asked
    final = Draft(
        values=dict(body.values),
        sources={
            name: asked.sources.get(name, "owner") if value == asked.values.get(name) else "owner"
            for name, value in body.values.items()
        },
    )
    # The copy exists: whatever happens to the request now, the answer is the copy.
    try:
        closed = await _close(
            services,
            request.id,
            "approved",
            by=caller.login,
            final=final,
            copy_uid=migrated.copy_.uid,
        )
    except Exception as exc:
        log.warning(
            "[requests] request %s made %s but was not closed: %s",
            request.id,
            migrated.copy_.uid,
            failure(exc),
        )
        closed = False  # tried once more below; the rule is migrated whatever happens
    if not closed:
        await _approve_after_copy(services, request.id, caller.login, final, migrated.copy_.uid)
    return migrated


async def _approve_after_copy(
    services: Services, request_id: int, by: str, final: Draft, copy_uid: str
) -> None:
    """This approval's `migrate()` made the copy, so the record says approved: after another close
    (a decline, a withdraw, a system withdraw that saw this very copy) landed while migrate made
    it, or after the approval's own close failed. Logged by id and state, never a note or reason.
    A failure is logged: the copy stands."""
    try:
        before = await run_in_threadpool(services.requests.get, request_id)
        await run_in_threadpool(
            partial(
                services.requests.approve_after_copy,
                request_id,
                by=by,
                final=final,
                copy_uid=copy_uid,
            )
        )
    except Exception as exc:
        log.error(
            "[requests] request %s made %s but is not marked approved: %s",
            request_id,
            copy_uid,
            failure(exc),
        )
        return
    log.warning(
        "[requests] request %s was %s while %s was made from it: marked approved",
        request_id,
        before.state if before else "missing",
        copy_uid,
    )


@router.post("/api/requests/{request_id}/decline", responses=errors(404, 409, codes=DECIDE_CODES))
async def decline_request(
    request_id: RequestId, body: DeclineIn, caller: CallerDep, services: ServicesDep
) -> Status:
    """Close the request with a reason. Needs Edit on the rule's folder, as approving does."""
    request = await _get(services, request_id)
    if not await allowed(services, caller, request.folder_uid, FolderPermission.EDIT):
        raise ApiError(403, "folder_access", reads.RULE_NEEDS_ACCESS)
    if not await _close(services, request.id, "declined", by=caller.login, reason=body.reason):
        raise ApiError(409, "not_waiting", NOT_WAITING)
    return Status(status="declined")


@router.post("/api/requests/{request_id}/withdraw", responses=errors(404, 409, codes=DECIDE_CODES))
async def withdraw_request(
    request_id: RequestId, team: str, caller: CallerDep, services: ServicesDep
) -> Status:
    """The sending team takes its request back. `team` must be the team that sent it, and the
    caller needs View on the rule's folder, as sending did."""
    request = await _get(services, request_id)
    if request.from_team_id != team:  # the same 404 as an unknown id
        raise ApiError(404, "not_found", NOT_FOUND)
    if request.folder_uid not in await _viewable(services, caller, [request.folder_uid]):
        raise ApiError(403, "folder_access", reads.RULE_NEEDS_ACCESS)
    if not await _close(services, request.id, "withdrawn", by=caller.login):
        raise ApiError(409, "not_waiting", NOT_WAITING)
    return Status(status="withdrawn")
