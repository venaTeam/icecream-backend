"""What the local Grafana is seeded with: data only, no HTTP.

The folders, policies and rules come from `sample/mock_teams.json`, the Icecream mock's invented
teams, and `sample/cloud_teams.json`, five cloud teams seeded next to them. Every rule is a Grafana provisioning body ready to send. The two shape builders, `v1_rule`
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
CLOUD: dict[str, Any] = json.loads(
    (Path(__file__).parent / "sample" / "cloud_teams.json").read_text()
)
FOLDERS: dict[str, str] = {**SAMPLE["folders"], **CLOUD["folders"]}
# Each is a contact point and a policy route, and the label that sends an alert to it.
POLICIES: list[str] = SAMPLE["policies"] + CLOUD["policies"]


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
    # The cloud teams (`cloud_teams.json`).
    "strm-under-replicated": (
        "sum by (instance) (kafka_server_replicamanager_underreplicatedpartitions)",
        0,
    ),
    "strm-offline-partitions": (
        "sum by (cluster) (kafka_controller_kafkacontroller_offlinepartitionscount)",
        0,
    ),
    "strm-consumer-lag": ("sum by (consumergroup) (kafka_consumergroup_lag)", 50000),
    "strm-isr-shrink": (
        "sum by (instance) (rate(kafka_server_replicamanager_isrshrinks_total[5m]))",
        0,
    ),
    "strm-broker-disk": (
        '100 * (1 - node_filesystem_avail_bytes{mountpoint="/var/lib/kafka"} '
        '/ node_filesystem_size_bytes{mountpoint="/var/lib/kafka"})',
        85,
    ),
    "strm-produce-latency": (
        "max by (instance) "
        '(kafka_network_requestmetrics_totaltimems{request="Produce",quantile="0.99"})',
        500,
    ),
    "nifi-backpressure": ("max by (connection) (nifi_percent_used_count)", 80),
    "nifi-node-disconnected": (
        'sum by (instance) (nifi_cluster_node_status{status="DISCONNECTED"})',
        0,
    ),
    "nifi-content-repo": (
        '100 * max by (instance) (nifi_repository_used_bytes{repository="content"} '
        '/ nifi_repository_max_bytes{repository="content"})',
        80,
    ),
    "strm-alive": ("count by (instance) (nifi_heartbeat_timestamp_seconds)", 0),
    "cmp-linux-cpu": (
        '100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])))',
        90,
    ),
    "cmp-linux-mem": (
        "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
        90,
    ),
    "cmp-fs-90": (
        '100 * (1 - node_filesystem_avail_bytes{fstype!="tmpfs"} '
        '/ node_filesystem_size_bytes{fstype!="tmpfs"})',
        90,
    ),
    "cmp-node-down": ("time() - max by (instance) (timestamp(node_time_seconds))", 120),
    "cmp-clock-drift": ("max by (instance) (abs(node_timex_offset_seconds))", 0.5),
    "cmp-win-service": (
        'sum by (instance, name) (windows_service_state{state="stopped",start_mode="auto"})',
        0,
    ),
    "cmp-win-disk": (
        '100 * (1 - windows_logical_disk_free_bytes{volume="C:"} '
        '/ windows_logical_disk_size_bytes{volume="C:"})',
        90,
    ),
    "cmp-win-cpu": (
        '100 - 100 * avg by (instance) (rate(windows_cpu_time_total{mode="idle"}[5m]))',
        90,
    ),
    "ocp-node-notready": (
        'sum by (node) (kube_node_status_condition{condition="Ready",status="false"})',
        0,
    ),
    "ocp-etcd-leader": ("sum(increase(etcd_server_leader_changes_seen_total[15m]))", 3),
    "ocp-apiserver-latency": (
        "histogram_quantile(0.99, sum by (verb, le) "
        '(rate(apiserver_request_duration_seconds_bucket{verb!="WATCH"}[5m])))',
        1,
    ),
    "ocp-operator-degraded": (
        'max by (name) (cluster_operator_conditions{condition="Degraded"})',
        0,
    ),
    "ocp-cert-expiry": ("14 - min by (name) (cert_exporter_not_after - time()) / 86400", 0),
    "ocp-crashloop": (
        "sum by (namespace, pod) "
        '(kube_pod_container_status_waiting_reason{reason="CrashLoopBackOff"})',
        0,
    ),
    "ocp-pvc-full": (
        "100 * max by (namespace, persistentvolumeclaim) "
        "(kubelet_volume_stats_used_bytes / kubelet_volume_stats_capacity_bytes)",
        85,
    ),
    "ocp-ingress-5xx": (
        'sum by (route) (rate(haproxy_backend_http_responses_total{code="5xx"}[5m])) '
        "/ sum by (route) (rate(haproxy_backend_http_responses_total[5m]))",
        0.05,
    ),
    "s3-5xx": (
        '100 * sum by (bucket) (rate(s3_requests_errors_total{code=~"5.."}[5m])) '
        "/ sum by (bucket) (rate(s3_requests_total[5m]))",
        1,
    ),
    "s3-4xx": (
        'sum by (bucket) (rate(s3_requests_errors_total{code=~"4.."}[5m])) '
        "/ sum by (bucket) (rate(s3_requests_total[5m]))",
        0.1,
    ),
    "s3-throttling": ('sum by (bucket) (rate(s3_requests_errors_total{code="503"}[5m]))', 5),
    "s3-latency": (
        "histogram_quantile(0.99, sum by (bucket, le) "
        '(rate(s3_request_duration_seconds_bucket{method="GET"}[5m])))',
        0.3,
    ),
    "s3-replication-lag": ("max by (target) (s3_replication_lag_seconds) / 60", 30),
    "s3-quota": ("100 * max by (bucket) (s3_bucket_usage_bytes / s3_bucket_quota_bytes)", 90),
    "llm-error-rate": (
        'sum by (model) (rate(llm_requests_total{status=~"5..|error"}[5m])) '
        "/ sum by (model) (rate(llm_requests_total[5m]))",
        0.05,
    ),
    "llm-latency": (
        "histogram_quantile(0.95, sum by (model, le) (rate(llm_request_duration_seconds_bucket[5m])))",
        20,
    ),
    "llm-rate-limit": ('sum by (tenant) (increase(llm_requests_total{status="429"}[5m]))', 10),
    "llm-token-usage": (
        "100 * max by (app) (llm_tokens_used_today / llm_tokens_daily_budget)",
        80,
    ),
    # Two cloud v1 rules left on a template's placeholder query: they can never fire.
    "cmp-swap": ("100 * vector(0)", 80),
    "llm-provider-timeouts": ("vector(0)", 5),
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
    for team in SAMPLE["teams"] + CLOUD["teams"]:
        for rule in team["rules"].values():
            if rule["uid"] not in seen:
                seen.add(rule["uid"])
                # shortcut: V2 is the mock's `schema`, which is the `Appchi - ...` label it
                # carries; ICE-2 must confirm how live Grafana shows V2 routing.
                yield (v2_rule if rule["schema"] == "v2" else v1_rule)(rule)
