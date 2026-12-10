"""Replay: a rule's last 7 days in Grafana's backtest, with its own pending period (`for`) and
with each one asked, so the page shows the incidents each would have had.

Each pending period is its own backtest with that `for`: Grafana's own answer. Deriving every
period from one backtest with `for: 0s` (a run of k steps alerts when (k - 1) x interval >= P) was
checked against Grafana on the local stack (v3 plan, item 2) and matched 60 of 72 rule and period
pairs: rules whose series go missing and come back (`noData: NoData`) alert later in Grafana than
the runs say, mid-window. So it is not used. A backtest is kept for the day by (rule, its
`updated`, `for`): a second replay of the rule that day asks Grafana only for periods not yet run.

An incident a longer pending period leaves out is one that stopped sooner: "shorter than P",
never "not real".
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from icecream.actions.reads import get_team, open_rule, unavailable
from icecream.contract.models import Replay, ReplayCount, ReplayResult
from icecream.errors import ApiError
from icecream.fixes import ConditionError, parse_for
from icecream.grafana.queries import BacktestDisabledError, datasources, may_query

if TYPE_CHECKING:
    from icecream.deps import Caller, Services

log = logging.getLogger(__name__)

FIRING = frozenset({"Alerting", "Recovering"})
REPLAY_DAYS = 7
DEFAULT_INTERVAL_S = 60
# Each backtest runs a week of the rule's queries in Grafana: at most two at once, the
# assistant's dry runs included, one per person, and 30 an hour for a team and for a person.
MAX_CONCURRENT_BACKTESTS = 2
BACKTESTS = asyncio.Semaphore(MAX_CONCURRENT_BACKTESTS)
TEAM_LIMIT = 30
TEAM_WINDOW_S = 3600.0
MAX_KEPT = 500

SeriesKey = tuple[tuple[str, str], ...]
Incidents = dict[SeriesKey, list[tuple[int, int]]]

BUSY = "A replay of yours is still running. Try again when it ends."
TEAM_BUSY = "This team replayed 30 rules in the last hour. Try again later."
PERSON_BUSY = "You replayed 30 rules in the last hour. Try again later."
NOT_TEAM_RULE = "This rule is not in one of the team's folders."
UNAVAILABLE = "Replay is not available on this Grafana."
QUERY_FORBIDDEN = "You may not query one of this rule's data sources in Grafana."
UNREADABLE = "Grafana's backtest answered in a form Icecream can't read."


def incidents(frame: dict[str, Any], rule_label_keys: set[str]) -> Incidents:
    """Runs of firing steps per series, as [start, end) in epoch ms.

    Series are keyed by their labels minus the rule's own label keys, so the same query
    series lines up across V1 and V2 although their rule labels differ.
    """
    fields = (frame.get("schema") or {}).get("fields") or []
    columns = (frame.get("data") or {}).get("values") or []
    if len(columns) < 2 or not columns[0]:
        return {}
    times = [int(t) for t in columns[0]]
    step = times[1] - times[0] if len(times) > 1 else 0
    found: Incidents = {}
    for field_, states in zip(fields[1:], columns[1:], strict=False):
        labels = field_.get("labels") or {}
        key: SeriesKey = tuple(
            sorted((k, str(v)) for k, v in labels.items() if k not in rule_label_keys)
        )
        runs: list[tuple[int, int]] = []
        start: int | None = None
        for index, state in enumerate(states):
            # Grafana 13 sends each step as an object ({"previous": ..., "current": ...});
            # Grafana 12 sends the state itself.
            if isinstance(state, dict):
                state = state.get("current")
            # Grafana 12 adds a reason: "Alerting (NoData)" and "Alerting (Error)" notify too.
            firing = isinstance(state, str) and state.split(" (")[0] in FIRING
            if firing and start is None:
                start = times[index]
            elif not firing and start is not None:
                runs.append((start, times[index]))
                start = None
        if start is not None:
            runs.append((start, times[-1] + step))
        if runs:
            found.setdefault(key, []).extend(runs)
    return found


def counts(
    current: Incidents, by_period: list[tuple[str, Incidents]]
) -> tuple[int, list[ReplayResult]]:
    """The incidents with the rule's own pending period (`current`, Grafana's Alerting runs), and
    for each of `by_period` (text, its runs): its incidents, the current ones it leaves out (none of
    its runs overlaps them: they stopped sooner) and how long the longest of those alerted, in
    whole minutes. Grafana's numbers only: how long one fired before it alerted is not rebuilt
    here (Grafana's pending start differs from its first firing step after missing data)."""

    def total(runs: Incidents) -> int:
        return sum(len(found) for found in runs.values())

    results = []
    for text, runs in by_period:
        shorter = [
            (end - start) // 1000
            for key, found in current.items()
            for start, end in found
            if not any(s < end and start < e for s, e in runs.get(key, ()))
        ]
        results.append(
            ReplayResult(
                **{"for": text},
                incidents=total(runs),
                dropped=len(shorter),
                longest_dropped_minutes=max(shorter) // 60 if shorter else None,
            )
        )
    return total(current), results


def backtest_body(rule: dict[str, Any], start_s: int, end_s: int, interval: int) -> dict[str, Any]:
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


@dataclass
class Replays:
    """The backtests kept per (rule, its `updated`, day, `for`), and the limits. One for the app.

    shortcut: in-process, one replica only, as the assistant's limits; upgrade when Icecream runs
    more than one replica."""

    clock: Callable[[], float]
    kept: dict[tuple[str, str, str, str], Incidents] = field(default_factory=dict)
    running: set[str] = field(default_factory=set)
    # The last hour's replays by ("team", id) and ("login", login).
    by_team: dict[tuple[str, str], list[float]] = field(default_factory=dict)

    def keep(self, key: tuple[str, str, str, str], runs: Incidents) -> None:
        self.kept.pop(key, None)
        while len(self.kept) >= MAX_KEPT:
            del self.kept[next(iter(self.kept))]
        self.kept[key] = runs

    def over_limit(self, team_id: str, login: str) -> str | None:
        """Count one replay for the team and the person, or the text of the limit (TEAM_LIMIT in
        the last hour) one of them reached; then nothing is counted. Per person too: the team in
        the body is the caller's choice."""
        now = self.clock()
        keys = {("team", team_id): TEAM_BUSY, ("login", login): PERSON_BUSY}
        recent = {
            key: [t for t in self.by_team.get(key, []) if now - t < TEAM_WINDOW_S] for key in keys
        }
        self.by_team.update(recent)
        for key, text in keys.items():
            if len(recent[key]) >= TEAM_LIMIT:
                return text
        for key in keys:
            self.by_team[key].append(now)
        return None


async def _backtests(
    services: Services,
    caller: Caller,
    team_id: str,
    rule: dict[str, Any],
    periods: list[str],
    window: tuple[int, int],
) -> dict[str, Incidents]:
    """Grafana's backtest of the rule with each of `periods`, one after another in one of the
    BACKTESTS slots: a replay never holds both."""
    replays = services.replays
    if caller.login in replays.running:
        raise ApiError(429, "busy", BUSY)
    if (limit := replays.over_limit(team_id, caller.login)) is not None:
        raise ApiError(429, "replay_limit", limit)
    replays.running.add(caller.login)
    keys = set((rule.get("labels") or {}).keys())
    found: dict[str, Incidents] = {}
    try:
        grafana = services.queries
        try:
            interval = await grafana.rule_group_interval(
                str(rule.get("folderUID") or ""), str(rule.get("ruleGroup") or "")
            )
        except Exception as exc:
            log.warning("[replay] no group interval, using 60 s: %s", type(exc).__name__)
            interval = 0
        interval = interval or DEFAULT_INTERVAL_S
        async with BACKTESTS:
            for text in periods:
                body = backtest_body({**rule, "for": text}, *window, interval)
                try:
                    frame = await grafana.backtest(body)
                except BacktestDisabledError:
                    raise ApiError(409, "replay_unavailable", UNAVAILABLE) from None
                except Exception as exc:
                    raise unavailable(exc) from exc
                try:
                    found[text] = incidents(frame, keys)
                except Exception as exc:
                    log.warning(
                        "[replay] unreadable backtest of %s: %s",
                        rule.get("uid"),
                        type(exc).__name__,
                    )
                    raise ApiError(502, "grafana_unavailable", UNREADABLE) from exc
    finally:
        replays.running.discard(caller.login)
    return found


async def replay_rule(
    services: Services, caller: Caller, uid: str, team_id: str, pending: list[str]
) -> Replay:
    """The rule's 7 days before today (UTC), with its own pending period and each of `pending`."""
    team = await get_team(services, team_id)  # an unknown team is a 404 before any check (A4)
    for text in pending:
        try:
            parse_for(text)
        except ConditionError as exc:
            raise ApiError(400, "pending", str(exc), {"pending": str(exc)}) from None
    live, raw = await open_rule(services, caller, uid)  # View on its folder (GR-2)
    # The team's own rules only: its limit can't be spent, or dodged, with another team's id.
    if live.folder_uid not in team.folder_uids:
        raise ApiError(403, "not_team_rule", NOT_TEAM_RULE)
    rule = dict(raw)
    sources = datasources(rule.get("data") or [])
    if not await may_query(services.queries, caller, sources, services.query_access):
        raise ApiError(403, "query_access", QUERY_FORBIDDEN)
    current_for = str(rule.get("for") or "0s")
    today = dt.datetime.fromtimestamp(services.clock(), dt.UTC).date()
    end_s = int(dt.datetime(today.year, today.month, today.day, tzinfo=dt.UTC).timestamp())
    window = (end_s - REPLAY_DAYS * 86400, end_s)
    # A rule with no `updated` is never kept: its version can't be told apart.
    version = str(rule.get("updated") or "")
    kept = services.replays.kept

    def key(text: str) -> tuple[str, str, str, str]:
        return (uid, version, today.isoformat(), text)

    periods = list(dict.fromkeys([current_for, *pending]))
    replayed = {text: kept[key(text)] for text in periods if version and key(text) in kept}
    missing = [text for text in periods if text not in replayed]
    if missing:
        ran = await _backtests(services, caller, team_id, rule, missing, window)
        if version:
            for text, found in ran.items():
                services.replays.keep(key(text), found)
        replayed |= ran
    current, results = counts(replayed[current_for], [(text, replayed[text]) for text in pending])

    def iso(seconds: int) -> dt.datetime:
        return dt.datetime.fromtimestamp(seconds, dt.UTC)

    return Replay(
        **{"from": iso(window[0])},
        to=iso(window[1]),
        current_for=current_for,
        current=ReplayCount(incidents=current),
        results=results,
    )
