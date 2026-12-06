"""A suggested value is accepted only when the rule's evidence backs it (spec Addendum 6)."""

from __future__ import annotations

from typing import Any

import pytest

from icecream.assistant.evidence.checks import TurnEvidence, check_evidence
from icecream.assistant.evidence.extract import Evidence, label_refs, series_evidence
from tests.assistant.helpers import SCHEMA, eval_result


def make_evidence(
    *,
    uid: str = "r1",
    v1: dict[str, tuple[str, str]] | None = None,
    series: list[dict[str, str] | None] | None = None,
    other: dict[str, list[dict[str, str] | None]] | None = None,
    texts: dict[str, str] | None = None,
) -> Evidence:
    query = (
        series_evidence(eval_result(condition="C", series=series, other=other), "C")
        if series is not None
        else None
    )
    texts = texts or {}
    return Evidence(
        rule_uid=uid,
        v1_labels=v1 or {},
        query=query,
        query_unavailable=None if query else "no_series",
        texts=texts,
        label_refs=label_refs(texts),
    )


def turn(
    *evidence: Evidence, known: dict[str, list[str]] | None = None, said: list[str] | None = None
) -> TurnEvidence:
    return TurnEvidence(
        by_rule={e.rule_uid: e for e in evidence}, known_values=known, user_texts=said or []
    )


def check(
    field: str, proposed: str, ev: Any, t: TurnEvidence, uid: str | None = "r1"
) -> tuple[dict | None, str | None]:
    return check_evidence(field, proposed, ev, uid, t, SCHEMA)


SITES = make_evidence(series=[{"dc": "tlv"}, {"dc": "hfa"}])


def test_evidence_is_required_for_evidence_fields() -> None:
    resolved, reason = check("site", "tlv", None, turn(SITES))
    assert resolved is None and reason is not None and "gather_evidence" in reason


def test_other_fields_need_no_evidence() -> None:
    assert check("message", "CPU high", None, turn()) == (None, None)


def test_unknown_source_is_rejected() -> None:
    assert check("site", "tlv", {"source": "guess"}, turn(SITES))[1]


# v1_label


def test_v1_label_accepted() -> None:
    ev = make_evidence(v1={"component": ("object", "db")})
    resolved, reason = check("component", "db", {"source": "v1_label", "label": "object"}, turn(ev))
    assert reason is None and resolved == {"source": "v1_label", "label": "object"}


def test_v1_label_with_other_value_rejected() -> None:
    ev = make_evidence(v1={"component": ("object", "db")})
    assert check("component", "api", {"source": "v1_label", "label": "object"}, turn(ev))[1]


# query: templates


def test_query_template_accepted_and_resolved() -> None:
    resolved, reason = check(
        "site", "{{ $labels.dc }}", {"source": "query", "label": "dc"}, turn(SITES)
    )
    assert reason is None
    assert resolved == {
        "source": "query",
        "label": "dc",
        "present_on": 2,
        "series_count": 2,
        "values": ["hfa", "tlv"],
        "distinct": 2,
        "match": {"layer": "exact", "word": "dc"},
    }


def test_template_accepted_when_the_v1_rule_has_its_own_label() -> None:
    # The template goes ahead of a V1 label's fixed value, the same key included (Yarin
    # 2026-12-06): the series keep their own values, so nothing refuses it.
    ev = make_evidence(
        v1={"site": ("site", "kafka-eu")}, series=[{"site": "kafka-eu"}, {"site": "kafka-us"}]
    )
    resolved, reason = check(
        "site", "{{ $labels.site }}", {"source": "query", "label": "site"}, turn(ev)
    )
    assert reason is None and resolved is not None and resolved["source"] == "query"
    assert resolved["values"] == ["kafka-eu", "kafka-us"]


def test_template_says_which_v1_label_it_replaces() -> None:
    # The card says it (Yarin 2026-12-06): the label and fixed value the V1 rule had for the
    # field, under the series label's own key or another (dc -> site).
    series = [{"site": "kafka-eu"}, {"site": "kafka-us"}]
    for v1 in ({"site": ("site", "kafka-eu")}, {"site": ("dc", "kafka-eu")}):
        resolved, _ = check(
            "site",
            "{{ $labels.site }}",
            {"source": "query", "label": "site"},
            turn(make_evidence(v1=v1, series=series)),
        )
        label, value = v1["site"]
        assert resolved is not None and resolved["replaces"] == {"label": label, "value": value}


