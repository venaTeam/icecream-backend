"""Incidents from a backtest frame, and the V1/V2 comparison (Epic B section 7 matching)."""

from __future__ import annotations

from typing import Any

from icecream.assistant.dryrun import compare, incidents

MIN = 60_000
T0 = 1_764_000_000_000  # an arbitrary start, in ms
WINDOW = (T0, T0 + 200 * MIN)


def frame(series: dict[str, list[str]], rule_labels: dict[str, str]) -> dict[str, Any]:
    """A backtest-shaped frame: a time column, then one state column per series."""
    steps = len(next(iter(series.values())))
    fields: list[dict[str, Any]] = [{"name": "Time", "type": "time"}]
    values: list[list[Any]] = [[T0 + i * MIN for i in range(steps)]]
    for name, states in series.items():
        fields.append({"type": "string", "labels": {"instance": name, **rule_labels}})
        values.append(states)
    return {"schema": {"fields": fields}, "data": {"values": values}}


def run(pattern: str) -> list[str]:
    """'..AA.' → Normal, Normal, Alerting, Alerting, Normal."""
    return ["Alerting" if c == "A" else "Recovering" if c == "R" else "Normal" for c in pattern]


def test_incidents_are_runs_of_alerting_per_series_without_rule_labels() -> None:
    found = incidents(
        frame({"a": run("..AAR..A."), "b": run("........A")}, {"severity": "critical"}),
        rule_label_keys={"severity"},
    )
    assert found == {
        (("instance", "a"),): [(T0 + 2 * MIN, T0 + 5 * MIN), (T0 + 7 * MIN, T0 + 8 * MIN)],
        (("instance", "b"),): [(T0 + 8 * MIN, T0 + 9 * MIN)],
    }


def test_grafana_13_steps_are_objects_with_the_current_state() -> None:
    # Grafana 13.2.4: a json.RawMessage "line" field, each row {"previous": ..., "current": ...}.
    # Grafana 12 sent the state as text; reading the object as a state raised TypeError.
    states = run(".AAR.A")
    lines = [
        {"previous": previous, "current": current}
        for previous, current in zip(["Normal", *states], states, strict=False)
    ]
    grafana_13 = {
        "schema": {
            "fields": [
                {"name": "Time", "type": "time"},
                {
                    "name": "line",
                    "type": "other",
                    "typeInfo": {"frame": "json.RawMessage"},
                    "labels": {"instance": "a", "severity": "critical"},
                },
            ]
        },
        "data": {"values": [[T0 + i * MIN for i in range(len(lines))], lines]},
    }
    assert incidents(grafana_13, {"severity"}) == incidents(
        frame({"a": states}, {"severity": "critical"}), {"severity"}
    )
    assert incidents(grafana_13, {"severity"}) == {
        (("instance", "a"),): [(T0 + MIN, T0 + 4 * MIN), (T0 + 5 * MIN, T0 + 6 * MIN)]
    }


def test_an_empty_frame_has_no_incidents() -> None:
    assert (
        incidents({"schema": {"fields": [{"name": "Time"}]}, "data": {"values": [[]]}}, set()) == {}
    )


def key(name: str) -> tuple[tuple[str, str], ...]:
    return (("instance", name),)


def test_passed_when_every_incident_matches_within_tolerance() -> None:
    v1 = {key("a"): [(T0 + 10 * MIN, T0 + 20 * MIN)]}
    # V2 starts 2 intervals after V1 ends: still a match (2 intervals tolerance).
    v2 = {key("a"): [(T0 + 22 * MIN, T0 + 30 * MIN)]}
    result = compare(v1, v2, interval_s=60, window=WINDOW)
    assert result["verdict"] == "passed"
    assert result["matched"] == 1
    assert result["v1"]["incidents"] == 1
    assert result["v1"]["timeline"] == [
        {"start": "2025-11-24T16:10:00Z", "end": "2025-11-24T16:20:00Z", "matched": True}
    ]
    assert result["window"] == {"from": "2025-11-24T16:00:00Z", "to": "2025-11-24T19:20:00Z"}
    assert result["interval_seconds"] == 60


def test_missed_beats_extra() -> None:
    v1 = {key("a"): [(T0, T0 + 5 * MIN)], key("b"): [(T0 + 50 * MIN, T0 + 55 * MIN)]}
    v2 = {key("a"): [(T0, T0 + 5 * MIN), (T0 + 100 * MIN, T0 + 101 * MIN)]}
    result = compare(v1, v2, interval_s=60, window=WINDOW)
    assert result["verdict"] == "missed"
    assert [i["matched"] for i in result["v1"]["timeline"]] == [True, False]
    assert [i["matched"] for i in result["v2"]["timeline"]] == [True, False]


def test_extra_when_v2_adds_incidents() -> None:
    v1 = {key("a"): [(T0, T0 + 5 * MIN)]}
    v2 = {key("a"): [(T0, T0 + 5 * MIN)], key("b"): [(T0 + 60 * MIN, T0 + 61 * MIN)]}
    assert compare(v1, v2, interval_s=60, window=WINDOW)["verdict"] == "extra"


