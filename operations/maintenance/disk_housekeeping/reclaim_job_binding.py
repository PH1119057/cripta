"""Manual-only service binding on the existing generic maintenance Rail."""
from __future__ import annotations

from pathlib import Path

from ..candidate import Component
from ..new_timer_adapter import NewTimerPolicy
from ..release_transaction import need
from .binding import ROOT

COMPONENT = 'disk_reclaim'
SERVICE = 'cripta-disk-reclaim.service'
FENCE = ROOT/COMPONENT/'deployment.pending'
PREFIX = 'operations/maintenance/disk_housekeeping/'
STORAGE = 'operations/maintenance/storage_retention/'
MODULES = (
    'audit.py', 'monitor.py', 'reclaim_plan.py', 'reclaim_cycle.py',
    'reclaim_diagnostics.py', 'reclaim_readiness.py', 'reclaim_binding.py',
    'reclaim_executor.py', 'reclaim_fence.py', 'reclaim_journal.py',
    'reclaim_native.py', 'reclaim_space.py', 'reclaim_job.py',
    'system_backup_candidate.py', 'system_backup_native.py',
    'system_backup_restore.py', 'system_backup_request.py',
)
# Existing signed-client attestation import closure, sealed independently in
# this component. No retention scheduler or retention command is invoked.
STORAGE_MODULES = (
    'state_retention.py', 'reconciliation_review.py', 'reconciliation_temporal.py',
    'reconciliation_executor.py', 'archive_match.py', 'archive_evidence.py',
    'historical_fence.py', 'gate_receipt.py', 'db_evidence.py', 'attempt_plan.py',
    'attempt_journal.py', 'bound_gate.py', 'run_batch.py', 'admission_receipt.py',
    'canary_review.py', 'canary_worker.py', 'canary_admission.py', 'rolling_plan.py',
    'rolling_prepare.py', 'rolling_policy.py', 'rolling_wire.py', 'rolling_ledger.py',
    'rolling_runtime.py', 'rolling_archive.py', 'rolling_refresh.py',
)
SHARED = ('operations/maintenance/host.py', 'operations/maintenance/candidate.py',
          'operations/maintenance/release_transaction.py',
          'operations/maintenance/systemd_timer_adapter.py')
SPEC = Component(
    COMPONENT,
    tuple((PREFIX+n, PREFIX+n) for n in MODULES)
    + tuple((STORAGE+n, STORAGE+n) for n in STORAGE_MODULES)
    + tuple((p, p) for p in SHARED)
    + ((PREFIX+SERVICE, SERVICE), ('operations/maintenance/execution_guard.py',
                                  'execution_guard.py')),
    '.github/workflows/maintenance-disk-housekeeping.yml', 'disk-audit-postgres',
    ('operations/maintenance/disk_housekeeping', 'operations/maintenance/storage_retention',
     'operations/maintenance/host.py', 'operations/maintenance/candidate.py',
     'operations/maintenance/release_transaction.py', 'operations/maintenance/new_timer_adapter.py',
     'operations/maintenance/systemd_timer_adapter.py', 'tests/maintenance',
     '.github/workflows/maintenance-disk-housekeeping.yml'),
)


def policy(stage: Path) -> NewTimerPolicy:
    service = (stage/SERVICE).read_bytes()
    lines = service.decode().splitlines()
    current = ROOT/COMPONENT/'current'
    need([x for x in lines if x.startswith('ExecStart=')] == [
        'ExecStart=/usr/bin/python3 -I -B '+str(current/PREFIX/'reclaim_job.py')],
        'HEAP_JOB_COMMAND')
    need(all(x in lines for x in ('User=root', 'Group=root', 'Type=oneshot',
                                  'NoNewPrivileges=true', 'ProtectSystem=strict'))
         and '[Install]' not in lines, 'HEAP_JOB_MANUAL_UNIT')
    return NewTimerPolicy(SERVICE, None, 'root', 'root', service, None, FENCE)
