import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from operations.maintenance.storage_retention.archive_match import compare
from operations.maintenance.storage_retention.db_evidence import (
    CAPACITY_WINDOW_SQL,
    capacity_windows,
    financial,
    intervals,
    match_live,
    routes,
)
from operations.maintenance.storage_retention.historical_fence import STRATEGIES


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class DB:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *args):
        return Cursor(self.rows)


def test_financial_gate_requires_actual_unique_mainnet_row():
    assert financial(DB([(0, 0, 0, 0, 0, 0, 1)]))['mainnet'] == 0
    for row in [(0, 0, 0, 0, 0, 0, 0), (0, 0, 0, 0, 0, 0, 2), (0, 0, 0, 0, 0, 1, 1)]:
        with pytest.raises(RuntimeError):
            financial(DB([row]))


def test_actual_registered_pair_contract():
    contract = ('PRIMARY', 'PRIMARY', 'DEDICATED_STRATEGY', 'UNIFIED', 'MAINNET',
                'venue-bybit', 'ACTIVE', 'CEX_PRIVATE_RUNTIME', 'BYBIT_V5_PRIVATE', 'ACTIVE', True)
    rows = [(STRATEGIES['MAIN'], 'MAIN', 'a', 'ca', '1', *contract),
            (STRATEGIES['SUB'], 'SUB', 'b', 'cb', '2', *contract)]
    assert routes(DB(rows), datetime.now(UTC)) == {
        'MAIN': ('a', 'ca', '1'), 'SUB': ('b', 'cb', '2'),
    }
    with pytest.raises(RuntimeError):
        routes(DB(rows+[rows[0]]), datetime.now(UTC))
    with pytest.raises(RuntimeError):
        routes(DB([rows[0], (*rows[1][:3], 'ca', *rows[1][4:])]), datetime.now(UTC))


def test_full_page_intervals_include_kept_rows_and_all_timestamps():
    table = 'runtime.account_state_generations'
    at = datetime.now(UTC)
    earlier = at-timedelta(seconds=30)
    later = at+timedelta(seconds=30)
    row = {'generation_id':'a', 'trading_account_id':'a', 'account_connector_id':'ca',
           'identity_status':'PROVEN', 'created_at': earlier.isoformat(),
           'completed_at': later.isoformat()}
    result = intervals(table, [('a', at, json.dumps(row), False)])
    assert result[0].started == earlier and result[0].finished == later


def test_live_full_copy_recheck_denies_row_drift():
    table = 'runtime.reconciliation_runs'
    cols = ('id', 'error')
    live = [b'1\t\\N\n', b'2\t\n']
    proof = compare(table, cols, ('1','2'), live,
                    [b'COPY runtime.reconciliation_runs (id, error) FROM stdin;\n',
                     *live, b'\\.\n'])
    match_live(table, cols, list(reversed(live)), proof)
    for rows in [[live[0]], [live[0], live[0]], [live[0], b'2\twrong\n']]:
        with pytest.raises(RuntimeError):
            match_live(table, cols, rows, proof)

