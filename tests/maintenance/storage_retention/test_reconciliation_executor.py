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


@pytest.mark.parametrize("failure", [None, "financial_after", "pin_locked", "pin_after"])
def test_real_gate_executor_and_independent_reconciliation(database, tmp_path, monkeypatch,
                                                           failure):
    """Real PostgreSQL transaction and full COPY/journal; synthetic external proofs only."""
    from dataclasses import asdict
    from datetime import UTC, datetime

    import psycopg

    from operations.maintenance.storage_retention import (
        attempt_journal,
        attempt_plan,
        db_evidence,
        gate_receipt,
        run_batch,
    )
    from operations.maintenance.storage_retention.archive_evidence import ArchiveEvidence
    from operations.maintenance.storage_retention.archive_match import compare
    from operations.maintenance.storage_retention.bound_gate import BoundVerifier
    from operations.maintenance.storage_retention.historical_fence import Fence

    conn, batch = database
    table = "runtime.reconciliation_runs"
    page = M._page(conn, batch)
    original = ids(conn)
    selected = tuple(str(i) for i in batch.candidate_ids)
    columns, all_rows = db_evidence.copy_rows(conn, table, tuple(map(str, original)))
    _, selected_rows = db_evidence.copy_rows(conn, table, selected)
    header = f"COPY {table} ({', '.join(columns)}) FROM stdin;\n".encode()
    match = compare(table, columns, selected, selected_rows,
                    [header, *all_rows, b"\\.\n"])
    plan = attempt_plan.prepare(table, columns, all_rows, selected)
    archive = ArchiveEvidence(match, "a"*64, "b"*64)
    identity = {"MAIN": "c"*64, "SUB": "d"*64}
    financial = dict.fromkeys(gate_receipt.FINANCIAL, 0)
    at = datetime.now(UTC)
    phase_calls = []

    def check(connection, **kwargs):
        assert connection is conn
        phase_calls.append(conn.info.transaction_status)
        local = dict(financial)
        if failure == "financial_after" and len(phase_calls) == 3:
            local["running"] = 1
        if (failure == "pin_locked" and len(phase_calls) == 2
                or failure == "pin_after" and len(phase_calls) == 3):
            raise RuntimeError("PG_TEMPORAL_PIN")
        return db_evidence.DatabaseEvidence(local, identity, "e"*64)

    # This fixture does not prove external signed exchange or pin-owner identity.
    lock_calls = []
    monkeypatch.setattr(db_evidence, "check", check)
    monkeypatch.setattr(db_evidence, "lock_pin_owners", lambda *_: lock_calls.append(True))
    # Old raw check vetoes the otherwise attested legacy-only page.
    monkeypatch.setattr(M, "temporal_pins", lambda *_: ("position_ownership",))
    verifier = BoundVerifier(
        conn, table=table, batch=batch, page=page, archive=archive,
        fence=Fence(at, frozenset(), "f"*64), legacy_id="fixture",
        legacy_sha="f"*64, consumer_sha="1"*64, policy_sha="2"*64, plan=plan,
    )
    observed_at = at.isoformat()
    receipt = {
        "schema_version": 1, "operation": "RETENTION_DELETE", "authorization": "EXACT_BATCH",
        "installed_sha": "a"*40, "installed_manifest_sha256": "3"*64,
        "table": table, "batch_sha256": gate_receipt.batch_digest(table, batch),
        "plan_sha256": plan.sha256, "archive_match_sha256": gate_receipt.digest(asdict(match)),
        "archive_sha256": archive.archive_sha256,
        "restore_proof_sha256": archive.restore_proof_sha256,
        "consumer_proof_sha256": "1"*64, "temporal_proof_sha256": "e"*64,
        "policy_sha256": "2"*64, "issued_at": observed_at, "account_identities": identity,
        "signed_proof": {
            "observed_at": observed_at, "financial": financial,
            "signed": {label: dict(state="FLAT", positions=0, orders=0, commands=0,
                                   observed_at=observed_at) for label in identity},
            "recovery_snapshot": {
                "state": "SIGNED_EXIT_POSITION_SNAPSHOT_READ_ONLY",
                "immutable_exit_plan_lineage_checked": True,
                "account_position_counts": {"MAIN": 0, "SUB": 0},
                "account_position_identity_and_protection_sha256": identity,
                "release_authorized": False, "rollback_ready": False,
                "runtime_behavior_verified": False, "financial_mutation_authorized": False,
                "observed_at": observed_at,
            },
        },
    }
    monkeypatch.setattr(gate_receipt, "read_protected", lambda _: receipt)
    tmp_path.chmod(0o700)
    # Fixture executor monkeypatches os.geteuid; journal needs the actual owner.
    monkeypatch.setattr(M.os, "geteuid", lambda: tmp_path.stat().st_uid)
    import pwd

    monkeypatch.setattr(pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=tmp_path.stat().st_uid))
    kwargs = dict(receipt_path=tmp_path / "receipt.json", journal=tmp_path,
                  installed_sha="a"*40, installed_manifest_sha="3"*64)
    with psycopg.connect(os.environ["CRIPTA_RETENTION_INTEGRATION_DSN"],
                         autocommit=True) as reader:
        if failure:
            reason = ("GATE_LOCAL_FINANCIAL_DRIFT" if failure == "financial_after"
                      else "PG_TEMPORAL_PIN")
            with pytest.raises(RuntimeError, match=reason):
                run_batch.run(conn, reader, verifier, **kwargs)
            assert ids(conn) == original
            if failure == "pin_locked":
                assert len(phase_calls) == 2 and lock_calls == [True]
                assert not (tmp_path / "pending.json").exists()
                return
            outcome = attempt_journal.reconcile(
                reader, tmp_path, expected_receipt_sha=gate_receipt.digest(receipt),
                expected_batch_sha=gate_receipt.batch_digest(table, batch),
                expected_plan_sha=plan.sha256,
            )
            assert outcome["disposition"] == "ORIGINAL_PAGE_PRESENT"
        else:
            result = run_batch.run(conn, reader, verifier, **kwargs)
            assert result["phase"] == "BATCH_COMMIT_OBSERVED"
            assert result["deleted"] == len(selected)
            assert ids(conn) == (1, 5, 6, 7, 11, 12)
        assert len(phase_calls) == 3 and lock_calls == [True]
        assert (tmp_path / "pending.json").is_file()
        with pytest.raises(RuntimeError, match="RUN_PENDING_RECONCILIATION"):
            run_batch.run(conn, reader, verifier, **kwargs)


