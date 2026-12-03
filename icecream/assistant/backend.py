"""The assistant's read-only view of Grafana rules, as the signed-in person.

`AssistantBackend` is the only thing the tools depend on. `IcecreamBackend` reads through
Icecream's rule cache and its folder View filter (GR-2), the same check the screens use: a rule
or folder the person can't open in Icecream is never shown, and reads as one that doesn't exist.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import Any, Protocol

from starlette.concurrency import run_in_threadpool

from icecream.actions.reads import get_standard, live_copy
from icecream.assistant.dryrun import compare, incidents
from icecream.assistant.evidence.collect import rule_evidence
from icecream.assistant.evidence.extract import Evidence
from icecream.assistant.grafana import AssistantGrafana, BacktestDisabledError
from icecream.assistant.rule_condition import (
    ConditionError,
    apply_condition,
    condition_of,
    parse_for,
)
from icecream.deps import Caller, Services
from icecream.grafana.access import FolderAccess, ViewCache
from icecream.grafana.errors import FolderNotFoundError, RuleNotFoundError, failure
from icecream.grafana.rule_cache import LiveRule
from icecream.permissions import grants_allow
from icecream.registry.live import live_migrations
from icecream.rules import viewable
from icecream.standard import (
    OPERATOR_LABEL_PREFIX,
    classify_rule_against_schema,
    sends_to_v2,
)
from icecream.urls import (
    parse_absolute_url,
    parse_folder_uid,
    parse_folder_url,
    parse_rule_uid,
    quote_component,
    rule_view_url,
)

log = logging.getLogger(__name__)

# One answer for "doesn't exist" and "you can't open it", so access can't be probed.
RULE_NOT_FOUND_MESSAGE = (
    "No alert rule you can open was found at that link: it doesn't exist or you don't "
    "have access to it. A rule link looks like https://<grafana>/alerting/grafana/<rule uid>/view."
)
FOLDER_NOT_FOUND_MESSAGE = (
    "No folder you can open was found at that link: it doesn't exist or you don't have "
    "access to it. A folder link looks like https://<grafana>/dashboards/f/<folder uid>/."
)
UPSTREAM_MESSAGE = "Could not reach Grafana or the compliance service."
NOT_A_RULE_URL = "Not a Grafana rule URL."
NOT_A_FOLDER_URL = "Could not parse folder UID from URL."
OTHER_GRAFANA_FOLDER_URL = (
    "That folder link is not on this Grafana. Send a link from {grafana} or the folder's UID."
)
COMPLIANCE_FAILED_MESSAGE = "Compliance check failed."
QUERY_FORBIDDEN_MESSAGE = (
    "The user may not query one of this rule's data sources in Grafana, or that couldn't be "
    "checked, so no dry run is possible."
)
# Grafana's expression engine: a query step, not a data source anyone has permissions on.
EXPRESSION_DATASOURCE = "__expr__"
# A data source's lowest permission (Grafana Enterprise), the one a query needs.
QUERY_LEVEL = 1
FOLDER_LIST_LIMIT = 50
CHECKLIST_LIMIT = 100
KNOWN_VALUE_FIELDS = ("site", "application", "component", "network", "environment")
KNOWN_VALUE_LIMIT = 30
DRY_RUN_DAYS = 7
DEFAULT_INTERVAL_S = 60
# Grafana's backtest evaluates the rule once per step (a week at 1m is ~10k queries):
# its own timeout, and at most two running at once across the process.
BACKTEST_TIMEOUT_S = 60.0
MAX_CONCURRENT_BACKTESTS = 2
_backtests = asyncio.Semaphore(MAX_CONCURRENT_BACKTESTS)
BACKTEST_DISABLED_MESSAGE = (
    "Grafana's backtest is switched off on this Grafana (feature toggle "
    "alertingBacktesting), so no dry run is possible here."
)
CHECKLIST_ORDER = {"needs_fields": 0, "migrated": 1, "v2": 2}
FOLDER_NOTE = (
    "Quick scan by Icecream, not the compliance engine. "
    "Run check_rule for an exact verdict on a rule."
)
VERDICT_FIELD_KEYS = (
    "name",
    "location",
    "status",
    "observed_value",
    "expected_value",
    "reason_code",
    "message",
)


class ToolError(Exception):
    """A lookup failed in a way the model should explain to the user."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class AssistantBackend(Protocol):
    async def check_rule(self, rule_url: str) -> dict[str, Any]: ...

    async def rule_definition(self, rule_url: str) -> dict[str, Any]: ...

    async def folder_scan(self, folder_url: str) -> dict[str, Any]: ...

    async def operators(self) -> list[str]: ...

    async def visible_operators(self) -> list[str]: ...

    async def team_operators(self, team_id: str) -> list[str]: ...

    async def known_values(self) -> dict[str, list[dict[str, Any]]]: ...

    async def migration_target(self, rule_url: str) -> dict[str, Any]: ...

    async def evidence(self, rule_url: str) -> Evidence: ...

    async def dry_run(
        self, rule_url: str, *, threshold: float | None, for_: str | None
    ) -> dict[str, Any]: ...


