"""The operator of a V1 rule's V2 copy (`copy_operator`): the team's own, unless the rule carries
the V1 operator of an LVL2 team linked to it. No database."""

from __future__ import annotations

import pytest

from icecream.errors import ApiError
from icecream.links import LinkedTeam, copy_operator
from icecream.teams import TeamRecord


def team(team_id: str, name: str, v1: list[str], v2: list[str]) -> TeamRecord:
    return TeamRecord(
        team_id=team_id,
        name=name,
        v1_operators=v1,
        v2_operators=v2,
        folders=[],
        version=1,
        level=None,
        links=[],
        folder_uids=[],
    )


strm = team("strm", "Streaming", ["STREAMING"], ["Appchi - streaming"])
checkout = team("checkout", "Checkout", ["CHECKOUT"], ["Appchi - checkout"])
ops = team("ops", "Cloud Ops", [" CLOUD-OPS ", "SHARED"], ["Appchi - cloud-ops", "Appchi - x"])
dops = team("dops", "Data Ops", ["SHARED"], ["Appchi - data-ops"])
ops_link = LinkedTeam(ops, ())
ops_kafka = LinkedTeam(ops, ("kafka",))
dops_flink = LinkedTeam(dops, ("flink",))
ops_without_v2 = LinkedTeam(team("ops", "Cloud Ops", ["CLOUD-OPS"], []), ())


def test_own_operator_stays_as_today() -> None:
    assert copy_operator(strm, {"operator": "STREAMING"}, [ops_link]) == "Appchi - streaming"


def test_rule_with_the_lvl2_operator_gets_the_lvl2_v2_operator() -> None:
    assert copy_operator(strm, {"operator": "CLOUD-OPS"}, [ops_link]) == "Appchi - cloud-ops"
    assert copy_operator(strm, {"operator": " CLOUD-OPS "}, [ops_link]) == "Appchi - cloud-ops"


def test_operators_compare_exactly_after_trimming() -> None:
    assert copy_operator(strm, {"operator": "cloud-ops"}, [ops_link]) == "Appchi - streaming"


def test_unknown_or_missing_operator_is_as_today() -> None:
    assert copy_operator(strm, {}, [ops_link]) == "Appchi - streaming"
    assert copy_operator(strm, {"operator": "NOBODY"}, [ops_link]) == "Appchi - streaming"


def test_two_lvl2_teams_map_it_application_decides() -> None:
    labels = {"operator": "SHARED", "application": "flink"}
    assert copy_operator(strm, labels, [ops_kafka, dops_flink]) == "Appchi - data-ops"


def test_two_map_it_and_no_application_first_by_name() -> None:
    assert copy_operator(strm, {"operator": "SHARED"}, [dops_flink, ops_kafka]) == (
        "Appchi - cloud-ops"
    )


def test_lvl2_team_without_a_v2_operator_is_no_operator() -> None:
    with pytest.raises(ApiError) as e:
        copy_operator(strm, {"operator": "CLOUD-OPS"}, [ops_without_v2])
    assert (e.value.status, e.value.error) == (400, "no_operator")


def test_team_without_a_v2_operator_is_no_operator() -> None:
    with pytest.raises(ApiError) as e:
        copy_operator(team("bare", "Bare", [], []), {}, [])
    assert e.value.error == "no_operator"


def test_unlinked_team_is_unchanged() -> None:
    assert copy_operator(checkout, {"operator": "CLOUD-OPS"}, []) == "Appchi - checkout"
