"""Actual PG16 transactions; synthetic gate is a fixture, never production proof."""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

from operations.maintenance.storage_retention import reconciliation_executor as M
from operations.maintenance.storage_retention.reconciliation_review import Row


@pytest.fixture
def database(monkeypatch):
    dsn = os.environ.get("CRIPTA_RETENTION_INTEGRATION_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL CI required")
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    if sys.platform != "linux":
        pytest.skip("Linux actor required")
    import pwd

    import psycopg

    # The separate temporal suite tests actual production predicates.
    monkeypatch.setattr(M, "temporal_pins", lambda conn, rows: ())
    monkeypatch.setattr(M.os, "geteuid", lambda: 123456)
    monkeypatch.setattr(pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=123456))
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT current_database()").fetchone() == ("cripta",)
        conn.execute("CREATE SCHEMA IF NOT EXISTS runtime")
        assert conn.execute(
            "SELECT to_regclass('runtime.reconciliation_runs')").fetchone() == (None,)
        conn.execute("""CREATE TABLE runtime.reconciliation_runs(
            id bigint PRIMARY KEY, trading_account_id text, account_connector_id text,
            identity_status text, started_at_epoch_ms bigint, finished_at_epoch_ms bigint,
            reason text, ok smallint, positions integer, orders integer, error text)""")
        rows = []
        for i in range(1, 13):
            exceptional = i == 6
            row = Row(i, "a", "c", "PROVEN", i * 100, i * 100 + 10,
                      "periodic", 0 if exceptional else 1, 0, 0,
                      "timeout" if exceptional else "")
            rows.append(row)
            conn.execute("INSERT INTO runtime.reconciliation_runs VALUES("
                         "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                         tuple(vars(row).values()))
        batch = M.prepare(list(reversed(rows)), before_id=13, page_limit=12,
                          cutoff_ms=1100)
        try:
            yield conn, batch
        finally:
            conn.execute("DROP TABLE runtime.reconciliation_runs")


class FixtureGate:
    def __init__(self, fail_phase=None):
        self.phases = []
        self.attempts = []
        self.fail_phase = fail_phase

    def verify(self, batch, *, phase):
        self.phases.append(phase)
        if phase == self.fail_phase:
            raise RuntimeError("FIXTURE_DENIED")

    def record_attempt(self, batch):
        self.attempts.append(batch)


def ids(conn):
    return tuple(r[0] for r in conn.execute(
        "SELECT id FROM runtime.reconciliation_runs ORDER BY id"))


def test_exact_transaction_and_preservation(database):
    conn, batch = database
    gate = FixtureGate()
    assert M.apply_verified(conn, batch, gate) == 6
    assert ids(conn) == (1, 5, 6, 7, 11, 12)
    assert gate.phases == ["before", "locked", "after"]
    assert gate.attempts == [batch]


def test_denial_and_after_failure_are_atomic(database):
    conn, batch = database
    original = ids(conn)
    for phase in ("before", "locked", "after"):
        gate = FixtureGate(phase)
        with pytest.raises(RuntimeError, match="FIXTURE_DENIED"):
            M.apply_verified(conn, batch, gate)
        assert ids(conn) == original
        assert len(gate.attempts) == int(phase == "after")


def test_row_drift_blocks_without_attempt(database):
    conn, batch = database
    conn.execute("UPDATE runtime.reconciliation_runs SET orders=1 WHERE id=3")
    gate = FixtureGate()
    with pytest.raises(M.ReconciliationBlocked, match="EXACT_BATCH_DRIFT"):
        M.apply_verified(conn, batch, gate)
    assert gate.attempts == []
    assert len(ids(conn)) == 12


def test_temporal_pin_blocks_before_attempt(database, monkeypatch):
    conn, batch = database
    monkeypatch.setattr(M, "temporal_pins", lambda conn, rows: ("position_ownership",))
    gate = FixtureGate()
    with pytest.raises(M.ReconciliationBlocked, match="TEMPORAL_EVIDENCE_PIN"):
        M.apply_verified(conn, batch, gate)
    assert gate.attempts == [] and len(ids(conn)) == 12
