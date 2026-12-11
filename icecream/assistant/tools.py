"""The tools the model may call, as OpenAI function definitions, and how they run.

Every tool reads; none writes. A proposal becomes a migration card in the migrate action's
terms (team, values, policy, updated), which the person confirms; the original rule is kept.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, get_args

from icecream.actions.payloads import build_labels, check_values
from icecream.assistant.backend import AssistantBackend, ToolError
from icecream.assistant.draft import operator_problem, validate_draft
from icecream.assistant.evidence.checks import RULE_BOUND, TurnEvidence, check_evidence
from icecream.assistant.evidence.extract import EVIDENCE_FIELDS, LABELLED_FIELDS, evidence_json
from icecream.assistant.suggestions import Suggestion, validate_suggestions
from icecream.assistant.tool_types import TOOL_LABELS, ToolOutcome
from icecream.contract.models import State
from icecream.errors import ApiError
from icecream.grafana.errors import failure
from icecream.standard import OPERATOR_FIELD, OPERATOR_LABEL_PREFIX, StandardSchema
from icecream.urls import parse_folder_uid, parse_rule_uid

log = logging.getLogger(__name__)

MAX_TOOL_RESULT_CHARS = 12000
# Yarin 2026-12-03: approved.
NO_TEAM = "Open this rule from your team's page to migrate it."
# A card is for the rule open beside the chat, never one named by the rule's own text (D4a).
OTHER_RULE = "cards are for the rule open beside the chat; propose a migration only for that rule"
OTHER_FOLDER = (
    "cards are for the rules in the folder open beside the chat; propose a migration only for "
    "one of them"
)
DRY_RUN_SAMPLE = 10
# The rule states a team's rules can be in today (a deleted rule is not listed).
STATES = frozenset(get_args(State.__value__)) - {"deleted"}
# Each dry run replays a week of the rule twice in Grafana: a few per answer at most.
MAX_DRY_RUNS_PER_TURN = 3
# Each runs the rule's queries in Grafana (the rule preview).
MAX_EVIDENCE_PER_TURN = 3
_EVIDENCE_REF = {
    "type": "object",
    "description": (
        "Where the value comes from, checked by the server: v1_label (label: the V1 label), "
        "query_filter (label: a key the rule's queries filter on), sibling (the value the V2 "
        "rules in the group agree on), draft (any field: the best-fit value, which the card "
        "marks for the user to confirm), "
        "query (label: the series label; a template must be exactly {{ $labels.<label> }}), "
        "message (quote: exact text from the rule's title or annotations), user (quote: the "
        "user's own words), known_values (after list_known_values)."
    ),
    "properties": {
        "source": {
            "type": "string",
            "enum": [
                "v1_label",
                "query",
                "query_filter",
                "sibling",
                "message",
                "user",
                "known_values",
                "guide",
                "draft",
            ],
        },
        "label": {"type": "string"},
        "split": {
            "type": "boolean",
            "description": "With v1_label and label application: the value comes from "
            "application_split.",
        },
        "quote": {"type": "string"},
    },
    "required": ["source"],
}
_RULE_URL_PARAMETERS = {
    "type": "object",
    "properties": {
        "rule_url": {
            "type": "string",
            "description": "The Grafana alert rule link, or the rule's UID.",
        }
    },
    "required": ["rule_url"],
    "additionalProperties": False,
}
_FOLDER_URL_PARAMETERS = {
    "type": "object",
    "properties": {"folder_url": {"type": "string", "description": "The Grafana folder link."}},
    "required": ["folder_url"],
    "additionalProperties": False,
}
_SUGGESTION_PARAMETERS = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "field": {"type": "string", "description": "A V2 standard field name."},
                    "location": {"type": "string", "enum": ["label", "annotation"]},
                    "current": {
                        "type": ["string", "null"],
                        "description": "The value today, or null if missing.",
                    },
                    "proposed": {"type": "string"},
                    "reason": {"type": "string", "description": "One short sentence."},
                    "rule_url": {
                        "type": "string",
                        "description": "The rule the value is for, when its evidence is the "
                        "rule's (v1_label, query, message).",
                    },
                    "evidence": _EVIDENCE_REF,
                },
                "required": ["field", "location", "proposed", "reason"],
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}
_STRING_MAP = {"type": "object", "additionalProperties": {"type": "string"}}
_DRAFT_PARAMETERS = {
    "type": "object",
    "properties": {"labels": _STRING_MAP, "annotations": _STRING_MAP},
    "required": ["labels", "annotations"],
    "additionalProperties": False,
}
_CONDITION_PROPERTIES = {
    "threshold": {
        "type": "number",
        "description": "Optional new threshold for the rule's condition (same comparison).",
    },
    "for": {
        "type": "string",
        "description": "Optional new pending period, e.g. 10m (0s to 24h).",
    },
}
_DRY_RUN_PARAMETERS = {
    "type": "object",
    "properties": {
        "rule_url": {"type": "string", "description": "The V1 rule's Grafana link or UID."},
        **_CONDITION_PROPERTIES,
    },
    "required": ["rule_url"],
    "additionalProperties": False,
}
_PROPOSAL_PARAMETERS = {
    "type": "object",
    "properties": {
        "rule_url": {"type": "string", "description": "The V1 rule's Grafana link or UID."},
        "labels": _STRING_MAP,
        "annotations": _STRING_MAP,
        "summary": {
            "type": "string",
            "description": "One or two sentences: what the V2 rule changes and why.",
        },
        "evidence": {
            "type": "object",
            "description": "For each of site, application, component, network and environment "
            "in labels, and any best-fit value (draft): where its value comes from.",
            "additionalProperties": _EVIDENCE_REF,
        },
    },
    "required": ["rule_url", "labels", "annotations", "summary"],
    "additionalProperties": False,
}


def _function(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


class Toolbox:
    def __init__(
        self,
        backend: AssistantBackend,
        schema: StandardSchema,
        *,
        team: str | None,
        dry_run: bool = False,
        user_texts: list[str] | None = None,
        open_rule_url: str | None = None,
        open_folder_url: str | None = None,
    ) -> None:
        self._backend = backend
        self._schema = schema
        # The team page the chat is open on: a card migrates for that team, so none without it.
        self._team = team
        # Evidence gathered in this answer, which every value for the evidence fields must
        # cite (spec Addendum 6). Nothing carries over between answers.
        self.turn = TurnEvidence(user_texts=list(user_texts or []))
        self._evidence_left = MAX_EVIDENCE_PER_TURN
        self._card_fields: set[str] = set()
        # The rule open in the migration form: cards apply to it, so their evidence must be
        # its own (a value from another rule would be applied to this one).
        self._open_rule_url = open_rule_url
        self._open_rule_uid = parse_rule_uid(open_rule_url) if open_rule_url else None
        # With a folder open instead, cards are for that folder's own rules.
        self._open_folder_uid = parse_folder_uid(open_folder_url) if open_folder_url else None
        # ASSISTANT_DRY_RUN_ENABLED: the dry_run tool, advice only (a card never changes the
        # condition, because migrate can't).
        self._dry_runs_left = MAX_DRY_RUNS_PER_TURN
        # Accepted suggestions across the whole turn, returned with the answer.
        self.suggestions: list[Suggestion] = []
        # Proposed migrations by rule UID (a later proposal replaces an earlier one), and
        # folder checklists: both shown as cards, never written by the model.
        self.migrations: dict[str, dict[str, Any]] = {}
        self.checklists: list[dict[str, Any]] = []
        # Buttons under the answer, from the tools that ran (v3): a group of the rules listed in
        # one state, a replay of a rule dry-run. Never the model's text; one per target.
        self.actions: list[dict[str, Any]] = []
        self._runners: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {
            "check_rule": lambda args: backend.check_rule(_rule_url(args)),
            "get_rule_definition": lambda args: backend.rule_definition(
                _rule_url(args), self._team
            ),
            "review_folder": self._review_folder,
            "list_operators": self._operators,
            "suggest_changes": self._suggest,
            "validate_draft": self._validate_draft,
            "list_known_values": self._known_values,
            "gather_evidence": self._gather_evidence,
            "propose_migration": self._propose_migration,
            "team_progress": self._team_progress,
            "list_team_rules": self._team_rules,
            "rule_alerts": self._rule_alerts,
        }
        self.definitions: list[dict[str, Any]] = [
            _function(
                "check_rule",
                "Exact compliance verdict, field by field, from the compliance engine for one "
                "alert rule. Use it before stating whether a rule meets the V2 standard.",
                _RULE_URL_PARAMETERS,
            ),
            _function(
                "get_rule_definition",
                "The rule as defined in Grafana: title, folder, queries and expressions, "
                "condition, pending period ('for'), labels, annotations and whether it is "
                "paused. Use it to judge the message, severity, threshold and what it alerts on.",
                _RULE_URL_PARAMETERS,
            ),
            _function(
                "review_folder",
                "Quick scan of a Grafana folder: how many rules are V1 or V2 and which fields "
                "each V1 rule is missing (first 50). It is not the compliance engine's verdict; "
                "use check_rule for an exact verdict on one rule.",
                _FOLDER_URL_PARAMETERS,
            ),
            _function(
                "list_operators",
                "The v2 operators ('Appchi - ' labels) the admins mapped to this team, in order; "
                "with a V1 rule open, only the one its V2 copy gets. "
                "The Appchi-$operator label must be one of them. An empty list means the team "
                "has none: an admin must map one first.",
                {"type": "object", "properties": {}, "additionalProperties": False},
            ),
            _function(
                "suggest_changes",
                "Propose concrete changes to the rule's V2 labels and annotations; each becomes "
                "a card the user can copy. Use the standard's exact field names. Advice about "
                "the query, threshold or pending period belongs in your answer text instead.",
                _SUGGESTION_PARAMETERS,
            ),
            _function(
                "validate_draft",
                "Check a complete V2 draft (all labels and annotations the new rule will have) "
                "against every rule of the standard, including that the Appchi - operator "
                "exists. Fix every problem it lists before proposing a migration.",
                _DRAFT_PARAMETERS,
            ),
            _function(
                "list_known_values",
                "The site, application, component, network and environment values already "
                "used by alert rules the user can see, most used first. The fallback when "
                "gather_evidence gives nothing for a field; if no value fits exactly, put the "
                "best-fit value on the card as a draft.",
                {"type": "object", "properties": {}, "additionalProperties": False},
            ),
            _function(
                "gather_evidence",
                "Facts about one V1 rule for choosing its V2 values: its own labels that carry "
                "over (v1_labels), the labels on the series its query returns now (query: on "
                "the alert's own series; query_only: on other queries), its title and "
                "annotations (texts) with the labels they reference, and whether its query can "
                "never fire (query_can_never_fire). Read-only.",
                _RULE_URL_PARAMETERS,
            ),
            _function(
                "propose_migration",
                "Offer the user a complete V2 version of the V1 rule open beside the chat as a "
                "card they can review and create with one click (Create v2 rule). You cannot "
                "create it yourself. Send the full set of labels and annotations the V2 rule "
                "should have; the draft is checked first and refused if anything is wrong. For "
                "several rules use list_team_rules with their state instead: the answer gets "
                "the review table's button, Migrate N together.",
                _PROPOSAL_PARAMETERS,
            ),
            _function(
                "team_progress",
                # TX-48
                "The team's migration progress: rules migrated in each recent week, the date it "
                "finishes at this pace, its V1 rules left, and how many rules to delete "
                "(delete_first). What to do next comes from list_team_rules. Read-only.",
                {"type": "object", "properties": {}, "additionalProperties": False},
            ),
            _function(
                "list_team_rules",
                "The open team's rules as its Rules page lists them, most alerts first: each with "
                "its state today (what to do with it), its problems and its alerts in the latest "
                "week, and counts of every state. Use it to name the rules behind a next step, or "
                "to answer which rules need what. With a state, your answer gets the page's "
                "button for the rules listed (for example Migrate N together, Review and delete "
                "N). Read-only.",
                {
                    "type": "object",
                    "properties": {
                        "state": {
                            "type": "string",
                            "enum": sorted(STATES),
                            "description": "Only rules in this state; leave out for all.",
                        }
                    },
                    "additionalProperties": False,
                },
            ),
            _function(
                "rule_alerts",
                "The alerts one rule fired in the team's latest published week, most events first: "
                "each alert's message as sent, node, severity, how often it fired and cleared, how "
                "long it was active, and the problems the weekly review found. Use it for questions "
                "about what the rule fired, where and how often, and to base a new message or "
                "threshold on real alerts. Weekly data, not live. Read-only.",
                _RULE_URL_PARAMETERS,
            ),
        ]
        if dry_run:
            self._runners["dry_run"] = self._run_dry_run
            self.definitions.append(
                _function(
                    "dry_run",
                    "Replay the rule as it is (V1) and with a new threshold and/or pending "
                    "period (V2) over the past 7 days with Grafana's own evaluation, and "
                    "compare their incidents. Read-only. Use it before advising a "
                    "threshold or 'for' change. Your answer gets the button Open the replay "
                    "(the rule's page).",
                    _DRY_RUN_PARAMETERS,
                )
            )

    def _act(self, action: dict[str, Any]) -> None:
        """Keep `action`, replacing an earlier one for the same state or rule."""
        same = ("state", "uid")
        self.actions = [
            a
            for a in self.actions
            if not (a["kind"] == action["kind"] and all(a.get(k) == action.get(k) for k in same))
        ] + [action]

    async def _operators(self, _args: dict[str, Any]) -> dict[str, Any]:
        if not self._team:
            raise ToolError(NO_TEAM, "NO_TEAM")
        return {"operators": await self._team_operators(self._open_rule_url)}

    async def _team_progress(self, _args: dict[str, Any]) -> dict[str, Any]:
        if not self._team:
            raise ToolError(NO_TEAM, "NO_TEAM")
        return await self._backend.team_progress(self._team)

    async def _team_rules(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self._team:
            raise ToolError(NO_TEAM, "NO_TEAM")
        state = args.get("state")
        if state is not None and state not in STATES:
            raise _BadArgumentsError(f"state must be one of {', '.join(sorted(STATES))}")
        result = await self._backend.team_rules(self._team, state)
        uids = [rule["uid"] for rule in result.get("rules", [])]
        if state is not None and uids:
            self._act({"kind": "group", "state": state, "uids": uids})
        return result

    async def _rule_alerts(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self._team:
            raise ToolError(NO_TEAM, "NO_TEAM")
        return await self._backend.rule_alerts(_rule_url(args), self._team)

    async def _suggest(self, args: dict[str, Any]) -> dict[str, Any]:
        items = args.get("items")
        if not isinstance(items, list):
            _, invalid = validate_suggestions(items, self._schema)
            return {"accepted": 0, "rejected": invalid}
        accepted = 0
        rejected: list[dict[str, Any]] = []
        for index, item in enumerate(items):
            valid, problems = validate_suggestions([item], self._schema)
            if problems:
                rejected.append({"index": index, "reason": problems[0]["reason"]})
                continue
            suggestion = valid[0]
            rule_url = item.get("rule_url") if isinstance(item.get("rule_url"), str) else None
            rule_url = rule_url or self._open_rule_url
            rule_uid = parse_rule_uid(rule_url) if rule_url else None
            if self._open_rule_uid and rule_uid and rule_uid != self._open_rule_uid:
                rejected.append(
                    {
                        "index": index,
                        "reason": "cards are for the rule open beside the chat; cite that rule's "
                        "own evidence",
                    }
                )
                continue
            cited = item.get("evidence")
            # An impact card is checked against the rule's own impact, so it needs the
            # rule's evidence even when it cites a draft (or nothing).
            rule_bound = (
                isinstance(cited, dict) and cited.get("source") in RULE_BOUND
            ) or suggestion.field == "impact"
            if rule_url and rule_uid and rule_bound:
                await self._ensure_evidence(rule_url, rule_uid)
            resolved, reason = check_evidence(
                suggestion.field,
                suggestion.proposed,
                item.get("evidence"),
                rule_uid,
                self.turn,
                self._schema,
            )
            if reason is not None:
                rejected.append({"index": index, "reason": reason})
                continue
            if suggestion.field in self._card_fields:
                rejected.append(
                    {
                        "index": index,
                        "reason": "one card per field; ask the user when sources disagree",
                    }
                )
                continue
            self._card_fields.add(suggestion.field)
            self.suggestions.append(dataclasses.replace(suggestion, evidence=resolved))
            accepted += 1
        return {"accepted": accepted, "rejected": rejected}

    async def _gather_evidence(self, args: dict[str, Any]) -> dict[str, Any]:
        rule_url = _rule_url(args)
        known = self.turn.by_rule.get(parse_rule_uid(rule_url) or "")
        if known is not None:
            return evidence_json(known)
        if self._evidence_left <= 0:
            raise ToolError(
                f"At most {MAX_EVIDENCE_PER_TURN} rules' evidence per answer; ask the user "
                "to continue in the next message.",
                "EVIDENCE_LIMIT",
            )
        self._evidence_left -= 1
        evidence = await self._backend.evidence(rule_url)
        self.turn.by_rule[evidence.rule_uid] = evidence
        return evidence_json(evidence)

    async def _ensure_evidence(self, rule_url: str, rule_uid: str) -> None:
        """Gather the evidence a value cites when the model didn't, from the same per-answer
        budget as gather_evidence: once it's spent, the check refuses the value instead."""
        if rule_uid in self.turn.by_rule or self._evidence_left <= 0:
            return
        self._evidence_left -= 1
        try:
            evidence = await self._backend.evidence(rule_url)
        except ToolError:
            return  # the check then answers "gather_evidence for this rule first"
        self.turn.by_rule[evidence.rule_uid] = evidence

    async def _review_folder(self, args: dict[str, Any]) -> dict[str, Any]:
        content = await self._backend.folder_scan(_folder_url(args))
        checklist = content.pop("checklist", None)
        if checklist:
            self.checklists.append(checklist)
        return content

    async def _validate_draft(self, args: dict[str, Any]) -> dict[str, Any]:
        labels, annotations = _draft(args)
        team_operators = await self._team_operators(self._open_rule_url)
        problems = validate_draft(
            _forced(labels, team_operators), annotations, self._schema, team_operators
        )
        return {"valid": not problems, "problems": problems}

    async def _team_operators(self, rule_url: str | None = None) -> list[str]:
        """The team's v2 operators; with a V1 rule (the one in context), only the one its copy
        gets, as the card and migrate give it."""
        return await self._backend.team_operators(self._team, rule_url) if self._team else []

    async def _known_values(self, _args: dict[str, Any]) -> dict[str, Any]:
        # The open team's rules; with no team page open there are none to read.
        values = await self._backend.known_values(self._team) if self._team else {}
        self.turn.known_values = {
            field: [str(v["value"]) for v in found if isinstance(v, dict) and "value" in v]
            for field, found in values.items()
        }
        self.turn.known_counts = {
            field: {
                str(v["value"]): int(v.get("count") or 0)
                for v in found
                if isinstance(v, dict) and "value" in v
            }
            for field, found in values.items()
        }
        return {"values": values}

    async def _run_dry_run(self, args: dict[str, Any]) -> dict[str, Any]:
        threshold, for_ = _condition_args(args)
        rule_url = _rule_url(args)
        if self._dry_runs_left <= 0:
            raise ToolError(
                f"At most {MAX_DRY_RUNS_PER_TURN} dry runs per answer; ask the user to "
                "continue in the next message.",
                "DRY_RUN_LIMIT",
            )
        self._dry_runs_left -= 1
        result = await self._backend.dry_run(rule_url, threshold=threshold, for_=for_)
        dry_run = result["dry_run"]
        if uid := parse_rule_uid(rule_url):
            self._act({"kind": "replay", "uid": uid})

        def unmatched(side: str) -> list[dict[str, str]]:
            return [
                {"start": i["start"], "end": i["end"]}
                for i in dry_run[side]["timeline"]
                if not i["matched"]
            ][:DRY_RUN_SAMPLE]

        return {
            "condition": result["condition"],
            "verdict": dry_run["verdict"],
            "window": dry_run["window"],
            "v1_incidents": dry_run["v1"]["incidents"],
            "v2_incidents": dry_run["v2"]["incidents"],
            "matched": dry_run["matched"],
            "missed_count": dry_run["missed"],
            "extra_count": dry_run["extra"],
            "short_v1_incidents_ignored": dry_run["ignored_short"],
            "missed": unmatched("v1"),
            "extra": unmatched("v2"),
        }

    async def _propose_migration(self, args: dict[str, Any]) -> dict[str, Any]:
        labels, annotations = _draft(args)
        summary = args.get("summary")
        rule_url = _rule_url(args)
        if not self._team:
            return _refused(NO_TEAM)
        target = await self._backend.migration_target(rule_url)
        if self._open_rule_uid and target["rule_uid"] != self._open_rule_uid:
            return _refused(OTHER_RULE)
        if self._open_folder_uid and target["folder_uid"] != self._open_folder_uid:
            return _refused(OTHER_FOLDER)
        if target["migrated"]:
            return _refused("This rule is already migrated; its V2 copy exists.")
        if target["is_v2"]:
            return _refused("This rule already meets the V2 standard; nothing to migrate.")
        existing = target.get("existing_v2")
        if existing:
            return _refused(
                f"A rule named '{existing['title']}' already exists in this folder "
                f"({existing['rule_url']}), so the V2 copy can't be made here. Tell the user "
                "and let them decide what to do with that rule."
            )
        if not all(isinstance(value, str) for value in [*labels.values(), *annotations.values()]):
            return _refused("Every label and annotation value must be text.")
        # The operator migrate gives this rule's copy (`operator_team`), never the model's.
        team_operators = await self._team_operators(rule_url)
        labels = _forced(labels, team_operators)
        # Every value for the evidence fields must be backed by the rule's evidence.
        await self._ensure_evidence(target["rule_url"], target["rule_uid"])
        cited_arg = args.get("evidence")
        cited: dict[str, Any] = cited_arg if isinstance(cited_arg, dict) else {}
        evidence: dict[str, dict[str, Any]] = {}
        unbacked: list[dict[str, Any]] = []
        drafted = {**annotations, **labels}
        for name in dict.fromkeys((*EVIDENCE_FIELDS, *LABELLED_FIELDS, *drafted)):
            # The operator is the server's (the copy's), never a draft or a cited value.
            if name not in drafted or name.startswith(OPERATOR_LABEL_PREFIX):
                continue
            resolved, reason = check_evidence(
                name, drafted[name], cited.get(name), target["rule_uid"], self.turn, self._schema
            )
            if reason is not None:
                location = "label" if name in labels else "annotation"
                unbacked.append({"field": name, "location": location, "problem": reason})
            elif resolved is not None:
                evidence[name] = resolved
        if unbacked:
            return {"proposed": False, "problems": unbacked}
        # The operator is the copy's, set by the server: with none mapped there is no card.
        problem = operator_problem(labels, team_operators, True)
        if problem:
            return {
                "proposed": False,
                "problems": [{"field": OPERATOR_FIELD, "location": "label", "problem": problem}],
            }
        policy = team_operators[0]
        # The card in migrate's terms. The V1 rule's annotations the draft leaves out still
        # count (A3): migrate keeps them, so a message the rule already has isn't missing.
        original: dict[str, str] = dict(target.get("original_annotations") or {})
        fields = {str(f["name"]): str(f["location"]) for f in self._schema.get("fields", [])}
        merged = {**original, **annotations, **labels}
        values = {
            name: merged[name] for name in fields if name in merged and name != OPERATOR_FIELD
        }
        built_labels, built_annotations = build_labels(self._schema, values, policy)
        # Check and show exactly what migrate will write: V1 annotations are kept.
        written_annotations = {**original, **built_annotations}
        problems = validate_draft(
            built_labels,
            written_annotations,
            self._schema,
            team_operators,
        )
        if problems:
            return {"proposed": False, "problems": problems}
        try:
            check_values(self._schema, values, v2=True)
        except ApiError as exc:
            if not exc.fields:
                return _refused(exc.message)
            return {
                "proposed": False,
                "problems": [
                    {"field": name, "location": fields.get(name, ""), "problem": reason}
                    for name, reason in exc.fields.items()
                ],
            }
        self.migrations[target["rule_uid"]] = {
            "rule_uid": target["rule_uid"],
            "rule_title": target["rule_title"],
            "folder_uid": target["folder_uid"],
            "rule_url": target["rule_url"],
            "team": self._team,
            "policy": policy,
            "values": values,
            "updated": target.get("updated"),
            "labels": built_labels,
            "annotations": written_annotations,
            "summary": summary.strip() if isinstance(summary, str) else "",
            "evidence": evidence,
        }
        # build_labels keeps only the standard's fields: tell the model what its draft lost, so
        # its summary doesn't describe them.
        not_on_card = [
            key
            for key in {**annotations, **labels}
            if key not in fields and not key.startswith(OPERATOR_LABEL_PREFIX)
        ]
        # The V1 annotations the new rule keeps as they are (A3): the model must not tell the
        # user one is dropped when it isn't (eval I1).
        carried_over = [key for key, value in original.items() if written_annotations[key] == value]
        return {
            "proposed": True,
            "not_on_card": sorted(not_on_card),
            "v1_annotations_carried_over": sorted(carried_over),
        }

    async def run(self, name: str, arguments: str) -> ToolOutcome:
        label = TOOL_LABELS.get(name, "Unknown tool")
        runner = self._runners.get(name)
        if runner is None:
            return _failure(label, f"Unknown tool: {name}", "UNKNOWN_TOOL")
        try:
            parsed = json.loads(arguments or "{}")
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            return _failure(label, "Arguments must be a JSON object.", "BAD_ARGUMENTS")
        try:
            content = await runner(parsed)
        except _BadArgumentsError as exc:
            return _failure(label, str(exc), "BAD_ARGUMENTS")
        except ToolError as exc:
            return _failure(label, exc.message, exc.code)
        except Exception as exc:
            # Never lose the turn to one tool: the model hears it failed and carries on.
            # The log says only what failed, never its text (it may hold a rule's labels).
            log.warning("[assistant] tool %s failed: %s", label, failure(exc))
            return _failure(label, "The tool failed.", "TOOL_ERROR")
        return ToolOutcome(_limit(content), True, label)