def test_a_template_never_replaces_itself() -> None:
    # A V1 label that already holds the template: nothing was replaced.
    ev = make_evidence(v1={"site": ("site", "{{ $labels.site }}")}, series=[{"site": "kafka-eu"}])
    resolved, reason = check(
        "site", "{{ $labels.site }}", {"source": "query", "label": "site"}, turn(ev)
    )
    assert reason is None and resolved is not None and "replaces" not in resolved


def test_a_template_over_many_values_says_how_many_there_are() -> None:
    series = [{"site": f"kafka-{i}"} for i in range(7)]
    resolved, _ = check(
        "site",
        "{{ $labels.site }}",
        {"source": "query", "label": "site"},
        turn(make_evidence(series=series)),
    )
    assert resolved is not None
    assert len(resolved["values"]) == 5 and resolved["distinct"] == 7  # "+2 more" on the card


def test_template_has_no_replaces_without_a_v1_label() -> None:
    resolved, _ = check("site", "{{ $labels.dc }}", {"source": "query", "label": "dc"}, turn(SITES))
    assert resolved is not None and "replaces" not in resolved


def test_template_needs_the_label_on_every_series() -> None:
    ev = make_evidence(series=[{"dc": "tlv"}, {"host": "b"}])
    assert check("site", "{{ $labels.dc }}", {"source": "query", "label": "dc"}, turn(ev))[1]


def test_template_under_another_label_name_needs_a_text_reference() -> None:
    # Addendum 8: any key only when the rule's own texts reference it.
    ev = make_evidence(series=[{"loc_code": "tlv"}])
    _, reason = check(
        "site", "{{ $labels.loc_code }}", {"source": "query", "label": "loc_code"}, turn(ev)
    )
    assert reason == "label 'loc_code' isn't a name for site"
    ev = make_evidence(series=[{"loc_code": "tlv"}], texts={"summary": "{{ $labels.loc_code }}"})
    resolved, reason = check(
        "site", "{{ $labels.loc_code }}", {"source": "query", "label": "loc_code"}, turn(ev)
    )
    assert reason is None and resolved is not None


@pytest.mark.parametrize(
    "value",
    ["{{$labels.dc}}", "{{ $labels.dc }}x", "{{ $labels.dc }}{{ .Values }}", "{{ .Labels.dc }}"],
)
def test_only_the_exact_template_form_is_accepted(value: str) -> None:
    assert check("site", value, {"source": "query", "label": "dc"}, turn(SITES))[1]


def test_template_rejected_on_allowed_value_field() -> None:
    ev = make_evidence(series=[{"environment": "prod"}])
    assert check(
        "environment",
        "{{ $labels.environment }}",
        {"source": "query", "label": "environment"},
        turn(ev),
    )[1]


def test_template_from_a_message_ref_when_the_query_saw_nothing() -> None:
    ev = make_evidence(texts={"summary": "Site {{ $labels.dc }} is down"})
    resolved, reason = check(
        "site", "{{ $labels.dc }}", {"source": "query", "label": "dc"}, turn(ev)
    )
    assert reason is None and resolved == {"source": "message_ref", "label": "dc"}


def test_template_without_any_evidence_of_the_label_rejected() -> None:
    ev = make_evidence(texts={"summary": "down"})
    assert check("site", "{{ $labels.dc }}", {"source": "query", "label": "dc"}, turn(ev))[1]


# query: plain values


def test_plain_value_from_a_single_valued_label() -> None:
    ev = make_evidence(series=[None], other={"A": [{"dc": "tlv"}, {"dc": "tlv"}]})
    resolved, reason = check("site", "tlv", {"source": "query", "label": "dc"}, turn(ev))
    assert reason is None and resolved is not None and resolved["values"] == ["tlv"]


def test_plain_value_rejected_when_series_carry_several() -> None:
    _, reason = check("site", "tlv", {"source": "query", "label": "dc"}, turn(SITES))
    assert reason == (
        "the series carry several values; use the template, or put the best-fit value on the "
        "card as a draft and say which of the alert's values it comes from"
    )


