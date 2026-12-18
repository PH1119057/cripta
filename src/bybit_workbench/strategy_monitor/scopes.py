"""Decode and publish each active StrategyCard independently of other cards."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime

from bybit_workbench.universal_entry.contracts import FrozenPolicy, StrategyActivation
from bybit_workbench.universal_entry.materializer import materialize_plans
from bybit_workbench.universal_entry.runtime_loader import strategy_card_from_storage

from .demands import ContractError, compile_demands
from .engine import Algorithm, Scope
from .postgres import (
    ActiveCardRow,
    Connection,
    load_active_card_rows,
    load_catalogue,
    publish_demands,
)


@dataclass(frozen=True, slots=True)
class ScopeDiscovery:
    scopes: tuple[Scope, ...]
    blocked_activations: tuple[str, ...]


def _prepare(
    connection: Connection, raw: ActiveCardRow, algorithms: Mapping[str, Algorithm],
) -> tuple[Scope, ...]:
    if raw.event_id is None or not isinstance(raw.enabled_at, datetime):
        raise ContractError("activation event missing")
    if not isinstance(raw.scope, dict):
        raise ContractError("activation scope invalid")
    card = strategy_card_from_storage(
        raw.card_json, approved_at=raw.approved_at, approved_source=raw.approved_source,
    )
    activation = StrategyActivation(
        raw.activation_id, raw.strategy_id, raw.strategy_version, raw.card_fingerprint,
        True, raw.enabled_at, scope=FrozenPolicy.from_mapping(raw.scope),
        operator=str(raw.operator), source=str(raw.source),
    )
    plan, _ = materialize_plans(card, activation)
    exact = connection.execute("""
        SELECT entry_plan_fingerprint FROM strategy_entry.entry_plans
        WHERE entry_plan_fingerprint=%s AND strategy_id=%s AND strategy_version=%s
          AND strategy_config_fingerprint=%s
    """, (plan.entry_plan_fingerprint, raw.strategy_id, raw.strategy_version,
          raw.card_fingerprint)).fetchone()
    if exact != (plan.entry_plan_fingerprint,):
        raise ContractError("materialized EntryPlan not stored")
    value = compile_demands(card, activation, load_catalogue(connection), frozenset(algorithms))
    config = card.entry_policy.to_dict().get("monitor")
    if not isinstance(config, dict):
        raise ContractError("monitor config missing")
    validity = config.get("candidate_validity_seconds")
    anchor = config.get("anchor")
    if type(validity) is not int or not isinstance(anchor, dict):
        raise ContractError("explicit candidate validity and anchor required")
    scopes: list[Scope] = []
    for symbol in plan.symbols:
        matches = tuple(d for d in value.demands if (
            d.symbol == symbol and d.data_type_id == anchor.get("data_type_id")
            and d.grain == anchor.get("grain") and d.source_id == anchor.get("source_id")
        ))
        if len(matches) != 1:
            raise ContractError("one exact market event anchor required per symbol")
        scopes.append(Scope.from_plan(
            value, raw.event_id, plan, source_id=matches[0].source_id,
            instrument_id=matches[0].instrument_id, symbol=symbol, validity_seconds=validity,
            anchor_data_type_id=matches[0].data_type_id, anchor_grain=matches[0].grain,
        ))
    if not scopes:
        raise ContractError("no compute scopes")
    if not publish_demands(connection, raw.event_id, value):
        raise ContractError("activation changed before demand publication")
    return tuple(scopes)


def record_activation_state(
    connection: Connection, activation_id: str, event_id: int, config_ok: bool,
) -> None:
    result = connection.execute("""
        INSERT INTO strategy_monitor.activation_state(
            activation_id,activation_event_id,config_ok,reason
        )
        SELECT a.activation_id,e.activation_event_id,%s,%s
        FROM strategy_entry.strategy_activations a
        JOIN LATERAL (
            SELECT x.activation_event_id,x.enabled
            FROM strategy_entry.strategy_activation_events x
            WHERE x.activation_id=a.activation_id
            ORDER BY x.activation_event_id DESC LIMIT 1
        ) e ON e.enabled
        WHERE a.activation_id=%s AND e.activation_event_id=%s AND a.enabled
        ON CONFLICT (activation_id,activation_event_id) DO UPDATE SET
            config_ok=excluded.config_ok,reason=excluded.reason,observed_at=clock_timestamp()
        RETURNING activation_event_id
    """, (config_ok, "CONFIG_OK" if config_ok else "CONFIG_OR_DEMAND_UNVERIFIED",
          activation_id, event_id)).fetchone()
    if result != (event_id,):
        raise ContractError("activation changed before state publication")


def discover_scopes(
    connection: Connection, algorithms: Mapping[str, Algorithm],
) -> ScopeDiscovery:
    """The read model returns invalid cards visibly; never fail all on one bad card."""
    scopes: list[Scope] = []
    blocked: list[str] = []
    for row in load_active_card_rows(connection):
        try:
            prepared = _prepare(connection, row, algorithms)
            if row.event_id is None:
                raise ContractError("activation event missing")
            record_activation_state(connection, row.activation_id, row.event_id, True)
            scopes.extend(prepared)
        except Exception:
            blocked.append(row.activation_id)
            if row.event_id is not None:
                # No false durable state when the database is unreachable.
                with suppress(Exception):
                    record_activation_state(connection, row.activation_id, row.event_id, False)
    return ScopeDiscovery(tuple(scopes), tuple(blocked))
