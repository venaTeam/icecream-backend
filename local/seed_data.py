"""What the local Grafana is seeded with: data only, no HTTP.

The folders, policies and rules come from `sample/mock_teams.json`, the Icecream mock's invented
teams. Every rule is a Grafana provisioning body ready to send. The two shape builders, `v1_rule`
and `v2_rule`, are the only place that decides what a rule looks like.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

DATA_SOURCE_UID = "local-prom"
DATA_SOURCE: dict[str, Any] = {
    "uid": DATA_SOURCE_UID,
    "name": DATA_SOURCE_UID,
    "type": "prometheus",
    "url": "http://prometheus:9090",
    "access": "proxy",
    "isDefault": True,
}
RULE_GROUP = "local"
OPERATOR_PREFIX = "Appchi - "
# Grafana's built-in contact point: the policy tree's root receiver.
ROOT_RECEIVER = "grafana-default-email"
# The rule fields that are annotations in the V2 standard; every other mock field is a label.
ANNOTATION_KEYS = ("message", "impact", "Runbook_url")

SAMPLE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "sample" / "mock_teams.json").read_text()
)
FOLDERS: dict[str, str] = SAMPLE["folders"]
# Each is a contact point and a policy route, and the label that sends an alert to it.
POLICIES: list[str] = SAMPLE["policies"]


# Each rule's query, fitting its title, on series that do not exist locally (Prometheus here
# scrapes only itself), so nothing fires and a rule with no data stays Normal. A migrated copy
# (`<uid>-v2`) has its original's query, as migrate clones it.
QUERIES: dict[str, tuple[str, float]] = {
    "ckt-lat-p99": (
        "histogram_quantile(0.99, sum by (service, le) "
        "(rate(http_server_request_duration_seconds_bucket[5m])))",
        1.5,
    ),
    "pg-disk-usage": (
        "100 * max by (instance) (pg_database_size_bytes) / max by (instance) "
        "(pg_volume_size_bytes)",
        90,
    ),
    "settle-queue": ("sum by (queue) (rabbitmq_queue_messages_ready)", 1000),
    "node-mem-pressure": (
        "1 - avg by (app, instance) (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
        0.9,
    ),
    "cart-restarts": (
        "sum by (pod) (increase(kube_pod_container_status_restarts_total"
        '{container=~"cart.*"}[15m]))',
        3,
    ),
    "pay-err-rate": (
        'sum(rate(payment_requests_total{code=~"5.."}[5m])) / sum(rate(payment_requests_total[5m]))',
        0.05,
    ),
    "apigw-cpu": (
        'avg(rate(container_cpu_usage_seconds_total{container=~"api-gateway.*"}[5m]))',
        0.9,
    ),
    "checkout-5xx-ratio": (
        'sum(rate(checkout_http_requests_total{code=~"5.."}[5m])) '
        "/ sum(rate(checkout_http_requests_total[5m]))",
        0.02,
    ),
    "cart-abandon-spike": (
        "sum(rate(cart_abandoned_total[15m])) / sum(rate(cart_created_total[15m]))",
        0.4,
    ),
    "checkout-p50-latency": (
        "histogram_quantile(0.5, sum by (le) (rate(checkout_request_duration_seconds_bucket[5m])))",
        0.5,
    ),
    "refund-failures": ("sum(increase(refund_failures_total[15m]))", 5),
    "api-saturation": (
        "sum(rate(checkout_http_requests_total[1m])) / sum(checkout_http_capacity_requests)",
        0.85,
    ),
    "postgres-replication-lag": ("max by (instance) (pg_replication_lag_seconds)", 30),
    "postgres-connections": (
        "sum by (instance) (pg_stat_activity_count) / max by (instance) "
        "(pg_settings_max_connections)",
        0.8,
    ),
    "redis-memory": ("max by (instance) (redis_memory_used_bytes / redis_memory_max_bytes)", 0.9),
    "redis-evictions": ("sum by (instance) (rate(redis_evicted_keys_total[5m]))", 10),
    "worker-crash-loop": (
        "sum by (pod) (increase(kube_pod_container_status_restarts_total"
        '{container=~"checkout-worker.*"}[10m]))',
        2,
    ),
    "job-retries": ("sum(increase(worker_job_retries_total[15m]))", 20),
    "dead-letter-queue": ('sum by (queue) (rabbitmq_queue_messages_ready{queue=~".*dlq"})', 0),
    "payout-delay": ("time() - max(payout_last_success_timestamp_seconds)", 3600),
    "ledger-sync": ("max(ledger_sync_lag_seconds)", 300),
    "settle-mismatch": ("sum(settlement_mismatched_transactions)", 0),
    "card-auth-lat": (
        "histogram_quantile(0.95, sum by (le) (rate(card_auth_duration_seconds_bucket[5m])))",
        0.8,
    ),
    "nightly-export": ("max by (job) (batch_export_last_run_failed)", 0),
    "batch-duration": ("max(batch_run_duration_seconds)", 7200),
    "svc-heartbeat": ("count by (app, instance) (service_heartbeat_timestamp_seconds)", 0),
    "pipeline-finished": (
        "sum by (app, instance) (increase(pipeline_runs_completed_total[10m]))",
        0,
    ),
    "loader-started": ("sum by (app, instance) (increase(loader_runs_started_total[10m]))", 0),
    "wh-refresh-done": (
        "sum by (app, instance) (increase(warehouse_refresh_completed_total[10m]))",
        0,
    ),
    "kafka-consumer-lag": ("sum by (app, instance) (kafka_consumergroup_lag)", 10000),
    "wh-disk-pressure": ("max by (app, instance) (warehouse_disk_used_ratio)", 0.85),
    "replica-delay": ("max by (app, instance) (pg_replication_lag_seconds)", 60),
    "job-failed-generic": ("sum by (app, instance) (increase(spark_job_failures_total[15m]))", 0),
    "loader-error": ("sum by (app, instance) (increase(loader_errors_total[15m]))", 0),
    "export-check": ("max by (app, instance) (export_last_check_failed)", 0),
    "stream-backpressure": (
        "max by (app, instance) (flink_taskmanager_job_task_backPressuredTimeMsPerSecond)",
        500,
    ),
    "sla-breach": ("max by (app, instance) (warehouse_load_delay_seconds)", 3600),
    "ingest-latency": (
        "histogram_quantile(0.95, sum by (app, instance, le) "
        "(rate(ingest_request_duration_seconds_bucket[5m])))",
        2,
    ),
    "etl-duration": ("max by (app, instance) (spark_job_duration_seconds)", 5400),
    "wh-query-errors": ("sum by (app, instance) (rate(warehouse_query_errors_total[5m]))", 1),
    "stream-throughput": (
        "1 - sum by (app, instance) (rate(flink_records_in_total[5m])) "
        "/ sum by (app, instance) (rate(flink_records_in_total[5m] offset 1h))",
        0.5,
    ),
    "schema-drift": (
        "sum by (app, instance) (increase(schema_registry_incompatible_changes_total[1h]))",
        0,
    ),
    "dq-null-rate": ("max by (app, instance) (dq_column_null_ratio)", 0.1),
    "backfill-stalled": (
        "time() - max by (app, instance) (backfill_last_progress_timestamp_seconds)",
        1800,
    ),
    "orders-load-time": ("max by (app, instance) (orders_load_duration_seconds)", 1800),
    "billing-export-lag": (
        "time() - max by (app, instance) (billing_export_last_success_timestamp_seconds)",
        7200,
    ),
    "wh-load-lag": ("max by (app, instance) (warehouse_load_lag_seconds)", 900),
    "consumer-stalled": (
        "max by (app, instance) (kafka_consumergroup_lag) and on (app, instance) "
        "sum by (app, instance) (rate(kafka_consumer_records_consumed_total[10m])) == 0",
        0,
    ),
    "ingest-node-alive": ("count by (app, instance) (ingest_node_up)", 0),
    "etl-job-sla": (
        "max by (app, instance) (etl_job_runtime_seconds / etl_job_sla_seconds)",
        1,
    ),
    "late-partitions": ("sum(warehouse_late_partitions)", 0),
    "topic-retention-low": (
        "24 - min by (topic) (kafka_topic_config_retention_ms) / 3600000",
        0,
    ),
    "connector-restarts": (
        "sum by (connector) (increase(kafka_connect_connector_restarts_total[30m]))",
        3,
    ),
    "dedup-ratio": (
        "sum(rate(dedup_dropped_records_total[15m])) / sum(rate(dedup_input_records_total[15m]))",
        0.2,
    ),
    "vacuum-overdue": (
        "time() - min by (instance) (pg_stat_user_tables_last_autovacuum)",
        86400,
    ),
    "watermark-delay": ("max by (app, instance) (flink_watermark_delay_seconds)", 600),
    "cluster-cpu": ("avg by (cluster) (rate(container_cpu_usage_seconds_total[5m]))", 0.85),
    "ingest-5xx": (
        'sum(rate(ingest_http_requests_total{code=~"5.."}[5m])) '
        "/ sum(rate(ingest_http_requests_total[5m]))",
        0.01,
    ),
    "cost-per-query": (
        "sum(increase(warehouse_query_cost_dollars_total[1h])) "
        "/ sum(increase(warehouse_queries_total[1h]))",
        2,
    ),
    "checkpoint-failures": (
        "sum by (app, instance) (increase(flink_job_checkpoints_failed_total[15m]))",
        0,
    ),
    # Two ready-to-migrate v1 rules whose query can never fire, so the demo shows Can't fire.
    "coupon-service-errors": ("vector(0)", 1),
    "snapshot-size-jump": ("vector(0)", 1),
}


def contact_point_uid(policy: str) -> str:
    return "appchi-" + policy.removeprefix(OPERATOR_PREFIX).lower().replace(" ", "-")


def prometheus_query(expr: str, threshold: float) -> list[dict[str, Any]]:
    """A PromQL query on the local data source, reduced to its last value and compared."""
    return [
        {
            "refId": "A",
            "datasourceUid": DATA_SOURCE_UID,
            "relativeTimeRange": {"from": 600, "to": 0},
            "model": {"refId": "A", "expr": expr, "instant": True},
        },
        {
            "refId": "B",
            "datasourceUid": "__expr__",
            "relativeTimeRange": {"from": 0, "to": 0},
            "model": {"refId": "B", "type": "reduce", "expression": "A", "reducer": "last"},
        },
        {
            "refId": "C",
            "datasourceUid": "__expr__",
            "relativeTimeRange": {"from": 0, "to": 0},
            "model": {
                "refId": "C",
                "type": "threshold",
                "expression": "B",
                "conditions": [{"evaluator": {"type": "gt", "params": [threshold]}}],
            },
        },
    ]


def _rule(
    rule: dict[str, Any], labels: dict[str, str], annotations: dict[str, str]
) -> dict[str, Any]:
    return {
        "uid": rule["uid"],
        "title": rule["title"],
        "folderUID": rule["folder"],
        "ruleGroup": RULE_GROUP,
        "condition": "C",
        "data": prometheus_query(*QUERIES[rule["uid"].removesuffix("-v2")]),
        # The seeded series do not exist, so a rule with no data stays Normal.
        "noDataState": "OK",
        "execErrState": "OK",
        "for": "5m",
        "labels": labels,
        "annotations": annotations,
    }


def _split(obs: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """The mock's fields of one rule as (labels, annotations)."""
    labels = {key: value for key, value in obs.items() if key not in ANNOTATION_KEYS}
    annotations = {key: obs[key] for key in ANNOTATION_KEYS if key in obs}
    return labels, annotations


