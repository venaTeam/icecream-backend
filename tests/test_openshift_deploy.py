"""The OpenShift templates, their example files and the settings the code reads stay in step.

The Template is read as YAML after `oc process`'s own substitution is done here with the values
of values.example.env. Setting names come from the code (`Settings.from_env`, `load_sql_config`,
the log library), so a setting that is renamed or added breaks these tests, not a deployment.
"""

from __future__ import annotations

import inspect
import os
import re
from pathlib import Path
from typing import Any

import alerts_bi_shared.logging_setup as logging_setup
import pytest
import yaml
from alerts_bi_shared.config.sql import load_sql_config

from icecream.config import Settings

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "openshift"
BACKEND = "icecream-backend"
FRONTEND = "icecream-frontend"
SECRET = "icecream-secrets"
CONFIG = "icecream-config"
# A secret setting's name: a token, a password, a secret, or the SQL login.
SECRET_NAME = re.compile(r"(TOKEN|PASSWORD|SECRET|_USER)$")
SECRET_LOOKING = re.compile(r"TOKEN|PASSWORD|SECRET|KEY|_USER$")
PARAMETER = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _env_file(name: str) -> dict[str, str]:
    """KEY=value lines as `oc` reads them: no quotes, comments only on their own lines."""
    pairs = (
        line.partition("=")
        for line in (DEPLOY / name).read_text("utf-8").splitlines()
        if line and not line.startswith("#")
    )
    return {key: value for key, _, value in pairs}


def _load(name: str, values: dict[str, str] | None = None) -> dict[str, Any]:
    """A Template with its parameters replaced: by `values`, else by the declared default."""
    text = (DEPLOY / name).read_text("utf-8")
    declared = yaml.safe_load(text)["parameters"]
    chosen = {p["name"]: p.get("value", "") for p in declared} | (values or {})
    loaded: dict[str, Any] = yaml.safe_load(PARAMETER.sub(lambda m: chosen[m[1]], text))
    return loaded


def _template() -> dict[str, Any]:
    return _load("icecream.yaml", _env_file("values.example.env"))


def _objects(kind: str) -> dict[str, dict[str, Any]]:
    return {o["metadata"]["name"]: o for o in _template()["objects"] if o["kind"] == kind}


def _pod(name: str) -> dict[str, Any]:
    pod: dict[str, Any] = _objects("Deployment")[name]["spec"]["template"]["spec"]
    return pod


