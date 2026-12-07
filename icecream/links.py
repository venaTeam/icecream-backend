"""A team's level and its links: an LVL3 team (L3) is served by LVL2 teams (L2), each for some of
its applications. Admin migration 028 holds them; `teams.py` reads and writes them.

The rules are Icecream's, not SQL's (the tables only keep what was checked here): a link joins an
L3 team to an L2 team, a team never links to itself, and the applications of one L3 team go each
to one L2 team only. Only an org Admin changes the level and the links (`changes_level_or_links`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from icecream.contract.models import Level, Team, TeamIn, TeamLink, TeamLinkIn
from icecream.errors import INVALID, ApiError

if TYPE_CHECKING:
    from icecream.teams import TeamRecord

# The texts of the refusals.
ADMIN_ONLY = "Only admins can change the level and the LVL2 teams."
NEED_APPLICATIONS = "With more than one LVL2 team, list the applications for each."
ONE_TEAM_PER_APPLICATION = "{name} is listed for two LVL2 teams. An application can go to only one."


@dataclass(frozen=True)
class LinkedTeam:
    """A team at the other end of a link, with the applications the link names (none: all)."""

    team: TeamRecord
    applications: tuple[str, ...]


def _refuse(text: str) -> ApiError:
    return ApiError(422, "invalid_request", INVALID, {"links": text})


def clean_links(
    level: Level | None,
    links: Sequence[TeamLinkIn],
    levels: Mapping[str, Level | None],
    own_id: str | None,
) -> list[TeamLinkIn]:
    """The links of the team `own_id`, which will have `level`, as they are stored: application
    names trimmed, empty ones dropped, one that repeats within a link kept once.

    `levels` holds the level of every team the links name; a team it doesn't hold has none.
    Refuses (422, under `links`) a link from a team that is not L3 or to one that is not L2, a link
    to itself, the same team twice, a link without applications beside another link, and an
    application that goes to two L2 teams (names compared ignoring case)."""
    if not links:
        return []
    if level != "L3":
        raise _refuse(INVALID)
    cleaned: list[TeamLinkIn] = []
    for link in links:
        if (
            link.team_id == own_id
            or levels.get(link.team_id) != "L2"
            or any(done.team_id == link.team_id for done in cleaned)
        ):
            raise _refuse(INVALID)
        names: dict[str, str] = {}
        for application in link.applications:
            if name := application.strip():
                names.setdefault(name.lower(), name)
        cleaned.append(TeamLinkIn(team_id=link.team_id, applications=list(names.values())))
    if len(cleaned) > 1 and not all(link.applications for link in cleaned):
        raise _refuse(NEED_APPLICATIONS)
    taken: set[str] = set()
    for link in cleaned:
        for name in link.applications:
            if name.lower() in taken:
                raise _refuse(ONE_TEAM_PER_APPLICATION.format(name=name))
            taken.add(name.lower())
    return cleaned


def _by_team(links: Sequence[TeamLink | TeamLinkIn]) -> dict[str, list[str]]:
    return {
        link.team_id: [name for a in link.applications if (name := a.strip())] for link in links
    }


def changes_level_or_links(body: TeamIn, current: Team | None) -> bool:
    """Whether a save sends another level or other links than the team has (`current`, None for
    a new team). A key left out, or links as they are stored, change nothing."""
    if "level" in body.model_fields_set and body.level != (current.level if current else None):
        return True
    if body.links is None:
        return False
    # The links an L2 team lists are its LVL3 teams': set on their side, never on its own.
    stored = current.links if current is not None and current.level == "L3" else []
    return _by_team(body.links) != _by_team(stored)
