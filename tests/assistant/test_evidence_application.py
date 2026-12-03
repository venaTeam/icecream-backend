"""Splitting a V1 application that names a part into product + part (spec Addendum 7)."""

from __future__ import annotations

import pytest

from icecream.assistant.evidence.application import Split, is_blocked_application, split_application

# The owner's approved table (Addendum 7).
TABLE = [
    ("kafka-broker", Split("kafka", "broker", None)),
    ("kafka-orders-topic", Split("kafka", "topic", None)),
    ("kafka-consumer", Split("kafka", "consumer group", None)),
    ("kafka-broker-3", Split("kafka", "broker", "broker-3")),
    ("postgres-replica", Split("postgresql", "replica", None)),
    ("pg-pool", Split("postgresql", "connection pool", None)),
    ("elastic-index", Split("elasticsearch", "index", None)),
    ("redis-sentinel", Split("redis", "sentinel", None)),
    ("rabbitmq-queue", Split("rabbitmq", "queue", None)),
    ("k8s-ingress", Split("kubernetes", "ingress", None)),
    ("checkout-api", Split("checkout", "api", None)),
    ("checkout-worker", Split("checkout", "worker", None)),
]


@pytest.mark.parametrize(("value", "expected"), TABLE)
def test_split_table(value: str, expected: Split) -> None:
    assert split_application(value) == expected
    assert not is_blocked_application(value)


@pytest.mark.parametrize("value", ["Unknown", "test", "default", "General", "n/a", "NONE"])
def test_generic_and_template_are_blocked(value: str) -> None:
    assert is_blocked_application(value)
    assert is_blocked_application("{{ $labels.instance }}")


@pytest.mark.parametrize("value", ["kafka", "checkout", "Payments Platform"])
def test_clean_application_is_not_split(value: str) -> None:
    assert split_application(value) is None
    assert not is_blocked_application(value)


def test_spelling_from_spellings_ignoring_case() -> None:
    assert split_application("kafka-broker", ["Kafka", "redis"]) == Split("Kafka", "broker", None)


def test_fixed_product_beats_v1_spelling() -> None:
    assert split_application("Postgres-replica") == Split("postgresql", "replica", None)


def test_separators() -> None:
    assert split_application("kafka_broker") == Split("kafka", "broker", None)
    assert split_application("kafka.broker") == Split("kafka", "broker", None)
    assert split_application("kafka broker") == Split("kafka", "broker", None)
    assert split_application("Kafka-Broker") == Split("Kafka", "broker", None)


@pytest.mark.parametrize("value", ["brokerKafka", "broker", "topic", "kafka-3", "", "  "])
def test_unknown_shapes_give_none(value: str) -> None:
    assert split_application(value) is None


def test_v2_spelling_applies_after_the_fixed_name() -> None:
    assert split_application("pg-pool", ["PostgreSQL"]) == Split(
        "PostgreSQL", "connection pool", None
    )


@pytest.mark.parametrize("value", ["test-api", "Unknown-worker", "default_queue"])
def test_generic_product_from_a_split_is_blocked(value: str) -> None:
    assert is_blocked_application(value)


def test_product_keeps_its_v1_spelling() -> None:
    assert split_application("Payments Gateway api") == Split("Payments Gateway", "api", None)
    assert split_application("my_kafka-broker") == Split("my_kafka", "broker", None)
    assert split_application("kafka-orders-topic") == Split("kafka", "topic", None)