class IcecreamBackend:
    """One per turn. Grafana is read with Icecream's service account, and only after the
    person's View check on the folder."""

    def __init__(
        self,
        services: Services,
        caller: Caller,
        grafana: AssistantGrafana,
        query_access: ViewCache | None = None,
    ) -> None:
        self._services = services
        self._caller = caller
        self._grafana = grafana
        self._access = FolderAccess(services.admin, caller, services.view_cache)
        # Per (login, data source): whether the caller may query it. The app's, or this turn's.
        self._query_access = query_access or ViewCache(services.clock)
        # The snapshot's rules in folders the caller may View, read once per turn.
        self._viewable: list[LiveRule] | None = None

    async def _rule(self, rule_url: str) -> dict[str, Any]:
        """The rule behind a link or UID, read fresh, once the caller may View its folder.
        Nothing about the rule is used before that check passes."""
        uid = parse_rule_uid(rule_url)
        if uid is None:
            raise ToolError(NOT_A_RULE_URL, "INVALID_URL")
        try:
            rule = await self._services.admin.get_rule(uid)
            folder = rule.get("folderUID")
            # A rule with no folder grants nothing: no call for an empty uid.
            allowed = bool(folder) and await self._access.check_view(str(folder))
        except Exception as exc:
            raise _tool_error(exc) from exc
        if not allowed:
            # Exactly like a rule that doesn't exist: another tenant's rule can't be probed.
            raise ToolError(RULE_NOT_FOUND_MESSAGE, "RULE_NOT_FOUND")
        return rule

    async def _may_query(self, rule: dict[str, Any]) -> bool:
        """Whether the caller may query every data source the rule's queries read (A8, EA-4).

        Grafana OSS has no per-data-source permissions (the API is 404, and Grafana's edition
        says Open Source): there every org Viewer can query every data source in Explore, so
        the folder View check already made is the answer. A check that fails any other way,
        a 404 from anything but OSS included, is False (fail closed), not kept.
        """
        login = self._caller.login
        sources = {
            str(query.get("datasourceUid") or "")
            for query in rule.get("data") or []
            if isinstance(query, dict)
        } - {EXPRESSION_DATASOURCE}
        for uid in sorted(sources):
            if not uid:
                return False  # a query without a data source: nothing to check it against
            allowed = self._query_access.get(login, uid)
            if allowed is None:
                try:
                    grants = await self._grafana.datasource_permissions(uid)
                except Exception as exc:
                    log.warning("[assistant] data source check failed: %s", failure(exc))
                    return False
                allowed = grants is None or grants_allow(grants, self._caller, QUERY_LEVEL)
                self._query_access.put(login, uid, allowed)
            if not allowed:
                return False
        return True

    async def _folder(self, folder_url: str) -> str:
        """The folder's UID once the caller may View it."""
        value = folder_url.strip()
        bare = "/" not in value and "\\" not in value
        folder = parse_folder_url(value, self._services.settings.grafana_url) or (
            parse_folder_uid(value) if bare else None
        )
        if folder is None:
            grafana = self._services.settings.grafana_url
            link, root = parse_absolute_url(value), parse_absolute_url(grafana)
            if not bare and link and root and link.netloc.lower() != root.netloc.lower():
                raise ToolError(OTHER_GRAFANA_FOLDER_URL.format(grafana=grafana), "INVALID_URL")
            raise ToolError(NOT_A_FOLDER_URL, "INVALID_URL")
        try:
            allowed = await self._access.check_view(folder)
        except Exception as exc:
            raise _tool_error(exc) from exc
        if not allowed:
            raise ToolError(FOLDER_NOT_FOUND_MESSAGE, "FOLDER_NOT_FOUND")
        return folder

    async def check_rule(self, rule_url: str) -> dict[str, Any]:
        rule = await self._rule(rule_url)
        uid = str(rule.get("uid") or "")
        try:
            # The UID, so the service evaluates exactly the rule checked above.
            response = await self._services.compliance.evaluate(uid)
            data = response.json() if response.is_success else None
        except Exception as exc:
            raise _tool_error(exc) from exc
        if not isinstance(data, dict):
            # Never the service's own text, which can carry Grafana's answer (NF-5).
            raise ToolError(COMPLIANCE_FAILED_MESSAGE, "COMPLIANCE_ERROR")
        try:
            # Migrated is Icecream's live-copy check (LM-1, GR-4), not the service's field.
            copy = await live_copy(self._services, uid)
        except Exception as exc:
            raise _tool_error(exc) from exc
        # The copy's link, so the answer can point to it: only in a folder the caller may View.
        copy_url = None
        if (
            copy
            and copy.created_uid
            and copy.folder_uid
            and await self._access.can_view(copy.folder_uid)
        ):
            copy_url = rule_view_url(self._services.settings.grafana_url, copy.created_uid)
        return {
            "rule_uid": data.get("rule_uid"),
            "rule_title": data.get("rule_title"),
            "folder_uid": data.get("folder_uid") or rule.get("folderUID"),
            "standard_version": data.get("standard_version"),
            "overall_status": data.get("overall_status"),
            "migrated": copy is not None,
            "v2_rule_url": copy_url,
            "fields": [
                {key: field.get(key) for key in VERDICT_FIELD_KEYS}
                for field in data.get("fields") or []
                if isinstance(field, dict)
            ],
        }

    async def rule_definition(self, rule_url: str) -> dict[str, Any]:
        rule = await self._rule(rule_url)
        return {
            "uid": rule.get("uid"),
            "title": rule.get("title"),
            "folder_uid": rule.get("folderUID"),
            "rule_group": rule.get("ruleGroup"),
            "condition": rule.get("condition"),
            "for": rule.get("for"),
            "no_data_state": rule.get("noDataState"),
            "exec_err_state": rule.get("execErrState"),
            "is_paused": bool(rule.get("isPaused")),
            "labels": rule.get("labels") or {},
            "annotations": rule.get("annotations") or {},
            "queries": [
                {
                    "ref_id": query.get("refId"),
                    "datasource_uid": query.get("datasourceUid"),
                    "model": query.get("model"),
                }
                for query in rule.get("data") or []
                if isinstance(query, dict)
            ],
        }

    async def folder_scan(self, folder_url: str) -> dict[str, Any]:
        folder = await self._folder(folder_url)
        services = self._services
        try:
            snapshot = await services.rule_cache.snapshot()
            rules = [rule for rule in snapshot.rules.values() if rule.folder_uid == folder]
            # Not in the folder list, which may be 10 minutes old: ask Grafana, once.
            if (
                not rules
                and folder not in snapshot.folders
                and await services.admin.get_folder(folder) is None
            ):
                raise FolderNotFoundError(folder)
            schema = await get_standard(services)
            rows = await run_in_threadpool(
                services.registry.migrations_for, [rule.uid for rule in rules]
            )
        except Exception as exc:
            raise _tool_error(exc) from exc
        # The one place Icecream decides Migrated (LM-1).
        migrated = live_migrations(rows, snapshot.rules).migrated
        v1: list[dict[str, Any]] = []
        v2: list[dict[str, Any]] = []
        for rule in rules:
            summary: dict[str, Any] = {
                "uid": rule.uid,
                "title": rule.title,
                "rule_url": rule_view_url(services.settings.grafana_url, rule.uid),
            }
            # V1 or V2 as the screens split them (ST-1).
            if rule.schema == "v1":
                summary["missing_fields"] = classify_rule_against_schema(
                    schema, rule.labels, rule.annotations
                )
                summary["migrated"] = rule.uid in migrated
                v1.append(summary)
            else:
                v2.append(summary)
        # Migrated rules sink to the end of the v1 list; nothing is hidden.
        v1.sort(key=lambda rule: bool(rule["migrated"]))
        data = {"folder_uid": folder, "counts": {"v1": len(v1), "v2": len(v2)}, "v1": v1, "v2": v2}
        return {
            "folder_uid": folder,
            "counts": data["counts"],
            "checklist": _checklist(data),
            "v1_total": len(v1),
            "v1": [
                {
                    "title": rule.get("title"),
                    "rule_url": rule.get("rule_url"),
                    "missing_fields": rule.get("missing_fields") or [],
                    "migrated": bool(rule.get("migrated")),
                }
                for rule in v1[:FOLDER_LIST_LIMIT]
            ],
            "note": FOLDER_NOTE,
        }

    async def operators(self) -> list[str]:
        path = f"/notification-policies?prefix={quote_component(OPERATOR_LABEL_PREFIX)}"
        try:
            response = await self._services.compliance.request("GET", path)
            data = response.json()
        except Exception as exc:
            raise _tool_error(exc) from exc
        if not response.is_success or not isinstance(data, dict):
            raise ToolError("Could not list the notification policies.", "COMPLIANCE_ERROR")
        return [str(policy) for policy in data.get("policies") or []]

    async def viewable_rules(self) -> list[LiveRule]:
        """The snapshot's rules in folders the caller may View (once per backend, one backend
        per turn). A folder whose check can't be made is left out (fail closed), and so is a
        rule with no folder."""
        if self._viewable is None:
            try:
                snapshot = await self._services.rule_cache.snapshot()
            except Exception as exc:
                raise _tool_error(exc) from exc
            rules = [rule for rule in snapshot.rules.values() if rule.folder_uid]
            may_view = await self._access.can_view_all(rule.folder_uid for rule in rules)
            self._viewable = [rule for rule in rules if viewable(may_view, rule.folder_uid)]
        return self._viewable

    async def visible_operators(self) -> list[str]:
        """Operator labels on rules the caller can view: never the org-wide policy list."""
        found: set[str] = set()
        for rule in await self.viewable_rules():
            for key in rule.labels:
                if isinstance(key, str) and key.startswith(OPERATOR_LABEL_PREFIX):
                    found.add(key)
        return sorted(found)

    async def team_operators(self, team_id: str) -> list[str]:
        """The team's v2 operators as the admins mapped them (`team_operators`), in order."""
        try:
            record = await run_in_threadpool(self._services.teams.get, team_id)
        except Exception as exc:
            raise _tool_error(exc) from exc
        return list(record.v2_operators) if record else []

    async def known_values(self) -> dict[str, list[dict[str, Any]]]:
        """Values of the common V2 labels, from rules in folders the caller can view."""
        counts: dict[str, dict[str, int]] = {field: {} for field in KNOWN_VALUE_FIELDS}
        for rule in await self.viewable_rules():
            for field in KNOWN_VALUE_FIELDS:
                value = rule.labels.get(field)
                if isinstance(value, str) and value.strip():
                    counts[field][value] = counts[field].get(value, 0) + 1
        return {
            field: [
                {"value": value, "count": count}
                for value, count in sorted(values.items(), key=lambda kv: (-kv[1], kv[0]))[
                    :KNOWN_VALUE_LIMIT
                ]
            ]
            for field, values in counts.items()
        }

    async def evidence(self, rule_url: str) -> Evidence:
        """The rule's own evidence for its V2 values (spec Addendum 6)."""
        rule = await self._rule(rule_url)
        may_query = await self._may_query(rule)
        try:
            schema = await get_standard(self._services)
            return await rule_evidence(self._grafana, rule, schema=schema, may_query=may_query)
        except Exception as exc:
            raise _tool_error(exc) from exc

    async def migration_target(self, rule_url: str) -> dict[str, Any]:
        """The rule a migration would copy, read fresh: whether it already has a live copy,
        whether it is V2, and its `updated` for the card's conflict check (GR-6)."""
        services = self._services
        rule = await self._rule(rule_url)
        uid = str(rule.get("uid") or "")
        title = str(rule.get("title") or "")
        folder = str(rule.get("folderUID") or "")
        try:
            # Fresh, never from the 30 s list (GR-4).
            migrated = await live_copy(services, uid) is not None
            # Migrate names the copy "<title>-v2" and refuses a title the folder has (GR-3).
            same_name = next(
                (
                    other
                    for other in await services.admin.list_rules_in_folder(folder)
                    if other.get("title") == f"{title}-v2"
                ),
                None,
            )
        except Exception as exc:
            raise _tool_error(exc) from exc
        labels = rule.get("labels") or {}
        annotations = rule.get("annotations") or {}
        grafana_url = services.settings.grafana_url
        return {
            "rule_uid": uid,
            "rule_title": title,
            "folder_uid": folder,
            "rule_url": rule_view_url(grafana_url, uid),
            "updated": rule.get("updated"),
            "migrated": migrated,
            # V2 as migrate decides it (ST-1), so a card is never offered for a rule it refuses.
            "is_v2": sends_to_v2(labels),
            # The clone keeps V1 annotations a draft doesn't override.
            "original_annotations": {
                str(k): v for k, v in annotations.items() if isinstance(v, str)
            },
            "existing_v2": None
            if same_name is None
            else {
                "title": same_name.get("title"),
                "rule_url": rule_view_url(grafana_url, same_name.get("uid")),
            },
        }

    async def dry_run(
        self, rule_url: str, *, threshold: float | None, for_: str | None
    ) -> dict[str, Any]:
        """Replay the rule as it is (V1) and with the new condition (V2) over the past
        7 days with Grafana's backtest, and compare their incidents.

        Returns {"condition": <changes or None>, "dry_run": <comparison>}.
        """
        services = self._services
        rule = await self._rule(rule_url)
        if not await self._may_query(rule):
            raise ToolError(QUERY_FORBIDDEN_MESSAGE, "FORBIDDEN")
        try:
            v2_rule = apply_condition(rule, threshold=threshold, for_=for_)
        except ConditionError as exc:
            raise ToolError(str(exc), "CONDITION_NOT_EDITABLE") from exc
        grafana = self._grafana
        try:
            interval = await grafana.rule_group_interval(
                str(rule.get("folderUID") or ""), str(rule.get("ruleGroup") or "")
            )
        except Exception as exc:
            log.warning("[assistant] rule group interval unavailable, using 60 s: %s", failure(exc))
            interval = 0
        interval = interval or DEFAULT_INTERVAL_S
        end_s = int(services.clock()) // interval * interval
        start_s = end_s - DRY_RUN_DAYS * 86400
        rule_keys = set((rule.get("labels") or {}).keys())
        change = _condition_change(rule, threshold, for_)

        async def backtest(definition: dict[str, Any]) -> dict[str, Any]:
            async with _backtests:
                return await grafana.backtest(_backtest_body(definition, start_s, end_s, interval))

        try:
            v1_frame = await backtest(rule)
            # Nothing changes: V2 fires exactly like V1, so one replay is enough.
            v2_frame = await backtest(v2_rule) if change else v1_frame
        except BacktestDisabledError as exc:
            raise ToolError(BACKTEST_DISABLED_MESSAGE, "BACKTEST_DISABLED") from exc
        except Exception as exc:
            raise _tool_error(exc) from exc
        ignore_shorter_ms = 0
        if change and change["for"]:
            old_s, new_s = parse_for(change["for"]["from"]), parse_for(change["for"]["to"])
            # V1 incidents begin after V1's own wait; V2 fires for those that last at
            # least the extra wait, so only shorter ones are left out (Epic B section 7).
            ignore_shorter_ms = (new_s - old_s) * 1000 if new_s > old_s else 0
        try:
            result = compare(
                incidents(v1_frame, rule_keys),
                incidents(v2_frame, rule_keys),
                interval_s=interval,
                window=(start_s * 1000, end_s * 1000),
                ignore_v1_shorter_ms=ignore_shorter_ms,
            )
        except Exception as exc:
            log.warning("[assistant] unreadable backtest result: %s", failure(exc))
            raise ToolError(
                "Grafana's backtest answered in a form the assistant can't read.",
                "UPSTREAM_ERROR",
            ) from exc
        return {"condition": change, "dry_run": result}