def _env(container: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {e["name"]: e for e in container["env"]}


def _names_read() -> set[str]:
    """Every setting name the backend reads, taken from the code that reads it."""
    code = inspect.getsource(Settings.from_env) + inspect.getsource(load_sql_config)
    library = inspect.getsource(logging_setup)
    return set(re.findall(r"""["']([A-Z][A-Z0-9_]+)["']""", code)) | set(
        re.findall(r"""os\.environ\.get\(\s*["']([A-Z_]+)["']""", library)
    )


def test_the_example_values_are_exactly_the_template_parameters() -> None:
    declared = {
        p["name"]: p for p in yaml.safe_load((DEPLOY / "icecream.yaml").read_text())["parameters"]
    }
    values = _env_file("values.example.env")
    # LEGACY_HOSTS is read by the runbook, which makes a Route for each (a Template cannot repeat one).
    assert set(values) == set(declared) | {"LEGACY_HOSTS"}
    text = (DEPLOY / "icecream.yaml").read_text("utf-8")
    assert set(PARAMETER.findall(text.partition("\nparameters:\n")[0])) == set(declared)
    for name, parameter in declared.items():
        if "value" in parameter:
            assert values[name] == parameter["value"], name
        else:
            assert parameter.get("required") is True, name
            if re.search(r"[.]|://", values[name]):
                assert "example" in values[name], name  # a placeholder, never a real address
    assert "example" in values["LEGACY_HOSTS"]


def test_both_images_are_taken_by_digest() -> None:
    values = _env_file("values.example.env")
    for name in ("BACKEND_IMAGE", "FRONTEND_IMAGE"):
        assert re.search(r"@sha256:[0-9a-f]{64}$", values[name]), name
    template = _template()
    images = {
        c["name"]: c["image"] for name in (BACKEND, FRONTEND) for c in _pod(name)["containers"]
    }
    assert images == {BACKEND: values["BACKEND_IMAGE"], FRONTEND: values["FRONTEND_IMAGE"]}
    assert template["kind"] == "Template"


def test_the_backend_is_one_replica_and_is_recreated() -> None:
    spec = _objects("Deployment")[BACKEND]["spec"]
    assert spec["replicas"] == 1  # the rule cache lives in the process
    assert spec["strategy"] == {"type": "Recreate"}
    assert spec["template"]["metadata"]["labels"]["app"] == BACKEND


def test_every_container_runs_as_non_root_without_privileges() -> None:
    for name in (BACKEND, FRONTEND):
        pod = _pod(name)
        assert pod["securityContext"]["runAsNonRoot"] is True, name
        for container in pod["containers"]:
            context = container["securityContext"]
            assert context["allowPrivilegeEscalation"] is False, name
            assert context["capabilities"] == {"drop": ["ALL"]}, name
            assert context["readOnlyRootFilesystem"] is True, name


def test_the_backend_listens_where_the_template_says() -> None:
    port = Settings().port
    assert f"EXPOSE {port}" in (ROOT / "Dockerfile").read_text("utf-8")
    (backend,) = _pod(BACKEND)["containers"]
    assert backend["ports"] == [{"name": "http", "containerPort": port}]
    for probe in ("readinessProbe", "livenessProbe"):
        assert backend[probe]["httpGet"] == {"path": "/healthz", "port": "http"}
    assert _objects("Service")[BACKEND]["spec"]["ports"] == [
        {"name": "http", "port": port, "targetPort": "http"}
    ]
    (frontend,) = _pod(FRONTEND)["containers"]
    assert _env(frontend)["BACKEND_URL"]["value"] == f"http://{BACKEND}:{port}"


def test_the_frontend_listens_on_8080() -> None:
    (frontend,) = _pod(FRONTEND)["containers"]
    assert frontend["ports"] == [{"name": "http", "containerPort": 8080}]
    assert _objects("Service")[FRONTEND]["spec"]["ports"] == [
        {"name": "http", "port": 8080, "targetPort": "http"}
    ]


def test_the_secret_keys_are_the_secret_settings_the_code_reads() -> None:
    expected = {name for name in _names_read() if SECRET_NAME.search(name)}
    # The four the contract plan named, plus the ones added since: a count that only grows on purpose.
    assert {"GRAFANA_ADMIN_TOKEN", "SESSION_SECRET", "SQL_USER", "SQL_PASSWORD"} <= expected
    (backend,) = _pod(BACKEND)["containers"]
    refs = {
        name: e["valueFrom"]["secretKeyRef"]
        for name, e in _env(backend).items()
        if "secretKeyRef" in e.get("valueFrom", {})
    }
    assert set(refs) == expected
    for name, ref in refs.items():
        assert ref["name"] == SECRET and ref["key"] == name
    assert set(_env_file("secrets.example.env")) == expected
    assert all(value == "" for value in _env_file("secrets.example.env").values())


def test_no_secret_in_configmap() -> None:
    # A Secret object is not in the Template: applying one with no values would blank the real
    # Secret on every upgrade. The runbook creates it from secrets.example.env.
    assert "Secret" not in {o["kind"] for o in _template()["objects"]}
    data = _objects("ConfigMap")[CONFIG]["data"]
    assert not set(data) & {name for name in _names_read() if SECRET_NAME.search(name)}
    assert not [key for key in data if SECRET_LOOKING.search(key)]
    # And none of its values carries a login: user:password@host.
    assert not [key for key, value in data.items() if re.search(r"://[^/\s]*@", value)]
    assert not [key for key in _env_file("values.example.env") if SECRET_LOOKING.search(key)]


def test_the_configmap_keys_are_names_the_code_reads() -> None:
    data = _objects("ConfigMap")[CONFIG]["data"]
    assert set(data) <= _names_read(), sorted(set(data) - _names_read())
    # The names that differ from their parameter (COMPLIANCE_URL, ORIGIN, SQL_SERVER).
    values = _env_file("values.example.env")
    assert data["COMPLIANCE_SERVICE_URL"] == values["COMPLIANCE_URL"]
    assert data["CORS_ORIGIN"] == values["ORIGIN"]
    assert data["SQL_HOST"] == values["SQL_SERVER"]
    assert data["SESSION_COOKIE_SECURE"] == "true"
    # Everything the backend needs to start is in the pod, from the ConfigMap or the Secret.
    (backend,) = _pod(BACKEND)["containers"]
    assert backend["envFrom"] == [{"configMapRef": {"name": CONFIG}}]


def test_the_origin_is_the_route_host() -> None:
    values = _env_file("values.example.env")
    assert values["ORIGIN"] == f"https://{values['HOST']}"


def test_one_route_per_host_to_the_frontend_service() -> None:
    values = _env_file("values.example.env")
    legacy = [h for h in values["LEGACY_HOSTS"].split(",") if h]
    assert len(legacy) >= 2  # the portal and the migration tool
    routes = list(_objects("Route").values()) + [
        _load(
            "legacy-route.yaml",
            {"LEGACY_HOST": host, "ROUTE_NAME": "icecream-legacy-" + host.replace(".", "-")},
        )["objects"][0]
        for host in legacy
    ]
    assert [r["spec"]["host"] for r in routes] == [values["HOST"], *legacy]
    assert len({r["metadata"]["name"] for r in routes}) == len(routes)
    for route in routes:
        assert route["spec"]["to"] == {"kind": "Service", "name": FRONTEND}
        assert route["spec"]["port"] == {"targetPort": "http"}
        assert route["spec"]["tls"]["termination"] == "edge"
    readme = (DEPLOY / "README.md").read_text("utf-8")
    for step in ("legacy-route.yaml", "${LEGACY_HOSTS//,/ }", "icecream-legacy-${host//./-}"):
        assert step in readme, step


def test_the_runbook_has_its_sections() -> None:
    headings = re.findall(r"^## (.+)$", (DEPLOY / "README.md").read_text("utf-8"), re.MULTILINE)
    assert headings == [
        "Install",
        "Upgrade",
        "Check",
        "Rollback",
        "Import the old registry at cutover",
    ]


def test_the_backend_label_is_the_one_the_log_collector_admits() -> None:
    admin = os.environ.get("ALERTS_BI_ADMIN_DIR")
    logging_template = Path(admin or "/nonexistent") / "deploy" / "openshift" / "logging.yaml"
    if not logging_template.is_file():
        pytest.skip("set ALERTS_BI_ADMIN_DIR to the alerts-bi-admin checkout to compare the labels")
    policy = next(
        o
        for o in yaml.safe_load(logging_template.read_text("utf-8"))["objects"]
        if o["kind"] == "NetworkPolicy"
    )
    (expression,) = policy["spec"]["ingress"][0]["from"][0]["podSelector"]["matchExpressions"]
    assert expression["key"] == "app"
    assert BACKEND in expression["values"]
    labels = _objects("Deployment")[BACKEND]["spec"]["template"]["metadata"]["labels"]
    assert labels["app"] in expression["values"]
