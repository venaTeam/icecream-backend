"""The five cloud teams seeded next to the mock's six (`local/sample/cloud_teams.json`)."""

from __future__ import annotations

import re

import seed_data
from icecream.cant_fire import query_can_never_fire

CLOUD = seed_data.CLOUD
TEAMS = {team["id"]: team for team in CLOUD["teams"]}


def test_the_teams_and_their_operators() -> None:
    # v1 many → one v2, as admins map them (`team_operators`, schema v2).
    assert {t["name"]: (t["v1ops"], t["v2ops"]) for t in TEAMS.values()} == {
        "Streaming Platform": (["STREAMING", "kafka-ops", "nifi_svc"], ["Appchi - streaming"]),
        "Compute": (["COMPUTE", "vm-ops"], ["Appchi - compute"]),
        "OpenShift Platform": (["OCP_PLATFORM", "ocp-ops"], ["Appchi - openshift"]),
        "Object Storage (S3)": (["S3_OPS", "objstore"], ["Appchi - storage"]),
        "LLM Platform (LLM API)": (["LLM_API", "llm-ops"], ["Appchi - llm"]),
    }
    assert CLOUD["policies"] == [t["v2ops"][0] for t in TEAMS.values()]
    # Nine folders, each listed by exactly one team, none of them the mock's.
    listed = [
        re.search(r"/dashboards/f/([^/]+)/", url)[1]  # type: ignore[index]
        for t in TEAMS.values()
        for url in t["folders"]
    ]
    assert sorted(listed) == sorted(CLOUD["folders"]) and len(listed) == 9
    assert not set(listed) & set(seed_data.SAMPLE["folders"])


def test_the_rules() -> None:
    counts = {
        team_id: (
            sum(r["schema"] == "v1" for r in t["rules"].values()),
            sum(r["schema"] == "v2" for r in t["rules"].values()),
            sum(bool(r.get("migrated")) for r in t["rules"].values()),
        )
        for team_id, t in TEAMS.items()
    }
    # (v1, v2, migrated v1 with a -v2 copy)
    assert counts == {
        "streaming": (9, 4, 3),
        "compute": (8, 1, 0),
        "openshift": (1, 8, 1),
        "object-storage": (4, 3, 1),
        "llm-platform": (3, 3, 1),
    }
    built = {rule["uid"]: rule for rule in seed_data.all_rules()}
    for team in TEAMS.values():
        folders = {re.search(r"/f/([^/]+)/", url)[1] for url in team["folders"]}  # type: ignore[index]
        for rule in team["rules"].values():
            assert rule["uid"].removesuffix("-v2") in seed_data.QUERIES, rule["uid"]
            assert rule["folder"] in folders
            if rule["schema"] == "v2":
                assert built[rule["uid"]]["labels"][team["v2ops"][0]] == "true"
            if rule.get("migrated"):
                assert team["rules"][rule["id"] + "-v2"]["copyOf"] == rule["id"]
    cloud = {uid: built[uid] for t in TEAMS.values() for uid in t["rules"]}
    assert len(cloud) == 44
    # Two rules on a template's placeholder query can never fire, and nothing fired them.
    dead = {uid for uid, rule in cloud.items() if query_can_never_fire(rule)}
    assert dead == {"cmp-swap", "llm-provider-timeouts"}
    assert not {a["rule"] for t in TEAMS.values() for a in t["alerts"]} & dead


def test_the_alerts() -> None:
    for team in TEAMS.values():
        assert 2000 <= sum(a["events"] for a in team["alerts"]) <= 5000, team["id"]
        assert all(team["rules"][a["rule"]]["schema"] == a["schema"] for a in team["alerts"])
    problems = {
        (t["id"], p) for t in TEAMS.values() for a in t["alerts"] for p in a["problems"]
    } | {(t["id"], a["pattern"]) for t in TEAMS.values() for a in t["alerts"] if a["pattern"]}
    assert problems >= {
        ("streaming", "Flapping"),
        ("streaming", "Generic message"),
        ("streaming", "Heartbeat"),
        ("streaming", "Hidden in panel"),
        ("compute", "Generic message"),
        ("compute", "Stuck"),
        ("openshift", "Critical, no runbook"),
    }
    # Every "Hidden in panel" alert has a panel that leaves it out.
    for team in TEAMS.values():
        if any("Hidden in panel" in a["problems"] for a in team["alerts"]):
            assert team["panels"], team["id"]
