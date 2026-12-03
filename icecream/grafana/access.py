"""Which folders a caller may View, for the screens that leave out what they can't (GR-2).

Reads only: a write calls `check_folder_permission` itself, so what it checks is never 30 s old.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from typing import TYPE_CHECKING

from icecream.aio import gather_limited
from icecream.grafana.client import GrafanaClient
from icecream.grafana.errors import (
    FolderNotFoundError,
    GrafanaAdminAuthError,
    GrafanaAPIError,
    failure,
)
from icecream.permissions import FolderPermission, check_folder_permission, is_org_admin

if TYPE_CHECKING:
    from icecream.deps import Caller

log = logging.getLogger(__name__)

VIEW_TTL_SECONDS = 30
_MAX_ANSWERS = 10_000


async def may_view(admin: GrafanaClient, folder_uid: str, caller: Caller) -> bool:
    """Whether Grafana says the caller may View the folder. A folder it doesn't have, or won't
    tell the service account about (403, 404), is one the caller can't View. Any other failure
    raises: the caller decides what an unknown answer means."""
    try:
        return await check_folder_permission(admin, folder_uid, caller, FolderPermission.VIEW)
    except FolderNotFoundError:
        return False  # as one the caller can't see: no hint which UIDs exist
    except GrafanaAdminAuthError as exc:
        if exc.status_code == 403:  # the service account is not let in either
            return False
        raise
    except GrafanaAPIError as exc:
        if exc.status_code in (403, 404):
            return False
        raise


class FolderViews(dict[str, bool]):
    """The folders asked and whether the caller may View each. `admin` is True for an org Admin,
    who may View every folder, one nobody can name (an unknown folder) too."""

    def __init__(self, answers: Mapping[str, bool], *, admin: bool) -> None:
        super().__init__(answers)
        self.admin = admin


class ViewCache:
    """What each login may View, kept 30 s per (login, folder). One for the whole app; at most
    `max_answers` are kept, the oldest going first."""

    def __init__(
        self,
        clock: Callable[[], float],
        ttl: float = VIEW_TTL_SECONDS,
        max_answers: int = _MAX_ANSWERS,
    ) -> None:
        self._clock = clock
        self._ttl = ttl
        self._max = max_answers
        # In the order put, which is the order they expire in.
        self._answers: dict[tuple[str, str], tuple[float, bool]] = {}

    def get(self, login: str, folder_uid: str) -> bool | None:
        kept = self._answers.get((login, folder_uid))
        if kept is None or self._clock() >= kept[0]:
            return None
        return kept[1]

    def put(self, login: str, folder_uid: str, viewable: bool) -> None:
        now = self._clock()
        self._answers.pop((login, folder_uid), None)  # a new answer goes last
        if len(self._answers) >= self._max:
            self._answers = {key: kept for key, kept in self._answers.items() if now < kept[0]}
        while len(self._answers) >= self._max:  # all alive: the oldest goes
            del self._answers[next(iter(self._answers))]
        self._answers[(login, folder_uid)] = (now + self._ttl, viewable)


class FolderAccess:
    """The folders one caller may View. A check that fails is False (fail closed), is logged by
    its type, status and path, and is not kept."""

    def __init__(self, admin: GrafanaClient, caller: Caller, cache: ViewCache) -> None:
        self._admin = admin
        self._caller = caller
        self._cache = cache

    async def check_view(self, folder_uid: str) -> bool:
        """As `can_view`, but a check that can't be made raises (and is not kept): for the caller
        that answers "Grafana is down" rather than "no access"."""
        login = self._caller.login
        kept = self._cache.get(login, folder_uid)
        if kept is not None:
            return kept
        viewable = await may_view(self._admin, folder_uid, self._caller)
        self._cache.put(login, folder_uid, viewable)
        return viewable

    async def can_view(self, folder_uid: str) -> bool:
        try:
            return await self.check_view(folder_uid)
        except Exception as exc:
            log.warning("[folders] View check failed: %s", failure(exc))
            return False

    async def can_view_all(self, folder_uids: Iterable[str]) -> FolderViews:
        """Each folder once, at most 8 Grafana calls at a time."""
        uids = list(dict.fromkeys(folder_uids))
        answers = await gather_limited(partial(self.can_view, uid) for uid in uids)
        return FolderViews(dict(zip(uids, answers, strict=True)), admin=is_org_admin(self._caller))
