"""Transactional implementation for one *independently attested* reconciliation batch.

No command-line entrypoint, timer, or production Gate provider. Review candidates
are NOT permission to delete. The caller must supply an independently verified,
exact-batch decision including archive disposition, all non-FK/temporal pins,
current consumer/financial safety, tested recovery, installed identity and
authorization. Neither a successful CI nor a disk percentage authorizes apply.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from .reconciliation_review import PAGE_SQL, Row, classify
from .reconciliation_temporal import temporal_pins

MAX_BATCH = 1000


@dataclass(frozen=True)
class Batch:
    before_id: int
    page_limit: int
    cutoff_ms: int
    page_sha256: str
    candidate_ids: tuple[int, ...]


class Gate(Protocol):
    def verify(self, batch: Batch, *, phase: str) -> None:
        """Raise unless all exact independent proofs remain valid."""

    def record_attempt(self, batch: Batch) -> None:
        """Durably record the exact attempt before DELETE, outside this DB tx."""


class ReconciliationBlocked(RuntimeError):
    pass


def need(condition: bool, message: str) -> None:
    if not condition:
        raise ReconciliationBlocked(message)


def digest(rows: list[Row]) -> str:
    raw = json.dumps([asdict(r) for r in rows], sort_keys=True,
                     separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def prepare(rows: list[Row], *, before_id: int, page_limit: int,
            cutoff_ms: int) -> Batch:
    need(type(before_id) is int and 0 < before_id <= 2**63 - 1
         and type(page_limit) is int and 1 <= page_limit <= MAX_BATCH
         and len(rows) <= page_limit
         and all(r.id < before_id for r in rows), "INVALID_BATCH")
    _, selected = classify(rows, cutoff_ms)
    return Batch(before_id, page_limit, cutoff_ms, digest(rows),
                 tuple(sorted(selected)))


def _schema(connection: Any) -> None:
    # Refuse any new inbound FK, user trigger, view or rewrite dependency.
    found = connection.execute(
        """SELECT
           (SELECT count(*) FROM pg_constraint
             WHERE confrelid='runtime.reconciliation_runs'::regclass),
           (SELECT count(*) FROM pg_trigger
             WHERE tgrelid='runtime.reconciliation_runs'::regclass
               AND NOT tgisinternal),
           (SELECT count(*) FROM pg_depend d JOIN pg_rewrite r
             ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
             WHERE d.refobjid='runtime.reconciliation_runs'::regclass),
           (SELECT relkind FROM pg_class
             WHERE oid='runtime.reconciliation_runs'::regclass),
           (SELECT count(*) FROM pg_constraint
             WHERE conrelid='runtime.reconciliation_runs'::regclass
               AND contype='p' AND pg_get_constraintdef(oid)='PRIMARY KEY (id)')"""
    ).fetchone()
    need(found == (0, 0, 0, "r", 1), "DEPENDENCY_CONTRACT_CHANGED")


def _page(connection: Any, batch: Batch) -> list[Row]:
    return [Row(*r) for r in connection.execute(
        PAGE_SQL, (batch.before_id, batch.page_limit)).fetchall()]


def _bound_historical_gate(connection: Any, batch: Batch, gate: Gate) -> bool:
    """Recognize only the sealed exact receipt/verifier pair.

    Other Gate providers retain the conservative screen. BoundVerifier
    rechecks the original page, audit-bound scopes, exact legacy row and
    direct references, and every other temporal pin on every phase.
    Its locked phase acquires all existing pin-owner locks before the proof.
    """
    from .bound_gate import BoundVerifier
    from .gate_receipt import ExactBatchGate

    if type(gate) is not ExactBatchGate:
        return False
    verifier = gate.verifier
    need(type(verifier) is BoundVerifier
         and gate.table == verifier.table == "runtime.reconciliation_runs"
         and verifier.connection is connection
         and verifier.batch == batch and gate.plan == verifier.plan,
         "RECONCILIATION_HISTORICAL_GATE_SCOPE")
    return True


def apply_verified(connection: Any, batch: Batch, gate: Gate) -> int:
    """One transaction, no automatic retry. Never called by the review CLI.

    The gate is a trusted *installed* provider, not supplied by a user or JSON
    boolean. It must prove the exact candidate set has no external pins, and
    the transaction-time operation is authorized. An unknown commit outcome
    requires independent reconciliation of the recorded attempt.
    """
    import pwd

    need(sys.platform == "linux"
         and os.geteuid() == pwd.getpwnam("postgres").pw_uid,
         "POSTGRES_UNIX_ACTOR_REQUIRED")
    need(connection.autocommit is True
         and connection.info.transaction_status == 0, "FRESH_CONNECTION_REQUIRED")
    need(type(batch.before_id) is int and 0 < batch.before_id <= 2**63 - 1
         and type(batch.page_limit) is int and 1 <= batch.page_limit <= MAX_BATCH
         and type(batch.cutoff_ms) is int and batch.cutoff_ms > 0
         and 0 < len(batch.candidate_ids) <= batch.page_limit,
         "INVALID_BATCH")
    historical = _bound_historical_gate(connection, batch, gate)
    # May perform independent checks before taking any DB write lock.
    gate.verify(batch, phase="before")
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout='500ms'")
        connection.execute("SET LOCAL statement_timeout='5000ms'")
        connection.execute("SET LOCAL idle_in_transaction_session_timeout='5000ms'")
        identity = connection.execute(
            "SELECT current_user,session_user,current_database(),"
            "current_setting('server_version_num'),"
            "current_setting('transaction_read_only')").fetchone()
        need(identity[:3] == ("postgres", "postgres", "cripta")
             and 160000 <= int(identity[3]) < 170000
             and identity[4] == "off", "POSTGRES_DB_ACTOR_REQUIRED")
        now_ms = connection.execute(
            "SELECT floor(extract(epoch FROM clock_timestamp())*1000)::bigint"
        ).fetchone()[0]
        need(batch.cutoff_ms < now_ms, "CUTOFF_NOT_PAST")
        # Fail fast if another writer/DDL owns the table. No queued exclusive
        # lock and no service stop. Existing readers remain permitted.
        connection.execute(
            "LOCK TABLE runtime.reconciliation_runs IN SHARE ROW EXCLUSIVE MODE NOWAIT")
        _schema(connection)
        rows = _page(connection, batch)
        current = prepare(rows, before_id=batch.before_id,
                          page_limit=batch.page_limit, cutoff_ms=batch.cutoff_ms)
        need(current == batch, "EXACT_BATCH_DRIFT")
        if not historical:
            need(not temporal_pins(connection, rows), "TEMPORAL_EVIDENCE_PIN")
        # The exact bound gate performs the mandatory historical pin proof
        # on the original page, under every existing pin-owner lock.
        # No DELETE or attempt record precedes this check.
        gate.verify(batch, phase="locked")
        gate.record_attempt(batch)
        deleted = connection.execute(
            "DELETE FROM runtime.reconciliation_runs WHERE id=ANY(%s::bigint[]) "
            "RETURNING id", (list(batch.candidate_ids),)).fetchall()
        need(tuple(sorted(r[0] for r in deleted)) == batch.candidate_ids,
             "DELETE_IDENTITY_MISMATCH")
        expected = [r for r in rows if r.id not in batch.candidate_ids]
        # Re-read the exact surviving row IDs rather than the shifting page.
        preserved = [Row(*r) for r in connection.execute(
            PAGE_SQL.replace("WHERE id < %s", "WHERE id=ANY(%s::bigint[])"),
            ([r.id for r in expected], batch.page_limit)).fetchall()]
        need(preserved == expected, "SURVIVOR_DRIFT")
        _schema(connection)
        gate.verify(batch, phase="after")
    return len(batch.candidate_ids)
