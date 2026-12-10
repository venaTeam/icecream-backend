"""Migrate a v1 rule: its v2 copy, made once, every check before the first change (GR-1 to GR-6).

The steps are the plan's (ICE-17 Tasks 4 and 5). The SQL application lock is held from the read
of the original to the end of its delete, so two people pressing together make one copy (GR-4). The
original is deleted only after the copy and its record exist (GR-1, ED-7). When a step fails after
the copy exists, the answer says what was done (GR-5). Nothing here reads a check result, whatever
the rule's state (MG-3). Logs name uids and outcomes, never a value (NF-5, NF-6).
"""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from starlette.concurrency import run_in_threadpool

from icecream.actions.lock import migration_lock
from icecream.actions.payloads import build_cloned_rule, build_labels, check_values
from icecream.actions.reads import (
    RULE_NEEDS_ACCESS,
    already_migrated,
    get_standard,
    get_team,
    live_copy,
    unavailable,
)
from icecream.actions.write import (
    CHANGED,
    PASTE_FOLDER,
    allowed,
    destination,
    new_uid,
    post_rule,
    record,
    refuse_taken_title,
    undo_rule,
)
from icecream.contract.models import FolderRef, Migrated, MigrateIn, RuleRef
from icecream.errors import ApiError
from icecream.grafana.errors import RuleNotFoundError, failure
from icecream.links import copy_operator, operator_team
from icecream.permissions import FolderPermission
from icecream.registry.store import RegistryStore
from icecream.standard import sends_to_v2
from icecream.urls import folder_url, parse_folder_url, rule_view_url

if TYPE_CHECKING:
    from icecream.deps import Caller, Services

log = logging.getLogger(__name__)

UNAVAILABLE = "This rule is no longer available for creation or migration."
NOT_DELETED = "The v2 rule was created. The original was not deleted."
# The surfaces that may name a plain clone. Closed: other readers of `created_via` (`rules`,
# `registry`, History) give each stored value its meaning, so an unknown or reused one would mislead.
_NAMED_VIA = frozenset({"assistant", "request"})


async def _original(services: Services, uid: str) -> dict[str, Any]:
    try:
        return await services.admin.get_rule(uid)
    except RuleNotFoundError:
        raise ApiError(409, "unavailable", UNAVAILABLE) from None
    except Exception as exc:
        raise unavailable(exc) from exc


def _mark_deleted(registry: RegistryStore, row_id: int) -> None:
    with registry.transaction() as tx:
        tx.mark_original_deleted(row_id)


async def _delete_original(
    services: Services,
    caller: Caller,
    uid: str,
    body: MigrateIn,
    original: dict[str, Any],
    row_id: int,
) -> bool:
    """Delete the original, now that its copy and the record of it exist (GR-1, ED-7). False when
    Grafana refused or failed: the copy and its record stay (GR-5). Once it is deleted the answer
    is True whatever the bookkeeping does: Grafana and the copy are right, and Migrated is decided
    live (LM-1), so a failed update or audit is logged by row id and uid, never by a value. With no
    backup of the original it is not deleted (False): never gone with no way back."""
    try:
        await run_in_threadpool(services.rule_changes.back_up, original, caller.login)
    except Exception as exc:
        log.error(
            "[migrate] the original %s was not backed up, so not deleted: %s", uid, failure(exc)
        )
        return False
    try:
        await services.admin.delete_rule(uid)
    except RuleNotFoundError:
        pass  # someone deleted it meanwhile: it is gone all the same
    except Exception as exc:
        log.error("[migrate] the original %s was not deleted: %s", uid, failure(exc))
        return False
    services.rule_cache.drop(uid)
    steps = {
        "record update": partial(_mark_deleted, services.registry, row_id),
        "audit": partial(
            services.rule_changes.record,
            rule_uid=uid,
            rule_title=original.get("title") or uid,
            folder_uid=original["folderUID"],
            team_id=body.team,
            action="delete_original",
            fields=None,  # names only, never values (NF-6)
            by=caller.login,
        ),
    }
    for what, step in steps.items():
        try:
            await run_in_threadpool(step)
        except Exception as exc:
            log.error(
                "[migrate] the %s of the deleted original %s (row %s) failed: %s",
                what,
                uid,
                row_id,
                failure(exc),
            )
    return True


