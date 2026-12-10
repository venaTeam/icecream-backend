"""Create a v2 rule from the form (NW-1): every check before the first change, then the rule and
its registry row, undone together (GR-5).

The checks follow the form's order: the folder, the title, the operator, the values, the query
(its pending period, then its data source, which the caller may query), Edit on the folder, a free
title. With no query the rule is a skeleton that never fires. There is no original, so no
migration lock; the title check is fresh, and two people creating one title at the same moment can
both pass it, as in migrate.
shortcut: no lock on the title, so that race stays; take an application lock on folder and title
if it is ever seen. No audit row: the registry row is the record of a create. Logs name uids and
outcomes, never a value (NF-5, NF-6).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool

from icecream.actions.payloads import build_labels, build_skeleton_rule, check_values
from icecream.actions.query import checked_datasource, checked_for, rule_data
from icecream.actions.reads import get_standard, get_team
from icecream.actions.write import (
    PASTE_FOLDER,
    destination,
    new_uid,
    post_rule,
    record,
    refuse,
    refuse_taken_title,
    undo_rule,
)
from icecream.contract.models import Created, CreateIn, FolderRef, RuleRef
from icecream.links import copy_operator
from icecream.standard import js_trim
from icecream.urls import folder_url, parse_folder_url, rule_view_url

if TYPE_CHECKING:
    from icecream.deps import Caller, Services

log = logging.getLogger(__name__)

GIVE_TITLE = "Give the rule a title."


async def create_rule(services: Services, caller: Caller, body: CreateIn) -> Created:
    team = await get_team(services, body.team)  # an unknown team is a 404 before any check (A4)

    # 1. to 3. What the form's three parts say, in its order.
    dest = parse_folder_url(body.folder_url or "", services.settings.grafana_url)
    if dest is None:
        raise refuse("folder_url", PASTE_FOLDER)
    if not (title := js_trim(body.title or "")):
        raise refuse("title", GIVE_TITLE)
    operator = copy_operator(team, {}, [])  # no V1 original: the team's own operator

    # 4. The values, and the query with its pending period.
    schema = await get_standard(services)
    check_values(schema, body.values, v2=True)
    labels, annotations = build_labels(schema, body.values, operator)
    rule = build_skeleton_rule(dest, title, labels, annotations)
    if body.query is not None:
        pending = checked_for(body.query)
        # The caller may query its data source, as the query test asks (fail closed).
        datasource = await checked_datasource(services, caller, body.query.datasource_uid)
        rule = {**rule, "condition": "C", "data": rule_data(body.query, datasource), "for": pending}

    # 5. Edit on the folder, asked now, and 6. nothing is overwritten (GR-3).
    folder_title = await destination(services, caller, dest)
    await refuse_taken_title(services, dest, folder_title, title)

    # 7. The rule, shown at once (NF-2).
    rule = {**rule, "uid": new_uid()}
    made = await post_rule(services, rule)

    # 8. Its record: no original, the team that made it (RU-2, LM-2).
    try:
        await run_in_threadpool(
            record,
            services.registry,
            original_uid=None,
            original_title=None,
            created_uid=made.uid,
            created_title=title,
            folder_uid=dest,
            deleted_original=False,
            created_via="create",
            migrated_by=caller.login,
            team_id=body.team,
        )
    except Exception:
        await undo_rule(services, made)
    log.info("[create] %s created", made.uid)
    return Created(
        rule=RuleRef(uid=made.uid, title=made.title),
        url=rule_view_url(services.settings.grafana_url, made.uid),
        folder=FolderRef(
            uid=dest, title=folder_title, url=folder_url(services.settings.grafana_url, dest)
        ),
    )
