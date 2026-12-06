"""Evidence kept per rule version, so Grafana evaluates a rule's query once for each."""

from __future__ import annotations

from icecream.assistant.evidence.cache import EVIDENCE_TTL_SECONDS, EvidenceCache
from icecream.assistant.evidence.extract import Evidence
from tests.conftest import FakeClock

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
    cache, kept = EvidenceCache(FakeClock()), evidence()
    cache.put("r1", UPDATED, kept)
    assert cache.get("r1", UPDATED) is kept
    assert cache.get("r2", UPDATED) is None


def test_an_edited_rule_is_a_miss_and_is_kept_afresh() -> None:
    cache, old, new = EvidenceCache(FakeClock()), evidence(), evidence()
    cache.put("r1", UPDATED, old)
    assert cache.get("r1", "2026-01-02T00:00:00Z") is None
    cache.put("r1", "2026-01-02T00:00:00Z", new)
    assert cache.get("r1", "2026-01-02T00:00:00Z") is new
    assert cache.get("r1", UPDATED) is None


def test_it_expires() -> None:
    clock = FakeClock()
    cache = EvidenceCache(clock)
    cache.put("r1", UPDATED, evidence())
    clock.advance(EVIDENCE_TTL_SECONDS - 1)
    assert cache.get("r1", UPDATED) is not None
    clock.advance(1)
    assert cache.get("r1", UPDATED) is None


def test_a_rule_without_updated_is_never_kept() -> None:
    cache = EvidenceCache(FakeClock())
    for updated in (None, ""):
        cache.put("r1", updated, evidence())
        assert cache.get("r1", updated) is None


def test_a_failed_preview_is_asked_again() -> None:
    cache = EvidenceCache(FakeClock())
    for unavailable in ("error", "timeout", "forbidden"):
        cache.put("r1", UPDATED, evidence(unavailable=unavailable))
        assert cache.get("r1", UPDATED) is None
    cache.put("r1", UPDATED, evidence(unavailable="no_series"))  # a preview that ran
    assert cache.get("r1", UPDATED) is not None


def test_the_oldest_rule_goes_first() -> None:
    cache = EvidenceCache(FakeClock(), max_rules=2)
    for uid in ("r1", "r2", "r3"):
        cache.put(uid, UPDATED, evidence(uid))
    assert [cache.get(uid, UPDATED) is not None for uid in ("r1", "r2", "r3")] == [
        False,
        True,
        True,
    ]
