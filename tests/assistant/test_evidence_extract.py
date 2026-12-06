"""Evidence about a V1 rule: its own labels, its query's series labels, and its texts."""

from __future__ import annotations

import pytest

from icecream.assistant.evidence.extract import (
    LabelStats,
    is_http_url,
    label_refs,
    rule_texts,
    series_evidence,
    v1_carry,
)
from tests.assistant.helpers import SCHEMA, SCHEMA_A7, eval_result


def test_object_carries_over_to_component() -> None:
    assert v1_carry({"object": "db"}, SCHEMA)["component"] == ("object", "db")


def test_same_name_label_carries_over() -> None:
    assert v1_carry({"site": "tlv"}, SCHEMA)["site"] == ("site", "tlv")


def test_empty_v1_value_is_not_carried() -> None:
    assert "component" not in v1_carry({"object": " "}, SCHEMA)


def test_own_component_label_wins_over_object() -> None:
    assert v1_carry({"object": "db", "component": "api"}, SCHEMA)["component"] == (
        "component",
        "api",
    )


def test_condition_series_labels_counted() -> None:
    q = series_evidence(
        eval_result(condition="C", series=[{"dc": "tlv", "host": "a"}, {"dc": "hfa", "host": "b"}]),
        "C",
    )
    assert q is not None
    assert q.series_count == 2
    assert q.labels["dc"] == LabelStats(present_on=2, values=["hfa", "tlv"])


def test_values_most_common_first() -> None:
    q = series_evidence(
        eval_result(condition="C", series=[{"dc": "tlv"}, {"dc": "hfa"}, {"dc": "tlv"}]),
        "C",
    )
    assert q is not None and q.labels["dc"].values == ["tlv", "hfa"]


def test_name_dropped() -> None:
    q = series_evidence(
        eval_result(condition="C", series=[{"__name__": "up", "team": "x", "dc": "tlv"}]), "C"
    )
    assert q is not None and set(q.labels) == {"team", "dc"}


def test_a_series_label_is_kept_whatever_the_rule_labels_hold() -> None:
    # The rule's own `site: kafka-eu` is not in the preview, so the series keep their own values.
    q = series_evidence(
        eval_result(condition="C", series=[{"site": "kafka-eu"}, {"site": "kafka-us"}]), "C"
    )
    assert q is not None and q.labels["site"] == LabelStats(
        present_on=2, values=["kafka-eu", "kafka-us"]
    )


def test_label_missing_on_some_series() -> None:
    q = series_evidence(eval_result(condition="C", series=[{"dc": "tlv"}, {"host": "b"}]), "C")
    assert q is not None
    assert q.series_count == 2 and q.labels["dc"].present_on == 1


def test_other_refid_labels_are_query_only() -> None:
    q = series_evidence(eval_result(condition="C", series=[{}], other={"A": [{"dc": "tlv"}]}), "C")
    assert q is not None
    assert "dc" not in q.labels and q.query_only["dc"].values == ["tlv"]


def test_classic_condition_gives_no_template() -> None:
    q = series_evidence(
        eval_result(condition="C", series=[None], other={"A": [{"dc": "tlv"}, {"dc": "tlv"}]}),
        "C",
    )
    assert q is not None
    assert q.labels == {}
    assert q.query_only["dc"] == LabelStats(present_on=2, values=["tlv"])


def test_no_frames_is_none() -> None:
    assert series_evidence({"results": {}}, "C") is None
    assert series_evidence({"results": {"C": {"frames": []}}}, "C") is None


def test_values_capped_at_20_and_keys_at_50() -> None:
    many_values = [{"dc": f"d{i:02}"} for i in range(30)]
    q = series_evidence(eval_result(condition="C", series=many_values), "C")
    assert q is not None and len(q.labels["dc"].values) == 20
    many_keys = [{f"k{i:02}": "v" for i in range(60)}]
    q = series_evidence(eval_result(condition="C", series=many_keys), "C")
    assert q is not None and len(q.labels) == 50


def test_texts_include_title_and_annotations_capped() -> None:
    texts = rule_texts(
        {
            "title": "[TLV] checkout down",
            "annotations": {"summary": "s" * 3000, "description": "d", "empty": " "},
        }
    )
    assert next(iter(texts)) == "title"
    assert "empty" not in texts
    assert sum(len(t) for t in texts.values()) <= 2000


def test_label_refs_both_forms() -> None:
    assert label_refs({"message": "Site {{ $labels.dc }} {{ .Labels.host }} {{$labels.dc}}"}) == [
        "dc",
        "host",
    ]


def test_expression_frames_have_no_time_field() -> None:
    """Reduce and threshold steps answer one number field per frame, with no time column
    (as Grafana 12.3's /api/v1/eval does)."""

    def number(ref: str, labels: dict[str, str]) -> dict:
        return {
            "schema": {"fields": [{"name": ref, "type": "number", "labels": labels}]},
            "data": {"values": [[1.0]]},
        }

    result = {
        "results": {
            "A": {
                "frames": [
                    {
                        "schema": {
                            "fields": [
                                {"name": "time", "type": "time"},
                                {"name": "load", "type": "number", "labels": {"dc": "dc0"}},
                            ]
                        },
                        "data": {"values": [[1], [2.0]]},
                    }
                ]
            },
            "C": {"frames": [number("C", {"dc": "dc0"}), number("C", {"dc": "dc1"})]},
        }
    }
    q = series_evidence(result, "C")
    assert q is not None
    assert q.series_count == 2
    assert q.labels["dc"] == LabelStats(present_on=2, values=["dc0", "dc1"])


