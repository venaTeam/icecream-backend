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
import httpx
import httpx._config as httpx_config
import pytest
import yaml
from alerts_bi_shared.config.sql import load_sql_config

from icecream.config import Settings

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "openshift"
BACKEND = "icecream-backend"
FRONTEND = "icecream-frontend"
EXPORTER = "nginx-exporter"
SECRET = "icecream-secrets"
CONFIG = "icecream-config"
# A secret setting's name: a token, a password, a secret, a key, or the SQL login.
SECRET_NAME = re.compile(r"(TOKEN|PASSWORD|SECRET|_KEY|_USER)$")
SECRET_LOOKING = re.compile(r"TOKEN|PASSWORD|SECRET|KEY|_USER$")
PARAMETER = re.compile(r"\$\{([A-Z0-9_]+)\}")
ROUTE_TIMEOUT = "haproxy.router.openshift.io/timeout"
# What `oc create secret --from-env-file` and `oc process --param-file` read: no quotes, no
# spaces, comments only on their own lines (as alerts-bi-admin's test of its own examples).
ENV_FILE_LINE = re.compile(r"""[A-Z][A-Z0-9_]*=[^"'#\s]*""")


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


def _declared(name: str) -> dict[str, dict[str, Any]]:
    """The parameters a Template declares, by name."""
    parameters = yaml.safe_load((DEPLOY / name).read_text("utf-8"))["parameters"]
    return {p["name"]: p for p in parameters}


def _admin_file(name: str) -> Path:
    """A file of the admin checkout: skipped when ALERTS_BI_ADMIN_DIR is unset, a failure when it is
    set to a place without the file (a wrong path must not look like a pass)."""
    admin = os.environ.get("ALERTS_BI_ADMIN_DIR")
    if not admin:
        pytest.skip("set ALERTS_BI_ADMIN_DIR to the alerts-bi-admin checkout to compare with it")
    path = Path(admin) / "deploy" / "openshift" / name
    if not path.is_file():
        pytest.fail(f"ALERTS_BI_ADMIN_DIR is set but has no deploy/openshift/{name}: {path}")
    return path


def _section(heading: str) -> str:
    """The runbook text under one `## ` heading."""
    readme = (DEPLOY / "README.md").read_text("utf-8")
    return re.split(rf"^## {re.escape(heading)}$", readme, flags=re.MULTILINE)[1].split("\n## ")[0]


def _routes() -> list[dict[str, Any]]:
    """HOST's Route, then one for each legacy host as the runbook's loop renders them: from
    values.env, `--ignore-unknown-parameters`, and -p for the host and the name."""
    values = _env_file("values.example.env")
    legacy = [h for h in values["LEGACY_HOSTS"].split(",") if h]
    return list(_objects("Route").values()) + [
        _load(
            "legacy-route.yaml",
            values | {"LEGACY_HOST": h, "ROUTE_NAME": "icecream-legacy-" + h.replace(".", "-")},
        )["objects"][0]
        for h in legacy
    ]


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
    # The log library's settings, and the http client's (SSL_CERT_FILE, SSL_CERT_DIR).
    libraries = inspect.getsource(logging_setup) + inspect.getsource(httpx_config)
    return set(re.findall(r"""["']([A-Z][A-Z0-9_]+)["']""", code)) | set(
        re.findall(r"""os\.environ\.get\(\s*["']([A-Z_]+)["']""", libraries)
    )


def test_the_example_values_are_exactly_the_template_parameters() -> None:
    declared = _declared("icecream.yaml")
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
    for name in ("BACKEND_IMAGE", "FRONTEND_IMAGE", "NGINX_EXPORTER_IMAGE"):
        assert re.search(r"@sha256:[0-9a-f]{64}$", values[name]), name
    template = _template()
    images = {
        c["name"]: c["image"] for name in (BACKEND, FRONTEND) for c in _pod(name)["containers"]
    }
    assert images == {
        BACKEND: values["BACKEND_IMAGE"],
        FRONTEND: values["FRONTEND_IMAGE"],
        EXPORTER: values["NGINX_EXPORTER_IMAGE"],
    }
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
    frontend, _exporter = _pod(FRONTEND)["containers"]
    assert _env(frontend)["BACKEND_URL"]["value"] == f"http://{BACKEND}:{port}"


