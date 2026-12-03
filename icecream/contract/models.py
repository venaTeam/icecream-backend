"""The request and response models the frontend's typed client is generated from."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

type SchemaVersion = Literal["v1", "v2"]
type State = Literal[
    "delete_first",
    "fix_noise_first",
    "review_first",
    "ready_to_migrate",
    "migrated",
    "v2_delete",
    "v2_better_message",
    "v2_not_checked",
    "v2",
    "deleted",
]
type Problem = Literal[
    "heartbeat",
    "generic_message",
    "critical_no_runbook",
    "stuck",
    "flapping",
    "hidden_in_panel",
]
type Category = Literal["meets_standard", "better_message", "should_delete", "not_checked"]


class ErrorBody(BaseModel):
    """The one error body of every route. `fields` names the invalid fields of a 422.

    Codes: `bad_request` (400: a body or value the route refuses), `unauthorized` (401),
    `forbidden` (403: another origin, or no permission), `not_found` (404),
    `method_not_allowed` (405), `already_migrated` (409), `too_large` (413),
    `invalid_request` (422, with `fields`), `internal` (500), `session_error` (500),
    `not_implemented` (501: the route is not built yet), `grafana_error` (Grafana refused or
    failed: 400, 403 or 502), `grafana_admin_error` (502: Grafana refused the service account),
    `compliance_error` (the compliance service refused or failed: its 4xx, or 502),
    `request_failed` (502: an action failed for another reason), `schema_missing` (503: the
    database is not ready), `database_unavailable` (503: the database can't be reached),
    `grafana_unavailable` (502: Grafana can't be reached and no earlier list is kept),
    `http_error` (any other status). A route adds its own codes.
    """

    error: str
    message: str
    fields: dict[str, str] | None = None


class LoginIn(BaseModel):
    username: str
    password: str


class Me(BaseModel):
    login: str


class Status(BaseModel):
    status: str


class FolderRef(BaseModel):
    uid: str
    title: str
    url: str


class TeamSummary(BaseModel):
    team_id: str
    name: str


class Team(BaseModel):
    team_id: str
    name: str
    v1_operators: list[str]
    v2_operators: list[str]
    folders: list[FolderRef]
    version: int


class TeamIn(BaseModel):
    name: str
    v1_operators: list[str]
    v2_operators: list[str]
    folders: list[str] = Field(description="Folder URLs.")
    version: int | None = None


class Policy(BaseModel):
    name: str
    used_by: list[str]


class StandardField(BaseModel):
    name: str
    kind: Literal["label", "annotation"]
    required: bool
    allowed: list[str] | None
    max_length: int | None
    min_length: int | None
    default: str | None
    exact: str | None
    starts_with: str | None
    description: str


class MigrationRef(BaseModel):
    copy_uid: str
    copy_title: str
    migrated_at: datetime


class RuleRef(BaseModel):
    uid: str
    title: str


class RuleRow(BaseModel):
    # `schema` would shadow a BaseModel attribute; it is the name on the wire.
    model_config = ConfigDict(populate_by_name=True)

    uid: str
    title: str
    schema_: SchemaVersion = Field(alias="schema")
    state: State
    problems: list[Problem]
    alerts: int
    url: str
    migrated: MigrationRef | None
    folder: FolderRef | None = Field(
        description="None for a rule that is gone and whose folder the registry doesn't know."
    )
    copy_of: RuleRef | None
    new: bool
    elsewhere: dict[State, int]
    checked: bool = Field(
        description="False when the model did not check an alert of the rule that week "
        "(the mark Not checked by the model)."
    )


class FolderSection(BaseModel):
    folder: FolderRef | None = Field(description="None is the section Not in your folders.")
    v1_left: int
    migrated: int
    v2: int
    rules: list[RuleRow]


class RulesPage(BaseModel):
    as_of: datetime
    stale: bool
    counts: dict[State, int]
    omitted_folders: int
    sections: list[FolderSection]
    rule_count: int = Field(description="The Rules tab number; copies are not counted.")


class RuleAlert(BaseModel):
    alert_id: str = Field(description="Hex.")
    message: str
    application: str
    component: str
    lane: State | None
    category: Category | None
    cycles: int | None
    events: int


class NameValue(BaseModel):
    name: str
    value: str


class MigrationInfo(BaseModel):
    migrated: MigrationRef | None
    original: RuleRef | None
    new: bool


class RulePage(BaseModel):
    rule: RuleRow
    labels: list[NameValue]
    alerts: list[RuleAlert]
    what_to_fix: list[Problem]
    migration: MigrationInfo
    as_of: datetime
    stale: bool


class FolderRules(BaseModel):
    folder: FolderRef
    v1: list[RuleRow]
    v2: list[RuleRow]
    as_of: datetime


class ResolveIn(BaseModel):
    url: str


class Resolved(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    kind: Literal["rule", "folder"]
    uid: str
    schema_: SchemaVersion | None = Field(alias="schema")
    migrated: MigrationRef | None
