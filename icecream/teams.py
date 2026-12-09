"""Teams in SQL (ICE-8, TM-1 to TM-5): the store, the team window's validation and team ids.

The tables are admin's migration 023: `teams` (with `version`), `team_operators`, `team_folders`
and `team_changes`. `panels`, `weekly_enabled` and `v1_rule_effort_days` belong to admin's
loader and its console: a team is created with the defaults and an edit never touches them (TM-5).
`panels` is never read here, so whatever text the loader wrote stays as it is.

Migration 028 adds the team's level (`team_level`) and the links between an LVL3 team and the
LVL2 teams that serve it (`team_links`, `team_link_applications`); `links.py` has their rules.
Migration 029 adds the team's department and group (`department`, `team_group`): free text.

Every failure of the database is `DatabaseUnavailableError` (503). A refusal is an `ApiError`:
422 with `fields` (the window's rules), 404, or 409 `name_taken` / `version_changed`.
"""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from alerts_bi_shared.db.connection import Database, WebDatabasePool
from alerts_bi_shared.logging_setup import log

from icecream.contract.models import (
    FolderRef,
    Level,
    Team,
    TeamIn,
    TeamLink,
    TeamLinkIn,
    TeamSummary,
)
from icecream.errors import INVALID, ApiError, DatabaseUnavailableError
from icecream.links import LinkedTeam, clean_links
from icecream.sql import utc_naive
from icecream.urls import folder_url, parse_folder_url

NAME_REQUIRED = "Enter a team name."
NOT_A_FOLDER_URL = (
    "That isn't a Grafana folder URL. Copy it from the folder's page; it contains /dashboards/f/."
)
NAME_TAKEN = "A team with this name already exists."
# Texts that neither the spec nor the mock give (VERSION_CHANGED is the controller's).
VERSION_CHANGED = "Someone else changed this team. Reload it to see their changes."
OPERATOR_EMPTY = "An operator can't be empty."
VERSION_REQUIRED = "Send the version you loaded."
TEAM_NOT_FOUND = "Team not found."
NO_FOLDER_ACCESS = "You don't have access to that folder in Grafana."
DEPARTMENT_ADMIN_ONLY = "Only admins can change the department and the group."


def too_long(limit: int) -> str:
    return f"Use at most {limit} characters."


# The column widths of migration 023, in UTF-16 units as SQL Server counts them.
NAME_MAX, OPERATOR_MAX, APPLICATION_MAX = 200, 256, 200
DEPARTMENT_MAX = 128  # migration 029: `department` and `team_group`

_NOT_ID = re.compile(r"[^a-z0-9]+")
# The window's own: a collation that ignores case, whatever the database default is.
_ALPHABETICAL = "COLLATE Latin1_General_100_CI_AS"


class TeamRecord(Team):
    """A team as stored. Folder titles are the UIDs: the store knows no Grafana folder."""

    folder_uids: list[str]

    def summary(self) -> TeamSummary:
        return TeamSummary(team_id=self.team_id, name=self.name, level=self.level, links=self.links)

    def titled(self, titles: Mapping[str, str]) -> Team:
        """The team as the API answers it; a folder Grafana doesn't list keeps its UID."""
        return Team(
            team_id=self.team_id,
            name=self.name,
            v1_operators=self.v1_operators,
            v2_operators=self.v2_operators,
            folders=[
                FolderRef(uid=f.uid, title=titles.get(f.uid, f.uid), url=f.url)
                for f in self.folders
            ],
            version=self.version,
            level=self.level,
            links=self.links,
            department=self.department,
            group=self.group,
        )


@dataclass(frozen=True)
class CleanTeam:
    """A `TeamIn` that passed the window's rules."""

    name: str  # trimmed
    v1_operators: list[str]  # exactly as sent
    v2_operators: list[str]
    folders: list[tuple[str, str]]  # (uid, canonical URL), each folder once
    department: str | None  # trimmed; blank is None
    group: str | None

    @property
    def folder_uids(self) -> list[str]:
        return [uid for uid, _ in self.folders]

    @property
    def key(self) -> str:
        """What two names are compared by (TM-3)."""
        return self.name.lower()


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _tidy(text: str | None) -> str | None:
    """A department or group as it is stored: trimmed, and blank is not set."""
    return (text or "").strip() or None


