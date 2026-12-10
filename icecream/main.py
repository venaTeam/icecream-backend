"""FastAPI application factory: `uvicorn icecream.main:create_app --factory`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from alerts_bi_shared.db.connection import WebDatabasePool
from alerts_bi_shared.request_logging import RequestLogMiddleware
from anyio import to_thread
from dotenv import load_dotenv
from fastapi import FastAPI
from prometheus_client import CollectorRegistry

from icecream import health, metrics
from icecream.audit import RuleChanges
from icecream.compliance.client import COMPLIANCE_TIMEOUT, ComplianceClient
from icecream.config import ADMIN_TOKEN_REQUIRED, Settings
from icecream.cors import CorsMiddleware, OriginCheckMiddleware
from icecream.deps import Services
from icecream.errors import register_error_handlers
from icecream.grafana.access import ViewCache
from icecream.grafana.client import GrafanaClient
from icecream.grafana.queries import BACKTEST_TIMEOUT_S, QueryGrafana
from icecream.grafana.rule_cache import TeamRuleCache
from icecream.jsonio import BodyLimitMiddleware
from icecream.logs import configure
from icecream.metrics import MetricsMiddleware
from icecream.registry.store import RegistryStore, SqlRegistry
from icecream.replay import Replays
from icecream.requests import RequestStore, SqlRequests
from icecream.routes import (
    auth,
    backtest,
    checks,
    policies,
    rules_api,
    standard,
    teams,
    weekly,
)
from icecream.routes import requests as request_routes
from icecream.session.middleware import SessionMiddleware
from icecream.session.recheck import SessionRechecker, TeamDirectory
from icecream.session.store import SessionStore, SqlSessionStore
from icecream.sql import open_pool
from icecream.standard import StandardSchemaCache
from icecream.teams import TeamStore
from icecream.weekly import WeeklyReader

log = logging.getLogger(__name__)

SESSION_CLEANUP_SECONDS = 3600


async def _clean_up_sessions(sessions: SessionStore, rechecker: SessionRechecker) -> None:
    """At start and then hourly, in the background: a slow or down SQL Server never delays start."""
    while True:
        try:
            # Abandoned on shutdown, so the stop doesn't wait on it. Its worker thread is not a
            # daemon: against a SQL Server that is down, the process can stay up until the connect
            # gives up (SQL_REQUEST_TIMEOUT_MS).
            removed = await to_thread.run_sync(sessions.delete_expired, abandon_on_cancel=True)
            if removed:
                log.info("[sessions] removed %d expired session(s)", removed)
        except Exception:
            log.warning("[sessions] cleanup failed", exc_info=True)
        rechecker.prune()
        await asyncio.sleep(SESSION_CLEANUP_SECONDS)


def create_app(
    settings: Settings | None = None,
    *,
    clock: Callable[[], float] = time.time,
    sessions: SessionStore | None = None,
    registry: RegistryStore | None = None,
    requests: RequestStore | None = None,
    pool: WebDatabasePool | None = None,
) -> FastAPI:
    if settings is None:
        load_dotenv(Path.cwd() / ".env")
        settings = Settings.from_env()
    token = settings.grafana_admin_token
    if not token:
        raise ValueError(f"Invalid configuration: {ADMIN_TOKEN_REQUIRED}")

    configure(settings)
    sql_pool = open_pool(settings) if pool is None else pool

    if registry is None:
        registry = SqlRegistry(sql_pool, clock)
    if requests is None:
        requests = SqlRequests(sql_pool, clock)
    if sessions is None:
        sessions = SqlSessionStore(sql_pool, settings, clock)

    grafana_http = httpx.AsyncClient(verify=not settings.grafana_insecure_tls)
    compliance_http = httpx.AsyncClient(timeout=COMPLIANCE_TIMEOUT)
    admin = GrafanaClient(grafana_http, settings.grafana_url, token=token, admin=True)
    compliance = ComplianceClient(
        compliance_http,
        settings.compliance_service_url,
        grafana_url=settings.grafana_url,
        token=token,
    )
    rechecker = SessionRechecker(
        admin,
        TeamDirectory(admin, clock=clock),
        interval_seconds=settings.session_recheck_hours * 3600,
        clock=clock,
    )
    services = Services(
        settings=settings,
        pool=sql_pool,
        registry=registry,
        requests=requests,
        rule_changes=RuleChanges(sql_pool, clock),
        teams=TeamStore(sql_pool, settings.grafana_url, clock),
        weekly=WeeklyReader(sql_pool),
        sessions=sessions,
        compliance=compliance,
        admin=admin,
        grafana_http=grafana_http,
        standard_schema=StandardSchemaCache(compliance, clock=clock),
        rule_cache=TeamRuleCache(admin, clock),
        view_cache=ViewCache(clock),
        rechecker=rechecker,
        clock=clock,
        queries=QueryGrafana(
            grafana_http, settings.grafana_url, token=token, admin=True, timeout=BACKTEST_TIMEOUT_S
        ),
        query_access=ViewCache(clock),
        replays=Replays(clock),
        previews=set(),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        log.info("UI backend listening on port %s", settings.port)
        log.info("Compliance service: %s", settings.compliance_service_url)
        cleanup = asyncio.create_task(_clean_up_sessions(sessions, rechecker))
        try:
            yield
        finally:
            cleanup.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cleanup
            await grafana_http.aclose()
            await compliance_http.aclose()
            sql_pool.dispose()

    # One schema per model, so the generated client's names are the models' own.
    app = FastAPI(
        lifespan=lifespan,
        title="Icecream",
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        separate_input_output_schemas=False,
    )
    app.state.services = services
    app.state.metrics = CollectorRegistry()
    register_error_handlers(app)

    for module in (
        metrics,
        health,
        auth,
        standard,
        policies,
        backtest,
        teams,
        weekly,
        rules_api,
        checks,
        request_routes,
    ):
        app.include_router(module.router)

    if settings.assistant_enabled:
        # The one allowed import (tests/assistant/test_boundary.py).
        from icecream.assistant.routes import mount

        mount(app, services)

    # The last added runs first: CORS answers preflights, then the origin check,
    # then the session loads.
    app.add_middleware(
        SessionMiddleware,
        store=sessions,
        secret=settings.session_secret,
        cookie_secure=settings.session_cookie_secure,
    )
    app.add_middleware(OriginCheckMiddleware, origins=settings.cors_origins)
    app.add_middleware(CorsMiddleware, origins=settings.cors_origins)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(MetricsMiddleware, registry=app.state.metrics)
    # Outermost: one `http.request` record for every request, whatever answers it.
    app.add_middleware(RequestLogMiddleware)
    return app
