"""Seed the local Grafana (see local/README.md) through its HTTP API.

The API, not file provisioning, because provisioned rules cannot be edited through the API
and Icecream edits and deletes rules. Re-running is safe: what exists is updated in place.
Writes GRAFANA_URL and GRAFANA_ADMIN_TOKEN to .env; prints only counts, never the token.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx

from env_file import update_env_file
from seed_data import DATA_SOURCE, FOLDERS, POLICIES, ROOT_RECEIVER, all_rules, contact_point_uid

DEFAULT_GRAFANA_URL = "http://127.0.0.1:3400"
ADMIN_AUTH = ("admin", "admin")  # local only, set by the compose file
SERVICE_ACCOUNT_NAME = "icecream-local"
TOKEN_NAME = "local-dev"
# Without this, Grafana marks API-created objects as provisioned and locks them in the UI.
EDITABLE = {"X-Disable-Provenance": "true"}


def _send(
    http: httpx.Client,
    method: str,
    path: str,
    body: Any = None,
    headers: Mapping[str, str] | None = None,
) -> Any:
    response = http.request(method, path, json=body, headers=headers)
    response.raise_for_status()
    return response.json() if response.content else None


def _exists(http: httpx.Client, path: str) -> bool:
    response = http.get(path)
    if response.status_code == 404:
        return False
    response.raise_for_status()
    return True


def _save(
    http: httpx.Client,
    *,
    exists: bool,
    create_path: str,
    update_path: str,
    body: Any,
    headers: Mapping[str, str] | None = None,
) -> None:
    """Create the object, or update it in place when it is already there."""
    if exists:
        _send(http, "PUT", update_path, body, headers)
    else:
        _send(http, "POST", create_path, body, headers)


def seed_data_source(http: httpx.Client) -> None:
    path = f"/api/datasources/uid/{DATA_SOURCE['uid']}"
    _save(
        http,
        exists=_exists(http, path),
        create_path="/api/datasources",
        update_path=path,
        body=DATA_SOURCE,
    )


def seed_folders(http: httpx.Client, folders: Mapping[str, str]) -> None:
    for uid, title in folders.items():
        path = f"/api/folders/{uid}"
        _save(
            http,
            exists=_exists(http, path),
            create_path="/api/folders",
            update_path=path,
            body={"uid": uid, "title": title, "overwrite": True},
        )


def seed_contact_points(http: httpx.Client, policies: list[str]) -> None:
    path = "/api/v1/provisioning/contact-points"
    existing = {point["uid"] for point in _send(http, "GET", path)}
    for policy in policies:
        uid = contact_point_uid(policy)
        point = {
            "uid": uid,
            "name": policy,
            "type": "webhook",
            "settings": {"url": f"http://localhost:9/{uid}"},
        }
        _save(
            http,
            exists=uid in existing,
            create_path=path,
            update_path=f"{path}/{uid}",
            body=point,
            headers=EDITABLE,
        )


def seed_policies(http: httpx.Client, policies: list[str]) -> None:
    """One route per policy: the `Appchi - <operator>` label sends the alert to its contact point."""
    tree = {
        "receiver": ROOT_RECEIVER,
        "routes": [
            {"receiver": policy, "object_matchers": [[policy, "=", "true"]]} for policy in policies
        ],
    }
    _send(http, "PUT", "/api/v1/provisioning/policies", tree, EDITABLE)


def seed_rules(http: httpx.Client, rules: list[dict[str, Any]]) -> None:
    path = "/api/v1/provisioning/alert-rules"
    for rule in rules:
        rule_path = f"{path}/{rule['uid']}"
        _save(
            http,
            exists=_exists(http, rule_path),
            create_path=path,
            update_path=rule_path,
            body=rule,
            headers=EDITABLE,
        )


def _service_account_id(http: httpx.Client) -> int:
    found = _send(http, "GET", f"/api/serviceaccounts/search?query={SERVICE_ACCOUNT_NAME}")
    # The search matches parts of names, so pick the exact one.
    for account in found["serviceAccounts"]:
        if account["name"] == SERVICE_ACCOUNT_NAME:
            return int(account["id"])
    created = _send(
        http, "POST", "/api/serviceaccounts", {"name": SERVICE_ACCOUNT_NAME, "role": "Admin"}
    )
    return int(created["id"])


def seed_token(http: httpx.Client) -> str:
    """A fresh token for the service account; Grafana shows a token only when it is made."""
    tokens_path = f"/api/serviceaccounts/{_service_account_id(http)}/tokens"
    for token in _send(http, "GET", tokens_path):
        if token["name"] == TOKEN_NAME:
            _send(http, "DELETE", f"{tokens_path}/{token['id']}")
    created = _send(http, "POST", tokens_path, {"name": TOKEN_NAME})
    return str(created["key"])


def main(grafana_url: str = DEFAULT_GRAFANA_URL, env_path: Path = Path(".env")) -> None:
    rules = list(all_rules())
    with httpx.Client(base_url=grafana_url, auth=ADMIN_AUTH, timeout=15.0) as http:
        seed_data_source(http)
        seed_folders(http, FOLDERS)
        seed_contact_points(http, POLICIES)
        seed_policies(http, POLICIES)
        seed_rules(http, rules)
        token = seed_token(http)
    update_env_file(env_path, {"GRAFANA_URL": grafana_url, "GRAFANA_ADMIN_TOKEN": token})
    print(
        f"Seeded {grafana_url}: 1 data source, {len(FOLDERS)} folders, "
        f"{len(POLICIES)} contact points, {len(rules)} rules, 1 service-account token."
    )
    print(f"Wrote GRAFANA_URL and GRAFANA_ADMIN_TOKEN to {env_path}.")


if __name__ == "__main__":
    main()