def changes_department_or_group(body: TeamIn, current: Team | None) -> bool:
    """Whether a save sends another department or group than the team has (`current`, None for a
    new team): only an org Admin may. A key left out, or the stored value, changes nothing."""
    return any(
        field in body.model_fields_set
        and _tidy(getattr(body, field)) != (getattr(current, field) if current else None)
        for field in ("department", "group")
    )


def validate_team(body: TeamIn, grafana_url: str, *, saving: bool = False) -> CleanTeam:
    """The window's rules in one 422 with `fields`; folder URLs must be of `grafana_url`.
    `saving` is an edit, which needs `version`."""
    fields: dict[str, str] = {}
    name = body.name.strip()
    if not name:
        fields["name"] = NAME_REQUIRED
    elif _units(name) > NAME_MAX or _units(name.lower()) > NAME_MAX:
        fields["name"] = too_long(NAME_MAX)

    folders: dict[str, str] = {}
    for url in body.folders:
        uid = parse_folder_url(url, grafana_url)
        if uid is None:
            fields["folders"] = NOT_A_FOLDER_URL
        else:
            # What the person typed is never stored or answered, only this; another URL of a
            # folder already listed adds nothing.
            folders.setdefault(uid, folder_url(grafana_url, uid))

    for field, operators in (
        ("v1_operators", body.v1_operators),
        ("v2_operators", body.v2_operators),
    ):
        # The table refuses an empty operator, and a blank one is no operator either.
        if any(not operator.strip() for operator in operators):
            fields[field] = OPERATOR_EMPTY
        elif any(_units(operator) > OPERATOR_MAX for operator in operators):
            fields[field] = too_long(OPERATOR_MAX)

    # The name of an application and its key (trimmed, lower-cased) are columns of that width.
    for link in body.links or []:
        for application in (a.strip() for a in link.applications):
            if (
                _units(application) > APPLICATION_MAX
                or _units(application.lower()) > APPLICATION_MAX
            ):
                fields["links"] = too_long(APPLICATION_MAX)

    department, group = _tidy(body.department), _tidy(body.group)
    for field, text in (("department", department), ("group", group)):
        if text is not None and _units(text) > DEPARTMENT_MAX:
            fields[field] = too_long(DEPARTMENT_MAX)

    if saving and body.version is None:
        fields["version"] = VERSION_REQUIRED
    if fields:
        raise ApiError(422, "invalid_request", INVALID, fields)
    return CleanTeam(
        name,
        list(body.v1_operators),
        list(body.v2_operators),
        list(folders.items()),
        department,
        group,
    )


def new_team_id(name: str, taken: Collection[str]) -> str:
    """The id of a new team: the name in lower case, other runs of characters as `-` (TM-4).

    It never changes after that, whatever the team is renamed to."""
    base = _NOT_ID.sub("-", name.lower()).strip("-")[:100].strip("-") or "team"
    team_id, n = base, 1
    while team_id in taken:
        n += 1
        team_id = f"{base}-{n}"
    return team_id


