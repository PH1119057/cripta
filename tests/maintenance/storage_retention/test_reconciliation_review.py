"""Pure and real PostgreSQL 16 tests for read-only reconciliation review."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "reconciliation_review_ci",
    ROOT / "operations/maintenance/storage_retention/reconciliation_review.py",
)
assert SPEC and SPEC.loader
M = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = M
SPEC.loader.exec_module(M)


def row(i, *, account="a", connector="c", identity="PROVEN", ok=1,
        reason="periodic", positions=0, orders=0, error="", finished=None):
    return M.Row(i, account, connector, identity, i * 100,
                 i * 100 + 10 if finished is None else finished,
                 reason, ok, positions, orders, error)


def test_review_preserves_boundaries_exceptions_and_recovery():
    rows = [row(i, ok=0, error="timeout") if i == 6 else row(i)
            for i in range(12, 0, -1)]
    result = M.review(rows, 1100)
    assert result["authorized"] is False and result["deletion_eligible"] is False
    assert result["counts"] == {
        "exception_or_unknown": 1, "scope_boundary": 2, "recent": 1,
        "recovery_neighbor": 2, "latest_success_or_time": 0,
        "routine_flat_review": 6,
    }
    assert sum(result["counts"].values()) == 12


def test_no_cross_account_connector_or_unknown_identity():
    rows = [row(8, account="a"), row(7, account="b"),
            row(6, connector="other"), row(5, identity="LEGACY_UNKNOWN"),
            row(4, account="a", orders=1), row(3, account="b"),
            row(2, connector="other"), row(1, account="a")]
    assert M.review(rows, 9999)["counts"]["routine_flat_review"] == 0


def test_latest_completion_and_nonmonotonic_ids():
    rows = [row(6), row(5, finished=9000), row(4), row(3), row(2), row(1)]
    result = M.review(rows, 10000)
    assert result["counts"]["latest_success_or_time"] == 1
    assert result["counts"]["routine_flat_review"] == 3
    with pytest.raises(ValueError, match="PAGE_ORDER"):
        M.review(list(reversed(rows)), 10000)


def test_postgres_read_only_page_and_schema_drift():
    dsn = os.environ.get("CRIPTA_RETENTION_INTEGRATION_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL CI required")
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    import psycopg

    # Separate CI connection and exact test table; never use production.
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT current_database()").fetchone() == ("cripta",)
        conn.execute("CREATE SCHEMA IF NOT EXISTS runtime")
        assert conn.execute(
            "SELECT to_regclass('runtime.reconciliation_runs')").fetchone() == (None,)
        conn.execute("""CREATE TABLE runtime.reconciliation_runs(
            id bigint PRIMARY KEY, trading_account_id text, account_connector_id text,
            identity_status text, started_at_epoch_ms bigint, finished_at_epoch_ms bigint,
            reason text, ok smallint, positions integer, orders integer, error text)""")
        try:
            for i in range(1, 11):
                r = row(i)
                conn.execute("INSERT INTO runtime.reconciliation_runs VALUES("
                             "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                             tuple(vars(r).values()))
            result = M.collect(conn, 11, 5, 24)
            assert result["rows_examined"] == 5 and result["next_before_id"] == 6
            assert result["counts"]["routine_flat_review"] == 3
            assert conn.execute("SELECT count(*) FROM runtime.reconciliation_runs"
                                ).fetchone() == (10,)
            conn.execute("CREATE VIEW runtime.reconciliation_review_test_view AS "
                         "SELECT id FROM runtime.reconciliation_runs")
            with pytest.raises(RuntimeError, match="DEPENDENCY_CONTRACT"):
                M.collect(conn, 11, 5, 24)
            conn.execute("DROP VIEW runtime.reconciliation_review_test_view")
        finally:
            conn.execute("DROP VIEW IF EXISTS runtime.reconciliation_review_test_view")
            conn.execute("DROP TABLE runtime.reconciliation_runs")