def test_prefix_maps_prod_to_production() -> None:
    ev = make_evidence(series=[{"environment": "prod"}])
    resolved, reason = check(
        "environment", "production", {"source": "query", "label": "environment"}, turn(ev)
    )
    assert reason is None and resolved is not None and resolved["mapped_from"] == "prod"


def test_case_only_difference_is_same_value() -> None:
    ev = make_evidence(series=[None], other={"A": [{"dc": "TLV"}]})
    resolved, reason = check("site", "tlv", {"source": "query", "label": "dc"}, turn(ev))
    assert reason is None and resolved is not None


# message


TITLED = make_evidence(texts={"title": "[TLV]   checkout down", "summary": "env=prod"})


def test_message_quote_accepted() -> None:
    resolved, reason = check(
        "site", "tlv", {"source": "message", "quote": "[TLV] checkout"}, turn(TITLED)
    )
    assert reason is None
    assert resolved == {"source": "message", "quote": "[TLV] checkout", "text": "title"}


def test_quote_must_be_in_the_message() -> None:
    assert check("site", "tlv", {"source": "message", "quote": "[TLV] payments"}, turn(TITLED))[1]


def test_value_must_be_in_the_quote() -> None:
    assert check("site", "hfa", {"source": "message", "quote": "[TLV]"}, turn(TITLED))[1]


def test_message_value_mapped_for_allowed_field() -> None:
    resolved, reason = check(
        "environment", "production", {"source": "message", "quote": "env=prod"}, turn(TITLED)
    )
    assert reason is None and resolved is not None and resolved["mapped_from"] == "prod"


# user and known values


def test_user_quote_accepted() -> None:
    t = turn(SITES, said=["Please use   tlv for the site"])
    resolved, reason = check("site", "tlv", {"source": "user", "quote": "use tlv"}, t)
    assert reason is None and resolved == {"source": "user", "quote": "use tlv"}


def test_user_quote_must_be_what_the_user_said() -> None:
    assert check("site", "tlv", {"source": "user", "quote": "use tlv"}, turn(SITES, said=["hi"]))[1]


def test_known_values_needs_the_list_this_turn() -> None:
    assert check("site", "tlv", {"source": "known_values"}, turn(SITES))[1]
    t = turn(SITES, known={"site": ["tlv"]})
    assert check("site", "tlv", {"source": "known_values"}, t) == ({"source": "known_values"}, None)
    assert check("site", "hfa", {"source": "known_values"}, t)[1]


# turn and rule binding


def test_evidence_from_another_rule_is_rejected() -> None:
    other = make_evidence(uid="r2", series=[{"dc": "tlv"}])
    _, reason = check("site", "{{ $labels.dc }}", {"source": "query", "label": "dc"}, turn(other))
    assert reason == "gather_evidence for this rule first"


def test_rule_bound_source_without_rule_rejected() -> None:
    assert check(
        "site", "{{ $labels.dc }}", {"source": "query", "label": "dc"}, turn(SITES), uid=None
    )[1]


# Final review fixes


def test_v1_label_check_accepts_the_mapped_allowed_value() -> None:
    ev = make_evidence(v1={"environment": ("environment", "prod")})
    resolved, reason = check(
        "environment", "production", {"source": "v1_label", "label": "environment"}, turn(ev)
    )
    assert reason is None and resolved == {
        "source": "v1_label",
        "label": "environment",
        "mapped_from": "prod",
    }


def _failed(unavailable: str, *, classic: bool = False) -> Evidence:
    texts = {"summary": "Site {{ $labels.dc }} is down"}
    return Evidence(
        rule_uid="r1",
        v1_labels={},
        query=None,
        query_unavailable=unavailable,
        texts=texts,
        label_refs=label_refs(texts),
        classic=classic,
    )


@pytest.mark.parametrize("unavailable", ["timeout", "forbidden", "error"])
def test_message_ref_template_refused_when_the_preview_failed(unavailable: str) -> None:
    ev = _failed(unavailable)
    assert check("site", "{{ $labels.dc }}", {"source": "query", "label": "dc"}, turn(ev))[1]


def test_message_ref_template_refused_on_a_classic_condition() -> None:
    ev = _failed("no_series", classic=True)
    assert check("site", "{{ $labels.dc }}", {"source": "query", "label": "dc"}, turn(ev))[1]


