"""query_can_never_fire: True only when the condition reads no data at all."""

from __future__ import annotations

import time
from typing import Any

import pytest

from icecream.actions.payloads import build_skeleton_rule
from icecream.cant_fire import query_can_never_fire


def prom(ref: str, expr: Any) -> dict[str, Any]:
    return {"refId": ref, "datasourceUid": "prom", "model": {"refId": ref, "expr": expr}}


def expr(ref: str, **model: Any) -> dict[str, Any]:
    return {"refId": ref, "datasourceUid": "__expr__", "model": {"refId": ref, **model}}


def rule(*data: dict[str, Any], condition: str = "C") -> dict[str, Any]:
    return {"condition": condition, "data": list(data)}


def reduce_threshold(query: dict[str, Any], above: float = 1) -> dict[str, Any]:
    """The usual shape: A is the query, B reduces it, C compares it with `above`."""
    evaluator = {"evaluator": {"type": "gt", "params": [above]}}
    return rule(
        query,
        expr("B", type="reduce", expression="A", reducer="last"),
        expr("C", type="threshold", expression="B", conditions=[evaluator]),
    )


@pytest.mark.parametrize(
    "text",
    ["vector(0)", "vector(0) == 1", "vector(1) == 2", " vector( 1 ) > bool 2 ", "-vector(3) * 1e3"],
)
def test_a_constant_promql_query_that_is_false_can_never_fire(text: str) -> None:
    assert query_can_never_fire(reduce_threshold(prom("A", text)))


@pytest.mark.parametrize("text", ["vector(0) == 1", "vector(1) == 2", "vector(0)"])
def test_a_constant_condition_that_is_false_or_empty_can_never_fire(text: str) -> None:
    assert query_can_never_fire(rule(prom("A", text), condition="A"))


@pytest.mark.parametrize(
    "case",
    [
        rule(prom("A", "vector(1)"), condition="A"),  # the watchdog
        rule(prom("A", "vector(1) > 0"), condition="A"),
        rule(prom("A", "vector(2) * 3 == 6"), condition="A"),
        reduce_threshold(prom("A", "vector(5)")),  # 5 > 1
        reduce_threshold(prom("A", "scalar(vector(3)) * 1e3 + .5")),
        rule(expr("A", type="math", expression="1 > 0"), condition="A"),
        rule(prom("A", "vector(1)"), expr("C", type="math", expression="$A + 1 > 1")),
        # re-review M2: these fire, or are NaN, in Prometheus and Grafana
        rule(prom("A", "round(vector(0.5))"), condition="A"),  # PromQL rounds .5 up to 1
        rule(prom("A", "vector(-1^2 - 1)"), condition="A"),  # -(1^2) - 1 = -2, not 0
        rule(expr("A", type="math", expression="abs((-1)^0.5) - 1"), condition="A"),  # NaN
    ],
)
def test_an_always_true_constant_is_never_flagged(case: dict[str, Any]) -> None:
    """A watchdog fires by design: it can meet its condition."""
    assert not query_can_never_fire(case)


def test_math_over_constant_queries_can_never_fire() -> None:
    assert query_can_never_fire(
        rule(
            prom("A", "vector(0)"),
            prom("B", "vector(1)"),
            expr("C", type="math", expression="$A + ${B} > 5"),
        )
    )


def test_math_with_no_data_source_query_can_never_fire() -> None:
    """New v2 rule's placeholder (Yarin accepted it shows Can't fire until its query is written)."""
    assert query_can_never_fire(build_skeleton_rule("f", "t", {}, {}))


def test_classic_conditions_are_not_evaluated() -> None:
    classic = expr("C", type="classic_conditions", conditions=[{"query": {"params": ["A"]}}])
    assert not query_can_never_fire(rule(prom("A", "vector(0)"), classic))


@pytest.mark.parametrize(
    "text",
    [
        "up == 0",
        "some_metric",
        'rate(http_requests_total{job="api"}[5m]) > 1',
        "sum by (job) (kafka_consumergroup_lag)",
        "absent(up)",
        "vector(time()) > 0",
        "vector(0) or up",
        'count_over_time({app="kafka"}[5m])',
        "Inf",
        "",
    ],
)
def test_a_query_on_data_is_never_flagged(text: str) -> None:
    """A quiet query on a real series, or anything not understood, is False."""
    assert not query_can_never_fire(reduce_threshold(prom("A", text)))


def test_math_that_reads_a_real_query_is_never_flagged() -> None:
    assert not query_can_never_fire(
        rule(prom("A", "vector(0)"), prom("B", "up"), expr("C", type="math", expression="$A + $B"))
    )


