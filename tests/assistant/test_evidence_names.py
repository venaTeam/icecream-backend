"""Loose label-name matching in three layers (spec Addendum 8)."""

from __future__ import annotations

import pytest

from icecream.assistant.evidence.names import (
    best_key,
    match_label,
    normalise,
    template_for,
    template_key,
    words,
)


@pytest.mark.parametrize(
    ("field", "key", "layer", "word"),
    [
        ("node_name", "node_name", "exact", "node_name"),
        ("node_name", "node_Name", "normalised", "nodename"),
        ("node_name", "nodeName", "normalised", "nodename"),
        ("node_name", "node-name", "normalised", "nodename"),
        ("node_name", "hostName", "normalised", "hostname"),
        ("site", "data_center", "normalised", "datacenter"),
        ("environment", "Env", "normalised", "env"),
        ("node_name", "k8s_node", "word", "node"),
        ("node_name", "serverName", "word", "server"),
        ("site", "aws_region", "word", "region"),
        ("site", "clusterName", "word", "cluster"),
        ("environment", "deploy_env", "word", "env"),
        ("application", "appName", "word", "app"),
        ("application", "service_name", "word", "service"),
        ("application", "k8s_namespace", "word", "namespace"),
        ("component", "topicName", "word", "topic"),
        ("component", "queue_name", "word", "queue"),
        ("component", "db_instance", "word", "db"),
        # camelCase splits nodeNmae into "node" + "nmae": the word layer catches it first.
        ("node_name", "nodeNmae", "word", "node"),
        ("node_name", "nodenmae", "typo", "nodename"),
        ("node_name", "hsotname", "typo", "hostname"),
    ],
)
def test_spec_examples(field: str, key: str, layer: str, word: str) -> None:
    found = match_label(field, key)
    assert found is not None
    assert (found.layer, found.word) == (layer, word)


@pytest.mark.parametrize(
    ("field", "key"), [("application", "team"), ("environment", "evn"), ("site", "severity")]
)
def test_no_match(field: str, key: str) -> None:
    assert match_label(field, key) is None


def test_qualifier_words_stop_a_word_match() -> None:
    # job_count, app_version, application_owner describe something about the thing.
    for field, key in [
        ("application", "job_count"),
        ("application", "app_version"),
        ("application", "application_owner"),
        ("node_name", "host_type"),
        ("site", "time_zone"),
    ]:
        assert match_label(field, key) is None, (field, key)


def test_layers_rank_exact_over_typo() -> None:
    assert best_key("node_name", ["nodes", "hsotname", "k8s_node", "nodeName"]) is not None
    key, found = best_key("node_name", ["hsotname", "k8s_node", "nodeName"])  # type: ignore[misc]
    assert (key, found.layer) == ("nodeName", "normalised")
    key, found = best_key("node_name", ["hsotname", "k8s_node"])  # type: ignore[misc]
    assert (key, found.layer) == ("k8s_node", "word")
    key, found = best_key("node_name", ["instance", "host"])  # type: ignore[misc]
    assert key == "host"  # same layer: the key word order decides (host before instance)


def test_normalise_and_words() -> None:
    assert normalise("Node_Name-x.y z") == "nodenamexyz"
    assert words("k8sNodeName_v2") == ["k8s", "node", "name", "v2"]
    assert words("HTTPServer") == ["http", "server"]


def test_template_forms() -> None:
    assert template_for("dc") == "{{ $labels.dc }}"
    assert template_for("node-name") == '{{ index $labels "node-name" }}'
    assert template_key("{{ $labels.dc }}") == "dc"
    assert template_key('{{ index $labels "node-name" }}') == "node-name"
    assert template_key('{{ index $labels "a" }}{{ x }}') is None
    assert template_key("{{$labels.dc}}") is None
    assert template_key('{{ index $labels "a b" }}') is None


def test_one_label_two_fields() -> None:
    assert match_label("component", "db_host") is not None
    assert match_label("node_name", "db_host") is not None


@pytest.mark.parametrize("key", ['a"}} {{ .Values', "a b", 'x" }}', "", "a\nb"])
def test_unsafe_keys_get_no_template(key: str) -> None:
    assert template_for(key) is None