def test_financial_gate_actual_pg16_smallint_and_boolean():
    dsn = os.environ.get("CRIPTA_RETENTION_INTEGRATION_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL CI required")
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    import psycopg

    with (
        psycopg.connect(dsn, autocommit=True) as conn,
        pytest.raises(RuntimeError, match="ROLLBACK_FINANCIAL_FIXTURE"),
        conn.transaction(),
    ):
        assert conn.execute("SELECT current_database()").fetchone() == ("cripta",)
        for schema in ("control", "strategy_entry", "runtime"):
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        for name, fields in (
            ("control.execution_gates", "mode text, enabled smallint"),
            ("strategy_entry.execution_permissions", "enabled boolean"),
            ("control.live_arm_sessions", "state text"),
            ("control.account_live_arm_sessions", "state text"),
            ("runtime.trade_commands", "state text"),
        ):
            conn.execute(f"DROP TABLE IF EXISTS {name} CASCADE")
            conn.execute(f"CREATE TABLE {name} ({fields})")
        with pytest.raises(RuntimeError, match="PG_FINANCIAL_DRIFT"):
            financial(conn)
        conn.execute("INSERT INTO control.execution_gates VALUES ('mainnet',0)")
        assert set(financial(conn).values()) == {0}
        for value in (1, -1, None):
            conn.execute("UPDATE control.execution_gates SET enabled=%s", (value,))
            with pytest.raises(RuntimeError, match="PG_FINANCIAL_DRIFT"):
                financial(conn)
        conn.execute("UPDATE control.execution_gates SET enabled=0")
        conn.execute("INSERT INTO strategy_entry.execution_permissions VALUES (true)")
        with pytest.raises(RuntimeError, match="PG_FINANCIAL_DRIFT"):
            financial(conn)
        conn.execute("DELETE FROM strategy_entry.execution_permissions")
        assert set(financial(conn).values()) == {0}
        raise RuntimeError("ROLLBACK_FINANCIAL_FIXTURE")