def test_rolling_actual_independent_reader(database):
    from datetime import UTC, datetime

    import psycopg

    from operations.maintenance.storage_retention import rolling_plan as R

    conn, original_batch = database
    assert conn.execute("SELECT count(*) FROM pg_roles WHERE rolname='cripta'").fetchone() == (0,)
    conn.execute("CREATE ROLE cripta NOLOGIN")
    try:
        conn.execute("GRANT USAGE ON SCHEMA runtime TO cripta")
        conn.execute("GRANT SELECT ON runtime.reconciliation_runs TO cripta")
        cutoff = datetime.fromtimestamp(1.1, UTC)
        with psycopg.connect(os.environ["CRIPTA_RETENTION_INTEGRATION_DSN"],
                             autocommit=True) as reader:
            reader.execute("SET SESSION AUTHORIZATION cripta")
            page = R.inspect(reader, R.Cursor.first('reconciliation', cutoff, 12))
            assert page.plan is not None and page.rows == 12
            assert page.batch.candidate_ids == original_batch.candidate_ids
            assert page.plan.delete_ids == tuple(sorted(map(str, original_batch.candidate_ids)))
            assert len(page.plan.row_hashes) == 12
            assert page.report()['authorized'] is False
            assert page.next_cursor is not None
            assert R.inspect(reader, page.next_cursor).rows == 0
        assert ids(conn) == tuple(range(1, 13))
    finally:
        conn.execute("REVOKE SELECT ON runtime.reconciliation_runs FROM cripta")
        conn.execute("REVOKE USAGE ON SCHEMA runtime FROM cripta")
        conn.execute("DROP ROLE cripta")


def test_unbound_or_wrong_verifier_cannot_claim_historical_gate():
    from operations.maintenance.storage_retention.gate_receipt import ExactBatchGate

    conn, batch = object(), object()
    assert not M._bound_historical_gate(conn, batch, FixtureGate())
    gate = object.__new__(ExactBatchGate)
    gate.verifier = FixtureGate()
    with pytest.raises(M.ReconciliationBlocked, match="HISTORICAL_GATE_SCOPE"):
        M._bound_historical_gate(conn, batch, gate)