async def migrate(
    services: Services,
    caller: Caller,
    uid: str,
    body: MigrateIn,
    *,
    created_via: Literal["assistant", "request"] | None = None,
) -> Migrated:
    """`created_via` names a plain clone made by another surface; None keeps "clone" and
    "clone-and-delete". A named surface never deletes: its row's `folder_uid` is the destination."""
    if created_via is not None and (created_via not in _NAMED_VIA or body.delete_original):
        raise ValueError("created_via is not a surface that makes a plain clone")  # no value (NF-5)
    team = await get_team(services, body.team)  # an unknown team is a 404 before any check (A4)
    # The copy's operator follows the original's V1 operator and, for an LVL2 team, its owner
    # (`operator_team`), so it is chosen once the original is read. A team with no links can
    # only get its own: refused now (TX-3).
    served = (
        await run_in_threadpool(services.teams.linked_l3, team.team_id)
        if team.level == "L2" and team.links
        else []
    )
    l2 = (
        await run_in_threadpool(services.teams.linked_l2, team.team_id)
        if team.links and not served
        else []
    )
    if not l2 and not served:
        copy_operator(team, {}, [])

    # 1. The values and the destination.
    schema = await get_standard(services)
    check_values(schema, body.values, v2=True)
    chosen = None
    if body.folder_url is not None:
        chosen = parse_folder_url(body.folder_url, services.settings.grafana_url)
        if chosen is None:
            raise ApiError(400, "folder_url", PASTE_FOLDER, {"folder_url": PASTE_FOLDER})

    # 2. The lock, to the end of step 9.
    async with migration_lock(services.pool, uid):
        # 3. The original, fresh. Its own folder is checked before anything is said about it,
        # even that it was migrated (GR-2): Edit when it will be deleted, else View.
        original = await _original(services, uid)
        source: str = original.get("folderUID") or ""  # no folder grants nothing (as `edit_folder`)
        level = FolderPermission.EDIT if body.delete_original else FolderPermission.VIEW
        if not source or not await allowed(services, caller, source, level):
            raise ApiError(403, "folder_access", RULE_NEEDS_ACCESS)
        if original.get("updated") != body.updated:
            raise ApiError(409, "changed", CHANGED)  # GR-6
        if sends_to_v2(original.get("labels") or {}):
            raise ApiError(409, "unavailable", UNAVAILABLE)  # only a v1 rule migrates
        rule_labels = original.get("labels") or {}
        acting = operator_team(team, source, rule_labels, served)
        if acting is not team:  # a linked LVL3 team's rule: its mapping and its LVL2 teams
            l2 = await run_in_threadpool(services.teams.linked_l2, acting.team_id)
        operator = copy_operator(acting, rule_labels, l2)
        labels, annotations = build_labels(schema, body.values, operator)

        # 4. Once while its copy exists (GR-4, LM-1).
        if (row := await live_copy(services, uid)) is not None:
            raise already_migrated(original.get("title") or uid, row)

        # 5. Edit on the destination.
        dest = chosen or source
        title = await destination(services, caller, dest)

        # 6. Nothing is overwritten (GR-3).
        cloned = {**build_cloned_rule(original, labels, annotations, dest), "uid": new_uid()}
        await refuse_taken_title(services, dest, title, cloned["title"])

        # 7. The copy, shown at once (NF-2).
        copy = await post_rule(services, cloned, original=uid)

        # 8. Its record. `folder_uid` is the destination of a clone and the original's folder of
        # a clone-and-delete: the legacy writer's rule, read by `rules._ORIGINAL_FOLDER_VIA` (A7).
        try:
            row_id = await run_in_threadpool(
                record,
                services.registry,
                original_uid=uid,
                original_title=original.get("title") or None,
                created_uid=copy.uid,
                created_title=copy.title,
                folder_uid=source if body.delete_original else dest,
                deleted_original=False,
                created_via=created_via
                or ("clone-and-delete" if body.delete_original else "clone"),
                migrated_by=caller.login,
                team_id=body.team,
            )
        except Exception:
            await undo_rule(services, copy, original=uid)
        log.info("[migrate] %s migrated to %s", uid, copy.uid)

        # 9. The original, only after the copy and its record exist, and still under the lock:
        # nobody else migrates it while it is being deleted.
        deleted = body.delete_original and await _delete_original(
            services, caller, uid, body, original, row_id
        )
    return Migrated(
        copy=RuleRef(uid=copy.uid, title=copy.title),
        copy_url=rule_view_url(services.settings.grafana_url, copy.uid),
        folder=FolderRef(
            uid=dest, title=title, url=folder_url(services.settings.grafana_url, dest)
        ),
        original_deleted=deleted,
        warning=NOT_DELETED if body.delete_original and not deleted else None,
    )
