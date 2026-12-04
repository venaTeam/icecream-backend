"""Whether a rule's query can never fire: it can never meet its condition.

Pure. True only when certain: every query the condition depends on is a constant (no metric
selector) and the condition then evaluates to false (0) or to no series at all, such as
`vector(0)`, `vector(0) == 1` or `vector(1) == 2`. An always-true constant (`vector(1)`, a
watchdog) fires, so it is never this; nor is a quiet query on a real series. Anything not
understood is False.
"""

from __future__ import annotations

import math
import operator
import re
from collections.abc import Callable, Mapping
from typing import Any

EXPRESSION_DATASOURCE = "__expr__"
EMPTY = None  # no series at all: nothing to alert on
Value = float | None


class _UnsureError(Exception):
    """The rule holds something this module doesn't evaluate: the answer is False."""


_TOKEN = re.compile(
    r"\s*(?:(?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)|(?P<ref>\$\{[^}]*\}|\$[A-Za-z_]\w*)"
    r"|(?P<word>[A-Za-z_]\w*)|(?P<op>==|!=|>=|<=|[-+*/%^()<>]))"
)
_COMPARE: dict[str, Callable[[float, float], bool]] = {
    "==": operator.eq, "!=": operator.ne, ">": operator.gt,
    "<": operator.lt, ">=": operator.ge, "<=": operator.le,
}  # fmt: skip
_ARITHMETIC: dict[str, Callable[[float, float], float]] = {
    "+": operator.add, "-": operator.sub, "*": operator.mul,
    "/": operator.truediv, "%": math.fmod, "^": operator.pow,
}  # fmt: skip
# Functions that give a constant from a constant. `time()` and the like are not.
_FUNCTIONS: dict[str, Callable[[float], float]] = {
    "abs": abs, "ceil": math.ceil, "floor": math.floor, "round": round, "sqrt": math.sqrt,
    "exp": math.exp, "ln": math.log, "sgn": lambda x: float((x > 0) - (x < 0)),
}  # fmt: skip
# Reducers whose result over a constant series is that constant (not count or sum).
_SAME_VALUE_REDUCERS = frozenset({"last", "mean", "min", "max", "median"})
_THRESHOLDS: dict[str, Callable[[float, list[float]], bool]] = {
    "gt": lambda x, p: x > p[0],
    "lt": lambda x, p: x < p[0],
    "within_range": lambda x, p: p[0] < x < p[1],
    "outside_range": lambda x, p: x < p[0] or x > p[1],
}


def query_can_never_fire(rule: Mapping[str, Any]) -> bool:
    data, condition = rule.get("data"), rule.get("condition")
    if not isinstance(data, list) or not isinstance(condition, str) or not condition:
        return False
    queries = {q.get("refId"): q for q in data if isinstance(q, dict)}
    try:
        result = _node(queries, condition, frozenset())
    except (_UnsureError, ArithmeticError, ValueError, IndexError, TypeError):
        return False
    # Grafana alerts on a non-zero condition; no series or 0 never fires.
    return result is EMPTY or result == 0


def _node(queries: Mapping[Any, Any], ref: str, seen: frozenset[str]) -> Value:
    if ref in seen:
        raise _UnsureError
    query = queries.get(ref) or {}
    model = query.get("model")
    if not isinstance(model, dict):
        raise _UnsureError
    if query.get("datasourceUid") != EXPRESSION_DATASOURCE:
        return _Parser(model.get("expr"), promql=True).parse()
    kind, expression = model.get("type"), model.get("expression")
    if not isinstance(expression, str) or not expression.strip():
        raise _UnsureError
    seen = seen | {ref}
    if kind == "math":
        return _Parser(expression, refs=lambda r: _node(queries, r, seen)).parse()
    value = _node(queries, expression.removeprefix("$"), seen)
    if kind == "resample":
        return value
    if kind == "reduce":
        if model.get("reducer") not in _SAME_VALUE_REDUCERS:
            raise _UnsureError
        return value
    if kind == "threshold":
        evaluator = model["conditions"][0]["evaluator"]
        test = _THRESHOLDS[evaluator["type"]]
        return (
            EMPTY if value is EMPTY else float(test(value, [float(p) for p in evaluator["params"]]))
        )
    raise _UnsureError  # classic_conditions, sql and anything newer


