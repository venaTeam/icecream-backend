"""Migrate a v1 rule: its v2 copy, made once, every check before the first change (GR-1 to GR-6).

The steps are the plan's (ICE-17 Task 4). The SQL application lock is held from the read of the
original to the registry insert, so two people pressing together make one copy (GR-4). When a step
fails after the copy exists, the answer says what was done (GR-5). Nothing here reads a check
result, whatever the rule's state (MG-3). Logs name uids and outcomes, never a value (NF-5, NF-6).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any, NoReturn

from starlette.concurrency import run_in_threadpool

from icecream.actions.lock import migration_lock
from icecream.actions.payloads import build_cloned_rule, build_labels, check_values
from icecream.actions.reads import (
    FOLDER_NOT_FOUND,
    RULE_NEEDS_ACCESS,
    _standard,
    _team,
    _unavailable,
    already_migrated,
    live_copy,
)
from icecream.contract.models import FolderRef, Migrated, MigrateIn, RuleRef
from icecream.errors import ApiError
from icecream.grafana.errors import FolderNotFoundError, RuleNotFoundError, failure
from icecream.grafana.rule_cache import LiveRule
from icecream.permissions import FolderPermission, check_folder_permission
from icecream.registry.store import RegistryStore
from icecream.standard import sends_to_v2
from icecream.urls import folder_url, parse_folder_url, rule_view_url

if TYPE_CHECKING:
    from icecream.deps import Caller, Services

log = logging.getLogger(__name__)

CHOOSE_POLICY = "Choose a notification policy."
PASTE_FOLDER = "Paste the folder's URL from Grafana; it contains /dashboards/f/."
UNAVAILABLE = "This rule is no longer available for creation or migration."
CHANGED = "This rule changed in Grafana after you opened it. Load it again to see the changes."
DESTINATION_NEEDS_ACCESS = "The destination requires Grafana folder access."
NOT_CREATED = "The v2 rule could not be created. The original is still in Grafana."
NOT_DELETED = "The v2 rule was created. The original was not deleted."


async def _fresh[T](call: Awaitable[T]) -> T:
    """A Grafana read before any change: its failure is 502, never its text."""
    try:
        return await call
    except Exception as exc:
        raise _unavailable(exc) from exc


async def _allowed(
    services: Services, caller: Caller, folder_uid: str, level: FolderPermission
) -> bool:
    """The caller's permission on the folder, asked of Grafana now (never a cache). A folder
    Grafana doesn't have grants nothing."""
    try:
        return await check_folder_permission(services.admin, folder_uid, caller, level)
    except FolderNotFoundError:
        return False
    except Exception as exc:
        raise _unavailable(exc) from exc


async def _original(services: Services, uid: str) -> dict[str, Any]:
    try:
        return await services.admin.get_rule(uid)
    except RuleNotFoundError:
        raise ApiError(409, "unavailable", UNAVAILABLE) from None
    except Exception as exc:
        raise _unavailable(exc) from exc


def _record(registry: RegistryStore, **row: Any) -> None:
    """The migration's registry row, or an exception: a failed write fails the action (A2)."""
    with registry.transaction() as tx:
        tx.insert_migration(**row)


async def _undo(services: Services, uid: str, copy: LiveRule) -> NoReturn:
    """The copy was made but not recorded: remove it, and say whether that worked (GR-5)."""
    try:
        await services.admin.delete_rule(copy.uid)
    except RuleNotFoundError:
        pass  # already gone
    except Exception as exc:
        log.error(
            "[migrate] the copy %s of %s was neither recorded nor removed: %s",
            copy.uid,
            uid,
            failure(exc),
        )
        raise ApiError(
            503,
            "record_and_undo_failed",
            f"The v2 rule “{copy.title}” was created in Grafana but could not be recorded or "
            "removed. Delete it in Grafana, then try again.",
        ) from exc
    services.rule_cache.drop(copy.uid)
    log.warning("[migrate] the copy %s of %s was not recorded and was removed", copy.uid, uid)
    raise ApiError(503, "record_failed", NOT_CREATED)