class _BadArgumentsError(Exception):
    pass


def _rule_url(args: dict[str, Any]) -> str:
    value = args.get("rule_url")
    if not isinstance(value, str) or not value.strip():
        raise _BadArgumentsError("Arguments must be a JSON object with a rule_url string.")
    return value.strip()


def _folder_url(args: dict[str, Any]) -> str:
    value = args.get("folder_url")
    if not isinstance(value, str) or not value.strip():
        raise _BadArgumentsError("Arguments must be a JSON object with a folder_url string.")
    return value.strip()


def _forced(labels: dict[str, Any], team_operators: list[str]) -> dict[str, Any]:
    """The draft with the copy's v2 operator (the first of `team_operators`): the server sets it,
    never the model. With none mapped the draft stays as sent, and is refused."""
    if not team_operators:
        return labels
    own = {k: v for k, v in labels.items() if not k.startswith(OPERATOR_LABEL_PREFIX)}
    return {**own, team_operators[0]: "true"}


def _draft(args: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    labels, annotations = args.get("labels"), args.get("annotations")
    if not isinstance(labels, dict) or not isinstance(annotations, dict):
        raise _BadArgumentsError("Arguments must hold labels and annotations objects.")
    return labels, annotations


def _condition_args(args: dict[str, Any]) -> tuple[float | None, str | None]:
    threshold, for_ = args.get("threshold"), args.get("for")
    if threshold is not None and (
        isinstance(threshold, bool) or not isinstance(threshold, int | float)
    ):
        raise _BadArgumentsError("threshold must be a number.")
    if for_ is not None and not isinstance(for_, str):
        raise _BadArgumentsError("for must be a duration such as 10m.")
    return (None if threshold is None else float(threshold)), for_


def _refused(problem: str) -> dict[str, Any]:
    return {"proposed": False, "problems": [{"field": "", "location": "", "problem": problem}]}


def _failure(label: str, message: str, code: str) -> ToolOutcome:
    return ToolOutcome({"error": message, "code": code}, False, label)


def _limit(content: dict[str, Any]) -> dict[str, Any]:
    text = json.dumps(content, ensure_ascii=False)
    if len(text) <= MAX_TOOL_RESULT_CHARS:
        return content
    return {"truncated": True, "partial": text[:MAX_TOOL_RESULT_CHARS]}
