"""What the actions that make a v2 rule (migrate, create) do alike: the checks on the destination,
the POST with its undo, and the registry row with its undo (GR-1, GR-3, GR-5).

Logs name uids and outcomes, never a value (NF-5, NF-6).
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any, NoReturn

from icecream.actions.reads import FOLDER_NOT_FOUND, RULE_NEEDS_ACCESS, team_operator, unavailable
from icecream.errors import ApiError
from icecream.grafana.errors import (
    FolderNotFoundError,
    GrafanaAdminAuthError,
    GrafanaAPIError,
    RuleNotFoundError,
    failure,
)
from icecream.grafana.rule_cache import LiveRule
from icecream.permissions import FolderPermission, check_folder_permission
from icecream.registry.store import RegistryStore
from icecream.rules import RULE_DELETED
from icecream.standard import sends_to_v2

if TYPE_CHECKING:
    from icecream.deps import Caller, Services
    from icecream.teams import TeamRecord

log = logging.getLogger(__name__)

NO_OPERATOR = "No v2 operator mapped"  # TX-3
PASTE_FOLDER = "Paste the folder's URL from Grafana; it contains /dashboards/f/."
DESTINATION_NEEDS_ACCESS = "The destination requires Grafana folder access."
NOT_CREATED = "The v2 rule could not be created. The original is still in Grafana."
NEW_NOT_CREATED = "The v2 rule could not be created."  # no original to mention
CHANGED = "This rule changed in Grafana after you opened it. Load it again to see the changes."


def refuse(field: str, message: str) -> ApiError:
    """400 with the message under the field it is about."""
    return ApiError(400, field, message, {field: message})


def forced_operator(team: TeamRecord) -> str:
    """G-2: the operator of the team's new v2 rule, never the body's. TX-3 when the admins mapped
    none, or the first is no `Appchi - ` label (the rule would not send to Appchi V2)."""
    operator = team_operator(team) or ""
    if not sends_to_v2({operator: "true"}):
        raise ApiError(400, "no_operator", NO_OPERATOR)
    return operator


async def fresh[T](call: Awaitable[T]) -> T:
    """A Grafana read before any change: its failure is 502, never its text."""
    try:
        return await call
    except Exception as exc:
        raise unavailable(exc) from exc


async def allowed(
    services: Services, caller: Caller, folder_uid: str, level: FolderPermission
) -> bool:
    """The caller's permission on the folder, asked of Grafana now (never a cache). A folder
    Grafana doesn't have grants nothing."""
    try:
        return await check_folder_permission(services.admin, folder_uid, caller, level)
    except FolderNotFoundError:
        return False
    except Exception as exc:
        raise unavailable(exc) from exc


async def fresh_rule(services: Services, uid: str) -> dict[str, Any]:
    """The rule as Grafana has it now (never the cache): 404 `rule_deleted` when it has none."""
    try:
        return await services.admin.get_rule(uid)
    except RuleNotFoundError:
        raise ApiError(404, "rule_deleted", RULE_DELETED) from None
    except Exception as exc:
        raise unavailable(exc) from exc


async def edit_folder(services: Services, caller: Caller, rule: dict[str, Any]) -> str:
    """The folder the fresh rule is in now, once the caller has Edit on it (A6, GR-2). A rule
    with no folder grants nothing, as a folder Grafana doesn't have (`allowed`)."""
    folder_uid: str = rule.get("folderUID") or ""
    if not folder_uid or not await allowed(services, caller, folder_uid, FolderPermission.EDIT):
        raise ApiError(403, "folder_access", RULE_NEEDS_ACCESS)
    return folder_uid


async def destination(services: Services, caller: Caller, folder_uid: str) -> str:
    """The title of the folder the rule will be made in, once the caller has Edit on it."""
    if not await allowed(services, caller, folder_uid, FolderPermission.EDIT):
        raise ApiError(403, "folder_access", DESTINATION_NEEDS_ACCESS)
    title = await fresh(services.admin.get_folder(folder_uid))
    if title is None:
        raise ApiError(404, "not_found", FOLDER_NOT_FOUND)
    return title