def test_message_ref_template_allowed_when_no_series() -> None:
    ev = _failed("no_series")
    resolved, reason = check(
        "site", "{{ $labels.dc }}", {"source": "query", "label": "dc"}, turn(ev)
    )
    assert reason is None and resolved is not None


# Addendum 7

from icecream.assistant.evidence.application import split_application  # noqa: E402
from tests.assistant.helpers import SCHEMA_A7  # noqa: E402


def a7_evidence(
    *,
    application: str | None = None,
    blocked: str | None = None,
    v1: dict[str, tuple[str, str]] | None = None,
    texts: dict[str, str] | None = None,
    spellings: tuple[str, ...] = (),
) -> Evidence:
    texts = texts or {}
    return Evidence(
        rule_uid="r1",
        v1_labels=v1 or {},
        query=None,
        query_unavailable="no_series",
        texts=texts,
        label_refs=label_refs(texts),
        application_split=split_application(application, spellings) if application else None,
        blocked_application=blocked,
    )


def check7(field: str, value: str, ev: Any, e: Evidence, said: list[str] | None = None):  # type: ignore[no-untyped-def]
    return check_evidence(field, value, ev, "r1", turn(e, said=said), SCHEMA_A7)


SPLIT = {"source": "v1_label", "label": "application", "split": True}


def test_split_card_must_match_the_computed_spelling() -> None:
    e = a7_evidence(application="kafka-broker", spellings=("Kafka",))
    assert check7("application", "Kafka", SPLIT, e) == (
        {"source": "v1_split", "v1": "kafka-broker", "part": "broker"},
        None,
    )
    assert check7("application", "kafka", SPLIT, e)[1]


def test_split_component_and_node_accepted() -> None:
    e = a7_evidence(application="kafka-broker-3")
    assert check7("component", "broker", SPLIT, e)[1] is None
    assert check7("node_name", "broker-3", SPLIT, e)[1] is None
    assert check7("component", "topic", SPLIT, e)[1]
    assert check7("application", "kafka", SPLIT, a7_evidence(application="kafka"))[1]


def test_guide_source_only_for_severity() -> None:
    e = a7_evidence()
    assert check7("severity", "warning", {"source": "guide"}, e) == ({"source": "guide"}, None)
    assert check7("site", "tlv", {"source": "guide"}, e)[1]
    assert check7("application", "kafka", {"source": "guide"}, e)[1]


def test_severity_without_evidence_is_fine() -> None:
    assert check7("severity", "high", None, a7_evidence()) == (None, None)


def test_severity_v1_label_mapped() -> None:
    e = a7_evidence(v1={"severity": ("severity", "crit")})
    resolved, reason = check7(
        "severity", "critical", {"source": "v1_label", "label": "severity"}, e
    )
    assert reason is None and resolved is not None and resolved["mapped_from"] == "crit"


def test_generic_application_cannot_be_cited() -> None:
    e = a7_evidence(blocked="Unknown")
    _, reason = check7("application", "Unknown", {"source": "v1_label", "label": "application"}, e)
    assert reason == (
        "the V1 application is generic; put the best-fit product on the card as a draft and say "
        "which of the alert's values it comes from"
    )


def test_runbook_needs_http_and_the_quote() -> None:
    e = a7_evidence(
        v1={"Runbook_url": ("runbook", "https://wiki.example/rb")},
        texts={"description": "Runbook: https://wiki.example/other and more"},
    )
    assert (
        check7(
            "Runbook_url", "https://wiki.example/rb", {"source": "v1_label", "label": "runbook"}, e
        )[1]
        is None
    )
    quote = {"source": "message", "quote": "Runbook: https://wiki.example/other"}
    assert check7("Runbook_url", "https://wiki.example/other", quote, e)[1] is None
    assert check7(
        "Runbook_url",
        "see the wiki",
        {"source": "user", "quote": "see the wiki"},
        e,
        said=["see the wiki"],
    )[1]
    assert check7("Runbook_url", "https://evil.example", quote, e)[1]


def test_split_does_not_override_v1_component_or_node() -> None:
    e = a7_evidence(
        application="kafka-broker-3",
        v1={"component": ("object", "db"), "node_name": ("node_name", "db-01")},
    )
    assert check7("component", "broker", SPLIT, e)[1]
    assert check7("node_name", "broker-3", SPLIT, e)[1]
    assert check7("application", "kafka", SPLIT, e)[1] is None