def test_capacity_correlator_windows_actual_pg16():
    dsn = os.environ.get("CRIPTA_RETENTION_INTEGRATION_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL CI required")
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    import psycopg

    with (
        psycopg.connect(dsn, autocommit=True) as conn,
        pytest.raises(RuntimeError, match="ROLLBACK_CAPACITY_FIXTURE"),
        conn.transaction(),
    ):
        assert conn.execute("SELECT current_database()").fetchone() == ("cripta",)
        for schema in ("runtime", "dispatcher_v2", "supervisor"):
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        for name, fields in (
            ("dispatcher_v2.trading_capacity_snapshots",
             "capacity_snapshot_id text, trading_account_id text, identity_status text,"
             " observed_at timestamptz"),
            ("runtime.trade_commands",
             "identity_status text, trading_account_id text, requested_at_epoch_ms bigint"),
            ("runtime.executions",
             "identity_status text, trading_account_id text, exec_time_ms bigint,"
             " received_at_epoch_ms bigint"),
            ("runtime.position_ownership",
             "position_id text, identity_status text, trading_account_id text"),
            ("runtime.position_lifecycle_events", "position_id text, occurred_at timestamptz"),
            ("supervisor.transitions", "position_id text, observed_at_epoch_ms bigint"),
            ("supervisor.exit_decisions", "position_id text, decided_at timestamptz"),
        ):
            conn.execute(f"DROP TABLE IF EXISTS {name} CASCADE")
            conn.execute(f"CREATE TABLE {name} ({fields})")
        page = []
        for i in range(1, 5):
            at = datetime.fromtimestamp(i*100, UTC)
            key = f"c{i}"
            conn.execute(
                "INSERT INTO dispatcher_v2.trading_capacity_snapshots VALUES (%s,'a','PROVEN',%s)",
                (key, at),
            )
            data = dict(capacity_snapshot_id=key, trading_account_id="a",
                        identity_status="PROVEN", observed_at=at.isoformat())
            page.append((key, at, json.dumps(data), True))
        ids = ("c2", "c3")
        # Compare all returned fields with the previous correlated query.
        # This explicitly tests the real PostgreSQL planner/result semantics.
        baseline = CAPACITY_WINDOW_SQL.replace(
            """), transition_events AS MATERIALIZED (
    SELECT p.trading_account_id AS account, e.observed_at_epoch_ms
    FROM supervisor.transitions e
    JOIN runtime.position_ownership p ON p.position_id=e.position_id
    WHERE p.identity_status='PROVEN'
      AND p.trading_account_id IN (SELECT account FROM selected)
), windows AS (""", "), windows AS (",
        ).replace(
            "SELECT 1 FROM transition_events e\n      WHERE e.account=w.account",
            """SELECT 1 FROM supervisor.transitions e
      JOIN runtime.position_ownership p ON p.position_id=e.position_id
      WHERE p.identity_status='PROVEN' AND p.trading_account_id=w.account""",
        )
        assert "transition_events" not in baseline
        params = dict(ids=list(ids), accounts=["a", "a"],
                      times=[page[1][1], page[2][1]])
        def equivalent():
            assert conn.execute(CAPACITY_WINDOW_SQL, params).fetchall() == (
                conn.execute(baseline, params).fetchall()
            )
        equivalent()
        proof = capacity_windows(conn, page, ids)
        # Event lies after one candidate and before the next surviving snapshot.
        conn.execute("INSERT INTO runtime.trade_commands VALUES ('PROVEN','a',350000)")
        with pytest.raises(RuntimeError, match="CAPACITY_CORRELATOR_PIN"):
            capacity_windows(conn, page, ids)
        conn.execute("DELETE FROM runtime.trade_commands")
        conn.execute("INSERT INTO runtime.position_ownership VALUES ('p','PROVEN','a')")
        conn.execute("INSERT INTO supervisor.transitions VALUES ('p',350000)")
        with pytest.raises(RuntimeError, match="CAPACITY_CORRELATOR_PIN"):
            capacity_windows(conn, page, ids)
        conn.execute("DELETE FROM supervisor.transitions")
        # Materialized transition evidence is account-scoped, includes null
        # times, retains tied boundaries and is rebuilt on every invocation.
        conn.execute("INSERT INTO runtime.position_ownership VALUES ('q','PROVEN','b'),"
                     "('legacy','LEGACY_UNKNOWN','a')")
        conn.execute("INSERT INTO supervisor.transitions VALUES "
                     "('q',NULL),('legacy',NULL),('p',400000),('p',199999)")
        assert capacity_windows(conn, page, ids) == proof
        for timestamp in (None, 200000, 399999):
            conn.execute("INSERT INTO supervisor.transitions VALUES ('p',%s)", (timestamp,))
            equivalent()
            with pytest.raises(RuntimeError, match="CAPACITY_CORRELATOR_PIN"):
                capacity_windows(conn, page, ids)
            conn.execute("DELETE FROM supervisor.transitions "
                         "WHERE position_id='p' AND observed_at_epoch_ms IS NOT DISTINCT FROM %s",
                         (timestamp,))
            assert capacity_windows(conn, page, ids) == proof
        # All other independent pin sources still reject, including nulls.
        for relation, statement in (
            ("runtime.trade_commands",
             "INSERT INTO runtime.trade_commands VALUES ('PROVEN','a',NULL)"),
            ("runtime.executions",
             "INSERT INTO runtime.executions VALUES ('PROVEN','a',NULL,NULL)"),
            ("runtime.position_lifecycle_events",
             "INSERT INTO runtime.position_lifecycle_events VALUES ('p',to_timestamp(350))"),
            ("supervisor.exit_decisions",
             "INSERT INTO supervisor.exit_decisions VALUES ('p',NULL)"),
        ):
            conn.execute(statement)
            with pytest.raises(RuntimeError, match="CAPACITY_CORRELATOR_PIN"):
                capacity_windows(conn, page, ids)
            conn.execute(f"DELETE FROM {relation}")
            assert capacity_windows(conn, page, ids) == proof
        # At the surviving boundary, the old snapshots cannot be selected.
        conn.execute("INSERT INTO runtime.executions VALUES ('PROVEN','a',400000,400000)")
        assert capacity_windows(conn, page, ids) == proof
        conn.execute("DELETE FROM dispatcher_v2.trading_capacity_snapshots "
                     "WHERE capacity_snapshot_id=ANY(%s)", (list(ids),))
        equivalent()
        assert capacity_windows(conn, page, ids) == proof
        conn.execute("DELETE FROM dispatcher_v2.trading_capacity_snapshots "
                     "WHERE capacity_snapshot_id='c4'")
        with pytest.raises(RuntimeError, match="CAPACITY_CORRELATOR_PIN"):
            capacity_windows(conn, page, ids)
        raise RuntimeError("ROLLBACK_CAPACITY_FIXTURE")
