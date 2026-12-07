"""A team's folders and who may see them: titles only for a caller who may View the folder, and
no new folder the caller can't View. The store is a fake; Grafana is faked over HTTP."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icecream.contract.models import FolderRef, TeamIn
from icecream.grafana.client import GRAFANA_UNREACHABLE
from icecream.teams import NO_FOLDER_ACCESS, VERSION_CHANGED, TeamRecord
from tests.conftest import GRAFANA, FakeClock, login, mock_login, mock_permissions, mock_ruler
from tests.test_permissions import grant

TITLES = {"a": "Checkout API", "b": "Checkout DB", "c": "Platform"}
VIEWABLE = [grant("View", builtInRole="Viewer")]
HIDDEN = [grant("Edit", teamId=99, team="other")]


def url(uid: str) -> str:
    return f"{GRAFANA}/dashboards/f/{uid}/x"


def record(*uids: str, version: int = 1) -> TeamRecord:
    folders = [FolderRef(uid=uid, title=uid, url=url(uid)) for uid in uids]
    return TeamRecord(
        team_id="checkout",
        name="Checkout",
        v1_operators=[],
        v2_operators=[],
        folders=folders,
        version=version,
        level=None,
        links=[],
        folder_uids=list(uids),
    )


class FakeTeams:
    """What a route asks of the store: the team it holds, and the saves it was handed."""

    def __init__(self, current: TeamRecord | None = None) -> None:
        self.current = current
        self.saved: list[tuple[str, TeamIn]] = []

    def get(self, team_id: str) -> TeamRecord | None:
        return self.current

    def _save(self, how: str, body: TeamIn) -> TeamRecord:
        self.saved.append((how, body))
        uids = [u.split("/dashboards/f/")[1].split("/")[0] for u in body.folders]
        return record(*uids, version=(body.version or 0) + 1)

    def create(self, body: TeamIn, actor: str) -> TeamRecord:
        return self._save("create", body)

    def update(self, team_id: str, body: TeamIn, actor: str) -> TeamRecord:
        return self._save("update", body)


@pytest.fixture
def teams(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> FakeTeams:
    fake = FakeTeams(record("a"))
    monkeypatch.setattr(app.state.services, "teams", fake)
    return fake


@pytest.fixture
def known() -> dict[str, str]:
    """The folders Grafana has, by title; a test may add one."""
    return dict(list(TITLES.items())[:2])


@pytest.fixture
def folders(mock: respx.MockRouter, known: dict[str, str]) -> dict[str, respx.Route]:
    """Grafana has a and b, by title (not c); `a` may be viewed, `b` and `c` may not."""
    mock_ruler(mock, [], known)
    return {
        "a": mock_permissions(mock, VIEWABLE, "a"),
        "b": mock_permissions(mock, HIDDEN, "b"),
        "c": mock_permissions(mock, HIDDEN, "c"),
    }


def body(*uids: str, version: int | None = 1) -> dict[str, Any]:
    return {
        "name": "Checkout",
        "v1_operators": [],
        "v2_operators": [],
        "folders": [url(uid) for uid in uids],
        "version": version,
    }


def titles(response: Any) -> dict[str, str]:
    return {f["uid"]: f["title"] for f in response.json()["folders"]}


def test_a_title_only_for_a_folder_the_caller_may_view(
    logged_in: TestClient, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    teams.current = record("a", "b", "c")

    response = logged_in.get("/api/teams/checkout")

    assert response.status_code == 200
    # `a` is viewable and listed; `b` is listed but not viewable; `c` is not listed at all.
    assert titles(response) == {"a": "Checkout API", "b": "b", "c": "c"}
    assert "Checkout DB" not in response.text
    # Nothing is asked about a folder that has no title to show.
    assert [r.call_count for r in folders.values()] == [1, 1, 0]


def test_reads_within_30_seconds_ask_each_folder_once_and_a_write_asks_fresh(
    logged_in: TestClient,
    clock: FakeClock,
    teams: FakeTeams,
    folders: dict[str, respx.Route],
) -> None:
    teams.current = record("a", "b", "c")

    first = logged_in.get("/api/teams/checkout")
    clock.advance(29)
    second = logged_in.get("/api/teams/checkout")

    assert titles(first) == titles(second) == {"a": "Checkout API", "b": "b", "c": "c"}
    assert [r.call_count for r in folders.values()] == [1, 1, 0]
    clock.advance(2)  # past 30 s: asked again
    assert logged_in.get("/api/teams/checkout").status_code == 200
    assert [r.call_count for r in folders.values()] == [2, 2, 0]

    # The cache holds `a` as viewable; a save that adds it still asks Grafana.
    teams.current = record(version=1)
    assert logged_in.put("/api/teams/checkout", json=body("a", version=1)).status_code == 200
    assert folders["a"].call_count == 3


def test_an_org_admin_is_never_asked(
    client: TestClient, mock: respx.MockRouter, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    mock_login(mock, role="Admin")
    assert login(client).status_code == 200
    teams.current = record("a", "b", "c")

    response = client.get("/api/teams/checkout")

    assert titles(response) == {"a": "Checkout API", "b": "Checkout DB", "c": "c"}
    assert [r.call_count for r in folders.values()] == [0, 0, 0]


def test_a_failed_permission_call_shows_no_title(
    logged_in: TestClient,
    mock: respx.MockRouter,
    teams: FakeTeams,
    folders: dict[str, respx.Route],
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock.get(f"{GRAFANA}/api/access-control/folders/a").respond(500, text="sk-SECRET answer")
    mock.get(f"{GRAFANA}/api/folders/a").respond(200, json={})

    response = logged_in.get("/api/teams/checkout")

    # The team itself is answered; a title is shown only on a yes.
    assert (response.status_code, titles(response)) == (200, {"a": "a"})
    assert "sk-SECRET" not in caplog.text


def test_a_created_team_shows_titles_by_the_same_rule(
    logged_in: TestClient, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    response = logged_in.post("/api/teams", json=body("a"))

    assert (response.status_code, titles(response)) == (200, {"a": "Checkout API"})
    # One check per folder for the whole request: the one that allowed it also shows its title.
    assert folders["a"].call_count == 1


def test_create_refuses_a_folder_the_caller_cannot_view(
    logged_in: TestClient, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    response = logged_in.post("/api/teams", json=body("a", "b"))

    assert response.status_code == 422
    assert response.json() == {
        "error": "invalid_request",
        "message": "Some fields are not valid.",
        "fields": {"folders": NO_FOLDER_ACCESS},
    }
    assert teams.saved == []


def test_a_folder_grafana_does_not_know_is_refused_the_same_way(
    logged_in: TestClient, mock: respx.MockRouter, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    mock.get(f"{GRAFANA}/api/access-control/folders/gone").respond(404)

    response = logged_in.post("/api/teams", json=body("gone"))

    assert (response.status_code, response.json()["fields"]) == (422, {"folders": NO_FOLDER_ACCESS})
    assert teams.saved == []


PERMISSIONS = f"{GRAFANA}/api/access-control/folders/c"


@pytest.fixture
def new_folder(mock: respx.MockRouter, known: dict[str, str]) -> respx.Route:
    """`c` as Grafana answers it when its permissions can't be read (set per test); it exists."""
    known["c"] = TITLES["c"]
    return mock.get(PERMISSIONS)