def test_runbook_quote_must_hold_the_exact_url() -> None:
    e = a7_evidence(texts={"description": "Runbook: https://wiki.example/runbooks/Kafka-Broker."})
    quote = {"source": "message", "quote": "Runbook: https://wiki.example/runbooks/Kafka-Broker."}
    assert check7("Runbook_url", "https://wiki.example/runbooks/kafka", quote, e)[1]
    assert check7("Runbook_url", "https://wiki.example/runbooks/Kafka-Broker", quote, e)[1] is None


@pytest.mark.parametrize(
    "ev",
    [{"source": "known_values"}, {"source": "message", "quote": "app Unknown"}],
)
def test_generic_application_refused_from_any_source_but_the_user(ev: dict) -> None:
    e = a7_evidence(texts={"summary": "app Unknown"})
    t = TurnEvidence(
        by_rule={"r1": e}, known_values={"application": ["Unknown"]}, user_texts=["use Unknown"]
    )
    assert check_evidence("application", "Unknown", ev, "r1", t, SCHEMA_A7)[1]
    user = {"source": "user", "quote": "use Unknown"}
    assert check_evidence("application", "Unknown", user, "r1", t, SCHEMA_A7)[1] is None


def test_missing_evidence_names_the_guide_for_severity() -> None:
    _, reason = check7("severity", "high", {"source": "bogus"}, a7_evidence())
    assert reason is not None and "guide" in reason


def test_runbook_v1_annotation_resolves_as_annotation() -> None:
    e = a7_evidence(v1={"Runbook_url": ("runbook", "https://wiki.example/rb")})
    resolved, _ = check7(
        "Runbook_url", "https://wiki.example/rb", {"source": "v1_label", "label": "runbook"}, e
    )
    assert resolved == {"source": "v1_label", "label": "runbook", "annotation": True}


def test_quote_must_hold_the_value_as_a_whole_word() -> None:
    e = make_evidence(texts={"title": "[TLV] checkout down"})
    assert check("site", "LV", {"source": "message", "quote": "[TLV]"}, turn(e))[1]
    assert check("site", "tlv", {"source": "message", "quote": "[TLV]"}, turn(e))[1] is None


def test_known_values_card_carries_the_count() -> None:
    t = turn(SITES, known={"site": ["tlv"]})
    t.known_counts = {"site": {"tlv": 9}}
    assert check("site", "tlv", {"source": "known_values"}, t) == (
        {"source": "known_values", "count": 9},
        None,
    )


# Addendum 8

from icecream.assistant.evidence.extract import Sibling  # noqa: E402


def ev8(
    *,
    series: list[dict[str, str] | None] | None = None,
    other: dict[str, list[dict[str, str] | None]] | None = None,
    texts: dict[str, str] | None = None,
    filters: dict[str, str] | None = None,
    siblings: dict[str, Sibling] | None = None,
    impact: tuple[str, str] | None = None,
) -> Evidence:
    base = make_evidence(series=series, other=other, texts=texts)
    return Evidence(
        rule_uid="r1",
        v1_labels={},
        query=base.query,
        query_unavailable=base.query_unavailable,
        texts=base.texts,
        label_refs=base.label_refs,
        query_filters=filters or {},
        siblings=siblings or {},
        impact_line=impact,
    )


SCHEMA_IMPACT = {
    **SCHEMA_A7,
    "fields": [
        *SCHEMA_A7["fields"],
        {
            "name": "impact",
            "location": "annotation",
            "required": False,
            "explanation": "",
            "constraints": {"min_length": 2, "max_length": 800},
            "default_value": None,
        },
    ],
}


def chk(field: str, value: str, ev: Any, e: Evidence) -> tuple[dict | None, str | None]:
    return check_evidence(field, value, ev, "r1", turn(e), SCHEMA_IMPACT)


def test_plain_value_needs_a_matching_key() -> None:
    e = ev8(series=[None], other={"A": [{"team": "payments"}]})
    _, reason = chk("application", "payments", {"source": "query", "label": "team"}, e)
    assert reason == "label 'team' isn't a name for application"


