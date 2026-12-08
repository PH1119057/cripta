"""Fixed storage-retention component contract; no database or systemd action."""
from __future__ import annotations

from pathlib import Path

from ..candidate import Component
from ..release_transaction import need
from ..systemd_timer_adapter import TimerPolicy

ROOT = Path('/usr/local/libexec/cripta-maintenance')
COMPONENT = 'storage_retention'
SERVICE = 'cripta-market-hot-retention.service'
TIMER = 'cripta-market-hot-retention.timer'
FENCE = ROOT / COMPONENT / 'deployment.pending'
CURRENT = ROOT / COMPONENT / 'current'
HELPERS = ('market_source_hot_retention.py', 'native_public_trade_hot_retention.py',
           'market_hot_retention.py')
LIMITS = (15000, 15000, 5000)
LEGACY_FILES = tuple('cripta-' + name.replace('_', '-') for name in HELPERS)
PREFIX = 'operations/maintenance/storage_retention/'
# Sealed, inert state-retention library. Installing these modules grants no job authority.
STATE_MODULES = (
    'state_retention.py',
    'reconciliation_review.py',
    'reconciliation_temporal.py',
    'reconciliation_executor.py',
    'archive_match.py',
    'archive_evidence.py',
    'historical_fence.py',
    'gate_receipt.py',
    'db_evidence.py',
    'attempt_plan.py',
    'attempt_journal.py',
    'bound_gate.py',
    'run_batch.py',
    'admission_receipt.py',
    'canary_review.py',
    'canary_worker.py',
    'canary_admission.py',
)
SPEC = Component(
    COMPONENT,
    tuple((PREFIX + n, n) for n in (*HELPERS, *STATE_MODULES, SERVICE, TIMER))
    + (('operations/maintenance/execution_guard.py', 'execution_guard.py'),),
    '.github/workflows/maintenance-storage-retention.yml',
    'scoped-retention-postgres',
    ('operations/maintenance/candidate.py', 'operations/maintenance/release_transaction.py',
     'operations/maintenance/host.py',
     'tests/maintenance/test_host_entrypoint.py',
     'operations/maintenance/systemd_timer_adapter.py', PREFIX.rstrip('/'),
     'tests/maintenance/storage_retention', 'tests/maintenance/test_candidate.py',
     'tests/maintenance/test_release_transaction.py',
     'tests/maintenance/test_systemd_timer_adapter.py',
     '.github/scripts/workstream-scope.js', '.github/scripts/workstream-scope.test.js',
     'operations/infrastructure/install_verified_release.sh'),
)


def selected_unit(legacy: bytes) -> bytes:
    """Permit only path relocation and the mandatory execution guard."""
    result = legacy.decode('utf-8')
    need(result.count('[Unit]\n') == result.count('[Service]\n') == 1,
         'LEGACY_UNIT_SECTION_MISMATCH')
    expected = tuple(f'ExecStart=/usr/bin/python3 -B /usr/local/libexec/{n} '
                     f'--apply --batch-limit {limit}' for n, limit in zip(LEGACY_FILES, LIMITS))
    actual = tuple(s for s in result.splitlines() if s.startswith('ExecStart='))
    need(actual == expected, 'LEGACY_RETENTION_COMMAND_MISMATCH')
    need(not any(s.startswith(('ExecCondition=', 'ConditionPathExists='))
                 for s in result.splitlines()), 'LEGACY_GUARD_ALREADY_PRESENT')
    for previous, name, limit in zip(expected, HELPERS, LIMITS):
        replacement = (f'ExecStart=/usr/bin/python3 -B {CURRENT}/{name} '
                       f'--apply --batch-limit {limit}')
        result = result.replace(previous + '\n', replacement + '\n')
    result = result.replace('[Unit]\n', f'[Unit]\nConditionPathExists=!{FENCE}\n')
    guard = f'/usr/bin/python3 -I -B {CURRENT}/execution_guard.py {FENCE}'
    result = result.replace('[Service]\n', f'[Service]\nExecCondition={guard}\n')
    return result.encode('utf-8')


def policy(legacy_service: bytes, legacy_timer: bytes, stage: Path) -> TimerPolicy:
    """Exact approved old bytes must be supplied by a trusted Git/host check."""
    new_service = (stage / SERVICE).read_bytes()
    need(new_service == selected_unit(legacy_service), 'RETENTION_SERVICE_SEMANTIC_DRIFT')
    need((stage / TIMER).read_bytes() == legacy_timer, 'RETENTION_TIMER_DRIFT')
    return TimerPolicy(SERVICE, TIMER, 'postgres', 'postgres',
                       legacy_service, new_service, legacy_timer, FENCE)
