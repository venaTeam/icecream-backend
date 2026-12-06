"""The result of a rule's query preview, kept per rule version: Grafana evaluates a rule's
query once for each, however many answers (or callers at once) ask for it. Only the preview is
kept; the group's siblings and the schema's parts are read afresh by every gather."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from icecream.assistant.evidence.extract import QueryEvidence

_MAX_RULES = 500
# What the preview found (the series' labels, if it ran) and why it has none, if it didn't.
Preview = tuple[QueryEvidence | None, str | None]


class PreviewCache:
    """One per app. A rule's preview is kept under its `updated`, until the rule is edited: an
    edited rule is a miss and is evaluated afresh. The least recently used rule goes first past
    `max_rules`. A hit is only the data; the caller's View and query checks come first.

    One preview runs per version at a time: a second caller of the same version awaits the
    first one's. Only a preview that ran is kept (a failed one is asked again, by the next
    caller), and the callers waiting at that moment all get its answer, failed or not.

    shortcut: the series are those of the first preview of a version, however old, and a
    restart empties it; upgrade if a rule's series change a lot without the rule being edited."""

    def __init__(self, max_rules: int = _MAX_RULES) -> None:
        self._max = max_rules
        # rule uid -> (updated, preview), the least recently used first.
        self._kept: dict[str, tuple[str, Preview]] = {}
        self._pending: dict[tuple[str, str], asyncio.Future[Preview]] = {}

    async def get_or_run(
        self, uid: str, updated: object, run: Callable[[], Awaitable[Preview]]
    ) -> Preview:
        if not updated:  # no version to key on: never shared
            return await run()
        version = str(updated)
        kept = self._kept.get(uid)
        if kept is not None and kept[0] == version:
            self._kept[uid] = self._kept.pop(uid)  # used now: last to go
            return kept[1]
        key = (uid, version)
        pending = self._pending.get(key)
        if pending is None:
            pending = self._pending[key] = asyncio.ensure_future(run())
            pending.add_done_callback(lambda done: self._done(key, done))
        # Shielded: a caller that leaves does not stop the preview the others wait for.
        return await asyncio.shield(pending)

    def _done(self, key: tuple[str, str], done: asyncio.Future[Preview]) -> None:
        self._pending.pop(key, None)
        if done.cancelled() or done.exception() is not None:
            return  # asked again by the next caller
        preview = done.result()
        if preview[1] not in (None, "no_series"):
            return
        uid, version = key
        self._kept.pop(uid, None)
        while len(self._kept) >= self._max:
            del self._kept[next(iter(self._kept))]
        self._kept[uid] = (version, preview)
