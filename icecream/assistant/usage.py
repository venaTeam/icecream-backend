"""Assistant usage as Prometheus metrics, through prometheus_client.

Counters and the answer-time histogram live in memory (Prometheus keeps the history); migration
totals are read from the registry at each scrape. No login, team, message, answer, label or
annotation in any metric (NF-5, NF-6).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator

from alerts_bi_shared.db.connection import WebDatabasePool
from prometheus_client import CollectorRegistry, Counter, Histogram
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric
from prometheus_client.exposition import choose_encoder
from prometheus_client.registry import Collector

from icecream.grafana.errors import failure

log = logging.getLogger(__name__)

# Up to the 240 s turn deadline, so slow days still show their real median.
BUCKETS = (1.0, 2.0, 5.0, 10.0, 20.0, 30.0, 60.0, 90.0, 120.0, 180.0, 240.0)
WINDOWS = {"1d": 1, "7d": 7, "30d": 30}
DAY_S = 86400.0
# /metrics takes no token: however often it is asked, SQL is read at most this often.
COUNTS_TTL_S = 15.0
MIGRATION_COUNTS = """
SELECT CASE WHEN created_via = N'assistant' THEN 'assistant' ELSE 'form' END AS via, COUNT(*) AS n
FROM rule_migrations
WHERE created_via IN (N'assistant', N'create', N'clone', N'clone-and-delete', N'request')
GROUP BY CASE WHEN created_via = N'assistant' THEN 'assistant' ELSE 'form' END"""


def migration_counts(pool: WebDatabasePool) -> dict[str, int]:
    """V2 rules made, by surface: {"assistant": n, "form": n}. Read-only."""
    with pool.connect() as db:
        rows = db.query(MIGRATION_COUNTS)
    return {str(row["via"]): int(row["n"]) for row in rows}


class _Scraped(Collector):
    """Values worked out at each scrape: active users, and the registry's migration totals."""

    def __init__(self, usage: Usage) -> None:
        self._usage = usage

    def collect(self) -> Iterator[Metric]:
        now = self._usage.clock()
        last_turns = list(self._usage.last_turn.values())
        users = GaugeMetricFamily(
            "assistant_active_users", "Users with a chat answer in the window.", labels=["window"]
        )
        for window, days in WINDOWS.items():
            users.add_metric([window], sum(1 for t in last_turns if now - t < days * DAY_S))
        yield users
        try:
            counts = self._usage.cached_migration_counts()
        except Exception as exc:
            log.warning("[assistant] migration counts unavailable: %s", failure(exc))
            return
        migrations = CounterMetricFamily(
            "alert_migrations",
            "V2 rules made, from the assistant's card or the form.",
            labels=["via"],
        )
        for via, n in counts.items():
            migrations.add_metric([via], n)
        yield migrations


class Usage:
    """One per app, on the app's CollectorRegistry (not the process-global one)."""

    def __init__(
        self,
        migration_counts: Callable[[], dict[str, int]],
        clock: Callable[[], float],
        metrics: CollectorRegistry | None = None,
    ) -> None:
        self.migration_counts = migration_counts
        self.clock = clock
        # shortcut: in memory, so a restart starts the count again; move to SQL with EA-5's tables
        self.last_turn: dict[str, float] = {}
        self.metrics = metrics or CollectorRegistry()
        self._counts: dict[str, int] = {}
        self._counted_at = float("-inf")
        self._counts_lock = threading.Lock()
        self._turns = Counter("assistant_turns", "Chat answers given.", registry=self.metrics)
        self._shown = Counter(
            "assistant_cards_shown", "Suggestion cards shown.", registry=self.metrics
        )
        self._seconds = Histogram(
            "assistant_turn_duration_seconds",
            "Time to answer one chat message.",
            buckets=BUCKETS,
            registry=self.metrics,
        )
        self.metrics.register(_Scraped(self))

    def turn(self, login: str, seconds: float, cards: int) -> None:
        self._turns.inc()
        self._shown.inc(cards)
        self._seconds.observe(seconds)
        now = self.clock()
        # Rebuilt, not changed in place: a scrape in another thread may be reading the old one.
        self.last_turn = {
            **{who: t for who, t in self.last_turn.items() if now - t < WINDOWS["30d"] * DAY_S},
            login: now,
        }

    def cached_migration_counts(self) -> dict[str, int]:
        # One read at a time, and a failed read waits its 15 s too: scrapes can't pile up on SQL.
        with self._counts_lock:
            now = self.clock()
            if now - self._counted_at >= COUNTS_TTL_S:
                self._counted_at = now
                self._counts = self.migration_counts()
            return self._counts

    def expose(self, accept: str | None) -> tuple[bytes, str]:
        """The scrape body and its content type, in the format Prometheus asked for."""
        encoder, content_type = choose_encoder(accept or "")
        return encoder(self.metrics), content_type
