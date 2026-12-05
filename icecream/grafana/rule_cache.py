"""Grafana's rules and folder titles as the screens read them.

`TeamRuleCache` reads a team's own folders when one of its screens opens, and keeps them 60 s for
the whole team. `RuleCache`, the full list, is left only for the assistant and seed-registry until
they read the team's folders too (the thin-MVP plan's Tasks 4 and 5).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from icecream.cant_fire import query_can_never_fire
from icecream.errors import ApiError
from icecream.grafana.client import GRAFANA_UNREACHABLE, GrafanaClient
from icecream.grafana.errors import failure
from icecream.standard import sends_to_v2

if TYPE_CHECKING:
    from icecream.teams import TeamRecord

TEAM_TTL_SECONDS = 60
_MAX_TEAMS = 1_000

log = logging.getLogger(__name__)


class GrafanaUnavailable(ApiError):  # noqa: N818 (the name the plan and its callers use)
    """No rules read yet and Grafana can't give them: never answered as an empty list (LM-3)."""

    def __init__(self) -> None:
        super().__init__(503, "grafana_unavailable", GRAFANA_UNREACHABLE)


@dataclass(frozen=True)
class LiveRule:
    uid: str
    title: str
    folder_uid: str
    # Out of repr: a rule's labels and annotations never reach a log or a traceback (NF-5).
    labels: Mapping[str, str] = field(repr=False)
    annotations: Mapping[str, str] = field(repr=False)
    updated: str
    schema: Literal["v1", "v2"]
    cant_fire: bool = False  # its query can never fire (`cant_fire.py`)


@dataclass(frozen=True)
class Snapshot:
    rules: Mapping[str, LiveRule] = field(repr=False)
    folders: Mapping[str, str]  # uid -> title
    as_of: datetime  # when the rules were read from Grafana
    stale: bool  # the last refresh failed


def _live_rule(rule: Mapping[str, Any]) -> LiveRule:
    labels = dict(rule.get("labels") or {})
    return LiveRule(
        uid=rule["uid"],
        title=rule["title"],
        folder_uid=rule["folderUID"],
        labels=labels,
        annotations=dict(rule.get("annotations") or {}),
        updated=rule.get("updated") or "",
        schema="v2" if sends_to_v2(labels) else "v1",
        cant_fire=query_can_never_fire(rule),
    )


def _apply(rules: dict[str, LiveRule], changes: Mapping[str, LiveRule | None]) -> None:
    for uid, rule in changes.items():
        if rule is None:
            rules.pop(uid, None)
        else:
            rules[uid] = rule


class RuleCache:
    """Grafana's rules (`rules_ttl` seconds) and folders (`folders_ttl`), read with the admin
    account. One caller at a time refreshes; the others keep reading the previous snapshot."""

    def __init__(
        self,
        admin: GrafanaClient,
        *,
        clock: Callable[[], float],
        rules_ttl: float = 30,
        folders_ttl: float = 600,
    ) -> None:
        self._admin = admin
        self._clock = clock
        self._rules_ttl = rules_ttl
        self._folders_ttl = folders_ttl
        self._lock = asyncio.Lock()
        self._current: Snapshot | None = None
        self._rules_at = 0.0
        self._folders_at = 0.0
        self._attempts = 0  # refreshes that ended, by success or failure
        # put() and drop() since the running refresh began: its answer may predate them.
        self._changed: dict[str, LiveRule | None] = {}

    async def snapshot(self) -> Snapshot:
        current = self._current
        if current is not None and (
            self._clock() - self._rules_at < self._rules_ttl or self._lock.locked()
        ):
            return current
        attempts = self._attempts
        async with self._lock:
            if self._attempts != attempts:
                # With no list, callers wait: share the outcome of the refresh that just ended.
                if self._current is None:
                    raise GrafanaUnavailable()
                return self._current
            return await self._refresh()

    async def _refresh(self) -> Snapshot:
        now = self._clock()
        self._changed = {}
        previous = self._current
        try:
            rules = {raw["uid"]: _live_rule(raw) for raw in await self._admin.list_rules()}
            if previous is not None and now - self._folders_at < self._folders_ttl:
                folders = previous.folders
            else:
                folders = {
                    folder["uid"]: folder["title"] for folder in await self._admin.list_folders()
                }
                self._folders_at = now
        except Exception as exc:
            log.warning("[rules] refresh failed: %s", failure(exc))
            self._attempts += 1
            # The current snapshot, not `previous`: it holds the puts and drops made meanwhile.
            current = self._current
            if current is None:
                raise GrafanaUnavailable() from exc
            # Counted as read now, so callers get the stale list for one TTL instead of each
            # waiting out a down Grafana's timeout.
            self._rules_at = now
            self._current = replace(current, stale=True)
            return self._current
        _apply(rules, self._changed)
        self._rules_at = now
        self._attempts += 1
        self._current = Snapshot(rules, folders, datetime.fromtimestamp(now, UTC), stale=False)
        return self._current

    def put(self, rule: Mapping[str, Any]) -> LiveRule:
        """A rule Grafana just answered, for a write or a read of a rule the list lacks: shown
        at once (NF-2). Returns it as the cache holds it."""
        live = _live_rule(rule)
        self._change({live.uid: live})
        return live

    def drop(self, uid: str) -> None:
        self._change({uid: None})

    def _change(self, changes: Mapping[str, LiveRule | None]) -> None:
        self._changed.update(changes)
        if self._current is not None:
            rules = dict(self._current.rules)
            _apply(rules, changes)
            self._current = replace(self._current, rules=rules)