def v1_rule(rule: dict[str, Any]) -> dict[str, Any]:
    """A v1 rule. PLACEHOLDER shape, not a confirmed v1 format.

    The mock's fields as they are (`object` stays `object`), guessed to fit the admin tool's
    V1_FIELDS; swap it for the real v1 example here, in this one function. It has no `Send-Alert`,
    so it never reaches Appchi v2.
    """
    # shortcut: the v1 shape is a guess, ICE-2 must give the real v1 rule format.
    return _rule(rule, *_split(rule["obs"]))


def v2_rule(rule: dict[str, Any]) -> dict[str, Any]:
    """A rule written to the V2 standard: `Send-Alert`, and its operator as a label set to true."""
    labels, annotations = _split(rule["obs"])
    # The mock keeps the operator as a field; Grafana routes on a label named after it.
    operator = labels.pop("operator")
    return _rule(rule, {"Send-Alert": "true", operator: "true", **labels}, annotations)


def all_rules() -> Iterator[dict[str, Any]]:
    """Every rule of every team once, in the mock's order; the first team to list a UID owns it."""
    seen: set[str] = set()
    for team in SAMPLE["teams"]:
        for rule in team["rules"].values():
            if rule["uid"] not in seen:
                seen.add(rule["uid"])
                # shortcut: V2 is the mock's `schema`, which is the `Appchi - ...` label it
                # carries; ICE-2 must confirm how live Grafana shows V2 routing.
                yield (v2_rule if rule["schema"] == "v2" else v1_rule)(rule)