def test_matched_key_resolves_with_its_match() -> None:
    e = ev8(series=[None], other={"A": [{"service_name": "checkout"}]})
    resolved, reason = chk(
        "application", "checkout", {"source": "query", "label": "service_name"}, e
    )
    assert reason is None and resolved is not None
    assert resolved["match"] == {"layer": "word", "word": "service"}


def test_template_any_key_if_texts_reference_it() -> None:
    e = ev8(series=[{"loc_code": "tlv"}], texts={"summary": "site {{ $labels.loc_code }}"})
    assert (
        chk("site", "{{ $labels.loc_code }}", {"source": "query", "label": "loc_code"}, e)[1]
        is None
    )
    e = ev8(series=[{"loc_code": "tlv"}])
    assert chk("site", "{{ $labels.loc_code }}", {"source": "query", "label": "loc_code"}, e)[1]


def test_part_word_gives_the_part_name() -> None:
    e = ev8(series=[{"topic": "orders"}])
    assert chk("component", "topic", {"source": "query", "label": "topic"}, e)[1] is None
    assert chk("component", "orders", {"source": "query", "label": "topic"}, e)[1]


def test_query_filter_checked() -> None:
    e = ev8(filters={"env": "prod"})
    resolved, reason = chk(
        "environment", "production", {"source": "query_filter", "label": "env"}, e
    )
    assert reason is None and resolved is not None and resolved["source"] == "query_filter"
    assert resolved["filter_value"] == "prod"
    assert chk("environment", "development", {"source": "query_filter", "label": "env"}, e)[1]
    assert chk("environment", "production", {"source": "query_filter", "label": "zone"}, e)[1]


def test_sibling_checked() -> None:
    e = ev8(siblings={"site": Sibling(value="tlv", count=3, group="g", template=False)})
    resolved, reason = chk("site", "tlv", {"source": "sibling"}, e)
    assert reason is None and resolved == {"source": "sibling", "count": 3, "group": "g"}
    assert chk("site", "hfa", {"source": "sibling"}, e)[1]


def test_any_field_may_be_a_draft() -> None:
    """The assistant's best guess goes on the card as a draft for the user to confirm."""
    e = ev8()
    draft = ({"source": "draft"}, None)
    assert chk("impact", "Checkout is down for all buyers", {"source": "draft"}, e) == draft
    assert chk("site", "tlv", {"source": "draft"}, e) == draft
    assert chk("application", "kafka", {"source": "draft"}, e) == draft
    assert chk("message", "Broker down on broker-3", {"source": "draft"}, e) == draft
    assert chk("message", "Broker down", None, e) == (None, None)
    # A draft is still held to what no source may give.
    assert chk("site", "{{ $labels.dc }}", {"source": "draft"}, e)[1]
    assert chk("Runbook_url", "see the wiki", {"source": "draft"}, e)[1]


def test_draft_refused_when_rule_states_impact() -> None:
    e = ev8(impact=("description", "checkout is slow"))
    _, reason = chk("impact", "Buyers wait", {"source": "draft"}, e)
    assert reason == "the rule states its impact; quote it"
    e = ev8(texts={"impact": "Buyers can't pay"})
    assert chk("impact", "Buyers wait", {"source": "draft"}, e)[1]


def test_impact_without_evidence_is_a_draft() -> None:
    assert chk("impact", "Buyers wait", None, ev8()) == ({"source": "draft"}, None)


# Final review fixes (Addendum 8)


def test_sibling_template_can_be_cited() -> None:
    e = ev8(
        series=[{"dc": "a"}],
        siblings={"site": Sibling(value="{{ $labels.dc }}", count=2, group="g", template=True)},
    )
    resolved, reason = chk("site", "{{ $labels.dc }}", {"source": "sibling"}, e)
    assert reason is None and resolved is not None


def test_split_value_from_a_filter_is_accepted() -> None:
    e = ev8(filters={"job": "kafka-broker"})
    assert chk("application", "kafka", {"source": "query_filter", "label": "job"}, e)[1] is None
    assert chk("application", "kafka-broker", {"source": "query_filter", "label": "job"}, e)[1]
    e = ev8(series=[None], other={"A": [{"service": "kafka-broker"}]})
    assert chk("application", "kafka", {"source": "query", "label": "service"}, e)[1] is None
