"""The local-stack seed script, against a mocked Grafana."""

from __future__ import annotations

import json
import re
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

import seed_data
import seed_grafana
from icecream.cant_fire import query_can_never_fire
from icecream.standard import classify_rule_against_schema

GRAFANA = "http://grafana.test"
TOKEN = "glsa_local_token_0123"
RULES = "/api/v1/provisioning/alert-rules"
CONTACT_POINTS = "/api/v1/provisioning/contact-points"
SAMPLE = json.loads((Path(seed_data.__file__).parent / "sample" / "mock_teams.json").read_text())
TEAMS = SAMPLE["teams"] + seed_data.CLOUD["teams"]
# The mock's 71 rules and the cloud teams' 44.
RULE_UIDS = {rule["uid"] for team in TEAMS for rule in team["rules"].values()}
POLICIES = seed_data.POLICIES
CHECKOUT_OPERATOR = "Appchi - checkout"
# The series the local Prometheus has (it scrapes only itself), and absent(), which fires on none.
LOCAL_SERIES = re.compile(r"\b(up|absent\w*|(go|process|prometheus|promhttp|scrape|net)_\w+)\b")


def _field(name: str, location: str, required: bool, **constraints: Any) -> dict[str, Any]:
    return {"name": name, "location": location, "required": required, "constraints": constraints}


# The real V2 standard's fields and constraints (migration-compliance, src/standard/schema.json,
# version 0.1.0), copied here because that repository is not part of this one's checkout.
STANDARD = {
    "fields": [
        _field("Send-Alert", "label", True, exact_value="true"),
        _field("Appchi-$operator", "label", True, starts_with="Appchi - "),
        _field("component", "label", True, min_length=2, max_length=200),
        _field("application", "label", True, min_length=2, max_length=50),
        _field("node_name", "label", False, min_length=2, max_length=200),
        _field("severity", "label", False, allowed_values=["critical", "high", "warning"]),
        _field("network", "label", False, min_length=2, max_length=200),
        _field("site", "label", True, min_length=2, max_length=200),
        _field(
            "environment",
            "label",
            False,
            allowed_values=["production", "integration", "load", "development", "test"],
        ),
        _field("message", "annotation", True, min_length=2, max_length=800),
        _field("impact", "annotation", False, min_length=2, max_length=200),
        _field("Runbook_url", "annotation", False, min_length=2, max_length=200),
    ]
}


@pytest.fixture
def grafana() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=GRAFANA, assert_all_called=False) as router:
        yield router


def mock_grafana(router: respx.MockRouter, *, existing: bool) -> None:
    """Grafana with nothing seeded yet, or with everything the seed creates already there."""
    found = 200 if existing else 404
    router.get("/api/datasources/uid/local-prom").respond(found, json={})
    router.post("/api/datasources").respond(200, json={})
    router.put("/api/datasources/uid/local-prom").respond(200, json={})

    router.get(path__regex=r"/api/folders/[^/]+").respond(found, json={})
    router.post("/api/folders").respond(200, json={})
    router.put(path__regex=r"/api/folders/[^/]+").respond(200, json={})

    default = {"uid": "", "name": "email receiver", "type": "email"}
    seeded = [{"uid": seed_data.contact_point_uid(name), "name": name} for name in POLICIES]
    router.get(CONTACT_POINTS).respond(200, json=[default, *(seeded if existing else [])])
    router.post(CONTACT_POINTS).respond(202, json={})
    router.put(path__regex=rf"{CONTACT_POINTS}/[^/]+").respond(202, json={})
    router.put("/api/v1/provisioning/policies").respond(202, json={})

    router.get(path__regex=rf"{RULES}/[^/]+").respond(found, json={})
    router.post(RULES).respond(201, json={})
    router.put(path__regex=rf"{RULES}/[^/]+").respond(200, json={})

    accounts = [{"id": 2, "name": "icecream-local"}, {"id": 3, "name": "icecream-local-other"}]
    router.get("/api/serviceaccounts/search").respond(
        200, json={"serviceAccounts": accounts if existing else []}
    )
    router.post("/api/serviceaccounts").respond(201, json={"id": 2})
    router.get("/api/serviceaccounts/2/tokens").respond(
        200, json=[{"id": 9, "name": "local-dev"}, {"id": 10, "name": "other"}] if existing else []
    )
    router.delete(path__regex=r"/api/serviceaccounts/2/tokens/\d+").respond(200, json={})
    router.post("/api/serviceaccounts/2/tokens").respond(
        200, json={"id": 11, "name": "local-dev", "key": TOKEN}
    )


