"""The Grafana calls the assistant makes, which are Icecream's own since the pages run them too
(`icecream.grafana.queries`): a rule preview, a backtest and a data source's permissions."""

from __future__ import annotations

from icecream.grafana.queries import BacktestDisabledError
from icecream.grafana.queries import QueryGrafana as AssistantGrafana

__all__ = ["AssistantGrafana", "BacktestDisabledError"]
