"""Conservative temporal protection for old routine reconciliation batches.

A page overlapping ANY protected evidence is kept in full, including legacy
unknown-account evidence. No account-attribution inference, interval truncation
or inferred missing event. This is an additional exclusion screen; it is not
the independent signed, archive, backup or authorization Gate.
"""
from __future__ import annotations

from typing import Any

from .reconciliation_review import Row

# Fixed predicates, no caller-provided relation/column names. All intervals are
# inclusive. Null interval boundaries conservatively pin instead of inventing
# dates; an open obligation cannot be considered historical/disposable.
SOURCES: tuple[tuple[str, str], ...] = (
    ("position_ownership", """SELECT 1 FROM runtime.position_ownership
        WHERE (fill_at IS NULL OR fill_at<=to_timestamp(%(hi)s/1000.0))
          AND (closed_at IS NULL OR closed_at>=to_timestamp(%(lo)s/1000.0))"""),
    ("trade_commands", """SELECT 1 FROM runtime.trade_commands
        WHERE (requested_at_epoch_ms IS NULL OR requested_at_epoch_ms<=%(hi)s)
          AND (finished_at_epoch_ms IS NULL OR finished_at_epoch_ms>=%(lo)s)"""),
    ("executions", """SELECT 1 FROM runtime.executions
        WHERE exec_time_ms IS NULL OR received_at_epoch_ms IS NULL
           OR (least(exec_time_ms,received_at_epoch_ms)<=%(hi)s
               AND greatest(exec_time_ms,received_at_epoch_ms)>=%(lo)s)"""),
    ("exchange_order_history", """SELECT 1 FROM runtime.exchange_order_history
        WHERE updated_at_epoch_ms IS NULL OR refreshed_at_epoch_ms IS NULL
           OR (least(updated_at_epoch_ms,refreshed_at_epoch_ms)<=%(hi)s
               AND greatest(updated_at_epoch_ms,refreshed_at_epoch_ms)>=%(lo)s)"""),
    ("slot_claims", """SELECT 1 FROM runtime.exchange_position_slot_claims
        WHERE (claimed_at IS NULL OR claimed_at<=to_timestamp(%(hi)s/1000.0))
          AND (released_at IS NULL OR released_at>=to_timestamp(%(lo)s/1000.0))"""),
    ("capital_reservations", """SELECT 1 FROM runtime.capital_reservations
        WHERE created_at IS NULL OR updated_at IS NULL
           OR (created_at<=to_timestamp(%(hi)s/1000.0)
               AND updated_at>=to_timestamp(%(lo)s/1000.0))"""),
    ("connection_events", """SELECT 1 FROM runtime.connection_events
        WHERE at_epoch_ms IS NULL OR at_epoch_ms BETWEEN %(lo)s AND %(hi)s"""),
    ("private_events", """SELECT 1 FROM runtime.private_events
        WHERE received_at_epoch_ms IS NULL OR creation_time_ms IS NULL
           OR (least(received_at_epoch_ms,creation_time_ms)<=%(hi)s
               AND greatest(received_at_epoch_ms,creation_time_ms)>=%(lo)s)"""),
    ("system_events", """SELECT 1 FROM safety.system_events
        WHERE at_epoch_ms IS NULL OR at_epoch_ms BETWEEN %(lo)s AND %(hi)s"""),
    ("account_recovery", """SELECT 1 FROM control.account_mutation_recovery_events
        WHERE blocked_at IS NULL OR recovered_at IS NULL
           OR (blocked_at<=to_timestamp(%(hi)s/1000.0)
               AND recovered_at>=to_timestamp(%(lo)s/1000.0))"""),
    ("pre_send_recovery", """SELECT 1 FROM control.pre_send_account_recovery_events
        WHERE blocked_at IS NULL OR recovered_at IS NULL
           OR (blocked_at<=to_timestamp(%(hi)s/1000.0)
               AND recovered_at>=to_timestamp(%(lo)s/1000.0))"""),
    ("entry_decisions", """SELECT 1 FROM strategy_entry.entry_decisions
        WHERE decided_at IS NULL OR decided_at BETWEEN
          to_timestamp(%(lo)s/1000.0) AND to_timestamp(%(hi)s/1000.0)"""),
    ("entry_requests", """SELECT 1 FROM strategy_entry.execution_requests
        WHERE requested_at IS NULL OR requested_at BETWEEN
          to_timestamp(%(lo)s/1000.0) AND to_timestamp(%(hi)s/1000.0)"""),
    ("exit_decisions", """SELECT 1 FROM strategy_exit.exit_decisions
        WHERE decided_at IS NULL OR decided_at BETWEEN
          to_timestamp(%(lo)s/1000.0) AND to_timestamp(%(hi)s/1000.0)"""),
    ("exit_requests", """SELECT 1 FROM strategy_exit.execution_requests
        WHERE requested_at IS NULL OR expires_at IS NULL
           OR (requested_at<=to_timestamp(%(hi)s/1000.0)
               AND expires_at>=to_timestamp(%(lo)s/1000.0))"""),
    ("position_lifecycle", """SELECT 1 FROM runtime.position_lifecycle_events
        WHERE occurred_at IS NULL OR occurred_at BETWEEN
          to_timestamp(%(lo)s/1000.0) AND to_timestamp(%(hi)s/1000.0)"""),
    ("trade_lifecycle", """SELECT 1 FROM runtime.trade_lifecycle_events
        WHERE occurred_at IS NULL OR occurred_at BETWEEN
          to_timestamp(%(lo)s/1000.0) AND to_timestamp(%(hi)s/1000.0)"""),
    ("protection_events", """SELECT 1 FROM runtime.protection_events
        WHERE occurred_at IS NULL OR occurred_at BETWEEN
          to_timestamp(%(lo)s/1000.0) AND to_timestamp(%(hi)s/1000.0)"""),
    ("effective_protection", """SELECT 1 FROM runtime.effective_protection_evidence
        WHERE observed_at IS NULL OR recorded_at IS NULL
           OR (least(observed_at,recorded_at)<=to_timestamp(%(hi)s/1000.0)
               AND greatest(observed_at,recorded_at)>=to_timestamp(%(lo)s/1000.0))"""),
)
PROTECTION_SQL = " UNION ALL ".join(
    f"SELECT '{name}' AS pin WHERE EXISTS ({query})" for name, query in SOURCES
)


def temporal_pins(connection: Any, rows: list[Row]) -> tuple[str, ...]:
    if not rows or any(not r.valid_time for r in rows):
        return ("RECONCILIATION_INTERVAL_UNVERIFIED",)
    lo = min(int(r.started or 0) for r in rows)
    hi = max(int(r.finished or 0) for r in rows)
    # One statement, one MVCC snapshot; missing relation/column and timeout
    # propagate and block. Never treat an SQL error as an empty result.
    found = connection.execute(PROTECTION_SQL, {"lo": lo, "hi": hi}).fetchall()
    allowed = {name for name, _ in SOURCES}
    pins = tuple(sorted(str(row[0]) for row in found))
    if len(set(pins)) != len(pins) or not set(pins) <= allowed:
        raise RuntimeError("TEMPORAL_PIN_RESULT_INVALID")
    return pins
