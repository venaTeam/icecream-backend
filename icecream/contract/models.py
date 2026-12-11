"""The request and response models the frontend's typed client is generated from."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from pydantic_core import PydanticCustomError

# An instant on the wire says it is UTC ("...Z"): a browser reads a time with no offset as its own
# local time. SQL Server's DATETIME2 columns come back naive, and they hold UTC. Not a `type`
# alias: that would put an "Instant" schema in the OpenAPI file in place of date-time.
Instant = Annotated[
    datetime,
    AfterValidator(lambda t: t.astimezone(UTC) if t.tzinfo else t.replace(tzinfo=UTC)),
]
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
    "cant_fire",
    "heartbeat",
    "generic_message",
    "critical_no_runbook",
    "stuck",
    "flapping",
    "hidden_in_panel",
]
type Category = Literal["meets_standard", "better_message", "should_delete", "not_checked"]
type Todo = Literal[
    "delete_rule",
    "fix_noise",
    "fix_message",
    "add_runbook",
    "fix_message_add_runbook",
    "migrate",
    "verified",
]
# The week's review phase (admin's `phase_derived`).
type Phase = Literal["no_data", "phase_0", "phase_1", "phase_2", "done"]
# A team's level: LVL2 teams serve LVL3 teams. A team with no level takes part in neither.
type Level = Literal["L2", "L3"]
# Where a migration request stands: only `requested` is open.
type RequestState = Literal["requested", "approved", "declined", "withdrawn"]
# Where a value of a request's draft came from; `owner` is the reviewer's change.
type DraftSource = Literal["v1", "assistant", "ops", "owner"]


def _utf16_at_most(limit: int) -> AfterValidator:
    """SQL Server counts NVARCHAR in UTF-16 units, so a character outside the BMP counts twice:
    the same refusal as `max_length`, by its count."""

    def check(text: str) -> str:
        if len(text.encode("utf-16-le", "surrogatepass")) // 2 > limit:
            raise PydanticCustomError(
                "string_too_long",
                "String should have at most {max_length} characters",
                {"max_length": limit},
            )
        return text

    return AfterValidator(check)


# A request's texts, as wide as their columns (admin's migration 028).
RequestNote = Annotated[str, Field(max_length=2000), _utf16_at_most(2000)]
Reason = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=2000),
    _utf16_at_most(2000),
]


class ErrorBody(BaseModel):
    """The one error body of every route. `fields` names the invalid fields of a 400 or 422.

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
    is_admin: bool = Field(description="Whether the caller is an org Admin in Grafana.")


class Status(BaseModel):
    status: str


class FolderRef(BaseModel):
    uid: str
    title: str
    url: str


class TeamLink(BaseModel):
    """The other end of a link: for an LVL3 team its LVL2 team, for an LVL2 team its LVL3 team."""

    team_id: str
    name: str
    level: Level = Field(description="The level of the linked team.")
    applications: list[str] = Field(
        description="What the LVL2 team serves of the LVL3 team, as typed; none means every "
        "application."
    )


class TeamLinkIn(BaseModel):
    team_id: str
    applications: list[str] = []


class TeamProgress(BaseModel):
    """A team's place in the migration, from its newest published week in SQL alone: the rules
    counted are the ones that fired that week (a quiet rule is only in Grafana, never read here)."""

    phase: Phase
    v1_left: int = Field(description="v1 rules that fired in the week, not migrated or deleted.")
    on_v2: int = Field(description="v2 rules that fired in the week.")
    next_state: State | None = Field(
        description="The state of the phase's next step (the rules page's order), or none."
    )
    next_count: int = Field(description="The rules in `next_state`; 0 with none.")


class TeamSummary(BaseModel):
    team_id: str
    name: str
    level: Level | None
    links: list[TeamLink]
    progress: TeamProgress | None = Field(
        default=None, description="None: the team has no published week."
    )


class Team(BaseModel):
    team_id: str
    name: str
    v1_operators: list[str]
    v2_operators: list[str]
    folders: list[FolderRef]
    version: int
    level: Level | None
    links: list[TeamLink] = Field(
        description="An LVL3 team's LVL2 teams, or an LVL2 team's LVL3 teams (read-only)."
    )
    department: str | None = None
    group: str | None = Field(default=None, description="The team's group in its department.")


