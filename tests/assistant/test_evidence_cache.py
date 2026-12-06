"""Evidence kept per rule version, so Grafana evaluates a rule's query once for each."""

from __future__ import annotations

from icecream.assistant.evidence.cache import EvidenceCache
from icecream.assistant.evidence.extract import Evidence

UPDATED = "2026-01-01T00:00:00Z"


def evidence(uid: str = "r1", unavailable: str | None = None) -> Evidence:
    return Evidence(
        rule_uid=uid,
        v1_labels={},
        query=None,
        query_unavailable=unavailable,
        texts={},
        label_refs=[],
    )


def test_a_rule_version_is_kept() -> None:
    cache, kept = EvidenceCache(), evidence()
    cache.put("r1", UPDATED, kept)
    assert cache.get("r1", UPDATED) is kept
    assert cache.get("r2", UPDATED) is None


def test_an_edited_rule_is_a_miss_and_is_kept_afresh() -> None:
    cache, old, new = EvidenceCache(), evidence(), evidence()
    cache.put("r1", UPDATED, old)
    assert cache.get("r1", "2026-01-02T00:00:00Z") is None
    cache.put("r1", "2026-01-02T00:00:00Z", new)
    assert cache.get("r1", "2026-01-02T00:00:00Z") is new
    assert cache.get("r1", UPDATED) is None


def test_it_is_kept_until_the_rule_is_edited() -> None:
    cache, kept = EvidenceCache(), evidence()
    cache.put("r1", UPDATED, kept)
    for _ in range(3):  # however many answers ask, and however long after
        assert cache.get("r1", UPDATED) is kept


def test_a_rule_without_updated_is_never_kept() -> None:
    cache = EvidenceCache()
    for updated in (None, ""):
        cache.put("r1", updated, evidence())
        assert cache.get("r1", updated) is None


def test_a_failed_preview_is_asked_again() -> None:
    cache = EvidenceCache()
    for unavailable in ("error", "timeout", "forbidden"):
        cache.put("r1", UPDATED, evidence(unavailable=unavailable))
        assert cache.get("r1", UPDATED) is None
    cache.put("r1", UPDATED, evidence(unavailable="no_series"))  # a preview that ran
    assert cache.get("r1", UPDATED) is not None


def test_the_least_recently_used_rule_goes_first() -> None:
    cache = EvidenceCache(max_rules=2)
    cache.put("r1", UPDATED, evidence("r1"))
    cache.put("r2", UPDATED, evidence("r2"))
    assert cache.get("r1", UPDATED) is not None  # r1 is used again: r2 is now the oldest
    cache.put("r3", UPDATED, evidence("r3"))
    assert [cache.get(uid, UPDATED) is not None for uid in ("r1", "r2", "r3")] == [
        True,
        False,
        True,
    ]
