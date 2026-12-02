"""What the local Grafana is seeded with: data only, no HTTP.

Every rule is a Grafana provisioning body ready to send. The two shape builders,
`v1_rule` and `v2_rule`, are the only place that decides what a rule looks like.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, NamedTuple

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


class Alert(NamedTuple):
    title: str
    expr: str
    threshold: float
    has_site: bool = True


@dataclass(frozen=True)
class Team:
    folder_uid: str
    name: str
    uid_prefix: str
    v1: tuple[Alert, ...]
    v2: tuple[Alert, ...]

    @property
    def operator(self) -> str:
        """The contact point name, and the label that routes alerts to it."""
        return OPERATOR_PREFIX + self.name

    @property
    def contact_point_uid(self) -> str:
        return f"appchi-{self.folder_uid}"


TEAMS = (
    Team(
        folder_uid="checkout",
        name="Checkout Platform",
        uid_prefix="chk",
        v1=(
            Alert("Kafka consumer lag high", "sum(kafka_consumergroup_lag)", 1000),
            Alert("PostgreSQL replication delay", "max(pg_replication_lag_seconds)", 30),
            Alert(
                "Redis memory usage high", "redis_memory_used_bytes / redis_memory_max_bytes", 0.9
            ),
        ),
        v2=(
            Alert("HTTP 5xx rate high", 'sum(rate(http_requests_total{code=~"5.."}[5m]))', 5),
            Alert("Disk space low", "min(node_filesystem_avail_bytes)", 1e9, has_site=False),
        ),
    ),
    Team(
        folder_uid="data",
        name="Data Platform",
        uid_prefix="data",
        v1=(
            Alert("Kafka broker offline", "3 - count(kafka_broker_info)", 0),
            Alert(
                "Elasticsearch cluster status red",
                'elasticsearch_cluster_health_status{color="red"}',
                0,
            ),
            Alert(
                "Airflow scheduler heartbeat missing", "time() - airflow_scheduler_heartbeat", 60
            ),
        ),
        v2=(
            Alert("PostgreSQL connections near limit", "sum(pg_stat_activity_count)", 450),
            Alert(
                "Spark job failures", "sum(increase(spark_job_failed_total[1h]))", 3, has_site=False
            ),
        ),
    ),
)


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
    team: Team, uid: str, alert: Alert, labels: dict[str, str], annotations: dict[str, str]
) -> dict[str, Any]:
    return {
        "uid": uid,
        "title": alert.title,
        "folderUID": team.folder_uid,
        "ruleGroup": RULE_GROUP,
        "condition": "C",
        "data": prometheus_query(alert.expr, alert.threshold),
        # The seeded series do not exist, so a rule with no data stays Normal.
        "noDataState": "OK",
        "execErrState": "OK",
        "for": "5m",
        "labels": labels,
        "annotations": annotations,
    }


def v1_rule(team: Team, uid: str, alert: Alert) -> dict[str, Any]:
    """A v1 rule. PLACEHOLDER shape, not a confirmed v1 format.

    Guessed from the admin tool's V1_FIELDS; swap it for the real v1 example here, in this
    one function. It has no `Send-Alert`, so it never reaches Appchi v2.
    """
    labels = {
        "object": alert.title.split()[0].lower(),
        "application": team.folder_uid,
        "operator": team.folder_uid,
        "severity": "error",
    }
    return _rule(team, uid, alert, labels, {"summary": alert.title})


def v2_rule(team: Team, uid: str, alert: Alert) -> dict[str, Any]:
    """A rule written to the V2 standard; `has_site=False` leaves out one required label."""
    labels = {
        "Send-Alert": "true",
        team.operator: "true",
        "component": alert.title.split()[0].lower(),
        "application": team.folder_uid,
        "severity": "warning",
    }
    if alert.has_site:
        labels["site"] = "local"
    return _rule(team, uid, alert, labels, {"message": alert.title})


def all_rules() -> Iterator[dict[str, Any]]:
    """Per team, its v1 rules (`chk-v1-1` ...) then its v2 rules (`chk-v2-1` ...)."""
    for team in TEAMS:
        for number, alert in enumerate(team.v1, start=1):
            yield v1_rule(team, f"{team.uid_prefix}-v1-{number}", alert)
        for number, alert in enumerate(team.v2, start=1):
            yield v2_rule(team, f"{team.uid_prefix}-v2-{number}", alert)
