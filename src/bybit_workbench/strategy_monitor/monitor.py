"""Bounded orchestration cycle; the PostgreSQL market reader is an internal port."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from .checkpoint_store import PostgresCheckpointStore
from .engine import Algorithm, Checkpoint, MarketFrame, Scope, ScopeKey, ScopeStatus, run_cycle
from .postgres import Connection
from .scopes import discover_scopes


@dataclass(frozen=True, slots=True)
class MonitorReport:
    scope_status: Mapping[ScopeKey, ScopeStatus]
    blocked_activations: tuple[str, ...]


def monitor_once(
    connection: Connection, algorithms: Mapping[str, Algorithm],
    read_market_frame: Callable[[Scope, Checkpoint | None], MarketFrame], now: datetime,
) -> MonitorReport:
    """Reload active cards every cycle; per-scope transactions never share a checkpoint."""
    store = PostgresCheckpointStore(connection)
    discovery = discover_scopes(connection, algorithms)
    result = run_cycle(discovery.scopes, store, read_market_frame, algorithms, now)
    return MonitorReport(result, discovery.blocked_activations)