def test_the_frontend_listens_on_8080() -> None:
    frontend, exporter = _pod(FRONTEND)["containers"]
    assert frontend["ports"] == [{"name": "http", "containerPort": 8080}]
    assert _objects("Service")[FRONTEND]["spec"]["ports"] == [
        {"name": "http", "port": 8080, "targetPort": "http"},
        {"name": "metrics", "port": 9113, "targetPort": "metrics"},
    ]
    # The exporter's /metrics is for the cluster: every Route names the `http` port.
    assert exporter["name"] == EXPORTER
    assert exporter["ports"] == [{"name": "metrics", "containerPort": 9113}]
    for file in ("icecream.yaml", "legacy-route.yaml"):
        raw = yaml.safe_load((DEPLOY / file).read_text("utf-8"))["objects"]
        for route in (o for o in raw if o["kind"] == "Route"):
            assert route["spec"]["port"] == {"targetPort": "http"}, file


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
    routes = _routes()
    assert [r["spec"]["host"] for r in routes] == [values["HOST"], *legacy]
    assert len({r["metadata"]["name"] for r in routes}) == len(routes)
    for route in routes:
        assert route["spec"]["to"] == {"kind": "Service", "name": FRONTEND}
        assert route["spec"]["port"] == {"targetPort": "http"}
        assert route["spec"]["tls"]["termination"] == "edge"
    readme = (DEPLOY / "README.md").read_text("utf-8")
    for step in (
        "-f legacy-route.yaml --param-file",
        "${LEGACY_HOSTS//,/ }",
        "icecream-legacy-${host//./-}",
    ):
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
    logging_template = _admin_file("logging.yaml")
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


def test_an_admin_dir_that_is_unset_skips_and_one_that_is_wrong_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("ALERTS_BI_ADMIN_DIR", raising=False)
    with pytest.raises(pytest.skip.Exception):
        _admin_file("logging.yaml")
    monkeypatch.setenv("ALERTS_BI_ADMIN_DIR", str(tmp_path))
    with pytest.raises(pytest.fail.Exception, match="ALERTS_BI_ADMIN_DIR"):
        _admin_file("logging.yaml")


def test_a_key_is_a_secret_name() -> None:
    assert SECRET_NAME.search("SOME_API_KEY") and not SECRET_NAME.search("SESSION_COOKIE_SECURE")


def test_the_example_files_follow_the_env_file_format() -> None:
    for name in ("values.example.env", "secrets.example.env"):
        for line in (DEPLOY / name).read_text("utf-8").splitlines():
            if line and not line.startswith("#"):
                assert ENV_FILE_LINE.fullmatch(line), f"{name}: {line}"


def test_sql_encryption_is_a_parameter_that_defaults_like_the_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SQL_ENCRYPT", raising=False)
    default = str(load_sql_config().encrypt).lower()
    assert _declared("icecream.yaml")["SQL_ENCRYPT"]["value"] == default
    assert _env_file("values.example.env")["SQL_ENCRYPT"] == default
    assert _objects("ConfigMap")[CONFIG]["data"]["SQL_ENCRYPT"] == default
    # The same default as alerts-bi-admin's own example, when its checkout is at hand.
    admin = _env_file_at(_admin_file("config.env.example"))
    assert admin["SQL_ENCRYPT"] == default


def _env_file_at(path: Path) -> dict[str, str]:
    lines = (line for line in path.read_text("utf-8").splitlines() if line and line[0] != "#")
    return {key: value for key, _, value in (line.partition("=") for line in lines)}


