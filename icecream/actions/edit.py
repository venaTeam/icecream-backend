"""Save the edit of a rule, v1 or v2 (ED-2, ED-3): every check before the PUT, then the change.

The rule is read fresh, then Edit is asked on its own folder (A6), then the form's `updated` is
compared with Grafana's (GR-6). The PUT sends that fresh rule with only the labels, annotations and
settings (`for`, `noDataState`, `execErrState`, V2-3) that changed, so what the form never showed
stays byte for byte; values are saved as sent after the form's trim (`js_trim`). The audit names
the fields, never their values (NF-6). Once Grafana has the change the answer is 200 whatever the
audit does (A11), and when the answer itself can't be built it says the change was saved (GR-5).
Logs name uids and outcomes, never a value (NF-5, NF-6).

shortcut: no lock between the read and the PUT, so two saves at the same moment can both pass
GR-6 (Grafana's PUT checks no version); take the rule's application lock (`icecream.actions.lock`)
if it is ever seen.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from starlette.concurrency import run_in_threadpool

from icecream.actions.payloads import SEND_ALERT, check_values
from icecream.actions.reads import get_standard, get_team
from icecream.actions.write import (
    CHANGED,
    cache_answer,
    edit_folder,
    fresh_rule,
    refuse,
)
from icecream.contract.models import EditIn, RuleRow, RuleSettings, Saved
from icecream.errors import ApiError
from icecream.fixes import ConditionError, parse_for
from icecream.grafana.access import FolderAccess
from icecream.grafana.errors import RuleNotFoundError, failure
from icecream.grafana.rule_cache import LiveRule
from icecream.rules import RULE_DELETED, load_team_rules
from icecream.standard import (
    OPERATOR_FIELD,
    StandardSchema,
    js_trim,
    resolve_field_value,
    sends_to_v2,
)

if TYPE_CHECKING:
    from icecream.deps import Caller, Services
    from icecream.teams import TeamRecord

log = logging.getLogger(__name__)

# What a v1 rule's edit changes (the mock's `V1_FIELDS`): two annotations, the rest labels.
V1_FIELDS = ("message", "Runbook_url", "application", "severity", "node_name", "environment")
_V1_ANNOTATIONS = ("message", "Runbook_url")

EMPTY_MESSAGE = "The message can't be empty."
WOULD_BE_V2 = "This change would send the rule to Appchi V2. Migrate it instead."
NOT_A_V1_FIELD = "A v1 rule's edit changes only: " + ", ".join(V1_FIELDS) + "."
NOT_SAVED = "The change could not be saved in Grafana. Load the rule again to see what is there."
SAVED_NOT_SHOWN = "Saved in Grafana, but the rule could not be reloaded here. Load it again."

type Pair = tuple[Mapping[str, str], Mapping[str, str]]  # a rule's labels and annotations


def _key(labels: Mapping[str, str], name: str) -> str:
    """The key the rule's label `name` is under, as the standard reads it: exact, else any case."""
    if name in labels:
        return name
    return next((key for key in labels if key.lower() == name.lower()), name)


def _apply(
    fields: Iterable[tuple[str, str]],
    values: Mapping[str, str],
    old: Pair,
    labels: dict[str, str],
    annotations: dict[str, str],
) -> dict[str, str]:
    """Write each sent field that differs from the rule's own value into `labels` and
    `annotations` (copies of the rule's): the value as trimmed, or the key removed when it is
    empty. Returns the fields that changed, with their new values."""
    changed: dict[str, str] = {}
    for name, location in fields:
        if name not in values:
            continue
        value = js_trim(values[name])
        if value == (resolve_field_value({"name": name, "location": location}, *old) or ""):
            continue
        target, key = (labels, _key(labels, name)) if location == "label" else (annotations, name)
        if value:
            target[key] = value
        elif target.pop(key, None) is None:
            continue  # nothing to remove: the value the form showed came from another label
        changed[name] = value
    return changed


def _edit_v1(
    schema: StandardSchema,
    body: EditIn,
    old: Pair,
    labels: dict[str, str],
    annotations: dict[str, str],
) -> dict[str, str]:
    """ED-3: the six fields only; every other label and annotation stays, `object` and
    `component` too. A v1 rule is held to the standard's length limits, not its lists (A19).
    A body has no policy (G-2)."""
    if unknown := [name for name in body.values if name not in V1_FIELDS]:
        raise ApiError(400, "unknown_field", NOT_A_V1_FIELD, dict.fromkeys(unknown, NOT_A_V1_FIELD))
    fields = [(name, "annotation" if name in _V1_ANNOTATIONS else "label") for name in V1_FIELDS]
    changed = _apply(fields, body.values, old, labels, annotations)
    if sends_to_v2(labels):  # defensive: migration is how a rule becomes v2
        raise ApiError(400, "would_be_v2", WOULD_BE_V2)
    if not js_trim(annotations.get("message", "")):
        raise refuse("message", EMPTY_MESSAGE)
    check_values(schema, changed, v2=False)
    return changed