class _Parser:
    """A constant PromQL (`promql=True`) or Grafana math expression, evaluated.

    PromQL: a comparison without `bool` filters (keeps the left value or gives no series); math:
    a comparison gives 1 or 0. Values are floats, or EMPTY for no series."""

    def __init__(
        self, text: Any, promql: bool = False, refs: Callable[[str], Value] | None = None
    ) -> None:
        if not isinstance(text, str):
            raise _UnsureError
        self.tokens: list[tuple[str, str]] = []
        pos = 0
        while text[pos:].strip():
            found = _TOKEN.match(text, pos)
            if found is None:
                raise _UnsureError
            assert found.lastgroup is not None
            self.tokens.append((found.lastgroup, found.group(found.lastgroup)))
            pos = found.end()
        self.promql, self.refs, self.at = promql, refs, 0

    def parse(self) -> Value:
        value = self._compare()
        if self.at != len(self.tokens):
            raise _UnsureError
        return value

    def _peek(self) -> str | None:
        return self.tokens[self.at][1] if self.at < len(self.tokens) else None

    def _take(self, expected: str | None = None) -> tuple[str, str]:
        if self.at >= len(self.tokens) or (expected and self.tokens[self.at][1] != expected):
            raise _UnsureError
        self.at += 1
        return self.tokens[self.at - 1]

    def _compare(self) -> Value:
        left = self._binary(0)
        while self._peek() in _COMPARE:
            test = _COMPARE[self._take()[1]]
            as_bool = not self.promql or self._peek() == "bool"
            if self._peek() == "bool":
                self._take()
            right = self._binary(0)
            if not as_bool and ("word", "vector") not in self.tokens:
                raise _UnsureError  # scalar == scalar is a PromQL error without bool
            if left is EMPTY or right is EMPTY:
                left = EMPTY
            elif as_bool:
                left = float(test(left, right))
            else:
                left = left if test(left, right) else EMPTY
        return left

    _LEVELS = (("+", "-"), ("*", "/", "%"))

    def _binary(self, level: int) -> Value:
        if level == len(self._LEVELS):
            return self._power()
        left = self._binary(level + 1)
        while self._peek() in self._LEVELS[level]:
            apply = _ARITHMETIC[self._take()[1]]
            right = self._binary(level + 1)
            left = EMPTY if left is EMPTY or right is EMPTY else apply(left, right)
        return left

    def _power(self) -> Value:
        base = self._unary()
        if self._peek() == "^":
            self._take()
            exponent = self._power()
            return EMPTY if base is EMPTY or exponent is EMPTY else base**exponent
        return base

    def _unary(self) -> Value:
        if self._peek() in ("-", "+"):
            negative = self._take()[1] == "-"
            value = self._unary()
            return EMPTY if value is EMPTY else (-value if negative else value)
        return self._atom()

    def _atom(self) -> Value:
        kind, text = self._take()
        if kind == "num":
            return float(text)
        if kind == "ref" and self.refs is not None:
            return self.refs(text.strip("${}"))
        if text == "(":
            value = self._compare()
            self._take(")")
            return value
        if kind == "word" and text in (*_FUNCTIONS, "vector", "scalar"):
            self._take("(")
            value = self._compare()
            self._take(")")
            if value is EMPTY:
                raise _UnsureError  # scalar() of nothing is NaN; keep it simple
            return value if text in ("vector", "scalar") else float(_FUNCTIONS[text](value))
        raise _UnsureError