def test_a_private_ca_bundle_is_optional_and_the_http_client_reads_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The same ConfigMap and mount as alerts-bi-admin's pods; absent means an empty directory.
    pod = _pod(BACKEND)
    (backend,) = pod["containers"]
    (volume,) = [v for v in pod["volumes"] if v["name"] == "ca-bundle"]
    assert volume["configMap"] == {"name": "alerts-bi-ca-bundle", "optional": True}
    mount = {"name": "ca-bundle", "mountPath": "/etc/alerts-bi-ca", "readOnly": True}
    assert mount in backend["volumeMounts"]
    # SSL_CERT_FILE is empty unless the runbook's private-CA step sets it ...
    assert _declared("icecream.yaml")["SSL_CERT_FILE"]["value"] == ""
    assert "SSL_CERT_FILE" in _objects("ConfigMap")[CONFIG]["data"]
    assert "SSL_CERT_FILE=/etc/alerts-bi-ca/ca-bundle.crt" in (DEPLOY / "README.md").read_text()
    # ... and the client the backend builds (verify on, as in main.py) takes it from the
    # environment: an empty value is harmless, a path to nothing stops it.
    monkeypatch.setenv("SSL_CERT_FILE", "")
    httpx.AsyncClient(verify=True)
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing.crt"))
    with pytest.raises(FileNotFoundError):
        httpx.AsyncClient(verify=True)


def test_every_route_has_the_router_timeout() -> None:
    values = _env_file("values.example.env")
    legacy_default = _declared("legacy-route.yaml")["ROUTE_TIMEOUT"]["value"]
    assert legacy_default == _declared("icecream.yaml")["ROUTE_TIMEOUT"]["value"]
    assert _declared("icecream.yaml")["ROUTE_TIMEOUT"]["value"] == "30m"  # as admin's console
    assert values["ROUTE_TIMEOUT"] == "30m"
    routes = _routes()
    assert len(routes) >= 3
    for route in routes:
        assert route["metadata"]["annotations"][ROUTE_TIMEOUT] == values["ROUTE_TIMEOUT"]


def test_both_containers_have_small_fixed_resources() -> None:
    raw = yaml.safe_load((DEPLOY / "icecream.yaml").read_text("utf-8"))["objects"]
    for deployment in (o for o in raw if o["kind"] == "Deployment"):
        for container in deployment["spec"]["template"]["spec"]["containers"]:
            resources = container["resources"]
            # CPU is requested, never limited; memory has both, as in alerts-bi-admin's templates.
            assert set(resources["requests"]) == {"cpu", "memory"}
            assert set(resources["limits"]) == {"memory"}
            assert "${" not in str(resources)


def test_the_runbook_names_bash_for_its_loop() -> None:
    # zsh does not split ${LEGACY_HOSTS//,/ } into words, and sh has no ${var//a/b}.
    prose = re.sub(r"```.*?```", "", _section("Install"), flags=re.DOTALL)  # not the code fences
    assert re.search(r"\bbash\b", prose)


def test_the_old_routes_are_moved_before_the_new_ones_and_admission_is_checked() -> None:
    # A Route whose host another project's Route holds is HostAlreadyClaimed and serves nothing.
    admitted = "ADMITTED:.status.ingress[0].conditions[0].status"
    install = _section("Install")
    assert "HostAlreadyClaimed" in install and admitted in install
    assert admitted in _section("Check")
    cutover = _section("Import the old registry at cutover")
    order = [
        cutover.index("oc get route -A"),  # who holds the hosts
        cutover.index("-o yaml > "),  # a copy of each old Route, to put back
        cutover.index("oc delete route"),
        cutover.index("Install step 5"),
        cutover.index(admitted),
    ]
    assert order == sorted(order)


def test_the_cutover_copies_an_old_routes_certificate_without_printing_it() -> None:
    # A saved Route with its own certificate and key: without them on the new Route, the old
    # bookmark meets the router's default certificate, which is not for the old host.
    cutover = _section("Import the old registry at cutover")
    patch = cutover.index("oc patch --local")
    assert cutover.index("Install step 5") < patch < cutover.index("ADMITTED:")
    for part in (
        "{.spec.tls}",
        "--type merge --patch-file",
        "rm -f",  # the patch file holds the key
        "umask 077",
        "never `cat`",
    ):
        assert part in cutover, part
    # A PEM does not fit a --param-file line, so the Template takes none.
    assert not [n for n in _declared("legacy-route.yaml") if re.search(r"CERT|KEY", n)]
