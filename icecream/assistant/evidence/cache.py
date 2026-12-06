"""Evidence kept per rule version: Grafana evaluates a rule's query and reads its group once
for each, however many answers ask for it."""

from __future__ import annotations

from icecream.assistant.evidence.extract import Evidence

_MAX_RULES = 500


class EvidenceCache:
    """One per app. A rule's evidence is kept under its `updated`, until the rule is edited:
    an edited rule is a miss and is evaluated afresh. The least recently used rule goes first
    past `max_rules`. A hit is only the data; the caller's View and query checks come first.

    shortcut: the series are those of the first preview of a version, however old, and a
    restart empties it; upgrade if a rule's series change a lot without the rule being edited."""

    def __init__(self, max_rules: int = _MAX_RULES) -> None:
        self._max = max_rules
        # rule uid -> (updated, evidence), the least recently used first.
        self._kept: dict[str, tuple[str, Evidence]] = {}

    def get(self, uid: str, updated: object) -> Evidence | None:
        kept = self._kept.get(uid)
        if not updated or kept is None or kept[0] != str(updated):
            return None
        self._kept[uid] = self._kept.pop(uid)  # used now: last to go
        return kept[1]

    def put(self, uid: str, updated: object, evidence: Evidence) -> None:
        """Keeps an answer that read the rule's data; a failed preview is asked again."""
        if not updated or evidence.query_unavailable not in (None, "no_series"):
            return
        self._kept.pop(uid, None)
        while len(self._kept) >= self._max:
            del self._kept[next(iter(self._kept))]
        self._kept[uid] = (str(updated), evidence)
