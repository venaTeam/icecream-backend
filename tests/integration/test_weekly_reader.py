"""WeeklyReader on a real SQL Server: the published weeks, and an alert read as groups.

Rows are written and removed by the `icecream-it-` prefix, as in test_rules_route.py.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from alerts_bi_shared.db.connection import WebDatabasePool

from icecream.states import Bit
from icecream.weekly import RuleGroup, WeeklyReader, WeekNotFound, label_of
from tests.integration.test_rules_route import (
    PREFIX,
    WEEK_1,
    WEEK_2,
    alert,
    make_team,
    pool,  # noqa: F401 (a fixture)
    publish,
    sql_settings,  # noqa: F401 (a fixture)
)

pytestmark = pytest.mark.integration


@pytest.fixture
def reader(pool: WebDatabasePool) -> WeeklyReader:  # noqa: F811
    return WeeklyReader(pool)


def test_weeks_newest_first_and_a_withdrawn_one_left_out(
    pool: WebDatabasePool,  # noqa: F811
    reader: WeeklyReader,
) -> None:
    team_id, other = make_team(pool, "Icecream IT W1"), make_team(pool, "Icecream IT W2")
    publish(pool, team_id, "r-old", WEEK_1, [])
    publish(pool, team_id, "r-new", WEEK_2, [])
    publish(pool, team_id, "r-gone", datetime(2026, 12, 7), [], withdrawn=True)
    publish(pool, other, "r-other", datetime(2026, 12, 14), [])

    weeks = reader.weeks(team_id)

    assert [w.run_id for w in weeks] == [f"{PREFIX}r-new", f"{PREFIX}r-old"]
    assert [w.key for w in weeks] == [date(2026, 11, 30), date(2026, 11, 23)]
    assert weeks[0].window_end == WEEK_2 and weeks[0].window_start == datetime(2026, 11, 23)
    assert reader.weeks(f"{PREFIX}nobody") == []


def test_week_by_key_or_the_latest(pool: WebDatabasePool, reader: WeeklyReader) -> None:  # noqa: F811
    team_id = make_team(pool, "Icecream IT W3")
    assert reader.week(team_id, None) is None  # no week yet
    with pytest.raises(WeekNotFound):
        reader.week(team_id, date(2026, 11, 30))
    publish(pool, team_id, "k-old", WEEK_1, [])
    publish(pool, team_id, "k-new", WEEK_2, [])

    latest = reader.week(team_id, None)
    assert latest is not None and latest.run_id == f"{PREFIX}k-new"
    older = reader.week(team_id, date(2026, 11, 23))
    assert older is not None and older.run_id == f"{PREFIX}k-old"
    with pytest.raises(WeekNotFound):
        reader.week(team_id, date(2026, 11, 24))
    with pytest.raises(WeekNotFound):
        reader.week(f"{PREFIX}nobody", date(2026, 11, 30))


def test_groups_are_counted_in_sql(pool: WebDatabasePool, reader: WeeklyReader) -> None:  # noqa: F811
    team_id = make_team(pool, "Icecream IT W4")
    publish(
        pool,
        team_id,
        "g-run",
        WEEK_2,
        [
            *alert("a", Bit.HEARTBEAT, n=3),
            *alert("a", Bit.HEARTBEAT, checked=False),
            *alert("a", 0, app="other"),
            *alert("b", 0, cycles=None),
            *alert("b", 0, cycles=3),
            *alert("b", 0, schema="v2"),
            *alert(None, Bit.STUCK),
        ],
    )

    groups = reader.rule_groups(f"{PREFIX}g-run")

    assert sorted(groups, key=lambda g: (g.rule_uid or "", g.schema, g.mask, g.checked)) == [
        RuleGroup(None, "v1", int(Bit.STUCK), True, 1, 2, 5),
        RuleGroup(f"{PREFIX}a", "v1", 0, True, 1, 2, 5),
        RuleGroup(f"{PREFIX}a", "v1", int(Bit.HEARTBEAT), False, 1, 2, 5),
        RuleGroup(f"{PREFIX}a", "v1", int(Bit.HEARTBEAT), True, 3, 6, 15),
        RuleGroup(f"{PREFIX}b", "v1", 0, True, 2, None, 10),  # a cycle count is missing
        RuleGroup(f"{PREFIX}b", "v2", 0, True, 1, 2, 5),
    ]
    only = reader.rule_groups(f"{PREFIX}g-run", "other")
    assert [(g.rule_uid, g.alerts) for g in only] == [(f"{PREFIX}a", 1)]
    assert reader.rule_groups(f"{PREFIX}nothing") == []


def test_the_latest_and_the_chosen_week(pool: WebDatabasePool, reader: WeeklyReader) -> None:  # noqa: F811
    team_id = make_team(pool, "Icecream IT W5")
    assert reader.latest_and_chosen_groups(team_id, None) == ([], [], None)
    with pytest.raises(WeekNotFound):
        reader.latest_and_chosen_groups(team_id, date(2026, 11, 30))
    publish(pool, team_id, "c-old", WEEK_1, alert("a", 0, n=7))
    publish(pool, team_id, "c-new", WEEK_2, alert("a", Bit.STUCK, n=2))

    latest, chosen, week = reader.latest_and_chosen_groups(team_id, None)
    assert latest == chosen and [g.alerts for g in latest] == [2]
    assert week == reader.week(team_id, None)
    latest, chosen, week = reader.latest_and_chosen_groups(team_id, date(2026, 11, 23))
    assert [g.alerts for g in latest] == [2] and [g.alerts for g in chosen] == [7]
    assert week == reader.week(team_id, date(2026, 11, 23))  # the week the groups are of
    assert reader.latest_and_chosen_groups(team_id, date(2026, 11, 30))[1] == latest


def test_a_rules_alerts_most_events_first(pool: WebDatabasePool, reader: WeeklyReader) -> None:  # noqa: F811
    team_id = make_team(pool, "Icecream IT W6")
    publish(
        pool,
        team_id,
        "a-run",
        WEEK_2,
        [
            *alert("a", 0, events=3, message="sk-MESSAGE", component="db"),
            *alert("a", Bit.STUCK, events=9, checked=False, cycles=None, schema="v2"),
            *alert("b", 0, events=50),
        ],
    )
    publish(pool, team_id, "a-gone", WEEK_1, alert("a", 0, events=99), withdrawn=True)

    found = reader.rule_alerts(f"{PREFIX}a-run", f"{PREFIX}a")

    assert [a.events for a in found] == [9, 3]
    first, second = found
    assert (first.alert_schema, first.problem_mask, first.checked, first.cycles) == (
        "v2",
        int(Bit.STUCK),
        False,
        None,
    )
    assert (second.message, second.component, second.application) == ("sk-MESSAGE", "db", "app")
    assert (
        len(first.alert_id) == 64
        and int(first.alert_id, 16) >= 0
        and first.alert_id != second.alert_id
    )
    assert first.run_id == f"{PREFIX}a-run" and first.rule_uid == f"{PREFIX}a"
    assert (first.window_start, first.window_end) == (datetime(2026, 11, 23), WEEK_2)
    assert (first.active_seconds, first.node_name, first.severity, first.rule_url) == (None,) * 4
    assert first.first_seen == datetime(2026, 12, 1, 9, 0) == first.last_seen
    assert not hasattr(first, "team_id")
    assert "sk-MESSAGE" not in repr(second)  # a message never reaches a log by its repr
    assert reader.rule_alerts(f"{PREFIX}a-run", f"{PREFIX}nothing") == []
    assert reader.rule_alerts(f"{PREFIX}a-gone", f"{PREFIX}a") == []  # withdrawn


def _at(rows: list[dict[str, object]], day: int) -> list[dict[str, object]]:
    return [{**row, "last_seen": datetime(2026, 11, day, 9, 0)} for row in rows]


def test_rule_with_two_applications_sits_under_its_newest_alert(
    pool: WebDatabasePool,  # noqa: F811
    reader: WeeklyReader,
) -> None:
    """A rule is labelled once, by the message, application and component of its newest alert."""
    team_id = make_team(pool, "Icecream IT W-labels")
    publish(
        pool,
        team_id,
        "labels",
        WEEK_2,
        [
            *_at(alert("kafka-broker-down", app="orders-consumer", message="Old text"), 24),
            *_at(
                alert(
                    "kafka-broker-down",
                    app="payments-api",
                    component="broker",
                    message="Broker down",
                ),
                28,
            ),
            *_at(alert("orders-consumer-lag", schema="v2", component="consumer"), 26),
            *alert(None, message="no rule"),
        ],
    )
    run_id = f"{PREFIX}labels"

    broker_uid, lag_uid = f"{PREFIX}kafka-broker-down", f"{PREFIX}orders-consumer-lag"
    labels = reader.rule_labels(run_id, [broker_uid, lag_uid, f"{PREFIX}quiet", broker_uid.upper()])

    broker = labels[f"{PREFIX}kafka-broker-down"]
    assert (broker.application, broker.component, broker.message, broker.alert_schema) == (
        "payments-api",
        "broker",
        "Broker down",
        "v1",
    )
    # Only the uids asked for that fired, compared in binary: another case is another rule.
    assert set(labels) == {broker_uid, lag_uid}
    assert set(reader.rule_labels(run_id, [lag_uid])) == {lag_uid}
    # A trailing space is another rule too, though `=` ignores it.
    assert reader.rule_labels(run_id, [f"{lag_uid} ", broker_uid.upper()]) == {}
    assert reader.rule_labels(run_id, []) == {}
    assert reader.rule_labels(f"{PREFIX}no-such-run", [broker_uid]) == {}


def test_empty_message_labels_the_rule_by_uid(
    pool: WebDatabasePool,  # noqa: F811
    reader: WeeklyReader,
) -> None:
    team_id = make_team(pool, "Icecream IT W-blank")
    publish(pool, team_id, "blank", WEEK_2, alert("orders-consumer-lag", message="  "))

    uid = f"{PREFIX}orders-consumer-lag"
    label = reader.rule_labels(f"{PREFIX}blank", [uid])[uid]

    assert label_of(label) == f"{PREFIX}orders-consumer-lag"