async def migrate(services: Services, caller: Caller, uid: str, body: MigrateIn) -> Migrated:
    await _team(services, body.team)  # an unknown team is a 404 before any check (A4)

    # 1. The values and the destination.
    schema = await _standard(services)
    check_values(schema, body.values, v2=True)
    labels, annotations = build_labels(schema, body.values, body.policy)
    if not sends_to_v2(labels):
        # Without a policy the "v2" copy would not send to Appchi V2.
        raise ApiError(400, "policy", CHOOSE_POLICY, {"policy": CHOOSE_POLICY})
    chosen = None
    if body.folder_url is not None:
        chosen = parse_folder_url(body.folder_url, services.settings.grafana_url)
        if chosen is None:
            raise ApiError(400, "folder_url", PASTE_FOLDER, {"folder_url": PASTE_FOLDER})

    # 2. The lock, to the registry insert.
    async with migration_lock(services.pool, uid):
        # 3. The original, fresh. Its own folder is checked before anything is said about it,
        # even that it was migrated (GR-2): Edit when it will be deleted, else View.
        original = await _original(services, uid)
        source: str = original["folderUID"]
        level = FolderPermission.EDIT if body.delete_original else FolderPermission.VIEW
        if not await _allowed(services, caller, source, level):
            raise ApiError(403, "folder_access", RULE_NEEDS_ACCESS)
        if original.get("updated") != body.updated:
            raise ApiError(409, "changed", CHANGED)  # GR-6

        # 4. Once while its copy exists (GR-4, LM-1).
        if (row := await live_copy(services, uid)) is not None:
            raise already_migrated(original.get("title") or uid, row)

        # 5. Edit on the destination.
        dest = chosen or source
        if not await _allowed(services, caller, dest, FolderPermission.EDIT):
            raise ApiError(403, "folder_access", DESTINATION_NEEDS_ACCESS)
        title = await _fresh(services.admin.get_folder(dest))
        if title is None:
            raise ApiError(404, "not_found", FOLDER_NOT_FOUND)

        # 6. Nothing is overwritten (GR-3).
        cloned = build_cloned_rule(original, labels, annotations, dest)
        in_dest = await _fresh(services.admin.list_rules_in_folder(dest))
        if any(rule.get("title") == cloned["title"] for rule in in_dest):
            raise ApiError(409, "title_exists", f"“{cloned['title']}” already exists in {title}.")

        # 7. The copy, shown at once (NF-2).
        try:
            created = await services.admin.create_editable_rule(cloned)
        except Exception as exc:
            log.warning("[migrate] the copy of %s was not created: %s", uid, failure(exc))
            raise ApiError(502, "create_failed", NOT_CREATED) from exc
        copy = services.rule_cache.put(created)

        # 8. Its record. `folder_uid` is the destination of a clone and the original's folder of
        # a clone-and-delete: the legacy writer's rule, read by `rules._ORIGINAL_FOLDER_VIA` (A7).
        try:
            await run_in_threadpool(
                _record,
                services.registry,
                original_uid=uid,
                original_title=original.get("title") or None,
                created_uid=copy.uid,
                created_title=copy.title,
                folder_uid=source if body.delete_original else dest,
                deleted_original=False,
                created_via="clone-and-delete" if body.delete_original else "clone",
                migrated_by=caller.login,
                team_id=body.team,
            )
        except Exception:
            await _undo(services, uid, copy)
    log.info("[migrate] %s migrated to %s", uid, copy.uid)

    # 9. Task 5 deletes the original here when asked; until then it stays, and the answer says so.
    return Migrated(
        copy=RuleRef(uid=copy.uid, title=copy.title),
        copy_url=rule_view_url(services.settings.grafana_url, copy.uid),
        folder=FolderRef(
            uid=dest, title=title, url=folder_url(services.settings.grafana_url, dest)
        ),
        original_deleted=False,
        warning=NOT_DELETED if body.delete_original else None,
    )