def _snapshot(team: Team) -> str:
    """What `team_changes` keeps of a team: what the window edits, its level, its links, its
    department and its group."""
    return json.dumps(
        {
            "name": team.name,
            "v1_operators": team.v1_operators,
            "v2_operators": team.v2_operators,
            "folders": [folder.url for folder in team.folders],
            "level": team.level,
            "links": [
                {"team_id": link.team_id, "applications": link.applications} for link in team.links
            ],
            "department": team.department,
            "group": team.group,
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _in(values: Collection[str]) -> tuple[str, dict[str, str]]:
    """`(:v0, :v1, ...)` and its binds, for an `IN` over the few ids a link or a save names."""
    binds = {f"v{n}": value for n, value in enumerate(values)}
    return f"({', '.join(f':{name}' for name in binds)})", binds


def _links(db: Database, only: Collection[str] | None = None) -> dict[str, list[TeamLink]]:
    """The links of every team, or of those in `only`, by team id: an LVL3 team's LVL2 teams, an
    LVL2 team's LVL3 teams, each by name ignoring case. Two queries, however many links there
    are."""
    where, params = "", None
    if only is not None:
        if not only:
            return {}
        marks, params = _in(only)
        where = f"WHERE l3_team_id IN {marks} OR l2_team_id IN {marks}"
    pairs = db.query(
        f"""SELECT l3_team_id, l2_team_id, a.display_name AS l3_name, b.display_name AS l2_name
            FROM team_links
            JOIN teams a ON a.team_id = l3_team_id
            JOIN teams b ON b.team_id = l2_team_id {where}""",
        params,
    )
    served: defaultdict[tuple[str, str], list[str]] = defaultdict(list)
    for row in db.query(
        f"SELECT l3_team_id, l2_team_id, application FROM team_link_applications {where} "
        "ORDER BY position",
        params,
    ):
        served[row["l3_team_id"], row["l2_team_id"]].append(row["application"])
    by_team: defaultdict[str, list[TeamLink]] = defaultdict(list)
    for pair in pairs:
        l3, l2 = pair["l3_team_id"], pair["l2_team_id"]
        applications = served[l3, l2]
        by_team[l3].append(
            TeamLink(team_id=l2, name=pair["l2_name"], level="L2", applications=applications)
        )
        by_team[l2].append(
            TeamLink(team_id=l3, name=pair["l3_name"], level="L3", applications=applications)
        )
    for links in by_team.values():
        links.sort(key=lambda link: (link.name.casefold(), link.team_id))
    return by_team


def _read_many(
    db: Database, team_ids: Sequence[str], grafana_url: str, *, lock: bool = False
) -> dict[str, TeamRecord]:
    """The teams of `team_ids` that exist, by id: one query for each table (and two for the
    links), however many teams there are. `lock` holds each team's row until the transaction ends."""
    if not team_ids:
        return {}
    marks, binds = _in(team_ids)
    teams = db.query(
        "SELECT team_id, display_name, version, team_level, department, team_group FROM teams "
        f"{'WITH (UPDLOCK) ' if lock else ''}WHERE team_id IN {marks}",
        binds,
    )
    operators = db.query(
        f"SELECT team_id, [schema], operator FROM team_operators WHERE team_id IN {marks} "
        "ORDER BY [schema], position",
        binds,
    )
    folders = db.query(
        f"SELECT team_id, folder_uid FROM team_folders WHERE team_id IN {marks} ORDER BY position",
        binds,
    )
    links = _links(db, team_ids)
    operators_of: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for operator in operators:
        operators_of[operator["team_id"]].append(operator)
    folders_of: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for folder in folders:
        folders_of[folder["team_id"]].append(folder)
    return {
        row["team_id"]: TeamRecord(
            team_id=row["team_id"],
            name=row["display_name"],
            v1_operators=[
                o["operator"] for o in operators_of[row["team_id"]] if o["schema"] == "v1"
            ],
            v2_operators=[
                o["operator"] for o in operators_of[row["team_id"]] if o["schema"] == "v2"
            ],
            folders=[
                # Built from the UID, not read from `url`: no stored text is ever answered.
                FolderRef(
                    uid=f["folder_uid"],
                    title=f["folder_uid"],
                    url=folder_url(grafana_url, f["folder_uid"]),
                )
                for f in folders_of[row["team_id"]]
            ],
            version=row["version"],
            level=row["team_level"],
            links=links.get(row["team_id"], []),
            department=row["department"],
            group=row["team_group"],
            folder_uids=[f["folder_uid"] for f in folders_of[row["team_id"]]],
        )
        for row in teams
    }


def _read(db: Database, team_id: str, grafana_url: str, *, lock: bool = False) -> TeamRecord | None:
    return _read_many(db, [team_id], grafana_url, lock=lock).get(team_id)


def _written(record: TeamRecord | None) -> TeamRecord:
    """The team just written, read back in the same transaction; without it, all is undone."""
    if record is None:
        raise RuntimeError("A team written in this transaction was not found")
    return record


def _refuse_taken_name(db: Database, team: CleanTeam, own_id: str | None) -> None:
    # The range lock is held to the end of the transaction, so a second save of the same name
    # waits here and then finds it.
    row = db.query_one(
        """SELECT team_id FROM teams WITH (UPDLOCK, HOLDLOCK)
           WHERE name_key = :key AND (:own IS NULL OR team_id <> :own)""",
        {"key": team.key, "own": own_id},
    )
    if row is not None:
        raise ApiError(409, "name_taken", NAME_TAKEN)


def _write_children(db: Database, team_id: str, team: CleanTeam) -> None:
    """The operators and folders, in the order given."""
    db.execute_many(
        "INSERT INTO team_operators (team_id, [schema], position, operator) "
        "VALUES (:team_id, :schema, :position, :operator)",
        [
            {"team_id": team_id, "schema": schema, "position": position, "operator": operator}
            for schema, operators in (("v1", team.v1_operators), ("v2", team.v2_operators))
            for position, operator in enumerate(operators)
        ],
    )
    db.execute_many(
        "INSERT INTO team_folders (team_id, position, folder_uid, url) "
        "VALUES (:team_id, :position, :folder_uid, :url)",
        [
            {"team_id": team_id, "position": position, "folder_uid": uid, "url": url}
            for position, (uid, url) in enumerate(team.folders)
        ],
    )


def _levels(db: Database, links: Sequence[TeamLinkIn]) -> dict[str, Level | None]:
    """The level of each team the links name, held to the end of the transaction: none of them
    stops being L2 before the links are written."""
    if not links:
        return {}
    marks, binds = _in([link.team_id for link in links])
    rows = db.query(
        f"SELECT team_id, team_level FROM teams WITH (HOLDLOCK) WHERE team_id IN {marks}", binds
    )
    return {row["team_id"]: row["team_level"] for row in rows}


def _set_links(
    db: Database,
    team_id: str,
    was: Level | None,
    level: Level | None,
    links: Sequence[TeamLinkIn] | None,
) -> None:
    """The team's own links after a save: `links` (None keeps them) replace them, and a team that
    stops being L3 loses them. `was` is its level before, `level` the one being written. Nothing
    is written when `links` are refused. (The links *to* a team that stops being L2 are
    `_release_l3_teams`'s.)"""
    wanted = [] if links is None else clean_links(level, links, _levels(db, links), team_id)
    # The applications of a deleted link go with it (ON DELETE CASCADE).
    if links is not None or (was == "L3" and level != "L3"):
        db.execute("DELETE FROM team_links WHERE l3_team_id = :id", {"id": team_id})
    db.execute_many(
        "INSERT INTO team_links (l3_team_id, l2_team_id) VALUES (:l3, :l2)",
        [{"l3": team_id, "l2": link.team_id} for link in wanted],
    )
    db.execute_many(
        "INSERT INTO team_link_applications (l3_team_id, l2_team_id, position, application, "
        "name_key) VALUES (:l3, :l2, :position, :application, :key)",
        [
            {
                "l3": team_id,
                "l2": link.team_id,
                "position": position,
                "application": name,
                "key": name.lower(),
            }
            for link in wanted
            for position, name in enumerate(link.applications)
        ],
    )


_RECORD_CHANGE = """INSERT INTO team_changes (team_id, changed_by, changed_at, [before], after)
                    VALUES (:team_id, :actor, :now, :before, :after)"""


def _record_change(
    db: Database, team_id: str, actor: str, now: datetime, before: str | None, after: str
) -> None:
    db.execute(
        _RECORD_CHANGE,
        {"team_id": team_id, "actor": actor, "now": now, "before": before, "after": after},
    )


def _release_l3_teams(
    db: Database, l2_team_id: str, actor: str, now: datetime, grafana_url: str
) -> None:
    """The team stops being L2: every LVL3 team it served loses its link to it, as an edit of
    that team: one version on, saved by `actor`, with its own `team_changes` row. Set-based: one
    read of those teams before, one UPDATE, one DELETE, one read after, one INSERT.

    Called before the UPDATE of the LVL2 team's own row. A save of an LVL3 team holds that team's
    row and then reads the LVL2 team's; taking the LVL3 rows first, with the LVL2 row not yet
    exclusive, keeps the two from waiting on each other. Called once more after that UPDATE, for
    a link such a save wrote after the first read: usually a single read that finds nothing.
    """
    served = db.query(
        "SELECT l3_team_id FROM team_links WHERE l2_team_id = :id", {"id": l2_team_id}
    )
    l3_ids = [row["l3_team_id"] for row in served]
    if not l3_ids:
        return
    before = _read_many(db, l3_ids, grafana_url, lock=True)
    marks, binds = _in(l3_ids)
    db.execute(
        "UPDATE teams SET version = version + 1, updated_at = :now, updated_by = :actor "
        f"WHERE team_id IN {marks}",
        {**binds, "now": now, "actor": actor},
    )
    # The applications of the links go with them (ON DELETE CASCADE).
    db.execute("DELETE FROM team_links WHERE l2_team_id = :id", {"id": l2_team_id})
    after = _read_many(db, l3_ids, grafana_url)
    db.execute_many(
        _RECORD_CHANGE,
        [
            {
                "team_id": team_id,
                "actor": actor,
                "now": now,
                "before": _snapshot(before[team_id]),
                "after": _snapshot(after[team_id]),
            }
            for team_id in l3_ids
        ],
    )


class TeamStore:
    """Teams in SQL, synchronous: a route calls it through the thread pool."""

    def __init__(
        self, pool: WebDatabasePool, grafana_url: str, clock: Callable[[], float] = time.time
    ) -> None:
        self._pool = pool
        self._grafana_url = grafana_url
        self._clock = clock

    @contextmanager
    def _db(self) -> Iterator[Database]:
        try:
            with self._pool.connect() as db:
                yield db
        except ApiError:
            raise
        except Exception as exc:
            # The class only: SQL Server's own text can quote a team name or an operator.
            log.warn("teams.sql", "A team query failed ({kind})", kind=type(exc).__name__)
            raise DatabaseUnavailableError from None

    def get(self, team_id: str) -> TeamRecord | None:
        with self._db() as db:
            return _read(db, team_id, self._grafana_url)

    def create(self, body: TeamIn, actor: str) -> TeamRecord:
        team = validate_team(body, self._grafana_url)
        now = utc_naive(self._clock())
        with self._db() as db, db.transaction():
            # Read under a range lock, so two creates of the same name never take the same id.
            taken = {
                row["team_id"]
                for row in db.query("SELECT team_id FROM teams WITH (UPDLOCK, HOLDLOCK)")
            }
            _refuse_taken_name(db, team, None)
            team_id = new_team_id(team.name, taken)
            db.execute(
                """INSERT INTO teams (team_id, display_name, name_key, weekly_enabled,
                                      v1_rule_effort_days, panels, version, created_at,
                                      updated_at, updated_by, team_level, department,
                                      team_group)
                   VALUES (:team_id, :name, :key, 1, NULL, N'[]', 1, :now, :now, :actor, :level,
                           :department, :team_group)""",
                {
                    "team_id": team_id,
                    "name": team.name,
                    "key": team.key,
                    "now": now,
                    "actor": actor,
                    "level": body.level,
                    "department": team.department,
                    "team_group": team.group,
                },
            )
            _write_children(db, team_id, team)
            _set_links(db, team_id, None, body.level, body.links)
            record = _written(_read(db, team_id, self._grafana_url))
            _record_change(db, team_id, actor, now, None, _snapshot(record))
            return record

    def update(self, team_id: str, body: TeamIn, actor: str) -> TeamRecord:
        team = validate_team(body, self._grafana_url, saving=True)
        now = utc_naive(self._clock())
        with self._db() as db, db.transaction():
            before = _read(db, team_id, self._grafana_url, lock=True)
            if before is None:
                raise ApiError(404, "not_found", TEAM_NOT_FOUND)
            # Before the name: a stale form has to reload first, whatever else is wrong with it.
            if before.version != body.version:
                raise ApiError(409, "version_changed", VERSION_CHANGED)
            _refuse_taken_name(db, team, team_id)
            # A key left out keeps what is stored; `level: null` clears it.
            level = body.level if "level" in body.model_fields_set else before.level
            # The same for the department and the group.
            sent = body.model_fields_set
            department = team.department if "department" in sent else before.department
            group = team.group if "group" in sent else before.group
            if before.level == "L2" and level != "L2":
                _release_l3_teams(db, team_id, actor, now, self._grafana_url)
            moved = db.query(
                """UPDATE teams SET display_name = :name, name_key = :key, version = version + 1,
                                    updated_at = :now, updated_by = :actor, team_level = :level,
                                    department = :department, team_group = :team_group
                   OUTPUT inserted.version
                   WHERE team_id = :team_id AND version = :version""",
                {
                    "team_id": team_id,
                    "name": team.name,
                    "key": team.key,
                    "now": now,
                    "actor": actor,
                    "level": level,
                    "department": department,
                    "team_group": group,
                    "version": body.version,
                },
            )
            if not moved:  # not reached while the row is locked; never a silent write
                raise ApiError(409, "version_changed", VERSION_CHANGED)
            if before.level == "L2" and level != "L2":
                # Again under this row's X: an LVL3 save that read it as L2 has committed its link
                # by now, and a later one waits on this row before writing any.
                _release_l3_teams(db, team_id, actor, now, self._grafana_url)
            db.execute("DELETE FROM team_operators WHERE team_id = :id", {"id": team_id})
            db.execute("DELETE FROM team_folders WHERE team_id = :id", {"id": team_id})
            _write_children(db, team_id, team)
            _set_links(db, team_id, before.level, level, body.links)
            record = _written(_read(db, team_id, self._grafana_url))
            _record_change(db, team_id, actor, now, _snapshot(before), _snapshot(record))
            return record

    def _linked(self, team_id: str, level: Level) -> list[LinkedTeam]:
        with self._db() as db:
            wanted = [
                link for link in _links(db, [team_id]).get(team_id, []) if link.level == level
            ]
            teams = _read_many(db, [link.team_id for link in wanted], self._grafana_url)
        return [
            LinkedTeam(teams[link.team_id], tuple(link.applications))
            for link in wanted
            if link.team_id in teams
        ]

    def linked_l2(self, team_id: str) -> list[LinkedTeam]:
        """The LVL2 teams that serve an LVL3 team, by name, with their applications."""
        return self._linked(team_id, "L2")

    def linked_l3(self, team_id: str) -> list[LinkedTeam]:
        """The LVL3 teams an LVL2 team serves, by name, with their applications."""
        return self._linked(team_id, "L3")

    def v2_users(self) -> dict[str, list[str]]:
        """Each policy a team uses as a v2 operator, with the teams' names in order."""
        with self._db() as db:
            rows = db.query(
                """SELECT o.operator, t.display_name
                   FROM team_operators o JOIN teams t ON t.team_id = o.team_id
                   WHERE o.[schema] = N'v2'"""
            )
        users: defaultdict[str, set[str]] = defaultdict(set)
        for row in rows:
            users[row["operator"]].add(row["display_name"])
        return {
            policy: sorted(names, key=lambda name: (name.casefold(), name))
            for policy, names in users.items()
        }

    # Last in the class: after this method, `list[...]` would read as the method to mypy.
    def list(self) -> list[TeamSummary]:
        """Every team by name, ignoring case (TM-1)."""
        with self._db() as db:
            rows = db.query(
                f"SELECT team_id, display_name, team_level FROM teams "
                f"ORDER BY display_name {_ALPHABETICAL}, team_id"
            )
            links = _links(db)
        return [
            TeamSummary(
                team_id=row["team_id"],
                name=row["display_name"],
                level=row["team_level"],
                links=links.get(row["team_id"], []),
            )
            for row in rows
        ]
