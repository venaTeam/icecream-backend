"""Evidence kept per rule version: Grafana evaluates a rule's query and reads its group once
for each, however many answers ask for it."""

from __future__ import annotations

from collections.abc import Callable

from icecream.assistant.evidence.extract import Evidence

# Long enough for one conversation; the series are "today's", so not for a day.
EVIDENCE_TTL_SECONDS = 1800
_MAX_RULES = 500


class EvidenceCache:
    """One per app. A rule's evidence is kept under its `updated`: an edited rule is a miss and
    is evaluated afresh. A hit is only the data; the caller's View and query checks come first."""

    def __init__(
        self,
        clock: Callable[[], float],
        ttl: float = EVIDENCE_TTL_SECONDS,
        max_rules: int = _MAX_RULES,
    ) -> None:
        self._clock = clock
        self._ttl = ttl
        self._max = max_rules
        # rule uid -> (updated, expires, evidence), the oldest first.
        self._kept: dict[str, tuple[str, float, Evidence]] = {}

    def get(self, uid: str, updated: object) -> Evidence | None:
        kept = self._kept.get(uid)
        if not updated or kept is None or kept[0] != str(updated) or self._clock() >= kept[1]:
            return None
        return kept[2]

    def put(self, uid: str, updated: object, evidence: Evidence) -> None:
        """Keeps an answer that read the rule's data; a failed preview is asked again."""
        if not updated or evidence.query_unavailable not in (None, "no_series"):
            return
        self._kept.pop(uid, None)  # the new answer goes last
        while len(self._kept) >= self._max:
            del self._kept[next(iter(self._kept))]
        self._kept[uid] = (str(updated), self._clock() + self._ttl, evidence)