def test_only_the_queries_the_condition_reads_count() -> None:
    assert query_can_never_fire(
        rule(prom("A", "up"), prom("B", "vector(0)"), expr("C", type="math", expression="$B > 1"))
    )


@pytest.mark.parametrize(
    "broken",
    [
        {},
        {"condition": "C", "data": "nope"},
        {"condition": "", "data": []},
        rule(prom("A", "vector(0)"), condition="Z"),  # the condition names no query
        rule(prom("A", "vector(0)"), {"refId": "C", "datasourceUid": "__expr__"}),  # no model
        rule(prom("A", "vector(0)"), expr("C", type="sql", expression="SELECT 1")),
        rule(prom("A", None), expr("C", type="threshold", expression="A")),
        rule(expr("C", type="classic_conditions", conditions=[{"query": {}}])),
        rule(expr("C", type="reduce", expression="")),
        rule(expr("C", type="math", expression="")),
        rule(  # a cycle
            expr("A", type="math", expression="$B"),
            expr("B", type="math", expression="$A"),
            condition="A",
        ),
        rule(prom("A", "vector(0)"), expr("C", type="reduce", expression="A", reducer="count")),
        rule(prom("A", "1 == 2"), condition="A"),  # PromQL needs bool here
    ],
)
def test_an_unparsable_rule_is_never_flagged(broken: dict[str, Any]) -> None:
    assert not query_can_never_fire(broken)


def _threshold(conditions: Any) -> dict[str, Any]:
    return rule(
        prom("A", "vector(0)"), expr("C", type="threshold", expression="A", conditions=conditions)
    )


@pytest.mark.parametrize(
    "case",
    [
        _threshold([{"evaluator": {"type": "no_such_type", "params": [1]}}]),
        _threshold([{"evaluator": {"type": "gt"}}]),  # no params
        _threshold([{}]),  # no evaluator
        _threshold([]),
        _threshold(None),  # no conditions
        rule(expr("C", type="threshold", expression="A")),  # no conditions key
        rule({"refId": ["unhashable"], "model": {}}, condition="A"),
        rule(prom("A", "(" * 10_000 + "vector(0)" + ")" * 10_000), condition="A"),
        rule(prom("A", "- " * 10_000 + "vector(0)"), condition="A"),
        rule(prom("A", "2 ^ " * 500 + "2"), condition="A"),
        rule(prom("A", "vector(0) + " * 100_000 + "vector(0)"), condition="A"),  # about 1 MB
        rule(prom("A", "vector(0)" + " " * 1_000_000), condition="A"),
        rule(
            *[expr(f"R{i}", type="math", expression=f"$R{i + 1}") for i in range(5_000)],
            condition="R0",
        ),
    ],
)
def test_a_crafted_rule_is_unsure_quickly_and_never_raises(case: dict[str, Any]) -> None:
    """Rule queries are untrusted (anyone with Grafana Edit): no exception, no slow walk."""
    started = time.perf_counter()
    assert not query_can_never_fire(case)
    assert time.perf_counter() - started < 0.05


def _chain(depth: int, base: str) -> dict[str, Any]:
    """R0 = $R1 + $R1 + $R1, ..., the last one a query: each ref read three times."""
    links = [
        expr(f"R{i}", type="math", expression=f"$R{i + 1} + $R{i + 1} + $R{i + 1}")
        for i in range(depth)
    ]
    return rule(*links, prom(f"R{depth}", base), condition="R0")


def test_a_ref_read_many_times_is_evaluated_once() -> None:
    """3^20 evaluations without the memo; with it, quick and still the right answer."""
    started = time.perf_counter()
    assert query_can_never_fire(_chain(20, "vector(0)"))  # 0 + 0 + ... is 0
    assert not query_can_never_fire(_chain(20, "vector(1)"))  # 3^20, fires
    assert not query_can_never_fire(_chain(20, "up"))
    assert time.perf_counter() - started < 0.05
    assert query_can_never_fire(_chain(2, "vector(0) == 1"))  # no series all the way up
    assert not query_can_never_fire(_chain(2, "vector(2)"))  # 18


def test_many_comparisons_stay_linear() -> None:
    """Re-review I1: each comparison no longer rescans every token."""
    chain = " == ".join(["1"] * 900) + " == vector(1)"
    refs = [prom(r, chain) for r in "ABCD"]
    start = time.perf_counter()
    query_can_never_fire(
        rule(*refs, expr("E", type="math", expression="$A+$B+$C+$D"), condition="E")
    )
    assert time.perf_counter() - start < 0.05