def test_incidents_of_different_series_never_match() -> None:
    v1 = {key("a"): [(T0, T0 + 5 * MIN)]}
    v2 = {key("b"): [(T0, T0 + 5 * MIN)]}
    assert compare(v1, v2, interval_s=60, window=WINDOW)["verdict"] == "missed"


def test_nothing_when_neither_fired() -> None:
    result = compare({}, {}, interval_s=60, window=WINDOW)
    assert result["verdict"] == "nothing"
    assert result["v1"] == {"incidents": 0, "firing_seconds": 0, "timeline": []}


def test_compare_caps_timeline() -> None:
    many = {key("a"): [(T0 + i * 10 * MIN, T0 + i * 10 * MIN + MIN) for i in range(300)]}
    result = compare(many, many, interval_s=60, window=WINDOW)
    assert result["v1"]["incidents"] == 300
    assert len(result["v1"]["timeline"]) == 200
    assert result["matched"] == 300
    assert (result["missed"], result["extra"]) == (0, 0)


def test_timeline_keeps_unmatched_incidents_first() -> None:
    v1 = {key("a"): [(T0 + i * 10 * MIN, T0 + i * 10 * MIN + MIN) for i in range(300)]}
    v2 = {key("a"): v1[key("a")][:250]}  # the last 50 V1 incidents are missed
    result = compare(v1, v2, interval_s=60, window=WINDOW)
    assert (result["verdict"], result["missed"], result["matched"]) == ("missed", 50, 250)
    timeline = result["v1"]["timeline"]
    assert len(timeline) == 200
    assert sum(not i["matched"] for i in timeline) == 50
    assert [i["start"] for i in timeline] == sorted(i["start"] for i in timeline)


def test_extra_counts_v2_incidents_exactly() -> None:
    v1 = {key("a"): [(T0 + i * 20 * MIN, T0 + i * 20 * MIN + 4 * MIN) for i in range(5)]}
    # Two V2 incidents inside every V1 incident: all matched, none extra.
    v2 = {
        key("a"): [
            (start + delta, start + delta + MIN)
            for start, _ in v1[key("a")]
            for delta in (0, 2 * MIN)
        ]
    }
    result = compare(v1, v2, interval_s=60, window=WINDOW)
    assert (result["verdict"], result["missed"], result["extra"]) == ("passed", 0, 0)


def test_short_v1_incidents_ignored_when_the_wait_grows() -> None:
    v1 = {key("a"): [(T0, T0 + 3 * MIN), (T0 + 50 * MIN, T0 + 70 * MIN)]}
    v2 = {key("a"): [(T0 + 60 * MIN, T0 + 70 * MIN)]}
    result = compare(v1, v2, interval_s=60, window=WINDOW, ignore_v1_shorter_ms=10 * MIN)
    assert (result["verdict"], result["ignored_short"], result["v1"]["incidents"]) == (
        "passed",
        1,
        1,
    )


def test_compare_is_fast_on_flapping_series() -> None:
    import time

    v1 = {key("a"): [(T0 + i * 2 * MIN, T0 + i * 2 * MIN + MIN) for i in range(5040)]}
    v2 = {key("a"): [(T0 + i * 4 * MIN, T0 + i * 4 * MIN + MIN) for i in range(2520)]}
    started = time.perf_counter()
    compare(v1, v2, interval_s=60, window=WINDOW)
    assert time.perf_counter() - started < 0.2


def test_a_longer_wait_drops_only_incidents_shorter_than_the_extra_wait() -> None:
    # V1 waits 5m; its incidents start after the condition held 5m. V2 waits 10m: it
    # fires for a V1 incident that lasted at least the extra 5m (B3 in the eval report).
    v1 = {key("a"): [(T0, T0 + 6 * MIN), (T0 + 50 * MIN, T0 + 53 * MIN)]}
    v2 = {key("a"): [(T0 + 5 * MIN, T0 + 6 * MIN)]}
    result = compare(v1, v2, interval_s=60, window=WINDOW, ignore_v1_shorter_ms=5 * MIN)
    assert (result["verdict"], result["ignored_short"], result["matched"]) == ("passed", 1, 1)


def test_a_v2_that_fires_far_longer_is_extra_even_if_it_matches() -> None:
    # 20 short V1 incidents become one long V2 incident covering them all (B2).
    v1 = {key("a"): [(T0 + i * 10 * MIN, T0 + i * 10 * MIN + MIN) for i in range(20)]}
    v2 = {key("a"): [(T0, T0 + 200 * MIN)]}
    result = compare(v1, v2, interval_s=60, window=WINDOW)
    assert result["verdict"] == "extra"
    assert result["v1"]["firing_seconds"] == 20 * 60
    assert result["v2"]["firing_seconds"] == 200 * 60
    assert result["longer_firing"] is True


def test_similar_firing_time_is_not_longer() -> None:
    v1 = {key("a"): [(T0, T0 + 10 * MIN)]}
    v2 = {key("a"): [(T0, T0 + 12 * MIN)]}
    result = compare(v1, v2, interval_s=60, window=WINDOW)
    assert (result["verdict"], result["longer_firing"]) == ("passed", False)
