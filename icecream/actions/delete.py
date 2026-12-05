"""Delete a rule (ED-7): the confirmation is the screen's, so there is no pause here.

The rule's migration lock is held from the read to the audit, so a delete can't race a migration
of the same rule (GR-4). The rule is read fresh, then Edit is asked on the folder it is in now
(A6), and everything the answer needs (the folder, the team's alerts, the original that loses
Migrated) is read before the DELETE: once Grafana has deleted the rule nothing here can fail the
answer (GR-5). The audit names the rule and who, never a value (NF-6); a failure of it is logged by
uid and the answer stays 200 (A11). Logs name uids and outcomes, never a value (NF-5, NF-6).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool

from icecream.actions.lock import migration_lock
from icecream.actions.reads import get_team
from icecream.actions.write import edit_folder, fresh, fresh_rule
from icecream.contract.models import Deleted, FolderRef, RuleRef
from icecream.errors import ApiError
from icecream.grafana.access import FolderAccess
from icecream.grafana.errors import RuleNotFoundError, failure
from icecream.grafana.rule_cache import Snapshot
from icecream.registry.live import live_migrations
from icecream.rules import viewable
from icecream.urls import folder_url

if TYPE_CHECKING:
    from icecream.deps import Caller, Services

log = logging.getLogger(__name__)

NOT_DELETED = "Grafana did not delete the rule. Nothing changed."


async def _reopened(
    services: Services, caller: Caller, snapshot: Snapshot, uid: str
) -> RuleRef | None:
    """The original that loses Migrated when the live copy `uid` goes (LM-1), by its title only
    when the caller may View its folder (A21). None for a rule that is no live copy, a copy
    whose original is gone, and an original another live copy still keeps Migrated."""
    # `uid` was just read fresh: it lives, in a team folder or not.
    live = snapshot.rules.keys() | {uid}
    rows = await run_in_threadpool(services.registry.migrations_for, [uid])
    row = live_migrations(rows, live).copy_of.get(uid)
    if row is None or row.original_uid is None or row.deleted_original:
        return None
    if (original := snapshot.rules.get(row.original_uid)) is None:
        return None  # deleted in Grafana, not by its migration
    rows = await run_in_threadpool(services.registry.migrations_for, [original.uid])
    if original.uid in live_migrations(rows, live - {uid}).migrated:
        return None
    access = FolderAccess(services.admin, caller, services.view_cache)
    may_view = await access.can_view_all({original.folder_uid})
    shown = original.title if viewable(may_view, original.folder_uid) else original.uid
    return RuleRef(uid=original.uid, title=shown)


async def delete_rule(services: Services, caller: Caller, uid: str, team: str) -> Deleted:
    record = await get_team(services, team)  # an unknown team is a 404 before any check (A4)

    async with migration_lock(services.pool, uid):
        # 1. The rule, fresh, and Edit on the folder it is in now (A6).
        rule = await fresh_rule(services, uid)
        folder_uid = await edit_folder(services, caller, rule)
        title = rule.get("title") or uid

        # 2. What the answer says, read before anything changes.
        snapshot = await services.rule_cache.snapshot(record)
        folder_title = (
            snapshot.folders.get(folder_uid)
            or await fresh(services.admin.get_folder(folder_uid))
            or folder_uid
        )
        reopened = await _reopened(services, caller, snapshot, uid)
        week = await run_in_threadpool(services.weekly.week, team, None)
        groups = (
            []
            if week is None
            else await run_in_threadpool(services.weekly.rule_groups, week.run_id)
        )
        alerts = sum(group.alerts for group in groups if group.rule_uid == uid)

        # 3. The DELETE.
        try:
            await services.admin.delete_rule(uid)
        except RuleNotFoundError:
            pass  # someone deleted it meanwhile: it is gone all the same
        except Exception as exc:
            log.warning("[delete] the rule %s was not deleted: %s", uid, failure(exc))
            raise ApiError(502, "delete_failed", NOT_DELETED) from exc
        services.rule_cache.drop(uid)  # gone from every screen at once (NF-2)

        # 4. Its audit. Grafana has deleted the rule, so a failure here is logged and not
        # answered (A11).
        try:
            await run_in_threadpool(
                services.rule_changes.record,
                rule_uid=uid,
                rule_title=title,
                folder_uid=folder_uid,
                team_id=team,
                action="delete",
                fields=None,  # names only, never values (NF-6)
                by=caller.login,
                reopened_original_uid=reopened.uid if reopened else None,
            )
        except Exception as exc:
            log.error("[delete] the deleted rule %s was not recorded: %s", uid, failure(exc))
    log.info("[delete] %s deleted", uid)
    return Deleted(
        deleted=RuleRef(uid=uid, title=title),
        folder=FolderRef(
            uid=folder_uid,
            title=folder_title,
            url=folder_url(services.settings.grafana_url, folder_uid),
        ),
        alerts=alerts,
        reopened_original=reopened,
    )
