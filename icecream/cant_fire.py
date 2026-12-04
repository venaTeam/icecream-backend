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
# Rules are written by anyone with Grafana Edit: untrusted. Past these limits the answer is False.
_MAX_QUERIES = 100
_MAX_TEXT = 10_000
_MAX_TOKENS = 2_000
_MAX_DEPTH = 50
_BUDGET = 10_000  # tokens plus node evaluations, across one whole rule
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
    "/": operator.truediv, "%": math.fmod,
}  # fmt: skip
# Functions that give a constant from a constant. `time()` and the like are not.
_FUNCTIONS: dict[str, Callable[[float], float]] = {
    "abs": abs, "ceil": math.ceil, "floor": math.floor, "sqrt": math.sqrt,  # not round: PromQL rounds .5 up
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
    if len(data) > _MAX_QUERIES:
        return False
    try:
        queries = {q.get("refId"): q for q in data if isinstance(q, dict)}
        result = _Walk(queries).node(condition, frozenset())
    except Exception:  # any failure means unsure → False
        return False
    # Grafana alerts on a non-zero condition; no series or 0 never fires.
    return result is EMPTY or result == 0


class _Walk:
    """One rule's walk: each refId is evaluated once (a ref read many times costs nothing more),
    and one budget bounds every parser and node together."""

    def __init__(self, queries: Mapping[Any, Any]) -> None:
        self.queries, self.memo, self.budget = queries, dict[str, Value](), _BUDGET

    def spend(self, cost: int = 1) -> None:
        self.budget -= cost
        if self.budget < 0:
            raise _UnsureError

    def node(self, ref: str, seen: frozenset[str]) -> Value:
        if ref in seen:
            raise _UnsureError
        if ref not in self.memo:
            self.spend()
            self.memo[ref] = self._evaluate(ref, seen | {ref})
        return self.memo[ref]

    def _evaluate(self, ref: str, seen: frozenset[str]) -> Value:
        query = self.queries.get(ref) or {}
        model = query.get("model")
        if not isinstance(model, dict):
            raise _UnsureError
        if query.get("datasourceUid") != EXPRESSION_DATASOURCE:
            return _Parser(model.get("expr"), self.spend, promql=True).parse()
        kind, expression = model.get("type"), model.get("expression")
        if not isinstance(expression, str) or not expression.strip():
            raise _UnsureError
        if kind == "math":
            return _Parser(expression, self.spend, refs=lambda r: self.node(r, seen)).parse()
        value = self.node(expression.removeprefix("$"), seen)
        if kind == "resample":
            return value
        if kind == "reduce":
            if model.get("reducer") not in _SAME_VALUE_REDUCERS:
                raise _UnsureError
            return value
        if kind == "threshold":
            conditions = model.get("conditions")
            first = conditions[0] if isinstance(conditions, list) and conditions else None
            evaluator = first.get("evaluator") if isinstance(first, dict) else None
            if not isinstance(evaluator, dict) or not isinstance(evaluator.get("params"), list):
                raise _UnsureError
            test = _THRESHOLDS.get(evaluator.get("type"))  # type: ignore[arg-type]
            if test is None:
                raise _UnsureError
            params = [float(p) for p in evaluator["params"]]
            return EMPTY if value is EMPTY else float(test(value, params))
        raise _UnsureError  # classic_conditions, sql and anything newer


class _Parser:
    """A constant PromQL (`promql=True`) or Grafana math expression, evaluated.

    PromQL: a comparison without `bool` filters (keeps the left value or gives no series); math:
    a comparison gives 1 or 0. Values are floats, or EMPTY for no series."""

    def __init__(
        self,
        text: Any,
        spend: Callable[[int], None],
        promql: bool = False,
        refs: Callable[[str], Value] | None = None,
    ) -> None:
        if not isinstance(text, str) or len(text) > _MAX_TEXT:
            raise _UnsureError
        self.tokens: list[tuple[str, str]] = []
        pos, end = 0, len(text.rstrip())
        while pos < end:
            found = _TOKEN.match(text, pos)
            if found is None or len(self.tokens) >= _MAX_TOKENS:
                raise _UnsureError
            assert found.lastgroup is not None
            self.tokens.append((found.lastgroup, found.group(found.lastgroup)))
            spend(1)
            pos = found.end()
        self.promql, self.refs, self.at, self.depth = promql, refs, 0, 0
        self.has_vector = ("word", "vector") in self.tokens  # once, not per comparison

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

    def _nest(self) -> None:
        self.depth += 1
        if self.depth > _MAX_DEPTH:
            raise _UnsureError

    def _compare(self) -> Value:
        self._nest()
        left = self._binary(0)
        while self._peek() in _COMPARE:
            test = _COMPARE[self._take()[1]]
            as_bool = not self.promql or self._peek() == "bool"
            if self._peek() == "bool":
                self._take()
            right = self._binary(0)
            if not as_bool and not self.has_vector:
                raise _UnsureError  # scalar == scalar is a PromQL error without bool
            if left is EMPTY or right is EMPTY:
                left = EMPTY
            elif as_bool:
                left = float(test(left, right))
            else:
                left = left if test(left, right) else EMPTY
        self.depth -= 1
        return left

    _LEVELS = (("+", "-"), ("*", "/", "%"))

    def _binary(self, level: int) -> Value:
        if level == len(self._LEVELS):
            return self._unary()
        left = self._binary(level + 1)
        while self._peek() in self._LEVELS[level]:
            apply = _ARITHMETIC[self._take()[1]]
            right = self._binary(level + 1)
            left = EMPTY if left is EMPTY or right is EMPTY else apply(left, right)
        return left

    def _power(self) -> Value:
        base = self._atom()
        if self._peek() == "^":
            self._take()
            self._nest()
            exponent = self._unary()  # right-associative, and 2^-1 is allowed
            self.depth -= 1
            # math.pow raises on a negative base with a fractional exponent (NaN in Grafana): unsure
            return EMPTY if base is EMPTY or exponent is EMPTY else math.pow(base, exponent)
        return base

    def _unary(self) -> Value:
        if self._peek() in ("-", "+"):
            negative = self._take()[1] == "-"
            self._nest()
            value = self._unary()
            self.depth -= 1
            return EMPTY if value is EMPTY else (-value if negative else value)
        return self._power()  # unary minus binds looser than ^: -1^2 is -1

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
