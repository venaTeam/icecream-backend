"""A team's level and its links: an LVL3 team (L3) is served by LVL2 teams (L2), each for some of
its applications. Admin migration 028 holds them; `teams.py` reads and writes them.

The rules are Icecream's, not SQL's (the tables only keep what was checked here): a link joins an
L3 team to an L2 team, a team never links to itself, and the applications of one L3 team go each
to one L2 team only. Only an org Admin changes the level and the links (`changes_level_or_links`).

A link also decides which rules an L2 team may request (`covers`, `owner_of`) and the operator of a
V1 rule's V2 copy (`operator_team`, `copy_operator`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from icecream.contract.models import Level, Team, TeamIn, TeamLink, TeamLinkIn
from icecream.errors import INVALID, ApiError
from icecream.standard import sends_to_v2

if TYPE_CHECKING:
    from icecream.teams import TeamRecord

# The texts of the refusals.
ADMIN_ONLY = "Only admins can change the level and the LVL2 teams."
NEED_APPLICATIONS = "With more than one LVL2 team, list the applications for each."
ONE_TEAM_PER_APPLICATION = "{name} is listed for two LVL2 teams. An application can go to only one."
NO_OPERATOR = "No v2 operator mapped"  # TX-3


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


def covers(applications: Sequence[str], rule_labels: Mapping[str, str]) -> bool:
    """Whether a link with `applications` (none: all) covers a rule: its `application` label is
    one of them, compared trimmed and ignoring case. A rule without one matches no list."""
    if not applications:
        return True
    application = (rule_labels.get("application") or "").strip().lower()
    return bool(application) and any(a.strip().lower() == application for a in applications)


def _first_by_name(teams: Iterable[LinkedTeam]) -> LinkedTeam | None:
    return min(
        teams, key=lambda linked: (linked.team.name.casefold(), linked.team.name), default=None
    )


def owner_of(folder_uid: str, l3_teams: Sequence[LinkedTeam]) -> LinkedTeam | None:
    """The linked L3 team that lists the folder, the first by name when several do."""
    return _first_by_name(linked for linked in l3_teams if folder_uid in linked.team.folder_uids)


def rule_owner(
    folder_uid: str, rule_labels: Mapping[str, str], l3_teams: Sequence[LinkedTeam]
) -> LinkedTeam | None:
    """The linked L3 team that owns a rule and that the acting team may ask: the folder's owner
    (`owner_of`), when its link covers the rule's application; else None."""
    owner = owner_of(folder_uid, l3_teams)
    return owner if owner is not None and covers(owner.applications, rule_labels) else None


def operator_team(
    team: TeamRecord,
    folder_uid: str,
    rule_labels: Mapping[str, str],
    l3_teams: Sequence[LinkedTeam],
) -> TeamRecord:
    """The team whose mapping decides the operator of `team`'s V2 copy of a V1 rule, for
    `copy_operator`: for an L2 team, the linked L3 team (of `l3_teams`, the ones it serves) that
    owns the rule and whose link covers it (`rule_owner`); otherwise `team` itself."""
    owner = rule_owner(folder_uid, rule_labels, l3_teams) if team.level == "L2" else None
    return owner.team if owner is not None else team


def copy_operator(
    team: TeamRecord, rule_labels: Mapping[str, str], l2_teams: Sequence[LinkedTeam]
) -> str:
    """G-2: the operator of `team`'s V2 copy of the V1 rule with `rule_labels`, never a body's: the
    team's first mapped V2 operator, unless the rule's `operator` label (trimmed, exact) is not one
    of the team's V1 operators but one of a linked L2 team's (`l2_teams`); then that team's first.
    Of two such teams, the one whose applications cover the rule, else the first by name. TX-3
    when the chosen team mapped none, or its first is no `Appchi - ` label."""
    chosen = team
    operator = (rule_labels.get("operator") or "").strip()
    if operator and operator not in {o.strip() for o in team.v1_operators}:
        mapping = [l2 for l2 in l2_teams if operator in {o.strip() for o in l2.team.v1_operators}]
        owner = _first_by_name(
            l2 for l2 in mapping if covers(l2.applications, rule_labels)
        ) or _first_by_name(mapping)
        if owner is not None:
            chosen = owner.team
    v2 = next(iter(chosen.v2_operators), "")
    if not sends_to_v2({v2: "true"}):
        raise ApiError(400, "no_operator", NO_OPERATOR)
    return v2