async def refuse_taken_title(
    services: Services, folder_uid: str, folder_title: str, title: str
) -> None:
    """Nothing is overwritten (GR-3): 409 when the folder has a rule of this title. Titles are
    unique per folder, so the folder's own rules are read: one ruler request."""
    in_folder = await fresh(services.admin.get_folder_rules(folder_uid))
    if any(rule.get("title") == title for rule in in_folder):
        raise ApiError(409, "title_exists", f"“{title}” already exists in {folder_title}.")


def record(registry: RegistryStore, **row: Any) -> int:
    """The migration's registry row and its id, or an exception: a failed write fails the
    action (A2)."""
    with registry.transaction() as tx:
        return tx.insert_migration(**row)


def new_uid() -> str:
    """The rule's uid, chosen before the POST so a POST that fails can still be undone:
    16 characters of `[A-Za-z0-9_-]`, as Grafana allows (at most 40)."""
    return secrets.token_urlsafe(12)


def _refused(exc: Exception) -> bool:
    """Grafana answered the POST with a refusal, so nothing was made. Anything else (a timeout,
    a lost connection, a 5xx) may have come after the rule was saved."""
    if isinstance(exc, GrafanaAdminAuthError):
        return True
    return isinstance(exc, GrafanaAPIError) and exc.status_code < 500


def _of(original: str | None) -> str:
    return f" of {original}" if original else ""


def cache_answer(services: Services, rule: dict[str, Any], answer: Any) -> LiveRule:
    """Put what was sent in the cache with what Grafana answered over it: an answer lacking a
    field is no 500 (NF-2)."""
    answer = answer if isinstance(answer, dict) else {}
    return services.rule_cache.put(
        {**rule, **{key: value for key, value in answer.items() if value}}
    )


async def post_rule(
    services: Services, rule: dict[str, Any], *, original: str | None = None
) -> LiveRule:
    """POST the rule and put it in the cache (NF-2). A failure that may have saved it removes
    it again, by its uid; when that fails too, the answer says it may exist (GR-5). `original`
    is the uid of the rule it copies, for the logs and the message."""
    uid = rule["uid"]
    try:
        created = await services.admin.create_editable_rule(rule)
    except Exception as exc:
        log.warning("[write] the rule %s%s was not created: %s", uid, _of(original), failure(exc))
        if not _refused(exc):
            try:
                await services.admin.delete_rule(uid)
            except RuleNotFoundError:
                pass  # never made
            except Exception as undo:
                log.error(
                    "[write] the rule %s%s may exist and was not removed: %s",
                    uid,
                    _of(original),
                    failure(undo),
                )
                raise ApiError(
                    502,
                    "create_and_undo_failed",
                    f"The v2 rule “{rule['title']}” may have been created in Grafana and could not "
                    "be removed. Check the folder in Grafana, delete it if it is there, then try "
                    "again.",
                ) from exc
        raise ApiError(502, "create_failed", NOT_CREATED if original else NEW_NOT_CREATED) from exc
    return cache_answer(services, rule, created)


async def undo_rule(services: Services, rule: LiveRule, *, original: str | None = None) -> NoReturn:
    """The rule was made but not recorded: remove it, and say whether that worked (GR-5)."""
    try:
        await services.admin.delete_rule(rule.uid)
    except RuleNotFoundError:
        pass  # already gone
    except Exception as exc:
        log.error(
            "[write] the rule %s%s was neither recorded nor removed: %s",
            rule.uid,
            _of(original),
            failure(exc),
        )
        raise ApiError(
            503,
            "record_and_undo_failed",
            f"The v2 rule “{rule.title}” was created in Grafana but could not be recorded or "
            "removed. Delete it in Grafana, then try again.",
        ) from exc
    services.rule_cache.drop(rule.uid)
    log.warning("[write] the rule %s%s was not recorded and was removed", rule.uid, _of(original))
    raise ApiError(503, "record_failed", NOT_CREATED if original else NEW_NOT_CREATED)