def sent(router: respx.MockRouter, method: str, path: str) -> list[httpx.Request]:
    """Requests to exactly `path`."""
    return [
        call.request
        for call in router.calls
        if call.request.method == method and call.request.url.path == path
    ]


def sent_below(router: respx.MockRouter, method: str, path: str) -> list[httpx.Request]:
    """Requests to a path under `path`."""
    return [
        call.request
        for call in router.calls
        if call.request.method == method and call.request.url.path.startswith(path + "/")
    ]


def body(request: httpx.Request) -> Any:
    return json.loads(request.content)


def seed(tmp_path: Path) -> Path:
    env_path = tmp_path / ".env"
    seed_grafana.main(GRAFANA, env_path)
    return env_path


def test_seed_creates_everything(grafana: respx.MockRouter, tmp_path: Path) -> None:
    mock_grafana(grafana, existing=False)

    seed(tmp_path)

    [data_source] = [body(r) for r in sent(grafana, "POST", "/api/datasources")]
    assert (data_source["uid"], data_source["type"], data_source["url"]) == (
        "local-prom",
        "prometheus",
        "http://prometheus:9090",
    )
    folders = {body(r)["uid"]: body(r)["title"] for r in sent(grafana, "POST", "/api/folders")}
    assert folders == seed_data.FOLDERS
    assert len(folders) == 19
    assert folders["ckt-api"] == "Checkout / API"
    contact_points = {body(r)["name"] for r in sent(grafana, "POST", CONTACT_POINTS)}
    assert contact_points == set(POLICIES)

    [policy_tree] = [body(r) for r in sent(grafana, "PUT", "/api/v1/provisioning/policies")]
    assert len(policy_tree["routes"]) == 13
    assert {
        (route["receiver"], tuple(route["object_matchers"][0])) for route in policy_tree["routes"]
    } == {(name, (name, "=", "true")) for name in POLICIES}

    created = sent(grafana, "POST", RULES)
    assert {body(r)["uid"] for r in created} == RULE_UIDS
    assert len(created) == 115
    assert all(r.headers["X-Disable-Provenance"] == "true" for r in created)
    assert not sent_below(grafana, "PUT", RULES)

    [account] = [body(r) for r in sent(grafana, "POST", "/api/serviceaccounts")]
    assert account == {"name": "icecream-local", "role": "Admin"}
    assert len(sent(grafana, "POST", "/api/serviceaccounts/2/tokens")) == 1


def test_seed_is_idempotent(grafana: respx.MockRouter, tmp_path: Path) -> None:
    mock_grafana(grafana, existing=True)

    seed(tmp_path)

    assert not sent(grafana, "POST", RULES)
    updated = sent_below(grafana, "PUT", RULES)
    assert {r.url.path.rsplit("/", 1)[1] for r in updated} == RULE_UIDS
    assert len(updated) == 115
    assert all(r.headers["X-Disable-Provenance"] == "true" for r in updated)

    assert not sent(grafana, "POST", "/api/datasources")
    assert not sent(grafana, "POST", "/api/folders")
    assert not sent(grafana, "POST", CONTACT_POINTS)
    assert len(sent_below(grafana, "PUT", CONTACT_POINTS)) == 13
    # The service account is found by its exact name, and its old token is replaced.
    assert not sent(grafana, "POST", "/api/serviceaccounts")
    assert [r.url.path for r in sent_below(grafana, "DELETE", "/api/serviceaccounts")] == [
        "/api/serviceaccounts/2/tokens/9"
    ]
    assert len(sent(grafana, "POST", "/api/serviceaccounts/2/tokens")) == 1


