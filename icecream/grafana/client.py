"""Grafana HTTP API client, for the admin account or (at login only) a user."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Mapping
from typing import Any

import httpx

from icecream.grafana.errors import (
    FolderNotFoundError,
    GrafanaAdminAuthError,
    GrafanaAPIError,
    GrafanaAuthError,
    GrafanaForbiddenError,
    RuleNotFoundError,
    failure,
)
from icecream.jsonio import dumps
from icecream.urls import quote_component

log = logging.getLogger(__name__)

GRAFANA_TIMEOUT_SECONDS = 15.0
ALERT_RULES_PATH = "/api/v1/provisioning/alert-rules"
RULER_PATH = "/api/ruler/grafana/api/v1/rules"
PAGE_SIZE = 1000
FOLDER = "dash-folder"  # the `type` of a folder in a search hit
GRAFANA_UNREACHABLE = "Grafana can't be reached. Try again."
_JSON = "application/json"


def ruler_rules(answer: Mapping[str, Any], folder_uid: str) -> list[dict[str, Any]]:
    """Each rule of a ruler answer (`{folder title: [group, ...]}`) in the provisioning API's
    shape, the one `rule_cache._live_rule` reads."""
    return [
        {
            "uid": alert["uid"],
            "title": alert["title"],
            "folderUID": folder_uid,
            "ruleGroup": group["name"],
            "labels": rule.get("labels") or {},
            "annotations": rule.get("annotations") or {},
            "for": rule.get("for"),
            "updated": alert.get("updated"),
            "data": alert.get("data") or [],
            "condition": alert.get("condition"),
            "noDataState": alert.get("no_data_state"),
            "execErrState": alert.get("exec_err_state"),
        }
        for groups in answer.values()
        for group in groups
        for rule in group.get("rules") or []
        if (alert := rule.get("grafana_alert"))
    ]


def group_path(folder_uid: str, group: str) -> str:
    return (
        f"/api/v1/provisioning/folder/{quote_component(folder_uid)}"
        f"/rule-groups/{quote_component(group)}"
    )


class GrafanaClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        base_url: str,
        *,
        username: str | None = None,
        password: str | None = None,
        token: str | None = None,
        admin: bool = False,
        timeout: float = GRAFANA_TIMEOUT_SECONDS,
    ) -> None:
        if admin and not token:
            raise ValueError("The admin client takes the service-account token only")
        self._http = http
        self._base_url = base_url
        self._org_id: int | None = None
        self._username = username
        self._password = password
        self._token = token
        self._admin = admin
        self._timeout = timeout

    def _authorization(self) -> str:
        if self._token:
            return f"Bearer {self._token}"
        pair = f"{self._username}:{self._password}".encode()
        return "Basic " + base64.b64encode(pair).decode("ascii")

    async def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        body: Any = None,
        disable_provenance: bool = False,
    ) -> tuple[int, str]:
        # Appended, so a sub-path in GRAFANA_URL is kept.
        url = self._base_url.removesuffix("/") + path
        headers = {"Accept": _JSON, "Content-Type": _JSON, "Authorization": self._authorization()}
        if disable_provenance:
            headers["X-Disable-Provenance"] = "true"
        try:
            response = await self._http.request(
                method,
                url,
                headers=headers,
                content=None if body is None else dumps(body),
                timeout=self._timeout,
            )
        except httpx.TimeoutException:
            raise GrafanaAPIError(
                f"Request to Grafana timed out after {int(self._timeout * 1000)}ms", 504, path
            ) from None
        except httpx.HTTPError as exc:
            # httpx's text can carry a URL or TLS details: the user sees only the fixed text.
            log.warning("[grafana] %s failed: %s", path, failure(exc))
            raise GrafanaAPIError(GRAFANA_UNREACHABLE, 502, path) from exc
        return response.status_code, response.text

    def _check(self, status: int, path: str, action: str, rule_uid: str | None = None) -> None:
        if self._admin and status in (401, 403):
            raise GrafanaAdminAuthError(status)
        if status == 401:
            raise GrafanaAuthError()
        if rule_uid is not None and status == 404:
            raise RuleNotFoundError(rule_uid)
        if not 200 <= status < 300:
            raise GrafanaAPIError(f"Failed to {action} (HTTP {status})", status, path)

    async def _get(self, path: str, action: str) -> Any:
        status, body = await self._request(path)
        self._check(status, path, action)
        return json.loads(body)

    # Alert rules

    async def get_rule(self, uid: str) -> dict[str, Any]:
        path = f"{ALERT_RULES_PATH}/{quote_component(uid)}"
        status, body = await self._request(path)
        self._check(status, path, "fetch rule", uid)
        return json.loads(body)  # type: ignore[no-any-return]

    async def create_editable_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        status, body = await self._request(
            ALERT_RULES_PATH, method="POST", body=rule, disable_provenance=True
        )
        self._check(status, ALERT_RULES_PATH, "create editable rule")
        return json.loads(body)  # type: ignore[no-any-return]

    async def list_rules(self) -> list[dict[str, Any]]:
        rules = await self._get(ALERT_RULES_PATH, "list rules")
        if not isinstance(rules, list):
            raise TypeError("Grafana returned a non-list for the alert rules")
        return rules

    async def get_folder_rules(self, folder_uid: str) -> list[dict[str, Any]]:
        """The folder's rules, in the provisioning API's shape: one ruler request. A folder
        Grafana doesn't have has none."""
        path = f"{RULER_PATH}/{quote_component(folder_uid)}"
        status, body = await self._request(path)
        # Grafana 12.3 answers a folder it doesn't have with 403 here.
        if status == 404 or (status == 403 and not await self._folder_exists(folder_uid)):
            return []
        self._check(status, path, "fetch folder rules")
        return ruler_rules(json.loads(body), folder_uid)

    async def get_rule_group(self, folder_uid: str, group: str) -> list[dict[str, Any]]:
        """One rule group's rules, in one request; a group Grafana doesn't have has none."""
        path = group_path(folder_uid, group)
        status, body = await self._request(path)
        if status == 404:
            return []
        self._check(status, path, "read rule group")
        return [
            {**rule, "folderUID": folder_uid, "ruleGroup": group}
            for rule in (json.loads(body) or {}).get("rules") or []
        ]

    async def rule_group_interval(self, folder_uid: str, group: str) -> int:
        """The rule group's evaluation interval in seconds."""
        group_info = await self._get(group_path(folder_uid, group), "fetch rule group")
        return int(group_info.get("interval") or 0)

    async def list_rules_in_folder(self, folder_uid: str) -> list[dict[str, Any]]:
        return [rule for rule in await self.list_rules() if rule.get("folderUID") == folder_uid]

    async def update_rule(self, uid: str, rule: dict[str, Any]) -> dict[str, Any]:
        path = f"{ALERT_RULES_PATH}/{quote_component(uid)}"
        status, body = await self._request(path, method="PUT", body=rule, disable_provenance=True)
        self._check(status, path, "update rule", uid)
        return json.loads(body)  # type: ignore[no-any-return]

    async def delete_rule(self, uid: str) -> None:
        path = f"{ALERT_RULES_PATH}/{quote_component(uid)}"
        status, _body = await self._request(path, method="DELETE")
        self._check(status, path, "delete rule", uid)

    async def list_folders(self) -> list[dict[str, Any]]:
        """Every folder, nested ones too, as `{uid, title, ...}`. Grafana 12's `/api/folders`
        lists only the root's children, so this pages through the search. Only hits of type
        `dash-folder` count: a dashboard in the answer is not a folder."""
        folders: dict[str, dict[str, Any]] = {}
        seen: set[str] = set()
        page = 1
        while True:
            batch = await self._get(
                f"/api/search?type=dash-folder&limit={PAGE_SIZE}&page={page}", "list folders"
            )
            if not isinstance(batch, list):
                raise TypeError("Grafana returned a non-list for the folders")
            fresh = {hit["uid"]: hit for hit in batch if hit["uid"] not in seen}
            seen.update(fresh)
            folders.update({uid: hit for uid, hit in fresh.items() if hit.get("type") == FOLDER})
            # A page with nothing new: the server ignores `page`, so there is no end to wait for.
            if len(batch) < PAGE_SIZE or not fresh:
                return list(folders.values())
            page += 1

    async def get_folder_permissions(self, folder_uid: str) -> list[dict[str, Any]]:
        """Every grant on the folder, those a subfolder inherits from its parents included
        (`/api/folders/<uid>/permissions` leaves those out on Grafana 12)."""
        path = f"/api/access-control/folders/{quote_component(folder_uid)}"
        status, body = await self._request(path)
        if status == 404 or (status == 500 and not await self._folder_exists(folder_uid)):
            # Grafana 12.3 answers a folder it doesn't have with 500 here.
            raise FolderNotFoundError(folder_uid)
        if status == 403 and self._admin:
            # Every caller then reads as "no access": this line is the visible cause.
            log.warning("[grafana] the service account may not read folder permissions (HTTP 403)")
        self._check(status, path, "fetch folder permissions")
        grants = json.loads(body)
        if not isinstance(grants, list):
            raise TypeError("Grafana returned a non-list for the folder permissions")
        return grants

    async def get_folder(self, folder_uid: str) -> str | None:
        """The folder's title, or None when Grafana has no such folder."""
        path = f"/api/folders/{quote_component(folder_uid)}"
        status, body = await self._request(path)
        if status == 404:
            return None
        self._check(status, path, "fetch folder")
        return str(json.loads(body)["title"])

    async def _folder_exists(self, folder_uid: str) -> bool:
        """False only when Grafana says it has no such folder."""
        status, _body = await self._request(f"/api/folders/{quote_component(folder_uid)}")
        return status != 404

    # The signed-in user (login, with the user's own credentials)

    async def get_current_user(self) -> dict[str, Any]:
        return await self._get("/api/user", "fetch user")  # type: ignore[no-any-return]

    async def get_current_user_orgs(self) -> list[dict[str, Any]]:
        return await self._get("/api/user/orgs", "fetch user orgs")  # type: ignore[no-any-return]

    async def get_current_user_teams(self) -> list[dict[str, Any]]:
        return await self._get("/api/user/teams", "fetch user teams")  # type: ignore[no-any-return]

    async def current_org_id(self) -> int:
        """The org these credentials work in (cached): where folders and rules are read."""
        if self._org_id is None:
            org = await self._get("/api/org", "fetch current org")
            self._org_id = int(org["id"])
        return self._org_id

    # Other users (admin account, for the session re-check)

    async def lookup_user(self, login: str) -> dict[str, Any] | None:
        """The user by login; None when Grafana has no such user.

        Raises GrafanaForbiddenError when the admin account is not a Grafana server admin.
        """
        path = f"/api/users/lookup?loginOrEmail={quote_component(login)}"
        status, body = await self._request(path)
        if status == 404:
            return None
        if status == 403:
            raise GrafanaForbiddenError("user lookup needs a Grafana server admin")
        self._check(status, path, "look up user")
        return json.loads(body)  # type: ignore[no-any-return]

    async def get_user_orgs(self, user_id: int) -> list[dict[str, Any]]:
        return await self._get(f"/api/users/{user_id}/orgs", "fetch user orgs")  # type: ignore[no-any-return]

    async def get_user_teams(self, user_id: int) -> list[dict[str, Any]]:
        return await self._get(f"/api/users/{user_id}/teams", "fetch user teams")  # type: ignore[no-any-return]

    async def find_org_user(self, login: str) -> dict[str, Any] | None:
        """The current org's member with exactly this login (with its role), or None."""
        page = 1
        while True:
            result = await self._get(
                f"/api/org/users/search?query={quote_component(login)}"
                f"&perpage={PAGE_SIZE}&page={page}",
                "search org users",
            )
            users = result.get("orgUsers") or []
            match = next((user for user in users if user.get("login") == login), None)
            if match is not None or len(users) < PAGE_SIZE:
                return match
            page += 1

    async def list_teams(self) -> list[dict[str, Any]]:
        teams: list[dict[str, Any]] = []
        page = 1
        while True:
            result = await self._get(
                f"/api/teams/search?perpage={PAGE_SIZE}&page={page}", "search teams"
            )
            batch = result.get("teams") or []
            teams.extend(batch)
            if len(batch) < PAGE_SIZE:
                return teams
            page += 1

    async def get_team_members(self, team_id: int) -> list[dict[str, Any]]:
        return await self._get(f"/api/teams/{team_id}/members", "fetch team members")  # type: ignore[no-any-return]