def _edit_v2(
    schema: StandardSchema,
    body: EditIn,
    old: Pair,
    labels: dict[str, str],
    annotations: dict[str, str],
) -> dict[str, str]:
    """ED-2: the standard's fields, checked as a v2 form, on the merged result. The rule keeps its
    own operator (G-2: a v2 rule always has one, `sends_to_v2`), and `Send-Alert` stays as it is."""
    fields = [
        (field["name"], field["location"])
        for field in schema["fields"]
        if field["name"] not in (OPERATOR_FIELD, SEND_ALERT)
    ]
    changed = _apply(fields, body.values, old, labels, annotations)
    merged = {
        name: resolve_field_value({"name": name, "location": location}, labels, annotations) or ""
        for name, location in fields
    }
    check_values(schema, merged, v2=True)
    return changed


def _settings(settings: RuleSettings | None, rule: Mapping[str, Any]) -> dict[str, str]:
    """V2-3: the rule's settings sent that differ from its own, under their Grafana names. A
    `for` that is no duration is a 400 on `for`."""
    if settings is None:
        return {}
    if settings.for_ is not None:
        try:
            parse_for(settings.for_)
        except ConditionError as exc:
            raise refuse("for", str(exc)) from None
    sent = {
        "for": settings.for_,
        "noDataState": settings.no_data_state,
        "execErrState": settings.exec_err_state,
    }
    return {
        name: value for name, value in sent.items() if value is not None and value != rule.get(name)
    }


async def _row(
    services: Services, caller: Caller, team: TeamRecord, rule: LiveRule, folder_uid: str
) -> RuleRow:
    """The rule, as Grafana answered it, as the team's row, with its state today."""
    rules, _snapshot, groups, _week = await load_team_rules(services, team, None, opened=rule)
    access = FolderAccess(services.admin, caller, services.view_cache)
    may_view = await access.can_view_all({folder_uid, *rules.folders_of(rule.uid)})
    return rules.row(rule.uid, groups, may_view=may_view)


async def edit_rule(services: Services, caller: Caller, uid: str, body: EditIn) -> Saved:
    team = await get_team(services, body.team)  # an unknown team is a 404 before any check (A4)

    # 1. The rule, fresh, and Edit on the folder it is in now (A6).
    original = await fresh_rule(services, uid)
    folder_uid = await edit_folder(services, caller, original)
    # 2. The form is of this rule as it is (GR-6).
    if original.get("updated") != body.updated:
        raise ApiError(409, "changed", CHANGED)

    # 3. The change, and every check of its values.
    schema = await get_standard(services)
    old = (original.get("labels") or {}, original.get("annotations") or {})
    labels, annotations = dict(old[0]), dict(old[1])
    v2 = sends_to_v2(old[0])
    # A fix's Apply changes settings only: the rule's labels and annotations go out as its own,
    # unchecked, so a value the person did not touch never refuses it (V2-3).
    settings_only = not body.values and body.settings is not None
    edit = _edit_v2 if v2 else _edit_v1
    changed = {} if settings_only else edit(schema, body, old, labels, annotations)
    settings = _settings(body.settings, original)
    changed.update(settings)

    # The rule as Grafana has it now (NF-2): its state before the change is read from that.
    fresh = services.rule_cache.put(original)
    row = await _row(services, caller, team, fresh, folder_uid)
    if not changed:
        return Saved(rule=row, state=row.state, previous=row.state, updated=fresh.updated)
    before = row.state

    # 4. The PUT: the fresh rule with its changed labels, annotations and settings only.
    sent = {**original, "labels": labels, "annotations": annotations, **settings}
    answer: Any = None
    try:
        answer = await services.admin.update_rule(uid, sent)
    except RuleNotFoundError:
        services.rule_cache.drop(uid)
        raise ApiError(404, "rule_deleted", RULE_DELETED) from None
    except json.JSONDecodeError:
        # Only the answer's body: the client read it after a 2xx, so Grafana has the change.
        log.warning("[edit] the answer to the save of %s was not JSON", uid)
    except Exception as exc:
        log.warning("[edit] the rule %s was not saved: %s", uid, failure(exc))
        raise ApiError(502, "save_failed", NOT_SAVED) from exc
    saved = cache_answer(services, sent, answer)  # shown at once (NF-2)
    # The next save of this form must send Grafana's new `updated` (GR-6); an answer without it
    # leaves nothing to send.
    updated = saved.updated if isinstance(answer, dict) and answer.get("updated") else None

    # 5. Its audit, by the names of the fields. Grafana has the change, so a failure here is
    # logged by uid and not answered (A11).
    try:
        await run_in_threadpool(
            services.rule_changes.record,
            rule_uid=uid,
            rule_title=original.get("title") or uid,
            folder_uid=folder_uid,
            team_id=body.team,
            action="edit_v2" if v2 else "edit_v1",
            fields=sorted(changed),
            by=caller.login,
        )
    except Exception as exc:
        log.error("[edit] the saved change of %s was not recorded: %s", uid, failure(exc))
    log.info("[edit] %s saved", uid)

    # 6. The state after. Grafana, the cache and the audit have the change: a failure here says so.
    try:
        row = await _row(services, caller, team, saved, folder_uid)
    except Exception as exc:
        log.error("[edit] the saved change of %s could not be reloaded: %s", uid, failure(exc))
        raise ApiError(503, "saved_not_shown", SAVED_NOT_SHOWN) from exc
    return Saved(rule=row, state=row.state, previous=before, updated=updated)
