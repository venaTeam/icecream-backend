"""Loose label-name matching for the V2 fields (spec Addendum 8).

Three layers, first match wins: an exact or normalised name, a key word inside the name, or
one typo. Within a layer the field's key-word order decides. Matching only finds a label;
the every-series and single-value rules still decide whether it fills a field.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

KEY_WORDS: dict[str, tuple[str, ...]] = {
    "node_name": (
        "node",
        "nodename",
        "host",
        "hostname",
        "instance",
        "machine",
        "server",
        "device",
        "pod",
        "container",
    ),
    "site": ("site", "dc", "datacenter", "region", "zone", "cluster", "location"),
    "environment": ("env", "environment", "stage", "tier"),
    "application": ("app", "application", "service", "job", "namespace"),
    "component": ("component", "topic", "queue", "db", "database", "broker", "consumer"),
}
# A component label matched through one of these words gives the part's name, not its value.
PART_NAMES: dict[str, str] = {
    "topic": "topic",
    "queue": "queue",
    "db": "database",
    "database": "database",
    "broker": "broker",
    "consumer": "consumer group",
}
TYPO_MIN = 5
# A name holding one of these words describes something about the thing, not the thing
# itself (application_owner, app_version, host_type, time_zone): no key-word match.
QUALIFIERS = frozenset(
    {"owner", "team", "version", "count", "type", "id", "size", "time", "age", "status"}
)
Layer = Literal["exact", "normalised", "word", "typo"]
_LAYER_ORDER: dict[str, int] = {"exact": 0, "normalised": 1, "word": 2, "typo": 3}
_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_INDEX_KEY = re.compile(r"[A-Za-z0-9_.:\-]+")
_TEMPLATE = re.compile(r"^\{\{ \$labels\.([A-Za-z_][A-Za-z0-9_]*) \}\}$")
_TEMPLATE_INDEX = re.compile(r'^\{\{ index \$labels "([A-Za-z0-9_.:\-]+)" \}\}$')


@dataclass(frozen=True)
class Match:
    field: str
    word: str
    layer: Layer
    rank: int


def normalise(key: str) -> str:
    return re.sub(r"[_\-.\s]", "", key).lower()


def words(key: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    return [w.lower() for w in re.split(r"[^A-Za-z0-9]+", spaced) if w]


def match_label(field: str, key: str) -> Match | None:
    keys = KEY_WORDS.get(field, ())
    if key == field or key in keys:
        return Match(field, key, "exact", keys.index(key) if key in keys else -1)
    norm = normalise(key)
    candidates = [(-1, normalise(field))] + [(i, normalise(w)) for i, w in enumerate(keys)]
    for rank, cand in candidates:
        if norm == cand:
            return Match(field, cand, "normalised", rank)
    found = set(words(key))
    if not found & QUALIFIERS:
        for rank, word in enumerate(keys):
            if word in found:
                return Match(field, word, "word", rank)
    if len(norm) >= TYPO_MIN:
        for rank, cand in candidates:
            if len(cand) >= TYPO_MIN and _one_edit(norm, cand):
                return Match(field, cand, "typo", rank)
    return None


def best_key(field: str, keys: Iterable[str]) -> tuple[str, Match] | None:
    found = [(k, m) for k in keys if (m := match_label(field, k)) is not None]
    if not found:
        return None
    return min(found, key=lambda km: (_LAYER_ORDER[km[1].layer], km[1].rank, km[0]))


def ranked_keys(field: str, keys: Iterable[str]) -> list[str]:
    """The keys that match the field, best match first (layer, then key-word order)."""
    found = [(k, m) for k in keys if (m := match_label(field, k)) is not None]
    found.sort(key=lambda km: (_LAYER_ORDER[km[1].layer], km[1].rank, km[0]))
    return [k for k, _ in found]


def template_for(key: str) -> str | None:
    """The template for a label key, or None for a key that isn't safe to put in one.

    A label key comes from the data source; only a plain name or a key of letters, digits,
    `_`, `.`, `:` and `-` is ever written into a template (no quotes, braces or spaces).
    """
    if _PLAIN.fullmatch(key):
        return "{{ $labels." + key + " }}"
    if _INDEX_KEY.fullmatch(key):
        return '{{ index $labels "' + key + '" }}'
    return None


def template_key(value: str) -> str | None:
    """The label key of a template in either accepted form, else None."""
    for pattern in (_TEMPLATE, _TEMPLATE_INDEX):
        found = pattern.fullmatch(value)
        if found:
            return found.group(1)
    return None


def _one_edit(a: str, b: str) -> bool:
    """Damerau distance exactly 1: one letter swapped, missing, extra or different."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        return (
            len(diff) == 2
            and diff[1] == diff[0] + 1
            and a[diff[0]] == b[diff[1]]
            and a[diff[1]] == b[diff[0]]
        )
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1 :] == short for i in range(len(long_)))
