"""Independent timer binding for state retention; market timer is untouched."""
from __future__ import annotations

from pathlib import Path

from ..candidate import Component
from ..new_timer_adapter import NewTimerPolicy
from ..release_transaction import need

ROOT = Path('/usr/local/libexec/cripta-maintenance')
COMPONENT = 'rolling_state_retention'
SERVICE = 'cripta-state-retention.service'
TIMER = 'cripta-state-retention.timer'
FENCE = ROOT/COMPONENT/'deployment.pending'
PREFIX = 'operations/maintenance/storage_retention/'
CURRENT = ROOT/COMPONENT/'current'
MODULES = (
    'state_retention.py', 'reconciliation_review.py', 'reconciliation_temporal.py',
    'reconciliation_executor.py', 'archive_match.py', 'archive_evidence.py',
    'historical_fence.py', 'gate_receipt.py', 'db_evidence.py', 'attempt_plan.py',
    'attempt_journal.py', 'bound_gate.py', 'run_batch.py', 'admission_receipt.py',
    'canary_review.py', 'canary_worker.py', 'canary_admission.py', 'rolling_plan.py',
    'rolling_prepare.py', 'rolling_policy.py', 'rolling_wire.py', 'rolling_ledger.py',
    'rolling_runtime.py', 'rolling_archive.py', 'rolling_refresh.py',
)
SPEC = Component(
    COMPONENT,
    tuple((PREFIX+n, n) for n in (*MODULES, SERVICE, TIMER))
    + (('operations/maintenance/execution_guard.py', 'execution_guard.py'),),
    '.github/workflows/maintenance-storage-retention.yml', 'scoped-retention-postgres',
    ('operations/maintenance/candidate.py', 'operations/maintenance/release_transaction.py',
     'operations/maintenance/host.py', 'operations/maintenance/new_timer_adapter.py',
     'operations/maintenance/systemd_timer_adapter.py', PREFIX.rstrip('/'),
     'tests/maintenance/storage_retention', 'tests/maintenance/test_new_timer_adapter.py',
     'tests/maintenance/test_release_transaction.py', 'tests/maintenance/test_host_entrypoint.py',
     '.github/scripts/workstream-scope.js', '.github/scripts/workstream-scope.test.js'),
)


def policy(stage: Path) -> NewTimerPolicy:
    service = (stage/SERVICE).read_bytes()
    timer = (stage/TIMER).read_bytes()
    lines = service.decode().splitlines()
    need([x for x in lines if x.startswith('ExecStart=')] == [
        f'ExecStart=/usr/bin/python3 -I -B {CURRENT}/canary_review.py --rolling-tick'],
        'ROLLING_TIMER_COMMAND')
    need(all(x in lines for x in (
        'User=root', 'Group=root', 'ProtectSystem=strict', 'NoNewPrivileges=true',
        'KillMode=control-group',
        f'ReadWritePaths={ROOT/COMPONENT/"rolling-642"}',
        'ReadWritePaths=/run/lock/cripta-install-verified-release.lock',
        'ReadWritePaths=/data/cripta/script_archive',
        'ReadWritePaths=/data/cripta/rolling_retention_scratch',
        f'ReadWritePaths={ROOT/"deploy.lock"}')), 'ROLLING_TIMER_ACTOR_CONTRACT')
    need(f'Unit={SERVICE}'.encode() in timer.splitlines(), 'ROLLING_TIMER_TARGET')
    return NewTimerPolicy(SERVICE, TIMER, 'root', 'root', service, timer, FENCE)
