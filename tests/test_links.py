"""The rules of an LVL3 team's links to LVL2 teams: no database."""

from __future__ import annotations

from typing import Any

import pytest

from icecream.contract.models import Level, Team, TeamIn, TeamLink, TeamLinkIn
from icecream.errors import ApiError
from icecream.links import (
    NEED_APPLICATIONS,
    ONE_TEAM_PER_APPLICATION,
    LinkedTeam,
    changes_level_or_links,
    clean_links,
    covers,
    owner_of,
)
from icecream.teams import TeamRecord

LEVELS: dict[str, Level | None] = {"ops": "L2", "dops": "L2", "strm": "L3", "none": None}


def refusal(level: Level | None, links: list[TeamLinkIn], own_id: str = "strm") -> ApiError:
    with pytest.raises(ApiError) as caught:
        clean_links(level, links, LEVELS, own_id)
    assert (caught.value.status, caught.value.error) == (422, "invalid_request")
    return caught.value


def test_one_link_may_have_no_applications() -> None:
    cleaned = clean_links("L3", [TeamLinkIn(team_id="ops")], LEVELS, "strm")

    assert cleaned[0].applications == []


def test_two_links_each_need_applications() -> None:
    error = refusal(
        "L3", [TeamLinkIn(team_id="ops"), TeamLinkIn(team_id="dops", applications=["flink"])]
    )

    assert error.fields == {"links": NEED_APPLICATIONS}
    assert NEED_APPLICATIONS == "With more than one LVL2 team, list the applications for each."


def test_an_application_goes_to_one_team_ignoring_case() -> None:
    error = refusal(
        "L3",
        [
            TeamLinkIn(team_id="ops", applications=["kafka"]),
            TeamLinkIn(team_id="dops", applications=["flink", " Kafka "]),
        ],
    )

    assert error.fields is not None
    assert "Kafka is listed for two LVL2 teams" in error.fields["links"]
    assert error.fields["links"] == ONE_TEAM_PER_APPLICATION.format(name="Kafka")


def test_an_application_twice_in_one_link_is_kept_once() -> None:
    link = TeamLinkIn(team_id="ops", applications=["Kafka", " kafka ", "Flink"])

    assert clean_links("L3", [link], LEVELS, "strm")[0].applications == ["Kafka", "Flink"]


@pytest.mark.parametrize(
    ("level", "target"),
    [("L2", "dops"), ("L3", "strm"), ("L3", "none"), (None, "ops"), ("L3", "nobody")],
)
def test_links_only_from_l3_to_l2(level: Level | None, target: str) -> None:
    assert refusal(level, [TeamLinkIn(team_id=target)], "x").fields == {
        "links": "Some fields are not valid."
    }


def test_a_team_does_not_link_to_itself() -> None:
    refusal("L3", [TeamLinkIn(team_id="ops")], own_id="ops")


def test_the_same_team_twice_is_refused() -> None:
    refusal(
        "L3",
        [
            TeamLinkIn(team_id="ops", applications=["a"]),
            TeamLinkIn(team_id="ops", applications=["b"]),
        ],
    )


def test_names_are_trimmed_and_empty_ones_dropped() -> None:
    link = TeamLinkIn(team_id="ops", applications=[" kafka ", ""])

    assert clean_links("L3", [link], LEVELS, "strm")[0].applications == ["kafka"]


@pytest.mark.parametrize("level", ["L2", "L3", None])
def test_no_links_is_always_fine(level: Level | None) -> None:
    assert clean_links(level, [], LEVELS, "x") == []


# Whether a save changes the level or the links: only an admin may.

OPS = TeamLink(team_id="ops", name="Ops", level="L2", applications=["kafka"])


def stored(level: Level | None, links: list[TeamLink]) -> Team:
    return Team(
        team_id="strm",
        name="Streaming",
        v1_operators=[],
        v2_operators=[],
        folders=[],
        version=1,
        level=level,
        links=links,
    )


def body(**fields: Any) -> TeamIn:
    return TeamIn(
        **{"name": "Streaming", "v1_operators": [], "v2_operators": [], "folders": [], **fields}
    )


def test_a_save_that_sends_neither_changes_nothing() -> None:
    assert not changes_level_or_links(body(), stored("L3", [OPS]))


def test_the_same_level_and_links_sent_back_change_nothing() -> None:
    same = body(level="L3", links=[{"team_id": "ops", "applications": [" kafka ", ""]}])

    assert not changes_level_or_links(same, stored("L3", [OPS]))


def test_another_level_or_other_links_are_a_change() -> None:
    current = stored("L3", [OPS])

    assert changes_level_or_links(body(level="L2"), current)
    assert changes_level_or_links(body(level=None), current)
    assert changes_level_or_links(body(links=[]), current)
    assert changes_level_or_links(body(links=[{"team_id": "dops"}]), current)


def test_a_new_team_with_a_level_or_a_link_is_a_change() -> None:
    assert not changes_level_or_links(body(level=None, links=[]), None)
    assert changes_level_or_links(body(level="L2"), None)
    assert changes_level_or_links(body(links=[{"team_id": "ops"}]), None)


def test_the_links_of_an_l2_team_are_not_its_to_send() -> None:
    current = stored(
        "L2", [TeamLink(team_id="strm", name="Streaming", level="L3", applications=[])]
    )

    assert not changes_level_or_links(body(links=[]), current)
    assert changes_level_or_links(body(links=[{"team_id": "strm"}]), current)


def _linked(team_id: str, name: str, folders: list[str]) -> LinkedTeam:
    record = TeamRecord(
        team_id=team_id,
        name=name,
        v1_operators=[],
        v2_operators=[],
        folders=[],
        version=1,
        level="L3",
        links=[],
        folder_uids=folders,
    )
    return LinkedTeam(record, ())


def test_covers_ignores_case_and_spaces() -> None:
    assert covers(["kafka"], {"application": " Kafka "})
    assert not covers(["kafka"], {"application": "flink"})


def test_no_application_label_matches_only_an_unfiltered_link() -> None:
    assert covers([], {}) and not covers(["kafka"], {})


def test_owner_is_first_by_name_when_two_list_the_folder() -> None:
    zeta = _linked("z", "zeta streaming", ["f1"])
    alpha = _linked("a", "Alpha Streaming", ["f1", "f2"])
    other = _linked("o", "Aaa Other", ["f3"])

    assert owner_of("f1", [zeta, alpha, other]) == alpha
    assert owner_of("f3", [zeta, alpha, other]) == other
    assert owner_of("f9", [zeta, alpha, other]) is None
