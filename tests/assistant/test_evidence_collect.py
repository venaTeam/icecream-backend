"""Collecting a rule's evidence: Grafana's rule preview and the rule's group, read with
Icecream's service account after the View check (the backend's)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import respx

from icecream.assistant.evidence import collect
from icecream.assistant.evidence.collect import rule_evidence
from icecream.assistant.evidence.extract import evidence_json
from icecream.assistant.grafana import AssistantGrafana
from tests.assistant.helpers import SCHEMA, SCHEMA_A7, eval_result
from tests.conftest import ADMIN_TOKEN, GRAFANA, grafana_rule

EVAL = f"{GRAFANA}/api/v1/eval"
GROUP = f"{GRAFANA}/api/v1/provisioning/folder/f1/rule-groups/g"

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def mock() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


@pytest.fixture
async def grafana() -> AsyncIterator[AssistantGrafana]:
    async with httpx.AsyncClient() as http:
        yield AssistantGrafana(http, GRAFANA, token=ADMIN_TOKEN, admin=True)


def v1_rule(**extra: Any) -> dict[str, Any]:
    rule = grafana_rule("o1", "[EU] checkout down")
    rule.update(
        condition="C",
        data=[{"refId": "A", "datasourceUid": "ds", "model": {"expr": "up"}}],
        labels={"team": "ops", "object": "db"},
        annotations={"summary": "Site {{ $labels.dc }} is down"},
        **extra,
    )
    return rule


def group(*rules: dict[str, Any]) -> dict[str, Any]:
    """The rule group as Grafana's provisioning API answers it."""
    return {"title": "g", "folderUid": "f1", "interval": 60, "rules": list(rules)}


async def test_preview_uses_the_service_account(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.get(GROUP).respond(json=group())
    route = mock.post(EVAL, headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}).respond(
        json=eval_result(condition="C", series=[{"dc": "eu-west", "team": "ops"}])
    )
    evidence = await rule_evidence(grafana, v1_rule(), schema=SCHEMA)
    assert route.called
    body = route.calls.last.request.read()
    assert b'"condition":"C"' in body.replace(b" ", b"")
    assert evidence.rule_uid == "o1"
    # The series' own labels, a `team` the rule also has as its own label included.
    assert evidence.query is not None and set(evidence.query.labels) == {"dc", "team"}
    assert evidence.query_unavailable is None
    assert evidence.v1_labels == {"component": ("object", "db")}
    assert evidence.texts["title"] == "[EU] checkout down"
    assert evidence.label_refs == ["dc"]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        # The service account refused (an admin 401/403 is GrafanaAdminAuthError).
        (httpx.Response(403, json={"message": "no"}), "forbidden"),
        (httpx.Response(401, json={"message": "no"}), "forbidden"),
        (httpx.Response(500, text="boom"), "error"),
        (httpx.Response(200, text="not json"), "error"),
        (httpx.Response(200, json={"results": {}}), "no_series"),
    ],
)
async def test_preview_failures_keep_the_rest(
    grafana: AssistantGrafana,
    mock: respx.MockRouter,
    answer: httpx.Response,
    reason: str,
) -> None:
    mock.get(GROUP).respond(json=group())
    mock.post(EVAL).mock(return_value=answer)
    evidence = await rule_evidence(grafana, v1_rule(), schema=SCHEMA)
    assert evidence.query is None and evidence.query_unavailable == reason
    assert evidence.v1_labels and evidence.texts