def _backtest_body(rule: dict[str, Any], start_s: int, end_s: int, interval: int) -> dict[str, Any]:
    def iso(seconds: int) -> str:
        return dt.datetime.fromtimestamp(seconds, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "from": iso(start_s),
        "to": iso(end_s),
        "interval": f"{interval}s",
        "for": rule.get("for") or "0s",
        "condition": rule.get("condition"),
        "data": rule.get("data") or [],
        "title": rule.get("title") or "",
        "labels": rule.get("labels") or {},
        "no_data_state": rule.get("noDataState") or "NoData",
    }


def _condition_change(
    rule: dict[str, Any], threshold: float | None, for_: str | None
) -> dict[str, Any] | None:
    """What a draft changes in the condition, or None when nothing changes."""
    current = condition_of(rule)
    change: dict[str, Any] = {"threshold": None, "for": None}
    if threshold is not None and float(threshold) != current["threshold"]:
        change["threshold"] = {
            "from": current["threshold"],
            "to": float(threshold),
            "comparison": current["comparison"],
        }
    old_for = str(rule.get("for") or "0s")
    if for_ is not None and for_ != old_for:
        change["for"] = {"from": old_for, "to": for_}
    return change if change["threshold"] or change["for"] else None


def _checklist(data: dict[str, Any]) -> dict[str, Any]:
    """Every rule of a classified folder with its live status, needs-fields first."""
    items = [
        {
            "title": rule.get("title"),
            "rule_url": rule.get("rule_url"),
            "status": "migrated" if rule.get("migrated") else "needs_fields",
            "missing": [] if rule.get("migrated") else list(rule.get("missing_fields") or []),
        }
        for rule in data.get("v1") or []
    ] + [
        {
            "title": rule.get("title"),
            "rule_url": rule.get("rule_url"),
            "status": "v2",
            "missing": [],
        }
        for rule in data.get("v2") or []
    ]
    items.sort(key=lambda item: CHECKLIST_ORDER[item["status"]])
    return {
        "folder_uid": data.get("folder_uid"),
        "total": len(items),
        "items": items[:CHECKLIST_LIMIT],
    }


def _tool_error(exc: Exception) -> ToolError:
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, RuleNotFoundError):
        return ToolError(RULE_NOT_FOUND_MESSAGE, "RULE_NOT_FOUND")
    if isinstance(exc, FolderNotFoundError):
        return ToolError(FOLDER_NOT_FOUND_MESSAGE, "FOLDER_NOT_FOUND")
    # A check that can't be made is never "not found": Grafana didn't say so.
    log.warning("[assistant] lookup failed: %s", failure(exc))
    return ToolError(UPSTREAM_MESSAGE, "UPSTREAM_ERROR")
