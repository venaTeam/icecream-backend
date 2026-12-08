"""Sessions against a real SQL Server (SQL_TEST_DATABASE) and the local Grafana (127.0.0.1:3400).

These tests insert and delete their own `web_sessions` rows, whose logins start with `icecream-it-`,
and never reset, drop or migrate the database: admin's fixtures own it. Grafana's users are made
for the test and deleted after. Run with `pytest -m integration -rs`; the normal run leaves them out.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from alerts_bi_shared.config.sql import load_sql_config
from alerts_bi_shared.db.connection import WebDatabasePool
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from icecream.config import Settings
from icecream.errors import DatabaseUnavailableError
from icecream.main import create_app
from icecream.session.middleware import COOKIE_NAME, sign
from icecream.session.store import SessionData, SqlSessionStore
from icecream.sql import open_pool
from tests.conftest import DAY, FakeClock, use_cookie
from tests.contracts.session_store_contract import (
    LOGIN_PREFIX,
    SessionStoreContract,
    StoreFactory,
)
from tests.test_auth_session import session_id

pytestmark = pytest.mark.integration

LOCAL_GRAFANA = "http://127.0.0.1:3400"
ENV_FILE = Path(__file__).parents[2] / ".env"
# Nothing listens here: Grafana "down".
DEAD_GRAFANA = "http://127.0.0.1:1"


class GrafanaUser:
    """A user made in the local Grafana for one test; deleted after it."""

    def __init__(self, admin: httpx.Client) -> None:
        self._admin = admin
        self.login = f"{LOGIN_PREFIX}{uuid.uuid4().hex[:8]}"
        self.password = secrets.token_urlsafe(16)
        created = admin.post(
            "/api/admin/users",
            json={
                "name": self.login,
                "login": self.login,
                "email": f"{self.login}@example.test",
                "password": self.password,
            },
        )
        created.raise_for_status()
        self.id = created.json()["id"]

    def disable(self) -> None:
        self._admin.post(f"/api/admin/users/{self.id}/disable").raise_for_status()

    def delete(self) -> None:
        self._admin.delete(f"/api/admin/users/{self.id}")


@pytest.fixture
def grafana_user() -> Iterator[GrafanaUser]:
    with httpx.Client(base_url=LOCAL_GRAFANA, auth=("admin", "admin"), timeout=5) as admin:
        try:
            admin.get("/api/health").raise_for_status()
        except httpx.HTTPError as exc:
            pytest.skip(f"The local Grafana is not reachable: {type(exc).__name__}")
        user = GrafanaUser(admin)
        try:
            yield user
        finally:
            user.delete()


@pytest.fixture
def sql_settings(settings: Settings) -> Settings:
    """The app on the test database and the local Grafana, with the seeded service account."""
    # As the app reads it: the environment wins over .env.
    token = os.environ.get("GRAFANA_ADMIN_TOKEN") or dotenv_values(ENV_FILE).get(
        "GRAFANA_ADMIN_TOKEN"
    )
    if not token:
        pytest.skip("No GRAFANA_ADMIN_TOKEN: run `python local/seed_grafana.py` first")
    return replace(
        settings,
        grafana_url=LOCAL_GRAFANA,
        grafana_admin_token=token,
        sql_database=load_sql_config().test_database,
    )


def delete_test_rows(pool: WebDatabasePool) -> None:
    with pool.connect() as db, db.transaction():
        db.execute(
            "DELETE FROM web_sessions WHERE login LIKE :prefix", {"prefix": f"{LOGIN_PREFIX}%"}
        )


@pytest.fixture
def pool(sql_settings: Settings) -> Iterator[WebDatabasePool]:
    pool = open_pool(sql_settings)
    delete_test_rows(pool)  # what a crashed run left
    try:
        yield pool
    finally:
        delete_test_rows(pool)
        pool.dispose()


@pytest.fixture
def clock() -> FakeClock:
    # Three days back, and no test advances it past now. The app's cleanup at start then only
    # removes rows that are expired in real time too, never another user's live session.
    return FakeClock(float(int(time.time()) - 3 * DAY))


def rows(pool: WebDatabasePool, login: str | None = None) -> list[dict[str, Any]]:
    with pool.connect() as db:
        if login is None:
            return db.query("SELECT * FROM web_sessions")
        return db.query("SELECT * FROM web_sessions WHERE login = :login", {"login": login})


def started(settings: Settings, clock: FakeClock) -> TestClient:
    """A new app on the settings' database; enter it with `with` to run its lifespan."""
    return TestClient(create_app(settings, clock=clock))