def test_rule_shapes() -> None:
    rules = {rule["uid"]: rule for rule in seed_data.all_rules()}

    assert set(rules) == RULE_UIDS
    for rule in rules.values():
        assert rule["ruleGroup"] == "local"
        assert rule["folderUID"] in seed_data.FOLDERS
        # Nothing fires locally: a query on a series this Prometheus doesn't have, no data is OK.
        [query, *_] = rule["data"]
        assert query["datasourceUid"] == seed_data.DATA_SOURCE_UID
        assert rule["noDataState"] == "OK"
        assert not LOCAL_SERIES.search(query["model"]["expr"]), rule["uid"]
    # Two ready-to-migrate v1 rules of the mock, and two of the cloud teams, can never fire.
    dead = {uid for uid, rule in rules.items() if query_can_never_fire(rule)}
    assert dead == {
        "coupon-service-errors",
        "snapshot-size-jump",
        "cmp-swap",
        "llm-provider-timeouts",
    }
    mock_dead = ("coupon-service-errors", "snapshot-size-jump")
    assert all(
        rules[uid]["data"] == seed_data.prometheus_query("vector(0)", 1) for uid in mock_dead
    )
    # A migrated copy queries what its original does.
    copies = [uid for uid in rules if uid.endswith("-v2")]
    assert len(copies) == 9 + 6
    assert all(rules[uid]["data"] == rules[uid.removesuffix("-v2")]["data"] for uid in copies)

    for rule in rules.values():
        verdict = classify_rule_against_schema(STANDARD, rule["labels"], rule["annotations"])
        routes = {key for key in rule["labels"] if key.startswith("Appchi - ")}
        if not routes:
            assert "Send-Alert" not in rule["labels"]
            assert "Send-Alert" in verdict
        else:
            # V2 is decided from the label: `Appchi - <operator>` set to true, a known policy.
            assert rule["labels"]["Send-Alert"] == "true"
            [operator] = routes
            assert operator in POLICIES
            assert rule["labels"][operator] == "true"
            assert "operator" not in rule["labels"]
            assert verdict == [], rule["uid"]
    # The mock's schema and the labels agree on which rules are V2.
    mock_v2 = {
        rule["uid"] for team in TEAMS for rule in team["rules"].values() if rule["schema"] == "v2"
    }
    assert mock_v2 == {uid for uid, rule in rules.items() if "Send-Alert" in rule["labels"]}
    assert len(mock_v2) == 24 + 19


def test_a_v1_and_a_v2_rule_body() -> None:
    rules = {rule["uid"]: rule for rule in seed_data.all_rules()}

    v1 = rules["pg-disk-usage"]
    assert (v1["title"], v1["folderUID"]) == ("Postgres disk usage > 90%", "ckt-db")
    assert v1["labels"] == {
        "application": "payments-db",
        "node_name": "{{ $labels.instance }}",
        "severity": "critical",
        "object": "postgres",
    }
    assert v1["annotations"] == {"message": "Disk full on {{ $labels.instance }}"}

    v2 = rules["apigw-cpu"]
    assert (v2["title"], v2["folderUID"]) == ("API gateway CPU", "ckt-api")
    assert v2["labels"] == {
        "Send-Alert": "true",
        CHECKOUT_OPERATOR: "true",
        "component": "gateway",
        "application": "api-gw",
        "severity": "critical",
        "site": "tlv-1",
        "environment": "production",
    }
    assert v2["annotations"] == {"message": "CPU high on api-gw"}

    # The two optional annotations travel with the rule that has them.
    assert rules["card-auth-lat"]["annotations"] == {
        "message": "Card auth latency above 800ms",
        "impact": "Card payments are slow",
        "Runbook_url": "https://wiki/payments/card-auth",
    }


def test_no_duplicate_uid(monkeypatch: pytest.MonkeyPatch) -> None:
    uids = [rule["uid"] for rule in seed_data.all_rules()]
    assert len(uids) == len(set(uids)) == 115

    # A rule listed by two teams is sent once, owned by the first.
    team = SAMPLE["teams"][0]
    monkeypatch.setitem(seed_data.SAMPLE, "teams", [team, team])
    monkeypatch.setitem(seed_data.CLOUD, "teams", [])
    assert [rule["uid"] for rule in seed_data.all_rules()] == [
        rule["uid"] for rule in team["rules"].values()
    ]


def test_seed_never_prints_token(
    grafana: respx.MockRouter, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mock_grafana(grafana, existing=False)

    env_path = seed(tmp_path)

    output = capsys.readouterr()
    assert TOKEN not in output.out + output.err
    assert (
        GRAFANA not in output.out + output.err
    )  # a value of .env, which stack.py keeps off screen
    assert f"GRAFANA_ADMIN_TOKEN={TOKEN}" in env_path.read_text().splitlines()
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600


def test_seed_keeps_other_env_lines(grafana: respx.MockRouter, tmp_path: Path) -> None:
    mock_grafana(grafana, existing=False)
    env_path = tmp_path / ".env"
    env_path.write_text(
        "# local settings\nSESSION_SECRET=keep-me-0123456789\n"
        "GRAFANA_URL=http://old\nGRAFANA_ADMIN_TOKEN=old\nLOG_LEVEL=debug\n"
    )
    env_path.chmod(0o644)

    seed_grafana.main(GRAFANA, env_path)

    assert env_path.read_text().splitlines() == [
        "# local settings",
        "SESSION_SECRET=keep-me-0123456789",
        f"GRAFANA_URL={GRAFANA}",
        f"GRAFANA_ADMIN_TOKEN={TOKEN}",
        "LOG_LEVEL=debug",
    ]
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600
