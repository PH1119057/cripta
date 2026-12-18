"""PostgreSQL-only demand publication, isolated per activation revision.

A connection owned by the monitor must use autocommit; each call then opens
its own transaction. An exception/unknown commit is reconciled by retrying
the *same* event and immutable content, never by inventing another event.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from .demands import ContractError, DataDemand, DataType, DemandSet


class Cursor(Protocol):
    def fetchone(self) -> tuple[object, ...] | None: ...
    def fetchall(self) -> list[tuple[object, ...]]: ...


class Connection(Protocol):
    @property
    def autocommit(self) -> bool: ...
    def execute(self, query: str, params: tuple[object, ...] = ()) -> Cursor: ...
    def transaction(self) -> AbstractContextManager[object]: ...


@dataclass(frozen=True, slots=True)
class ActiveCardRow:
    """Raw card and activation evidence; parse each independently upstream."""

    activation_id: str
    event_id: int | None
    strategy_id: str
    strategy_version: str
    card_fingerprint: str
    card_json: object
    approved_at: object
    approved_source: object
    enabled_at: object
    scope: object
    operator: object
    source: object


def load_active_card_rows(connection: Connection) -> tuple[ActiveCardRow, ...]:
    rows = connection.execute("""
        SELECT a.activation_id, e.activation_event_id, a.strategy_id,
               a.strategy_version, a.strategy_config_fingerprint, c.card_json,
               c.approved_at, c.approved_source, a.enabled_at, a.scope, a.operator, a.source
        FROM strategy_entry.strategy_activations a
        LEFT JOIN strategy_entry.strategy_cards c
          ON (c.strategy_id, c.strategy_version, c.strategy_config_fingerprint) =
             (a.strategy_id, a.strategy_version, a.strategy_config_fingerprint)
        LEFT JOIN LATERAL (
            SELECT x.activation_event_id, x.enabled
            FROM strategy_entry.strategy_activation_events x
            WHERE x.activation_id = a.activation_id
            ORDER BY x.activation_event_id DESC LIMIT 1
        ) e ON e.enabled
        WHERE a.enabled ORDER BY a.activation_id
    """).fetchall()
    return tuple(
        ActiveCardRow(
            str(r[0]), int(str(r[1])) if r[1] is not None else None,
            str(r[2]), str(r[3]), str(r[4]), r[5], r[6], r[7], r[8], r[9], r[10], r[11],
        )
        for r in rows
    )


def load_catalogue(connection: Connection) -> Mapping[str, DataType]:
    grouped: dict[str, set[str]] = {}
    rows = connection.execute("""
        SELECT data_type_id, grain FROM strategy_monitor.data_type_grains
        ORDER BY data_type_id, grain
    """).fetchall()
    for data_type_id, grain in rows:
        grouped.setdefault(str(data_type_id), set()).add(str(grain))
    return {key: DataType(key, frozenset(grains)) for key, grains in grouped.items()}


def _current(connection: Connection, activation_id: str) -> tuple[object, ...] | None:
    return connection.execute("""
        SELECT e.activation_event_id, a.strategy_id, a.strategy_version,
               a.strategy_config_fingerprint
        FROM strategy_entry.strategy_activations a
        JOIN LATERAL (
            SELECT x.activation_event_id, x.enabled
            FROM strategy_entry.strategy_activation_events x
            WHERE x.activation_id = a.activation_id
            ORDER BY x.activation_event_id DESC LIMIT 1
        ) e ON e.enabled
        WHERE a.activation_id = %s AND a.enabled
    """, (activation_id,)).fetchone()


def _demand_values(demand: DataDemand) -> tuple[object, ...]:
    return (
        demand.data_type_id, demand.grain, demand.source_id, demand.instrument_id,
        demand.symbol, demand.history_units, demand.freshness_seconds,
        demand.causal_anchor, demand.provenance,
    )


def publish_demands(connection: Connection, event_id: int, value: DemandSet) -> bool:
    """Return False for a stale/disabled activation; True for exact publication.

    Identical replay is a readback success. A different payload for the same
    activation event is a contract error, not an update. Disabled activations
    are withdrawn by the database view, not by deleting immutable history.
    """
    if not connection.autocommit:
        raise ContractError("monitor requires a dedicated autocommit connection")
    if type(event_id) is not int or event_id <= 0:
        raise ContractError("invalid activation event")
    if not value.algorithm_id or not value.demands:
        raise ContractError("active demand publication cannot be empty")
    identity = (value.strategy_id, value.strategy_version, value.card_fingerprint)
    expected = (event_id, *identity)
    key = (value.activation_id, event_id)
    rows = tuple(sorted(_demand_values(d) for d in value.demands))
    manifest = (*identity, value.algorithm_id, len(rows))
    with connection.transaction():
        if _current(connection, value.activation_id) != expected:
            return False
        inserted = connection.execute("""
            INSERT INTO strategy_monitor.demand_manifests(
                activation_id, activation_event_id, strategy_id, strategy_version,
                card_fingerprint, algorithm_id, demand_count
            ) VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (activation_id, activation_event_id) DO NOTHING
            RETURNING activation_event_id
        """, (*key, *manifest)).fetchone()
        if inserted is not None:
            for ordinal, row in enumerate(rows, start=1):
                inserted_demand = connection.execute("""
                    INSERT INTO strategy_monitor.data_demands(
                        activation_id, activation_event_id, demand_count, ordinal,
                        data_type_id, grain, source_id, instrument_id, symbol,
                        history_units, freshness_seconds, causal_anchor, provenance
                    )
                    SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                    FROM identity.market_sources s
                    JOIN identity.instruments i ON i.venue_id = s.venue_id
                    WHERE s.market_source_id = %s AND i.instrument_id = %s
                      AND i.external_symbol = %s
                      AND s.status = 'ACTIVE' AND i.status = 'ACTIVE'
                    RETURNING ordinal
                """, (*key, len(rows), ordinal, *row, *row[2:5])).fetchone()
                if inserted_demand != (ordinal,):
                    raise ContractError("unverified market source/instrument identity")
        stored = connection.execute("""
            SELECT strategy_id, strategy_version, card_fingerprint, algorithm_id, demand_count
            FROM strategy_monitor.demand_manifests
            WHERE activation_id = %s AND activation_event_id = %s
        """, key).fetchone()
        stored_rows = connection.execute("""
            SELECT data_type_id, grain, source_id, instrument_id, symbol, history_units,
                   freshness_seconds, causal_anchor, provenance
            FROM strategy_monitor.data_demands
            WHERE activation_id = %s AND activation_event_id = %s ORDER BY ordinal
        """, key).fetchall()
        if stored != manifest or tuple(stored_rows) != rows:
            raise ContractError("activation event already has different or incomplete demands")
        if _current(connection, value.activation_id) != expected:
            return False
        active_count = connection.execute("""
            SELECT count(*) FROM strategy_monitor.current_data_demands
            WHERE activation_id = %s AND activation_event_id = %s
        """, key).fetchone()
        if active_count != (len(rows),):
            raise ContractError("published demands not fully visible")
        return True