async def test_preview_timeout_is_reported(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.get(GROUP).respond(json=group())
    mock.post(EVAL).mock(side_effect=httpx.ReadTimeout("slow"))
    evidence = await rule_evidence(grafana, v1_rule(), schema=SCHEMA, timeout=0.5)
    assert evidence.query_unavailable == "timeout"


async def test_an_errored_query_is_reported_as_error(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.get(GROUP).respond(json=group())
    mock.post(EVAL).respond(
        json={"results": {"A": {"status": 400, "error": "bad query", "frames": []}}}
    )
    evidence = await rule_evidence(grafana, v1_rule(), schema=SCHEMA)
    assert evidence.query_unavailable == "error"


async def test_an_unexpected_failure_is_logged_without_its_text(
    grafana: AssistantGrafana,
    mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock.get(GROUP).respond(json=group())

    async def broken(*_args: Any) -> dict[str, Any]:
        raise RuntimeError("sk-LABEL-canary")

    monkeypatch.setattr(grafana, "eval_rule", broken)
    with caplog.at_level(logging.WARNING):
        evidence = await rule_evidence(grafana, v1_rule(), schema=SCHEMA)
    assert evidence.query_unavailable == "error"
    assert "sk-LABEL-canary" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


async def test_a_classic_condition_is_marked(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.get(GROUP).respond(json=group())
    mock.post(EVAL).respond(json={"results": {}})
    rule = v1_rule()
    rule["data"] = [
        {"refId": "A", "datasourceUid": "ds", "model": {"expr": "up"}},
        {"refId": "C", "datasourceUid": "__expr__", "model": {"type": "classic_conditions"}},
    ]
    evidence = await rule_evidence(grafana, rule, schema=SCHEMA)
    assert evidence.classic is True
    assert (await rule_evidence(grafana, v1_rule(), schema=SCHEMA)).classic is False


async def test_a_query_that_can_never_fire_is_marked(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.get(GROUP).respond(json=group())
    mock.post(EVAL).respond(json={"results": {}})
    live_rule = {**v1_rule(), "condition": "A"}
    rule = {
        **live_rule,
        "data": [{"refId": "A", "datasourceUid": "ds", "model": {"expr": "vector(0)"}}],
    }
    dead = await rule_evidence(grafana, rule, schema=SCHEMA)
    assert dead.query_can_never_fire is True
    assert evidence_json(dead)["query_can_never_fire"] is True
    live = await rule_evidence(grafana, live_rule, schema=SCHEMA)
    assert evidence_json(live)["query_can_never_fire"] is False


# Addendum 7: the application split, spelled as a V2 rule in the rule's group spells it.

V2_KAFKA = {
    **grafana_rule("v2", "Kafka lag"),
    "labels": {"component": "consumer group", "application": "Kafka", "site": "eu-west"},
    "annotations": {"message": "lag"},
}


def a7_rule(application: str) -> dict[str, Any]:
    rule = v1_rule()
    rule["labels"] = {"application": application}
    return rule


async def test_split_collected_and_application_not_carried(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    mock.get(GROUP).respond(json=group())
    ev = await rule_evidence(grafana, a7_rule("kafka-broker-3"), schema=SCHEMA_A7)
    assert ev.application_split is not None
    assert (ev.application_split.product, ev.application_split.part, ev.application_split.node) == (
        "kafka",
        "broker",
        "broker-3",
    )
    assert "application" not in ev.v1_labels


async def test_spelling_follows_a_v2_rule_in_the_group(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    v1_other = {**grafana_rule("x", "x"), "labels": {"application": "KAFKA"}}
    mock.get(GROUP).respond(json=group(V2_KAFKA, v1_other))
    ev = await rule_evidence(grafana, a7_rule("kafka-broker"), schema=SCHEMA_A7)
    assert ev.application_split is not None and ev.application_split.product == "Kafka"


@pytest.mark.parametrize("status", [404, 500, 403])
async def test_spelling_lookup_failure_falls_back(
    grafana: AssistantGrafana, mock: respx.MockRouter, status: int
) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    mock.get(GROUP).respond(status)
    ev = await rule_evidence(grafana, a7_rule("kafka-broker"), schema=SCHEMA_A7)
    assert ev.application_split is not None and ev.application_split.product == "kafka"


async def test_blocked_application_collected(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    mock.get(GROUP).respond(json=group())
    ev = await rule_evidence(grafana, a7_rule("Unknown"), schema=SCHEMA_A7)
    assert ev.blocked_application == "Unknown"
    assert "application" not in ev.v1_labels and ev.application_split is None


async def test_clean_application_still_carried(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    mock.get(GROUP).respond(json=group())
    ev = await rule_evidence(grafana, a7_rule("checkout"), schema=SCHEMA_A7)
    assert ev.v1_labels["application"] == ("application", "checkout")
    assert ev.application_split is None and ev.blocked_application is None


async def test_slow_spelling_lookup_falls_back(
    grafana: AssistantGrafana, mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(_folder: str, _group: str) -> list[dict[str, Any]]:
        await asyncio.sleep(5)
        return [V2_KAFKA]

    monkeypatch.setattr(collect, "SPELLING_TIMEOUT_S", 0.05)
    monkeypatch.setattr(grafana, "get_rule_group", slow)
    mock.post(EVAL).respond(json={"results": {}})
    ev = await rule_evidence(grafana, a7_rule("kafka-broker"), schema=SCHEMA_A7)
    assert ev.application_split is not None and ev.application_split.product == "kafka"


async def test_preview_has_a_hard_time_limit(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(2)
        return httpx.Response(200, json={"results": {}})

    mock.get(GROUP).respond(json=group())
    mock.post(EVAL).mock(side_effect=slow)
    ev = await rule_evidence(grafana, v1_rule(), schema=SCHEMA, timeout=0.1)
    assert ev.query_unavailable == "timeout"


async def test_spellings_read_only_the_group(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    every = mock.get(f"{GRAFANA}/api/v1/provisioning/alert-rules").respond(json=[V2_KAFKA])
    scoped = mock.get(GROUP).respond(json=group(V2_KAFKA))
    ev = await rule_evidence(grafana, a7_rule("kafka-broker"), schema=SCHEMA_A7)
    assert ev.application_split is not None and ev.application_split.product == "Kafka"
    assert not every.called and scoped.called


# Addendum 8: siblings, one group read


def sibling(uid: str, **labels: str) -> dict[str, Any]:
    base = {"component": "x1", "application": "checkout", "site": "eu-west"}
    return {
        **grafana_rule(uid, uid),
        "labels": {**base, **labels},
        "annotations": {"message": "lag is high"},
    }


def grouped(**labels: str) -> dict[str, Any]:
    rule = v1_rule()
    rule.update(ruleGroup="g", folderUID="f1", labels={"team": "ops", **labels})
    return rule


async def test_siblings_agree_and_count(grafana: AssistantGrafana, mock: respx.MockRouter) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    mock.get(GROUP).respond(json=group(sibling("s1"), sibling("s2"), {**grouped(), "uid": "o1"}))
    ev = await rule_evidence(grafana, grouped(), schema=SCHEMA_A7)
    assert ev.siblings["site"].value == "eu-west" and ev.siblings["site"].count == 2
    assert ev.siblings["site"].group == "g" and not ev.siblings["site"].template


async def test_siblings_disagree_offer_nothing(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    mock.get(GROUP).respond(json=group(sibling("s1"), sibling("s2", site="us-east")))
    ev = await rule_evidence(grafana, grouped(), schema=SCHEMA_A7)
    assert "site" not in ev.siblings and ev.siblings["application"].value == "checkout"


async def test_sibling_template_kept_with_flag(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    mock.get(GROUP).respond(json=group(sibling("s1", site="{{ $labels.dc }}")))
    ev = await rule_evidence(grafana, grouped(), schema=SCHEMA_A7)
    assert ev.siblings["site"].template and ev.siblings["site"].value == "{{ $labels.dc }}"


async def test_group_read_once(grafana: AssistantGrafana, mock: respx.MockRouter) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    route = mock.get(GROUP).respond(json=group(sibling("s1")))
    await rule_evidence(grafana, grouped(application="kafka-broker"), schema=SCHEMA_A7)
    assert route.call_count == 1


async def test_odd_sibling_templates_are_ignored(
    grafana: AssistantGrafana, mock: respx.MockRouter
) -> None:
    mock.post(EVAL).respond(json={"results": {}})
    odd = {"site": "{{ $labels.dc | toUpper }}", "application": "{{ $labels.job }}-svc"}
    mock.get(GROUP).respond(json=group(sibling("s1", **odd), sibling("s2", **odd)))
    ev = await rule_evidence(grafana, grouped(), schema=SCHEMA_A7)
    assert "site" not in ev.siblings and "application" not in ev.siblings
