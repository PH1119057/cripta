"""Append-only PostgreSQL checkpoint/candidate store; no execution interface."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from bybit_workbench.universal_entry.contracts import FrozenPolicy, TradeDirection
from bybit_workbench.universal_entry.fingerprint import fingerprint

from .demands import ContractError
from .engine import Checkpoint, EntryCandidateFact, ScopeKey, ScopeStatus
from .postgres import Connection


def _time(value: object) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ContractError("invalid checkpoint timestamp")
    return value


def _policy(value: object) -> FrozenPolicy:
    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        raise ContractError("invalid checkpoint policy")
    return FrozenPolicy.from_mapping(value)


def _scope_values(key: ScopeKey) -> tuple[object, ...]:
    return (
        key.activation_id, key.activation_event_id, key.strategy_id, key.strategy_version,
        key.card_fingerprint, key.entry_plan_fingerprint, key.source_id, key.instrument_id,
        key.symbol,
    )


class PostgresCheckpointStore:
    def __init__(self, connection: Connection) -> None:
        if not connection.autocommit:
            raise ContractError("monitor checkpoint connection must use autocommit")
        self.connection = connection

    def _ensure_scope(self, key: ScopeKey) -> bool:
        scope_id = fingerprint(key)
        values = _scope_values(key)
        self.connection.execute("""
            INSERT INTO strategy_monitor.compute_scopes(
                scope_id,activation_id,activation_event_id,strategy_id,strategy_version,
                card_fingerprint,entry_plan_fingerprint,source_id,instrument_id,symbol
            )
            SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s
            WHERE EXISTS (
                SELECT 1 FROM strategy_monitor.current_data_demands d
                WHERE d.activation_id=%s AND d.activation_event_id=%s
                  AND d.strategy_id=%s AND d.strategy_version=%s
                  AND d.card_fingerprint=%s AND d.source_id=%s
                  AND d.instrument_id=%s AND d.symbol=%s
            ) AND EXISTS (
                SELECT 1 FROM strategy_entry.entry_plans ep
                WHERE ep.entry_plan_fingerprint=%s
            )
            ON CONFLICT DO NOTHING
        """, (scope_id, *values, *values[:5], *values[6:],
              key.entry_plan_fingerprint))
        stored = self.connection.execute("""
            SELECT activation_id,activation_event_id,strategy_id,strategy_version,
                   card_fingerprint,entry_plan_fingerprint,source_id,instrument_id,symbol
            FROM strategy_monitor.compute_scopes WHERE scope_id=%s
        """, (scope_id,)).fetchone()
        if stored is None:
            return False
        if stored != values:
            raise ContractError("scope identity does not reproduce")
        return self.connection.execute("""
            SELECT EXISTS (
                SELECT 1 FROM strategy_monitor.current_data_demands d
                WHERE d.activation_id=%s AND d.activation_event_id=%s
                  AND d.source_id=%s AND d.instrument_id=%s AND d.symbol=%s
            )
        """, (key.activation_id, key.activation_event_id, key.source_id,
              key.instrument_id, key.symbol)).fetchone() == (True,)

    def _read(
        self, key: ScopeKey, publication_id: int | None, event_index: int | None = None,
    ) -> Checkpoint | None:
        scope_id = fingerprint(key)
        rows = self.connection.execute("""
            SELECT publication_id,previous_publication_id,source_event_id,event_at,
                   input_digest,algorithm_state,candidate_count,event_index,previous_event_index
            FROM strategy_monitor.compute_checkpoints
            WHERE scope_id=%s AND (%s::bigint IS NULL OR publication_id=%s)
              AND (%s::integer IS NULL OR event_index=%s)
            ORDER BY publication_id DESC,event_index DESC LIMIT 1
        """, (scope_id, publication_id, publication_id, event_index, event_index)).fetchone()
        if rows is None:
            return None
        candidate_rows = self.connection.execute("""
            SELECT candidate_id,direction,reference_price,event_at,valid_until,details
            FROM strategy_monitor.entry_candidate_facts
            WHERE scope_id=%s AND publication_id=%s AND event_index=%s ORDER BY direction
        """, (scope_id, rows[0], rows[7])).fetchall()
        if len(candidate_rows) != rows[6]:
            raise ContractError("incomplete stored checkpoint")
        candidates = tuple(EntryCandidateFact(
            str(r[0]), TradeDirection(str(r[1])), Decimal(str(r[2])),
            _time(r[3]), _time(r[4]), _policy(r[5]),
        ) for r in candidate_rows)
        return Checkpoint(
            key, int(str(rows[0])), int(str(rows[1])) if rows[1] is not None else None,
            str(rows[2]), _time(rows[3]), str(rows[4]), _policy(rows[5]), candidates,
            int(str(rows[7])), int(str(rows[8])) if rows[8] is not None else None,
        )

    def read_checkpoint(self, key: ScopeKey) -> Checkpoint | None:
        return self._read(key, None)

    def commit(self, checkpoint: Checkpoint) -> bool:
        key = checkpoint.key
        scope_id = fingerprint(key)
        with self.connection.transaction():
            if not self._ensure_scope(key):
                return False
            current = self._read(key, None)
            if current is not None and (current.publication_id, current.event_index) == (
                checkpoint.publication_id, checkpoint.event_index,
            ):
                if current != checkpoint:
                    raise ContractError("checkpoint replay content mismatch")
                return True
            if (
                (current.publication_id, current.event_index) if current else (None, None)
            ) != (checkpoint.previous_publication_id, checkpoint.previous_event_index):
                return False
            inserted = self.connection.execute("""
                INSERT INTO strategy_monitor.compute_checkpoints(
                    scope_id,publication_id,event_index,previous_publication_id,
                    previous_event_index,
                    source_event_id,event_at,input_digest,algorithm_state,candidate_count
                )
                SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s
                FROM analytics.market_publications p
                WHERE p.publication_id=%s AND p.market_source_id=%s
                  AND %s < p.as_of_second + interval '1 second'
                ON CONFLICT DO NOTHING RETURNING publication_id
            """, (scope_id, checkpoint.publication_id, checkpoint.event_index,
                  checkpoint.previous_publication_id, checkpoint.previous_event_index,
                  checkpoint.source_event_id, checkpoint.event_at, checkpoint.input_digest,
                  checkpoint.algorithm_state.payload_json, len(checkpoint.candidates),
                  checkpoint.publication_id, key.source_id, checkpoint.event_at)).fetchone()
            if inserted is None:
                stored = self._read(key, checkpoint.publication_id, checkpoint.event_index)
                if stored is not None and stored != checkpoint:
                    raise ContractError("checkpoint replay content mismatch")
                return stored == checkpoint
            for fact in checkpoint.candidates:
                self.connection.execute("""
                    INSERT INTO strategy_monitor.entry_candidate_facts(
                        candidate_id,scope_id,publication_id,event_index,direction,reference_price,
                        event_at,valid_until,details
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                """, (fact.candidate_id, scope_id, checkpoint.publication_id,
                      checkpoint.event_index,
                      fact.direction.value, fact.reference_price, fact.event_at,
                      fact.valid_until, fact.details.payload_json))
            if self._read(key, checkpoint.publication_id, checkpoint.event_index) != checkpoint:
                raise ContractError("checkpoint atomic readback mismatch")
            return True

    def record_status(self, key: ScopeKey, status: ScopeStatus, now: datetime) -> None:
        with self.connection.transaction():
            if not self._ensure_scope(key):
                raise ContractError("inactive or unverified compute scope")
            self.connection.execute("""
                INSERT INTO strategy_monitor.compute_state(
                    scope_id,input_ok,output_ok,publication_id,event_index,reason,observed_at
                ) VALUES (%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (scope_id) DO UPDATE SET
                    input_ok=excluded.input_ok,output_ok=excluded.output_ok,
                    publication_id=excluded.publication_id,event_index=excluded.event_index,
                    reason=excluded.reason,
                    observed_at=excluded.observed_at
                WHERE strategy_monitor.compute_state.observed_at <= excluded.observed_at
            """, (fingerprint(key), status.input_ok, status.output_ok,
                  status.publication_id,
                  status.event_index if status.publication_id is not None else None,
                  status.reason, now))
