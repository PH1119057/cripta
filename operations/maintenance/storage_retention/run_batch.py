"""Single admitted batch transaction, shared by the four retention families.

No public CLI, receipt issuer, scheduler, retry or deletion authorization.
The independently installed admission owner supplies the sealed receipt,
verified archive, consumer/policy proofs, and historical boundary. This
module connects the existing verifier and executor, and obtains independent
post-transaction row evidence. Pending records are deliberately retained.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import attempt_journal, reconciliation_executor, state_retention
from .bound_gate import BoundVerifier
from .gate_receipt import ExactBatchGate, need


def run(connection: Any, reader: Any, verifier: BoundVerifier, *,
        receipt_path: Path, journal: Path, installed_sha: str,
        installed_manifest_sha: str) -> dict[str, Any]:
    """Execute one independently admitted batch, never retry an unknown outcome.

    The reader must be a different, idle connection to the same production
    database. The executor enforces the actual postgres actor. Any exception,
    including a lost COMMIT acknowledgement, leaves the pending journal intact.
    """
    need(connection is verifier.connection and connection is not reader,
         'RUN_CONNECTION_SCOPE')
    need(connection.autocommit is True and reader.autocommit is True
         and connection.info.transaction_status == reader.info.transaction_status == 0,
         'RUN_CONNECTION_NOT_IDLE')
    need(not (journal / 'pending.json').exists()
         and not (journal / 'pending.json').is_symlink(), 'RUN_PENDING_RECONCILIATION')
    # Verify both sessions really address the same primary database, not just
    # a database named cripta in a scratch cluster.
    sql = ("SELECT current_database(),pg_is_in_recovery(),"
           "current_setting('server_version_num'),pg_postmaster_start_time(),"
           "current_setting('port'),(SELECT oid FROM pg_database "
           "WHERE datname=current_database())")
    writer_identity = connection.execute(sql).fetchone()
    reader_identity = reader.execute(sql).fetchone()
    need(writer_identity == reader_identity and writer_identity is not None
         and writer_identity[:2] == ('cripta', False)
         and 160000 <= int(writer_identity[2]) < 170000, 'RUN_DATABASE_IDENTITY')
    batch = verifier.batch
    table = verifier.table
    gate = ExactBatchGate(
        table=table, receipt_path=receipt_path, journal=journal,
        installed_sha=installed_sha, installed_manifest_sha=installed_manifest_sha,
        verifier=verifier, plan=verifier.plan,
    )
    if isinstance(batch, state_retention.Batch):
        need(batch.family in state_retention.SPECS
             and state_retention.SPECS[batch.family].table == table, 'RUN_FAMILY_SCOPE')
        count = state_retention.apply_verified(connection, batch, gate)
    elif isinstance(batch, reconciliation_executor.Batch):
        need(table == 'runtime.reconciliation_runs', 'RUN_FAMILY_SCOPE')
        # The exact bound gate owns the historical screen at all three phases.
        # Unbound callers retain the conservative screen.
        count = reconciliation_executor.apply_verified(connection, batch, gate)
    else:
        raise RuntimeError('RUN_BATCH_TYPE')
    need(gate.phase == 'after' and gate.receipt_sha is not None
         and gate.batch_sha is not None and count == len(verifier.plan.delete_ids),
         'RUN_COMMIT_CONTRACT')
    observed = attempt_journal.reconcile(
        reader, journal, expected_receipt_sha=gate.receipt_sha,
        expected_batch_sha=gate.batch_sha, expected_plan_sha=verifier.plan.sha256,
    )
    need(observed['disposition'] == 'EXACT_DELETE_AND_KEEP_PRESENT',
         'RUN_POST_COMMIT_OUTCOME_UNKNOWN')
    return {**observed, 'phase': 'BATCH_COMMIT_OBSERVED', 'table': table,
            'deleted': count, 'receipt_sha256': gate.receipt_sha,
            'batch_sha256': gate.batch_sha, 'journal_retirement': 'NOT_EXECUTED'}