class TeamIn(BaseModel):
    name: str
    v1_operators: list[str]
    v2_operators: list[str]
    folders: list[str] = Field(description="Folder URLs.")
    version: int | None = None
    level: Level | None = Field(
        default=None,
        description="Admins only. Leave the key out to keep the stored level; null clears it, "
        "and with it the team's links.",
    )
    links: list[TeamLinkIn] | None = Field(
        default=None,
        description="Admins only, on an LVL3 team: its LVL2 teams. Null (or no key) keeps the "
        "stored links.",
    )
    department: str | None = Field(
        default=None,
        description="Admins only, free text of at most 128 characters, stored trimmed. Leave the "
        "key out to keep the stored department; null (or blank) clears it.",
    )
    group: str | None = Field(
        default=None,
        description="Admins only: the team's group in its department. As `department`.",
    )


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
    migrated_at: Instant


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
    application: str | None = Field(
        default=None,
        description="For a rule outside the team's folders, its newest alert's application that "
        "week; None for a rule the folders hold.",
    )
    component: str | None = Field(
        default=None,
        description="For a rule outside the team's folders, its newest alert's component that "
        "week; None for a rule the folders hold.",
    )
    owner: TeamSummary | None = Field(
        default=None,
        description="On an LVL2 team's Rules page, for a rule in a folder of the team that a "
        "linked LVL3 team also lists: that LVL3 team (the first by name), which owns the rule. "
        "None elsewhere.",
    )


class FolderSection(BaseModel):
    folder: FolderRef | None = Field(description="None is the section Not in your folders.")
    v1_left: int
    migrated: int
    v2: int
    rules: list[RuleRow]


class RulesPage(BaseModel):
    as_of: Instant
    stale: bool
    counts: dict[State, int]
    sections: list[FolderSection]
    rule_count: int = Field(description="The Rules tab number; copies are not counted.")
    deleted: int | None = Field(
        description="Rules Icecream deleted in the team's folders, migrated originals left out; "
        "None when it could not be read.",
    )


class RequestRef(BaseModel):
    id: int
    state: RequestState
    from_team: TeamSummary
    requested_at: Instant


class LinkedRuleRow(BaseModel):
    # `schema` would shadow a BaseModel attribute; it is the name on the wire.
    model_config = ConfigDict(populate_by_name=True)

    uid: str
    title: str
    application: str | None
    operator: str | None = Field(
        description="A V1 rule's `operator` label, a V2 rule's `Appchi - ` label."
    )
    schema_: SchemaVersion = Field(alias="schema")
    migrated: MigrationRef | None = Field(
        description="Set when the rule has a live V2 copy: nothing to request."
    )
    request: RequestRef | None = Field(description="The rule's open request, if it has one.")
    url: str


class LinkedRules(BaseModel):
    team: TeamSummary = Field(description="The LVL3 team that owns the rules.")
    applications: list[str] = Field(
        description="The applications the link names, as typed; none means every application."
    )
    rules: list[LinkedRuleRow] = Field(
        description="The rules of the LVL3 team's folders the caller may View and the link "
        "covers: V1 not migrated first, then by title."
    )
    as_of: Instant
    stale: bool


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


class RuleSettings(BaseModel):
    # `for` is a Python keyword; it is the name on the wire, as in Grafana.
    model_config = ConfigDict(populate_by_name=True)

    for_: str | None = Field(default=None, alias="for")
    no_data_state: Literal["NoData", "Alerting", "OK", "KeepLast"] | None = None
    exec_err_state: Literal["Error", "Alerting", "OK", "KeepLast"] | None = None


class Fix(BaseModel):
    problem: Problem
    settings: RuleSettings
    share: int | None = None
    updated: str = Field(
        description="The rule's `updated` the fix was read from: send it as Edit's `updated`, so a "
        "rule changed since is refused (409 `changed`)."
    )


class RulePage(BaseModel):
    rule: RuleRow
    labels: list[NameValue]
    alerts: list[RuleAlert]
    what_to_fix: list[Problem]
    migration: MigrationInfo
    as_of: Instant
    stale: bool
    fixes: list[Fix] = []


class FolderRules(BaseModel):
    folder: FolderRef
    v1: list[RuleRow] = Field(
        description="Not migrated first (Ready to migrate, Review, Fix the noise, Delete), then the migrated."
    )
    v2: list[RuleRow] = Field(description="By state, then title.")
    as_of: Instant
    v1_left: int = Field(description="The v1 rules not migrated.")
    v1_migrated: int


class ResolveIn(BaseModel):
    url: str