@pytest.mark.parametrize("status", [403, 404])
def test_grafana_saying_no_is_the_no_access_text(
    logged_in: TestClient,
    teams: FakeTeams,
    folders: dict[str, respx.Route],
    new_folder: respx.Route,
    status: int,
) -> None:
    new_folder.respond(status, text="sk-SECRET answer")

    created = logged_in.post("/api/teams", json=body("c"))
    saved = logged_in.put("/api/teams/checkout", json=body("a", "c"))

    for answer in (created, saved):
        assert answer.status_code == 422
        assert answer.json() == {
            "error": "invalid_request",
            "message": "Some fields are not valid.",
            "fields": {"folders": NO_FOLDER_ACCESS},
        }
    assert teams.saved == []


@pytest.mark.parametrize("status", [400, 429, 500, 502, 503])
def test_grafana_failing_refuses_the_save_as_502_with_a_fixed_text(
    logged_in: TestClient,
    teams: FakeTeams,
    folders: dict[str, respx.Route],
    new_folder: respx.Route,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    caplog.set_level(logging.DEBUG)
    new_folder.respond(status, text="sk-SECRET answer")

    created = logged_in.post("/api/teams", json=body("c"))
    saved = logged_in.put("/api/teams/checkout", json=body("a", "c"))

    for answer in (created, saved):
        assert (answer.status_code, answer.json()) == (
            502,
            {"error": "grafana_error", "message": GRAFANA_UNREACHABLE},
        )
    assert teams.saved == []
    assert "sk-SECRET" not in created.text + saved.text + caplog.text


def test_grafana_unreachable_refuses_the_save_as_502(
    logged_in: TestClient,
    teams: FakeTeams,
    folders: dict[str, respx.Route],
    new_folder: respx.Route,
) -> None:
    new_folder.mock(side_effect=httpx.ConnectError("sk-SECRET connection refused"))

    response = logged_in.post("/api/teams", json=body("c"))

    assert (response.status_code, response.json()) == (
        502,
        {"error": "grafana_error", "message": GRAFANA_UNREACHABLE},
    )
    assert teams.saved == []


def test_the_service_account_being_rejected_is_its_own_502(
    logged_in: TestClient,
    teams: FakeTeams,
    folders: dict[str, respx.Route],
    new_folder: respx.Route,
) -> None:
    new_folder.respond(401)

    response = logged_in.post("/api/teams", json=body("c"))

    assert (response.status_code, response.json()["error"]) == (502, "grafana_admin_error")
    assert teams.saved == []


def test_a_403_shows_no_title_and_is_not_a_failure(
    logged_in: TestClient,
    teams: FakeTeams,
    folders: dict[str, respx.Route],
    caplog: pytest.LogCaptureFixture,
) -> None:
    folders["a"].respond(403)
    teams.current = record("a")

    response = logged_in.get("/api/teams/checkout")

    assert (response.status_code, titles(response)) == (200, {"a": "a"})
    assert "failed" not in caplog.text


def test_update_with_another_version_is_409_before_any_permission_call(
    logged_in: TestClient, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    # The folders to check are the ones added to the team as it is now (v1): a form from
    # another version has no such list.
    teams.current = record("a", version=1)

    for version in (0, 2):
        response = logged_in.put("/api/teams/checkout", json=body("a", "c", version=version))

        assert response.status_code == 409
        assert response.json() == {"error": "version_changed", "message": VERSION_CHANGED}

    assert teams.saved == []
    assert [r.call_count for r in folders.values()] == [0, 0, 0]


def test_update_at_the_current_version_checks_the_added_folders_and_saves(
    logged_in: TestClient, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    teams.current = record("a", version=1)

    response = logged_in.put("/api/teams/checkout", json=body("a", "b", version=1))

    # `b` is added and not viewable: asked about, refused, nothing saved.
    assert response.status_code == 422
    assert [r.call_count for r in folders.values()] == [0, 1, 0]
    assert teams.saved == []

    response = logged_in.put("/api/teams/checkout", json=body("a", version=1))

    assert response.status_code == 200
    assert [how for how, _ in teams.saved] == ["update"]


def test_a_team_without_folders_asks_nothing(
    logged_in: TestClient, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    assert logged_in.post("/api/teams", json=body()).status_code == 200
    assert [r.call_count for r in folders.values()] == [0, 0, 0]


def test_an_org_admin_may_add_any_folder(
    client: TestClient, mock: respx.MockRouter, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    mock_login(mock, role="Admin")
    assert login(client).status_code == 200

    response = client.post("/api/teams", json=body("a", "b", "c"))

    assert response.status_code == 200
    assert [r.call_count for r in folders.values()] == [0, 0, 0]
    assert len(teams.saved) == 1


def test_update_asks_only_about_folders_added(
    logged_in: TestClient, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    # The team has `b` already, which this caller can't View: it stays, and is not asked about
    # to allow the save (once for its title, which then shows as its UID).
    teams.current = record("b")

    response = logged_in.put("/api/teams/checkout", json=body("b", "a"))

    assert response.status_code == 200
    assert titles(response) == {"b": "b", "a": "Checkout API"}
    assert [r.call_count for r in folders.values()] == [1, 1, 0]
    assert [how for how, _ in teams.saved] == ["update"]


def test_update_refuses_an_added_folder_the_caller_cannot_view(
    logged_in: TestClient, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    teams.current = record("a")

    response = logged_in.put("/api/teams/checkout", json=body("a", "c"))

    assert (response.status_code, response.json()["fields"]) == (422, {"folders": NO_FOLDER_ACCESS})
    assert teams.saved == []
    # `a` was on the team, so only `c` was asked about.
    assert [r.call_count for r in folders.values()] == [0, 0, 1]


def test_update_of_an_unknown_team_is_404_before_any_check(
    logged_in: TestClient, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    teams.current = None

    response = logged_in.put("/api/teams/nobody", json=body("c"))

    assert (response.status_code, response.json()["error"]) == (404, "not_found")
    assert [r.call_count for r in folders.values()] == [0, 0, 0]


def test_a_folder_url_of_another_host_is_a_422_before_any_check(
    logged_in: TestClient, teams: FakeTeams, folders: dict[str, respx.Route]
) -> None:
    response = logged_in.post(
        "/api/teams", json={**body("a"), "folders": ["https://evil.example/dashboards/f/a/x"]}
    )

    assert response.status_code == 422
    assert list(response.json()["fields"]) == ["folders"]
    assert response.json()["fields"]["folders"] != NO_FOLDER_ACCESS
    assert teams.saved == []
    assert folders["a"].call_count == 0
