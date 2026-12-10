"""The assistant's read-only view of Grafana rules, as the signed-in person.

`AssistantBackend` is the only thing the tools depend on. `IcecreamBackend` reads one rule, one
folder, or the open team's folders (Icecream's team cache), never Grafana's full list, and applies
the folder View filter (GR-2), the same check an opened rule uses: a rule or folder the person
can't open in Icecream is never shown, and reads as one that doesn't exist.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import Any, Protocol

from starlette.concurrency import run_in_threadpool

from icecream import progress
from icecream.actions.reads import get_standard, live_copy
from icecream.assistant.dryrun import compare, incidents
from icecream.assistant.evidence.cache import PreviewCache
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
from icecream.errors import ApiError
from icecream.grafana.access import FolderAccess, ViewCache
from icecream.grafana.errors import FolderNotFoundError, RuleNotFoundError, failure
from icecream.grafana.rule_cache import LiveRule, _live_rule
from icecream.links import copy_operator, operator_team
from icecream.permissions import grants_allow
from icecream.registry.live import live_migrations
from icecream.rules import listed, load_team_rules, state_counts, viewable
from icecream.standard import (
    classify_rule_against_schema,
    sends_to_v2,
)
from icecream.states import PROBLEM_OF
from icecream.teams import TEAM_NOT_FOUND
from icecream.urls import (
    parse_absolute_url,
    parse_folder_uid,
    parse_folder_url,
    parse_rule_uid,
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


# What one answer hands the model: enough to see a pattern, bounded for the prompt.
TEAM_RULE_LIMIT = 40
RULE_ALERT_LIMIT = 20
ALERT_MESSAGE_CHARS = 300


class ToolError(Exception):
    """A lookup failed in a way the model should explain to the user."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class AssistantBackend(Protocol):
    async def check_rule(self, rule_url: str) -> dict[str, Any]: ...

    async def rule_definition(self, rule_url: str, team: str | None) -> dict[str, Any]: ...

    async def folder_scan(self, folder_url: str) -> dict[str, Any]: ...

    async def team_operators(self, team_id: str, rule_url: str | None = None) -> list[str]: ...

    async def team_progress(self, team_id: str) -> dict[str, Any]: ...

    async def team_rules(self, team_id: str, state: str | None) -> dict[str, Any]: ...

    async def rule_alerts(self, rule_url: str, team_id: str) -> dict[str, Any]: ...

    async def known_values(self, team_id: str) -> dict[str, list[dict[str, Any]]]: ...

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
        previews: PreviewCache | None = None,
    ) -> None:
        self._services = services
        self._caller = caller
        self._grafana = grafana
        self._access = FolderAccess(services.admin, caller, services.view_cache)
        # Per (login, data source): whether the caller may query it. The app's, or this turn's.
        self._query_access = query_access or ViewCache(services.clock)
        # The previews of rules already run, by rule version, across turns (None: never kept).
        self._previews = previews
        # The open team's rules in folders the caller may View, read once per turn.
        self._viewable: list[LiveRule] | None = None
        # The rules read in this turn, by UID: the View check still runs on every use.
        self._rules: dict[str, dict[str, Any]] = {}

    async def _rule(self, rule_url: str, *, fresh: bool = False) -> dict[str, Any]:
        """The rule behind a link or UID, once the caller may View its folder. Read from Grafana
        once per turn, or again when `fresh`; the View check runs on every call. Nothing about
        the rule is used before that check passes."""
        uid = parse_rule_uid(rule_url)
        if uid is None:
            raise ToolError(NOT_A_RULE_URL, "INVALID_URL")
        try:
            rule = None if fresh else self._rules.get(uid)
            if rule is None:
                rule = self._rules[uid] = await self._services.admin.get_rule(uid)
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

    async def rule_definition(self, rule_url: str, team: str | None) -> dict[str, Any]:
        """The rule as Grafana has it, with the open team's latest weekly review of its alerts."""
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
            # Before the keys that can be large: the tool keeps only the first characters of a
            # long result, and the prompt (TX-49) says the review is there.
            "weekly_review": await self._weekly_review(team, str(rule.get("uid") or "")),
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

    async def _weekly_review(self, team: str | None, uid: str) -> dict[str, Any] | None:
        """The verdicts on the rule's alerts in the team's newest published week (V2-9), or None
        without a team or a week. A failed read is None too: the definition still answers."""
        if not team:
            return None
        weekly = self._services.weekly
        try:
            week = await run_in_threadpool(weekly.week, team, None)
            if week is None:
                return None
            found = await run_in_threadpool(weekly.verdicts, week.run_id, uid)
        except Exception as exc:
            log.warning("[assistant] weekly review unavailable: %s", failure(exc))
            return None
        return {"week_end": week.key.isoformat(), **found}

    async def folder_scan(self, folder_url: str) -> dict[str, Any]:
        folder = await self._folder(folder_url)
        services = self._services
        try:
            # One read of the folder; an empty answer may be a folder Grafana doesn't have.
            raws = await services.admin.get_folder_rules(folder)
            if not raws and await services.admin.get_folder(folder) is None:
                raise FolderNotFoundError(folder)
            rules = [_live_rule(raw) for raw in raws]
            schema = await get_standard(services)
            rows = await run_in_threadpool(
                services.registry.migrations_for, [rule.uid for rule in rules]
            )
            held = {rule.uid for rule in rules}
            unheld = {row.created_uid for row in rows if row.created_uid} - held
            deleted = (
                await run_in_threadpool(services.rule_changes.deleted_uids, unheld)
                if unheld
                else set()
            )
        except Exception as exc:
            raise _tool_error(exc) from exc
        # As the team screens decide (`gone_uids`): a copy the folder doesn't hold lives in another
        # folder, unless Icecream deleted it or the registry puts it in this one.
        placed_here = {row.created_uid for row in rows if row.folder_uid == folder}
        # The one place Icecream decides Migrated (LM-1).
        migrated = live_migrations(rows, held | (unheld - deleted - placed_here)).migrated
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

    async def viewable_rules(self, team_id: str) -> list[LiveRule]:
        """The team's rules (its folders, Icecream's team cache) in folders the caller may View:
        once per backend, one backend and one team per turn. A folder whose check can't be made
        is left out (fail closed). A team that isn't one has none."""
        if self._viewable is None:
            services = self._services
            try:
                team = await run_in_threadpool(services.teams.get, team_id)
                snapshot = await services.rule_cache.snapshot(team) if team else None
            except Exception as exc:
                raise _tool_error(exc) from exc
            rules = list(snapshot.rules.values()) if snapshot else []
            may_view = await self._access.can_view_all(rule.folder_uid for rule in rules)
            self._viewable = [rule for rule in rules if viewable(may_view, rule.folder_uid)]
        return self._viewable

    async def team_operators(self, team_id: str, rule_url: str | None = None) -> list[str]:
        """The team's v2 operators as the admins mapped them (`team_operators`), in order. With a
        V1 rule (`rule_url`, read as `_rule` reads it), only the one migrate gives its copy
        (`operator_team`, `copy_operator`): none when migrate would refuse it (TX-3)."""
        teams = self._services.teams
        try:
            record = await run_in_threadpool(teams.get, team_id)
            rule = await self._rule(rule_url) if record is not None and rule_url else None
            labels = (rule.get("labels") or {}) if rule else {}
            if record is None or rule is None or sends_to_v2(labels):
                return list(record.v2_operators) if record else []
            folder = str(rule.get("folderUID") or "")
            served = (
                await run_in_threadpool(teams.linked_l3, team_id)
                if record.level == "L2" and record.links
                else []
            )
            acting = operator_team(record, folder, labels, served)
            l2 = await run_in_threadpool(teams.linked_l2, acting.team_id) if acting.links else []
        except Exception as exc:
            raise _tool_error(exc) from exc
        try:
            return [copy_operator(acting, labels, l2)]
        except ApiError:
            return []

    async def team_progress(self, team_id: str) -> dict[str, Any]:
        """V2-5 for the open team: its rules (its folders, the team cache) and the weeks the pace
        reads, as the Overview reads them. Counts and dates only: no folder or rule is named, so no
        View check, as a list has none."""
        services = self._services
        try:
            team = await run_in_threadpool(services.teams.get, team_id)
            if team is None:
                raise ToolError(TEAM_NOT_FOUND, "NO_TEAM")
            (rules, *_), history = await asyncio.gather(
                load_team_rules(services, team, None),
                run_in_threadpool(services.weekly.migrated_weeks, team_id, progress.PACE_WEEKS),
            )
        except Exception as exc:
            raise _tool_error(exc) from exc
        return progress.team_progress(rules, history)

    async def team_rules(self, team_id: str, state: str | None) -> dict[str, Any]:
        """The open team's rules as the Rules screen lists them (today's state, the latest week's
        problems and alerts), most alerts first: only rules in folders the caller may View are
        named, the rest are counted in `hidden`. `counts` are the whole team's, as the screen's."""
        services = self._services
        try:
            team = await run_in_threadpool(services.teams.get, team_id)
            if team is None:
                raise ToolError(TEAM_NOT_FOUND, "NO_TEAM")
            rules, _, groups, _ = await load_team_rules(services, team, None)
            wanted = [v for v in listed(rules) if state is None or v.state == state]
            may_view = await self._access.can_view_all(v.folder_uid for v in wanted if v.folder_uid)
        except Exception as exc:
            raise _tool_error(exc) from exc
        rows = sorted(
            (
                rules.row(v.uid, groups, may_view=may_view)
                for v in wanted
                if viewable(may_view, v.folder_uid)
            ),
            key=lambda row: (-row.alerts, row.title),
        )
        return {
            "counts": state_counts(rules),
            "rules": [
                {
                    "uid": row.uid,
                    "title": row.title,
                    "url": row.url,
                    "schema": row.schema_,
                    "state": row.state,
                    "problems": row.problems,
                    "alerts": row.alerts,
                }
                for row in rows[:TEAM_RULE_LIMIT]
            ],
            "not_listed": max(0, len(rows) - TEAM_RULE_LIMIT),
            "hidden": len(wanted) - len(rows),
        }

    async def rule_alerts(self, rule_url: str, team_id: str) -> dict[str, Any]:
        """The rule's alerts in the open team's newest published week, most events first (the rule
        page's list, RP-2), after the View check on its folder. The weekly run's, never live."""
        rule = await self._rule(rule_url)
        weekly = self._services.weekly
        try:
            week = await run_in_threadpool(weekly.week, team_id, None)
            records = (
                []
                if week is None
                else await run_in_threadpool(
                    weekly.rule_alerts, week.run_id, str(rule.get("uid") or "")
                )
            )
        except Exception as exc:
            raise _tool_error(exc) from exc
        return {
            "week_end": week.key.isoformat() if week else None,
            "alerts": len(records),
            "events": sum(r.events for r in records),
            "shown": [
                {
                    # The text is the rule author's: cut, and data to the model like the rule itself.
                    "message": (r.message or "")[:ALERT_MESSAGE_CHARS],
                    "node_name": r.node_name,
                    "application": r.application,
                    "component": r.component,
                    "severity": r.severity,
                    "events": r.events,
                    "cycles": r.cycles,
                    "active_minutes": None if r.active_seconds is None else r.active_seconds // 60,
                    "first_seen": r.first_seen.isoformat(),
                    "last_seen": r.last_seen.isoformat(),
                    "problems": [name for bit, name in PROBLEM_OF.items() if r.problem_mask & bit],
                    "checked_by_weekly_review": r.checked,
                }
                for r in records[:RULE_ALERT_LIMIT]
            ],
        }

    async def known_values(self, team_id: str) -> dict[str, list[dict[str, Any]]]:
        """Values of the common V2 labels, from the team's rules in folders the caller can
        view."""
        counts: dict[str, dict[str, int]] = {field: {} for field in KNOWN_VALUE_FIELDS}
        for rule in await self.viewable_rules(team_id):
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
        """The rule's own evidence for its V2 values (spec Addendum 6). Grafana evaluates the
        query once per rule version: later answers reuse its result, after the same View and
        query checks. The rest of the evidence is read afresh."""
        rule = await self._rule(rule_url)
        may_query = await self._may_query(rule)
        try:
            schema = await get_standard(self._services)
            return await rule_evidence(
                self._grafana, rule, schema=schema, may_query=may_query, previews=self._previews
            )
        except Exception as exc:
            raise _tool_error(exc) from exc

    async def migration_target(self, rule_url: str) -> dict[str, Any]:
        """The rule a migration would copy, read fresh: whether it already has a live copy,
        whether it is V2, and its `updated` for the card's conflict check (GR-6)."""
        services = self._services
        rule = await self._rule(rule_url, fresh=True)
        uid = str(rule.get("uid") or "")
        title = str(rule.get("title") or "")
        folder = str(rule.get("folderUID") or "")
        try:
            # Fresh, never from a cached read (GR-4).
            migrated = await live_copy(services, uid) is not None
            # Migrate names the copy "<title>-v2" and refuses a title the folder has (GR-3).
            same_name = next(
                (
                    other
                    for other in await services.admin.get_folder_rules(folder)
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
