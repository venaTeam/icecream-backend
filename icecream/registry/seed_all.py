"""Find the copies made before the registry existed, in every folder at once (ICE-9).

The seeder (flags.py) reads one folder. After the old tool's file is imported, this runs it once
over every folder that holds rules, from the rule cache's snapshot: no Grafana call of its own.
"""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool

from icecream.grafana.rule_cache import GrafanaUnavailable, RuleCache
from icecream.registry.flags import RegistryRule, seed_folder
from icecream.registry.store import RegistryStore
from icecream.standard import StandardSchema


async def seed_registry(cache: RuleCache, registry: RegistryStore, schema: StandardSchema) -> int:
    """Run the seeder over each folder that holds rules, once; returns the rows written. A folder
    already scanned is skipped. Raises GrafanaUnavailable, with nothing written, when there is no
    current rule list."""
    snapshot = await cache.snapshot()
    if snapshot.stale:  # a scan marks its folder done for good: never from a list that may be short
        raise GrafanaUnavailable
    by_folder: dict[str, list[RegistryRule]] = {}
    for rule in snapshot.rules.values():
        by_folder.setdefault(rule.folder_uid, []).append(
            RegistryRule(rule.uid, rule.title, rule.labels, rule.annotations)
        )
    written = 0
    for folder_uid, rules in by_folder.items():
        written += await run_in_threadpool(seed_folder, registry, folder_uid, rules, schema)
    return written
