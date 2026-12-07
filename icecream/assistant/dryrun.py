"""Dry run: incidents from a Grafana backtest, and the V1/V2 comparison.

Matching follows Epic B section 7: a V1 incident is matched when a V2 incident of the
same series overlaps it, allowing two evaluation intervals at each end. Verdict, first
that applies: missed (a V1 incident has no match), extra (a V2 incident matches none),
nothing (neither side fired), passed.
"""

from __future__ import annotations

import bisect
import datetime as dt
from typing import Any

FIRING = frozenset({"Alerting", "Recovering"})
TOLERANCE_INTERVALS = 2
TIMELINE_LIMIT = 200
# A V2 that matches every V1 incident but stays firing far longer (one long incident
# instead of many short ones) is noisier, not equivalent: counted as "extra".
LONGER_FACTOR = 2
LONGER_MIN_SECONDS = 3600

SeriesKey = tuple[tuple[str, str], ...]
Incidents = dict[SeriesKey, list[tuple[int, int]]]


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
    for field, states in zip(fields[1:], columns[1:], strict=False):
        labels = field.get("labels") or {}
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
            firing = state in FIRING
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


def _matched(
    mine: list[tuple[int, int]], theirs: list[tuple[int, int]], tolerance_ms: int
) -> list[bool]:
    """For each of `mine`, whether one of `theirs` overlaps it within the tolerance.

    Runs of one series never overlap, so sorted by start their ends are sorted too: the
    last of `theirs` starting before `mine` ends (plus tolerance) has the latest end, and
    is the only one to check. O(n log n) instead of comparing every pair.
    """
    ordered = sorted(theirs)
    starts = [start for start, _ in ordered]
    result = []
    for start, end in mine:
        index = bisect.bisect_right(starts, end + tolerance_ms) - 1
        result.append(index >= 0 and ordered[index][1] >= start - tolerance_ms)
    return result


def _iso(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _side(entries: list[tuple[int, int, bool]]) -> dict[str, Any]:
    """Counts and a timeline capped at TIMELINE_LIMIT, keeping unmatched incidents first
    (they are what the dry run is about), shown oldest first."""
    kept = sorted(entries, key=lambda e: (e[2], e[0]))[:TIMELINE_LIMIT]
    kept.sort()
    return {
        "incidents": len(entries),
        "firing_seconds": sum(end - start for start, end, _ in entries) // 1000,
        "timeline": [
            {"start": _iso(start), "end": _iso(end), "matched": matched}
            for start, end, matched in kept
        ],
    }


def compare(
    v1: Incidents,
    v2: Incidents,
    *,
    interval_s: int,
    window: tuple[int, int],
    ignore_v1_shorter_ms: int = 0,
) -> dict[str, Any]:
    """The contract's dry_run object for two sets of incidents.

    With a longer wait for V2, V1 incidents shorter than it are left out before matching
    (Epic B section 7): removing them is what the longer wait is for.
    """
    tolerance = TOLERANCE_INTERVALS * interval_s * 1000
    v1_entries: list[tuple[int, int, bool]] = []
    v2_entries: list[tuple[int, int, bool]] = []
    ignored = 0
    for key in set(v1) | set(v2):
        old = [i for i in v1.get(key, []) if i[1] - i[0] >= ignore_v1_shorter_ms]
        ignored += len(v1.get(key, [])) - len(old)
        new = v2.get(key, [])
        v1_entries += [(*i, m) for i, m in zip(old, _matched(old, new, tolerance), strict=True)]
        v2_entries += [(*j, m) for j, m in zip(new, _matched(new, old, tolerance), strict=True)]
    missed = sum(not matched for *_, matched in v1_entries)
    extra = sum(not matched for *_, matched in v2_entries)
    v1_firing = sum(end - start for start, end, _ in v1_entries) // 1000
    v2_firing = sum(end - start for start, end, _ in v2_entries) // 1000
    longer = v2_firing > LONGER_FACTOR * v1_firing and v2_firing - v1_firing >= LONGER_MIN_SECONDS
    if missed:
        verdict = "missed"
    elif extra or longer:
        verdict = "extra"
    elif not v1_entries and not v2_entries:
        verdict = "nothing"
    else:
        verdict = "passed"
    return {
        "window": {"from": _iso(window[0]), "to": _iso(window[1])},
        "interval_seconds": interval_s,
        "verdict": verdict,
        "matched": len(v1_entries) - missed,
        "missed": missed,
        "extra": extra,
        "ignored_short": ignored,
        "longer_firing": longer,
        "v1": _side(v1_entries),
        "v2": _side(v2_entries),
    }
