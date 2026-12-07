from __future__ import annotations

import os

import pytest

from operations.maintenance.storage_retention.reconciliation_review import Row
from operations.maintenance.storage_retention import reconciliation_temporal as M


def row():
    return Row(1, "a", "c", "PROVEN", 1000, 2000, "periodic", 1, 0, 0, "")


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class Connection:
    def __init__(self, rows):
        self.rows = rows
        self.params = None

    def execute(self, query, params):
        assert query == M.PROTECTION_SQL
        self.params = params
        return Result(self.rows)


def test_inclusive_page_span_and_legacy_pins():
    connection = Connection([("position_ownership",), ("connection_events",)])
    assert M.temporal_pins(connection, [row()]) == (
        "connection_events", "position_ownership")
    assert connection.params == {"lo": 1000, "hi": 2000}


def test_invalid_interval_and_unknown_result():
    connection = Connection([("invented",)])
    assert M.temporal_pins(connection, []) == ("RECONCILIATION_INTERVAL_UNVERIFIED",)
    with pytest.raises(RuntimeError, match="PIN_RESULT_INVALID"):
        M.temporal_pins(connection, [row()])


def test_postgres_protected_sources_and_missing_schema():
    dsn = os.environ.get("CRIPTA_RETENTION_INTEGRATION_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL CI required")
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    import psycopg

    # Fixture schemas are isolated by rollback. This test uses exact real
    # SQL predicates against PG16, not a string-matching SQL mock.
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT current_database()").fetchone() == ("cripta",)
        with pytest.raises(RuntimeError, match="FIXTURE_ROLLBACK"):
            with conn.transaction():
                specs = {
                    "runtime.position_ownership": "fill_at timestamptz,closed_at timestamptz",
                    "runtime.trade_commands": "requested_at_epoch_ms bigint,finished_at_epoch_ms bigint",
                    "runtime.executions": "exec_time_ms bigint,received_at_epoch_ms bigint",
                    "runtime.exchange_order_history": "updated_at_epoch_ms bigint,refreshed_at_epoch_ms bigint",
                    "runtime.exchange_position_slot_claims": "claimed_at timestamptz,released_at timestamptz",
                    "runtime.capital_reservations": "created_at timestamptz,updated_at timestamptz",
                    "runtime.connection_events": "at_epoch_ms bigint",
                    "runtime.private_events": "received_at_epoch_ms bigint,creation_time_ms bigint",
                    "safety.system_events": "at_epoch_ms bigint",
                    "control.account_mutation_recovery_events": "blocked_at timestamptz,recovered_at timestamptz",
                    "control.pre_send_account_recovery_events": "blocked_at timestamptz,recovered_at timestamptz",
                    "strategy_entry.entry_decisions": "decided_at timestamptz",
                    "strategy_entry.execution_requests": "requested_at timestamptz",
                    "strategy_exit.exit_decisions": "decided_at timestamptz",
                    "strategy_exit.execution_requests": "requested_at timestamptz,expires_at timestamptz",
                    "runtime.position_lifecycle_events": "occurred_at timestamptz",
                    "runtime.trade_lifecycle_events": "occurred_at timestamptz",
                    "runtime.protection_events": "occurred_at timestamptz",
                    "runtime.effective_protection_evidence": "observed_at timestamptz,recorded_at timestamptz",
                }
                for schema in {n.split(".")[0] for n in specs}:
                    conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
                # Other storage-retention tests may leave disposable tables.
                # Replace in a rollback-only transaction.
                for name, columns in specs.items():
                    conn.execute(f"DROP TABLE IF EXISTS {name} CASCADE")
                    conn.execute(f"CREATE TABLE {name} ({columns})")
                assert M.temporal_pins(conn, [row()]) == ()
                conn.execute("INSERT INTO runtime.position_ownership VALUES"
                             "(to_timestamp(0),NULL)")
                conn.execute("INSERT INTO runtime.connection_events VALUES(2000)")
                conn.execute("INSERT INTO runtime.executions VALUES(500,1500)")
                conn.execute("INSERT INTO runtime.trade_commands VALUES(3000,4000)")
                assert M.temporal_pins(conn, [row()]) == (
                    "connection_events", "executions", "position_ownership")
                with pytest.raises(psycopg.errors.UndefinedTable):
                    with conn.transaction():
                        conn.execute("DROP TABLE runtime.protection_events")
                        M.temporal_pins(conn, [row()])
                raise RuntimeError("FIXTURE_ROLLBACK")