class Resolved(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    kind: Literal["rule", "folder"]
    uid: str
    schema_: SchemaVersion | None = Field(alias="schema")
    migrated: MigrationRef | None


class WeekRef(BaseModel):
    key: date
    window_start: Instant
    window_end: Instant
    latest: bool


class Totals(BaseModel):
    alerts: int
    cycles: int | None = Field(description="None when the week has no cycles (WK-3).")
    events: int


class HistoryRow(BaseModel):
    week: WeekRef
    phase: Phase
    v1_alerts: int
    v1_cycles: int | None
    v1_rules_fired: int
    v2_alerts: int
    v2_meeting: int
    rules_migrated: int


class Weeks(BaseModel):
    weeks: list[HistoryRow]
    phase: Phase


class Box(BaseModel):
    key: State
    alerts: int
    rules_now: int | None = Field(description="None for deleted: its rules are gone.")


class Panel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    schema_: SchemaVersion = Field(alias="schema")
    rules: int
    totals: Totals
    meeting: int | None
    boxes: list[Box]


class ProblemRow(BaseModel):
    problem: Problem
    alerts: int
    rules: int


class Loudest(BaseModel):
    alert_id: str = Field(description="Hex.")
    application: str
    component: str
    events: int
    message: str = Field(description="The alert's own message, the text of the Overview's link.")


class Side(BaseModel):
    phase: Phase
    v1_left: int
    migrated_all_time: int
    v1_operators: list[str]
    v2_operators: list[str]
    loudest: Loudest | None
    migrated_this_week: int = 0
    done_by: date | None = None


class Overview(BaseModel):
    week: WeekRef | None = Field(description="None is the empty form: the team has no week.")
    applications: list[str] = Field(description="The week's distinct applications, sorted.")
    alerts: int
    panels: list[Panel]
    problems: list[ProblemRow]
    side: Side
    has_rules: bool


class PlanRow(BaseModel):
    rule: RuleRow
    todo: Todo
    cycles: int | None
    events: int


class LaneColumn(BaseModel):
    lane: State
    total: int
    rules: list[PlanRow]


class Plan(BaseModel):
    week: WeekRef | None = Field(description="None is the empty form: the team has no week.")
    applications: list[str]
    alerts: int
    start: list[PlanRow]
    lanes: list[LaneColumn]
    v2: list[PlanRow]
    v2_alerts: int
    v2_meeting: int
    lane_rules: int = Field(
        description="The rules that fired this week and are in the four v1 lanes today: the sum of "
        "the lanes' totals, whatever the caller may View."
    )
    lane_alerts: int = Field(
        description="The week's v1 alerts of those rules, in all the lanes (a v2 alert of such a "
        "rule is in the Alerts bucket of its category). With the week's alerts with no rule it is "
        "what the Alerts route finds in the four lane buckets, every other filter off."
    )


class AlertRow(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    alert_id: str = Field(description="Hex.")
    message: str
    application: str
    component: str
    node_name: str | None = Field(description="The node the alert came from.")
    schema_: SchemaVersion = Field(alias="schema")
    lane: State | None
    category: Category | None
    problems: list[Problem]
    checked: bool
    cycles: int | None
    events: int
    rule: RuleRef | None
    no_rule: bool
    rule_migrated: bool
    rule_deleted: bool
    letter: str | None
    migratable: bool
    rule_alerts: int | None = Field(
        description="The named rule's alerts in the whole week, every application and filter. "
        "None when the row has no letter: no rule, a Deleted rule, a rule the caller may not "
        "View, or a rule with one alert."
    )


class RuleChoice(RuleRef):
    """A choice of the Rule filter: the title is shown with the schema, `<title> (v1)`."""

    model_config = ConfigDict(populate_by_name=True)

    schema_: SchemaVersion = Field(alias="schema")


class AlertsPage(BaseModel):
    week: WeekRef | None = Field(description="None is the empty form: the team has no week.")
    applications: list[str]
    rows: list[AlertRow]
    page: int
    visible: int
    found: Totals
    rules: list[RuleChoice]
    week_alerts: int = Field(
        description="The week's alerts the caller may see with only the application filter, "
        "whatever the other filters, the search and the page: 0 is a week with none to show."
    )


class LinkedAlerts(BaseModel):
    team: TeamSummary = Field(description="The LVL2 team whose operator the alerts carry.")
    applications: list[str] = Field(
        description="The applications the link names, as stored: shown on the block, no filter."
    )
    week: WeekRef | None = Field(
        description="The LVL2 team's published week with the key of the LVL3 team's page week. "
        "None when the LVL2 team has no such week."
    )
    rows: list[AlertRow] = Field(
        description="25 a page: the week's alerts that the rules in the LVL3 team's folders today "
        "fired, To fix or not, in the Alerts page's order, named as the team's rules."
    )
    page: int
    visible: int = Field(description="The alerts of those rules, on every page.")
    found: Totals = Field(description="The totals of those alerts.")
    hidden: int = Field(
        description="The week's other alerts on the operator: of rules not in the team's folders "
        "today, or of no rule."
    )


class FieldValue(BaseModel):
    name: str
    value: str | None


class AlertRef(BaseModel):
    alert_id: str = Field(description="Hex.")
    message: str


class AlertPage(BaseModel):
    week: WeekRef
    alert: AlertRow
    active_seconds: int | None
    first_seen: Instant
    last_seen: Instant
    node_name: str | None
    severity: str | None
    key: str
    rule: RuleRow | None
    siblings: list[AlertRef]
    fields: list[FieldValue]
    what_to_fix: list[Problem]


class TabCounts(BaseModel):
    to_fix: int
    rules: int
    requests: int = Field(description="The requests waiting for the team's decision.")


class RuleForm(BaseModel):
    rule: RuleRow
    folder: FolderRef
    values: dict[str, str | None] = Field(
        description="Each field of the standard: the rule's value, or None when it has none."
    )
    carried: list[str] = Field(description="The names of the fields that keep the rule's value.")
    updated: str = Field(description="The rule's `updated` in Grafana: sent back with the action.")
    alerts: list[AlertRef] = Field(description="The rule's alerts of the week.")
    policy: str | None = Field(
        description="The operator the server will use: a v2 rule's own, else the one migrate "
        "gives the copy (for an LVL2 team's request, the one the owner's approval gives it). "
        "Read-only."
    )
    owner: TeamSummary | None = Field(
        default=None,
        description="For an LVL2 team and a rule a linked LVL3 team owns (and the link covers): "
        "that team, which decides the request and whose approval sets `policy`. None elsewhere.",
    )
    v1_operator: str | None = Field(
        default=None, description="A V1 rule's `operator` label, trimmed; None without one."
    )


class MigrateIn(BaseModel):
    team: str
    values: dict[str, str]
    folder_url: str | None = Field(
        default=None, description="The copy's folder. None is the original's folder."
    )
    delete_original: bool = False
    updated: str = Field(description="The `updated` of the form the values came from.")


class Migrated(BaseModel):
    # `copy` would shadow a BaseModel method; it is the name on the wire.
    model_config = ConfigDict(populate_by_name=True)

    copy_: RuleRef = Field(alias="copy")
    copy_url: str
    folder: FolderRef
    original_deleted: bool
    warning: str | None = Field(
        description="What went wrong after the copy was made, for example that the original "
        "was not deleted."
    )


type Operator = Literal["gt", "lt", "gte", "lte", "eq", "ne"]


class NewRuleQuery(BaseModel):
    """What a new rule alerts on: the query (A), its last value (B) compared with a threshold (C)."""

    model_config = ConfigDict(populate_by_name=True)

    expr: str = Field(min_length=1, max_length=4000, description="A PromQL query.")
    datasource_uid: str | None = Field(
        default=None, description="None: the team's Prometheus data source."
    )
    operator: Operator
    threshold: float
    for_: str = Field(alias="for", description="The pending period, as Grafana writes it: 5m.")


class CreateIn(BaseModel):
    team: str
    folder_url: str | None = None
    title: str | None = None
    values: dict[str, str]
    query: NewRuleQuery | None = Field(
        default=None, description="None makes a rule that never fires, for a query added later."
    )


class Created(BaseModel):
    rule: RuleRef
    url: str
    folder: FolderRef


class EditIn(BaseModel):
    team: str
    values: dict[str, str]
    updated: str = Field(description="The `updated` of the form the values came from.")
    settings: RuleSettings | None = None


class Saved(BaseModel):
    rule: RuleRow
    state: State
    previous: State
    updated: str | None = Field(
        description="The rule's `updated` in Grafana now: send it with the next save of the open "
        "form. None when Grafana's answer did not say; load the form again."
    )


class Deleted(BaseModel):
    deleted: RuleRef
    folder: FolderRef
    alerts: int = Field(description="The rule's alerts of the latest week; they now say deleted.")
    reopened_original: RuleRef | None = Field(
        description="The original that is migratable again, when a copy was deleted. None for a "
        "rule that is no live copy, and for a copy whose original is already deleted (it reopens "
        "nothing)."
    )


class RuleAlertsItem(BaseModel):
    alert_id: str = Field(description="Hex: the alert page's id.")
    message: str = Field(description="As sent, cut to 300 characters.")
    node_name: str | None
    application: str
    component: str | None
    severity: str | None
    events: int
    cycles: int | None
    active_minutes: int | None
    first_seen: Instant
    last_seen: Instant
    problems: list[Problem]
    checked_by_weekly_review: bool


class RuleAlerts(BaseModel):
    """The rule's alerts in the team's newest published week (the assistant's `rule_alerts`)."""

    week_end: date | None = Field(description="None: the team has no published week.")
    alerts: int = Field(description="The rule's alerts that week, all of them.")
    events: int = Field(description="Their events, all of them.")
    shown: list[RuleAlertsItem] = Field(description="Most events first, at most 20.")


class ReplayIn(BaseModel):
    team_id: str
    pending: list[str] = Field(
        min_length=1,
        max_length=5,
        description="Pending periods to try, as Grafana writes them: 10m, 1h30m (at most 24h).",
    )


class ReplayCount(BaseModel):
    incidents: int


class ReplayResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    for_: str = Field(alias="for")
    incidents: int
    dropped: int = Field(
        description="Incidents with the current pending period that this one leaves out: they "
        "stopped sooner than it, so they would not alert."
    )
    longest_dropped_minutes: int | None = Field(
        description="How long the longest of those alerted with the current pending period, "
        "whole minutes (Grafana's backtest); None when none."
    )


class Replay(BaseModel):
    """The rule's 7 days before today (UTC) in Grafana's backtest, with its pending period and
    with others: each a backtest of its own."""

    model_config = ConfigDict(populate_by_name=True)

    from_: Instant = Field(alias="from")
    to: Instant
    current_for: str = Field(description="The rule's own pending period.")
    current: ReplayCount
    results: list[ReplayResult] = Field(description="One for each pending period asked, in order.")


class PreviewIn(BaseModel):
    team_id: str
    expr: str = Field(min_length=1, max_length=4000, description="A PromQL query.")
    datasource_uid: str | None = Field(
        default=None, description="None: the team's Prometheus data source."
    )


class QueryPreview(BaseModel):
    series: int = Field(description="The series the query returns now.")
    label_keys: list[str] = Field(description="Every label key of those series, sorted.")
    sample: list[dict[str, str]] = Field(description="The labels of the first 5 series.")


class RequestIn(BaseModel):
    rule_uid: str = Field(max_length=64)
    values: dict[str, str]
    sources: dict[str, Literal["v1", "assistant", "ops"]] = Field(
        description="Each value's source; a value with none is `ops`, a source with no value is "
        "dropped."
    )
    note: RequestNote | None = None


class DraftOut(BaseModel):
    values: dict[str, str]
    sources: dict[str, DraftSource]


class RequestRow(BaseModel):
    id: int
    rule: RuleRef = Field(
        description="The V1 rule as it was sent. Its title is its uid for a caller who may not "
        "View its folder."
    )
    from_team: TeamSummary = Field(description="The LVL2 team that sent it.")
    to_team: TeamSummary = Field(description="The LVL3 team that owns the rule and decides.")
    state: RequestState
    note: str | None
    requested_at: Instant
    decided_at: Instant | None
    reason: str | None = Field(description="Why it was declined, or withdrawn by the system.")
    copy_uid: str | None = Field(description="The V2 rule an approval made.")
    hidden: bool = Field(
        description="The caller may not View the rule's folder: its title is its uid, and the note "
        "and reason are withheld (None)."
    )


class RequestsPage(BaseModel):
    side: Literal["sent", "received"] | None = Field(
        description="`sent` for an LVL2 team, `received` for an LVL3 team; None (and no requests) "
        "for a team with no level. A level change never hides a waiting request: `received` "
        "for any team a request waits for (`waiting` > 0), else `sent` for a team that sent "
        "one still waiting."
    )
    waiting: int = Field(description="The requests waiting for the team's decision.")
    requests: list[RequestRow] = Field(description="Waiting first, then newest first, at most 500.")


class RequestPage(BaseModel):
    request: RequestRow
    asked: DraftOut = Field(description="The draft as it was sent; never changed.")
    final: DraftOut | None = Field(
        description="What the owner approved; None until then, and None for a request the system "
        "marked approved when it found the copy that request's approval made."
    )
    form: RuleForm | None = Field(
        description="The rule's form, read fresh, with the owner's operator; None once the rule "
        "is gone."
    )
    may_decide: bool = Field(
        description="Whether the request waits and the caller may Edit the rule's folder."
    )


class ApproveIn(BaseModel):
    values: dict[str, str]
    updated: str = Field(description="The `updated` of the form the values came from.")


class DeclineIn(BaseModel):
    reason: Reason