def sign_in(client: TestClient, user: GrafanaUser, password: str | None = None) -> httpx.Response:
    return client.post(
        "/api/auth/login", json={"username": user.login, "password": password or user.password}
    )


class TestSqlSessionStore(SessionStoreContract):
    @pytest.fixture
    def make_store(self, pool: WebDatabasePool) -> StoreFactory:
        return lambda settings, clock: SqlSessionStore(pool, settings, clock)


def test_a_failed_query_logs_no_session_id_or_team(
    sql_settings: Settings,
    pool: WebDatabasePool,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(secrets, "token_urlsafe", lambda _size: "SID-MARKER-0123456789")
    store = SqlSessionStore(pool, sql_settings, clock)
    # A login too long for its column: SQL Server refuses the insert.
    data = SessionData(login=LOGIN_PREFIX + "x" * 300, teams=[{"id": 1, "name": "TEAM-MARKER"}])
    with pytest.raises(DatabaseUnavailableError):
        store.create(data)
    output = capsys.readouterr()
    logged = output.out + output.err
    assert "A session query failed" in logged
    assert "SID-MARKER" not in logged
    assert "TEAM-MARKER" not in logged


class TestSignIn:
    def test_no_password_stored(
        self,
        sql_settings: Settings,
        pool: WebDatabasePool,
        grafana_user: GrafanaUser,
        clock: FakeClock,
    ) -> None:
        with started(sql_settings, clock) as client:
            response = sign_in(client, grafana_user)
            assert (response.status_code, response.json()) == (
                200,
                {"login": grafana_user.login, "is_admin": False},  # a new user: Viewer
            )
            sid = session_id(sql_settings, client)
        table = rows(pool)
        mine = [row for row in table if row["login"] == grafana_user.login]
        assert len(mine) == 1
        # The id is kept as its SHA-256 and nothing else.
        assert bytes(mine[0]["id_hash"]) == hashlib.sha256(sid.encode()).digest()
        for row in table:
            for value in row.values():
                assert grafana_user.password not in repr(value)
                assert sid not in repr(value)

    def test_wrong_password_is_401(
        self,
        sql_settings: Settings,
        pool: WebDatabasePool,
        grafana_user: GrafanaUser,
        clock: FakeClock,
    ) -> None:
        with started(sql_settings, clock) as client:
            response = sign_in(client, grafana_user, password="not-the-password")
        assert (response.status_code, response.json()["error"]) == (401, "unauthorized")
        assert "set-cookie" not in response.headers
        assert rows(pool, grafana_user.login) == []

    @pytest.mark.parametrize(
        "body", [{"username": "", "password": "x"}, {"username": "alice", "password": ""}]
    )
    def test_an_empty_field_is_400_with_no_grafana_call(
        self, sql_settings: Settings, clock: FakeClock, body: dict[str, str]
    ) -> None:
        with respx.mock(assert_all_called=False) as router, started(sql_settings, clock) as client:
            route = router.route().respond(500)
            response = client.post("/api/auth/login", json=body)
            assert (response.status_code, response.json()["error"]) == (400, "bad_request")
            assert not route.called

    def test_a_restart_keeps_the_session(
        self,
        sql_settings: Settings,
        pool: WebDatabasePool,
        grafana_user: GrafanaUser,
        clock: FakeClock,
    ) -> None:
        with started(sql_settings, clock) as first:
            assert sign_in(first, grafana_user).status_code == 200
            cookie = first.cookies[COOKIE_NAME]
        # A new app on the same database, as after a deploy or on a second replica.
        with started(sql_settings, clock) as second:
            use_cookie(second, cookie)
            response = second.get("/api/auth/me")
        assert (response.status_code, response.json()) == (
            200,
            {"login": grafana_user.login, "is_admin": False},  # a new user: Viewer
        )

    def test_sign_out_deletes_the_row(
        self,
        sql_settings: Settings,
        pool: WebDatabasePool,
        grafana_user: GrafanaUser,
        clock: FakeClock,
    ) -> None:
        with started(sql_settings, clock) as client:
            assert sign_in(client, grafana_user).status_code == 200
            assert len(rows(pool, grafana_user.login)) == 1
            cookie = client.cookies[COOKIE_NAME]
            response = client.post("/api/auth/logout")
            assert response.status_code == 200
            assert response.headers["set-cookie"].startswith(f"{COOKIE_NAME}=;")
            assert rows(pool, grafana_user.login) == []
            use_cookie(client, cookie)
            assert client.get("/api/auth/me").status_code == 401

    def test_a_cross_site_write_gets_403(
        self,
        sql_settings: Settings,
        pool: WebDatabasePool,
        grafana_user: GrafanaUser,
        clock: FakeClock,
    ) -> None:
        with started(sql_settings, clock) as client:
            assert sign_in(client, grafana_user).status_code == 200
            response = client.post("/api/auth/logout", headers={"Origin": "https://evil.example"})
            assert (response.status_code, response.json()["error"]) == (403, "forbidden")
            # Nothing was signed out.
            assert len(rows(pool, grafana_user.login)) == 1
            assert client.get("/api/auth/me").status_code == 200

    def test_cookie_without_row_is_401(
        self,
        sql_settings: Settings,
        pool: WebDatabasePool,
        grafana_user: GrafanaUser,
        clock: FakeClock,
    ) -> None:
        with started(sql_settings, clock) as client:
            assert sign_in(client, grafana_user).status_code == 200
            delete_test_rows(pool)  # signed out in another tab, or cleaned up
            response = client.get("/api/auth/me")
        assert (response.status_code, response.json()["error"]) == (401, "unauthorized")
        assert response.headers["set-cookie"].startswith(f"{COOKIE_NAME}=;")


class TestTheDailyCheck:
    def test_a_disabled_user_is_signed_out_at_the_next_check(
        self,
        sql_settings: Settings,
        pool: WebDatabasePool,
        grafana_user: GrafanaUser,
        clock: FakeClock,
    ) -> None:
        with started(sql_settings, clock) as client:
            assert sign_in(client, grafana_user).status_code == 200
            grafana_user.disable()
            # The check is daily: until then Grafana is not asked.
            clock.advance(DAY - 60)
            assert client.get("/api/auth/me").status_code == 200
            clock.advance(120)
            response = client.get("/api/auth/me")
            assert (response.status_code, response.json()["error"]) == (401, "unauthorized")
            assert response.headers["set-cookie"].startswith(f"{COOKIE_NAME}=;")
        assert rows(pool, grafana_user.login) == []

    def test_grafana_down_at_the_check_keeps_the_session(
        self,
        sql_settings: Settings,
        pool: WebDatabasePool,
        grafana_user: GrafanaUser,
        clock: FakeClock,
    ) -> None:
        with started(sql_settings, clock) as client:
            assert sign_in(client, grafana_user).status_code == 200
            cookie = client.cookies[COOKIE_NAME]
        clock.advance(DAY + 1)
        with started(replace(sql_settings, grafana_url=DEAD_GRAFANA), clock) as down:
            use_cookie(down, cookie)
            for _ in range(2):
                response = down.get("/api/auth/me")
                assert (response.status_code, response.json()) == (
                    200,
                    {"login": grafana_user.login, "is_admin": False},
                )
        assert len(rows(pool, grafana_user.login)) == 1


def test_a_database_that_cannot_be_opened_is_503_not_401(
    sql_settings: Settings, clock: FakeClock
) -> None:
    # The real driver's errors, not a fake's: the server answers, but not for this database.
    settings = replace(sql_settings, sql_database="icecream_no_such_database")
    with started(settings, clock) as client:
        use_cookie(client, f"s:{sign('some-session-id', settings.session_secret)}")
        response = client.get("/api/auth/me")
    assert (response.status_code, response.json()["error"]) == (503, "database_unavailable")
    assert "set-cookie" not in response.headers
