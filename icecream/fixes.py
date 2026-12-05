"""The rule page's fixes (V2-3): a pending period for a flapping rule from its alerts' real
durations (R-9), and states that let a stuck rule's alerts resolve (R-10). Each is applied by the
person through Edit (`EditIn.settings`, G-1); nothing here writes.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any

from starlette.concurrency import run_in_threadpool

from icecream.contract.models import Fix, Problem, RuleSettings

if TYPE_CHECKING:
    from icecream.deps import Services

MAX_FOR_SECONDS = 24 * 3600
# A longer value is no duration, and is never parsed (Python's `int` refuses 4,300 digits) or
# repeated whole in the refusal: it comes from a body of up to 100 KB.
MAX_FOR_CHARS = 16
_FOR = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")
# R-9: the pending periods proposed, 1 to 15 minutes; `FLAPPING_SQL` counts the alerts within each.
FOR_STEPS = (60, 120, 300, 600, 900)
_KEEPS_FIRING = ("Alerting", "KeepLast")


class ConditionError(ValueError):
    """A threshold or pending period that can't be applied to this rule."""


def parse_for(value: str) -> int:
    """Seconds in a Go-style duration ("30s", "5m", "1h30m"), from 0 to 24h."""
    match = _FOR.match(value) if isinstance(value, str) and len(value) <= MAX_FOR_CHARS else None
    if not value or match is None:
        raise ConditionError(
            f"'{str(value)[:MAX_FOR_CHARS]}' is not a duration like 30s, 5m or 1h30m."
        )
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    total = hours * 3600 + minutes * 60 + seconds
    if total > MAX_FOR_SECONDS:
        raise ConditionError("The pending period can be at most 24h.")
    return total


def propose_for(
    alerts: int, p80: float, le: Mapping[int, int], interval_s: int, current_s: int
) -> tuple[int, int] | None:
    """R-9: the first step that is at least the 80th percentile of the flapping alerts' mean
    episode plus the group's interval, and above the current `for`, with the share (%, rounded
    down) of those alerts whose mean episode is within it. None when no step fits."""
    for step in FOR_STEPS:
        if step >= p80 + interval_s and step > current_s:
            return step, 100 * le[step] // alerts
    return None


def stuck_settings(rule: Mapping[str, Any]) -> RuleSettings | None:
    """R-10: no data resolves (`OK`) and an error is an error (`Error`), each only where the rule
    keeps firing (`Alerting`, `KeepLast`). None when neither does."""
    no_data, exec_err = rule.get("noDataState"), rule.get("execErrState")
    if no_data not in _KEEPS_FIRING and exec_err not in _KEEPS_FIRING:
        return None
    return RuleSettings(
        no_data_state="OK" if no_data in _KEEPS_FIRING else None,
        exec_err_state="Error" if exec_err in _KEEPS_FIRING else None,
    )


async def rule_fixes(
    services: Services, raw: Mapping[str, Any], problems: Collection[Problem], run_id: str
) -> list[Fix]:
    """One fix for each open flapping or stuck problem, in the page's order, from the rule the page
    already read (`raw`, as Grafana had it then: no second read of it). The group's interval is
    the one more request, and only for a flapping fix; the flapping rows are those of the page's
    week (`run_id`)."""
    wanted = [p for p in problems if p in ("flapping", "stuck")]
    if not wanted:
        return []
    uid = str(raw.get("uid") or "")
    updated = str(raw.get("updated") or "")
    fixes = []
    for problem in wanted:
        if problem == "stuck":
            if (settings := stuck_settings(raw)) is not None:
                fixes.append(Fix(problem=problem, settings=settings, updated=updated))
            continue
        try:
            current_s = parse_for(raw.get("for") or "0s")
        except ConditionError:
            continue  # a `for` this can't read (`1d`, over 24h): no step is known to be above it
        found = await run_in_threadpool(services.weekly.flapping, run_id, uid)
        if found is None:
            continue
        interval = await services.admin.rule_group_interval(
            str(raw.get("folderUID") or ""), str(raw.get("ruleGroup") or "")
        )
        proposed = propose_for(*found, interval, current_s)
        if proposed is not None:
            step, share = proposed
            settings = RuleSettings.model_validate({"for": f"{step // 60}m"})
            fixes.append(Fix(problem=problem, settings=settings, share=share, updated=updated))
    return fixes