def test_texts_put_message_first_and_skip_internal_annotations() -> None:
    texts = rule_texts(
        {
            "title": "t",
            "annotations": {
                "description": "d" * 3000,
                "__dashboardUid__": "abc",
                "summary": "[TLV] down",
                "message": "site tlv",
            },
        }
    )
    assert list(texts)[:3] == ["title", "message", "summary"]
    assert "__dashboardUid__" not in texts
    assert texts["summary"] == "[TLV] down"


def test_evidence_json_leads_with_texts_and_fits_the_budget() -> None:
    import json

    from icecream.assistant.evidence.extract import Evidence, evidence_json

    many = [{f"k{k:02}": f"value-{s}-{k}-" + "x" * 30 for k in range(40)} for s in range(40)]
    for s in many:
        s["dc"] = "tlv"
    q = series_evidence(eval_result(condition="C", series=many), "C")
    texts = {"title": "[TLV] checkout down"}
    ev = Evidence(
        rule_uid="r1",
        v1_labels={},
        query=q,
        query_unavailable=None,
        texts=texts,
        label_refs=[],
    )
    data = evidence_json(ev)
    keys = list(data)
    assert keys.index("texts") < keys.index("query")
    assert len(json.dumps(data)) <= 9000
    assert data["query"]["labels"]["dc"]["values"] == ["tlv"]
    assert all(len(stats["values"]) <= 5 for stats in data["query"]["labels"].values())


# Addendum 7


def test_runbook_carried_from_any_case_annotation() -> None:
    carried = v1_carry({}, SCHEMA_A7, {"RunbookURL": "https://wiki.example/rb"})
    assert carried["Runbook_url"] == ("RunbookURL", "https://wiki.example/rb")


@pytest.mark.parametrize("url", ["see wiki", "javascript:alert(1)", "ftp://x/y", "https://"])
def test_runbook_must_be_http_url(url: str) -> None:
    assert "Runbook_url" not in v1_carry({}, SCHEMA_A7, {"runbook_url": url})
    assert not is_http_url(url)


def test_node_name_and_severity_carried() -> None:
    carried = v1_carry({"node_name": "db-01", "severity": "crit"}, SCHEMA_A7)
    assert carried["node_name"] == ("node_name", "db-01")
    assert carried["severity"] == ("severity", "crit")


@pytest.mark.parametrize("url", ["http://a b", "https://wiki.example/x\ny", "https:// wiki"])
def test_http_url_rejects_whitespace(url: str) -> None:
    assert not is_http_url(url)


# Addendum 8

from icecream.assistant.evidence.extract import impact_line, query_filters  # noqa: E402


def test_loose_v1_labels() -> None:
    carried = v1_carry({"nodeName": "db-01", "Env": "prod", "db_name": "orders"}, SCHEMA_A7)
    assert carried["node_name"] == ("nodeName", "db-01")
    assert carried["environment"] == ("Env", "prod")
    assert carried["component"] == ("db_name", "database")  # a part word gives the part's name


def test_exact_v1_label_beats_a_loose_one() -> None:
    carried = v1_carry({"node_name": "a", "hostName": "b"}, SCHEMA_A7)
    assert carried["node_name"] == ("node_name", "a")


def test_query_filters_exact_only() -> None:
    def rule(*exprs: str) -> dict:
        return {"data": [{"model": {"expr": e}} for e in exprs]}

    got = query_filters(
        rule(
            'sum(rate(http_requests_total{env="prod", job=~"api.*", dc!="x", zone!~"y", app="$app", svc="{{x}}"}[5m]))'
        )
    )
    assert got == {"env": "prod"}
    assert query_filters(rule('up{env="prod"}', 'up{env="dev"}')) == {}
    assert query_filters(rule('up{env="prod"}', 'down{env="prod", region="eu"}')) == {
        "env": "prod",
        "region": "eu",
    }
    assert query_filters({"data": [{"model": {"scenarioId": "random_walk"}}]}) == {}


def test_impact_line_found() -> None:
    assert impact_line({"title": "t", "description": "Lag.\nImpact: checkout is slow\nmore"}) == (
        "description",
        "checkout is slow",
    )
    assert impact_line({"summary": "no impact here"}) is None


def test_distinct_count() -> None:
    many = [{"dc": f"d{i:02}"} for i in range(30)]
    q = series_evidence(eval_result(condition="C", series=many), "C")
    assert q is not None and q.labels["dc"].distinct == 30 and len(q.labels["dc"].values) == 20


def test_qualifier_words_block_a_loose_match() -> None:
    carried = v1_carry(
        {"application_owner": "alice", "app_version": "1.2", "host_type": "vm", "time_zone": "UTC"},
        SCHEMA_A7,
    )
    assert "application" not in carried and "node_name" not in carried and "site" not in carried


def _rule(*exprs: str) -> dict:
    return {"data": [{"model": {"expr": e}} for e in exprs]}


def test_query_filters_read_only_inside_selectors() -> None:
    # Text in a string argument (here a backtick string) outside {...} isn't a filter.
    expr = 'sum by (dc) (label_replace(rate(x{job="api"}[5m]), "x", `dc="tlv"`, "", ""))'
    assert query_filters(_rule(expr)) == {"job": "api"}


def test_query_filters_unescape_values() -> None:
    assert query_filters(_rule(r'up{path="a\"b", dc="tlv"}')) == {"path": 'a"b', "dc": "tlv"}


def test_a_key_with_another_matcher_anywhere_is_unsettled() -> None:
    assert query_filters(_rule('up{env="prod"}', 'down{env=~"dev|prod"}')) == {}
    assert query_filters(_rule('up{env="prod", env!="dev"}')) == {}
    assert query_filters(_rule('up{env="prod"}', 'down{dc="tlv"}')) == {"env": "prod", "dc": "tlv"}
