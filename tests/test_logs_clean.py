"""At DEBUG, no log record carries a password, the token, the session cookie, a Grafana answer
or a rule's labels and annotations: only rule and folder UIDs, paths and statuses."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

import pytest
import respx
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.registry.store import RegistryStore
from icecream.session.middleware import COOKIE_NAME
from tests.conftest import (
    ADMIN_TOKEN,
    COMPLIANCE,
    COMPLIANT_ANNOTATIONS,
    COMPLIANT_LABELS,
    GRAFANA,
    PASSWORD,
    RULES,
    USERNAME,
    grafana_rule,
    login,
    mock_login,
    mock_permissions,
    mock_schema,
)

ANNOTATION = "sk-ANNOTATION runbook text"
LABEL = "sk-LABEL value"
GRAFANA_BODY = "sk-GRAFANA answer body"
TEAM_EDIT = [{"teamId": 7, "permission": "Edit"}]


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return replace(settings, log_level="debug")


def fixture_rule(uid: str, **extra: Any) -> dict[str, Any]:
    rule = grafana_rule(uid, "CPU High", **extra)
    rule["labels"] = {**rule["labels"], "owner": LABEL}
    rule["annotations"] = {**rule["annotations"], "runbook": ANNOTATION}
    return rule


def test_no_secret_in_logs(
    client: TestClient,
    mock: respx.MockRouter,
    registry: RegistryStore,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    mock_login(mock)
    mock_schema(mock)
    mock_permissions(mock, TEAM_EDIT)
    rule = fixture_rule("o1")
    mock.get(f"{RULES}/o1").respond(json=rule)
    mock.get(RULES).respond(json=[rule, fixture_rule("o2", compliant=True)])
    # Grafana echoes the rule it made, labels and annotations included.
    mock.post(RULES).respond(json={**rule, "uid": "new1", "title": "CPU High-v2"})
    # A copy whose check fails, with a body: logged by load-list and refused by clone.
    mock.get(f"{RULES}/c-o3").respond(500, text=GRAFANA_BODY)
    mock.get(f"{RULES}/o3").respond(json=fixture_rule("o3"))
    registry.record_migration(
        original_uid="o3",
        original_title="CPU High",
        created_uid="c-o3",
        created_title="CPU High-v2",
        folder_uid="f1",
        deleted_original=False,
        created_via="clone",
        migrated_by=USERNAME,
    )
    mock.post(f"{COMPLIANCE}/api/v1/evaluate").respond(json={"rule_uid": "o1"})

    assert login(client).status_code == 200
    cookie = client.cookies[COOKIE_NAME]
    folder = {"folder_url": f"{GRAFANA}/dashboards/f/f1"}
    labels = {**COMPLIANT_LABELS, "owner": LABEL}
    annotations = {**COMPLIANT_ANNOTATIONS, "runbook": ANNOTATION}
    answers = [
        client.post("/api/rules/load", json={"rule_url": "o1"}),
        client.post("/api/rules/load-list", json={"rule_urls": ["o1", "o3"]}),
        client.post("/api/rules/load-folder", json=folder),
        client.post("/api/rules/load-folder-classified", json=folder),
        client.post("/api/rules/o1/clone", json={"labels": labels, "annotations": annotations}),
        client.post("/api/rules/o3/clone", json={"labels": labels, "annotations": annotations}),
        client.post(
            "/api/rules/create",
            json={**folder, "title": "New", "labels": labels, "annotations": annotations},
        ),
    ]
    assert [answer.status_code for answer in answers] == [200, 200, 200, 200, 200, 502, 200]

    logged = caplog.text + "\n".join(str(record.__dict__) for record in caplog.records)
    logged += capsys.readouterr().err
    assert "[clone]" in logged, "the routes were logged"
    for secret in (PASSWORD, ADMIN_TOKEN, cookie, ANNOTATION, LABEL, GRAFANA_BODY):
        assert secret not in logged, secret