@dataclass
class _Team:
    """One team's entry: its last snapshot, the folders it was read for and when."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    attempts: int = 0  # reads that ended, by success or failure
    snapshot: Snapshot | None = None
    folders: tuple[str, ...] = ()
    read_at: float = 0.0
    # put() and drop() while a read runs: its answer may predate them.
    changed: dict[str, LiveRule | None] = field(default_factory=dict)


class TeamRuleCache:
    """Each team's folders, read with the admin account when one of the team's screens opens: one
    folder after another, its rules (`get_folder_rules`) then its title (`get_folder`). The answer
    is kept `ttl` seconds for the whole team. One read per team at a time; nothing is read in the
    background, nor for a team nobody opens."""

    def __init__(
        self, admin: GrafanaClient, clock: Callable[[], float], ttl: float = TEAM_TTL_SECONDS
    ) -> None:
        self._admin = admin
        self._clock = clock
        self._ttl = ttl
        self._teams: dict[str, _Team] = {}  # least recently opened first

    async def snapshot(self, team: TeamRecord) -> Snapshot:
        folders = tuple(team.folder_uids)
        entry = self._teams.pop(team.team_id, None) or _Team()
        self._teams[team.team_id] = entry
        if len(self._teams) > _MAX_TEAMS:
            del self._teams[next(iter(self._teams))]
        attempts = entry.attempts
        async with entry.lock:
            if (
                entry.snapshot is not None
                and entry.folders == folders
                and self._clock() - entry.read_at < self._ttl
            ):
                return entry.snapshot
            if entry.attempts != attempts and entry.snapshot is None:
                # A read ended while this one waited and left nothing: share its failure.
                raise GrafanaUnavailable()
            return await self._read(entry, folders)

    async def _read(self, entry: _Team, folders: tuple[str, ...]) -> Snapshot:
        now = self._clock()
        entry.changed, entry.folders = {}, folders
        rules: dict[str, LiveRule] = {}
        titles: dict[str, str] = {}
        try:
            for folder in folders:
                for raw in await self._admin.get_folder_rules(folder):
                    rules[raw["uid"]] = _live_rule(raw)
                if (title := await self._admin.get_folder(folder)) is not None:
                    titles[folder] = title
        except Exception as exc:
            log.warning("[rules] a team folder read failed: %s", failure(exc))
            entry.attempts += 1
            if entry.snapshot is None:
                raise GrafanaUnavailable() from exc
            # Kept one TTL, so the team's screens don't each wait out a down Grafana.
            entry.read_at, entry.snapshot = now, replace(entry.snapshot, stale=True)
            return entry.snapshot
        _apply(rules, entry.changed)
        entry.attempts += 1
        entry.read_at = now
        entry.snapshot = Snapshot(rules, titles, datetime.fromtimestamp(now, UTC), stale=False)
        return entry.snapshot

    def put(self, rule: Mapping[str, Any]) -> LiveRule:
        """A rule Grafana just answered, for a write: shown at once (NF-2) by every team that
        holds its folder. Returns it as the cache holds it."""
        live = _live_rule(rule)
        self._change(live.uid, live)
        return live

    def drop(self, uid: str) -> None:
        self._change(uid, None)

    def _change(self, uid: str, live: LiveRule | None) -> None:
        for entry in self._teams.values():
            held = live if live is not None and live.folder_uid in entry.folders else None
            if entry.lock.locked():
                entry.changed[uid] = held
            if entry.snapshot is not None and (held is not None or uid in entry.snapshot.rules):
                rules = dict(entry.snapshot.rules)
                _apply(rules, {uid: held})
                entry.snapshot = replace(entry.snapshot, rules=rules)
