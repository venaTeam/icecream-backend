"""Splitting a V1 application that names a part (spec Addendum 7).

`application` is the product or system; `component` is a part of it. A V1 rule often names a
part as its application (`kafka-broker`); V2 wants `application = kafka`,
`component = broker`. The words and spellings come from the owner's approved table.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

# Part word (lowercase) -> the component value V2 gets.
PARTS: dict[str, str] = {
    "broker": "broker",
    "topic": "topic",
    "consumer": "consumer group",
    "consumers": "consumer group",
    "replica": "replica",
    "pool": "connection pool",
    "index": "index",
    "sentinel": "sentinel",
    "queue": "queue",
    "ingress": "ingress",
    "api": "api",
    "worker": "worker",
}
# Products with a fixed V2 spelling (lowercase key).
PRODUCTS: dict[str, str] = {
    "postgres": "postgresql",
    "pg": "postgresql",
    "elastic": "elasticsearch",
    "k8s": "kubernetes",
}
GENERIC: frozenset[str] = frozenset({"unknown", "test", "default", "general", "n/a", "none"})
_SEPARATORS = re.compile(r"[-_.\s]+")
_TOKEN = re.compile(r"[^-_.\s]+")


@dataclass(frozen=True)
class Split:
    product: str
    part: str
    node: str | None
    v1: str = field(default="", compare=False)  # the V1 value it was split from


def is_blocked_application(value: str) -> bool:
    """A value that can't be an application: a generic word, a template, or a value whose
    product, once split, is generic (`test-api`)."""
    if "{{" in value or value.strip().casefold() in GENERIC:
        return True
    split = split_application(value)
    return split is not None and split.product.casefold() in GENERIC


def split_application(value: str, spellings: Sequence[str] = ()) -> Split | None:
    """Product and part when `value` ends in a part word, else None.

    A trailing number becomes the node (`kafka-broker-3` -> node `broker-3`); a name just
    before `topic` is detail, not product (`kafka-orders-topic` -> `kafka`). The product keeps
    its V1 text (separators included), unless it has a fixed spelling or a V2 rule in
    `spellings` spells it differently (ignoring case).
    """
    text = value.strip()
    tokens = [(m.group(), m.start(), m.end()) for m in _TOKEN.finditer(text)]
    number = None
    if tokens and tokens[-1][0].isdigit():
        number = tokens.pop()[0]
    if not tokens or tokens[-1][0].casefold() not in PARTS:
        return None
    word = tokens.pop()[0].casefold()
    if word == "topic" and len(tokens) > 1:
        tokens.pop()
    if not tokens:
        return None
    product = text[tokens[0][1] : tokens[-1][2]]
    product = PRODUCTS.get(product.casefold(), product)
    product = next((s for s in spellings if s.casefold() == product.casefold()), product)
    return Split(
        product=product,
        part=PARTS[word],
        node=f"{word}-{number}" if number is not None else None,
        v1=text,
    )
