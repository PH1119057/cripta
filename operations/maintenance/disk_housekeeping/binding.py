"""Fixed source/host contract for the read-only disk housekeeping component."""
from __future__ import annotations

from pathlib import Path

from ..candidate import Component
from ..new_timer_adapter import NewTimerPolicy
from ..release_transaction import need

ROOT = Path('/usr/local/libexec/cripta-maintenance')
COMPONENT = 'disk_housekeeping'
SERVICE = 'cripta-disk-housekeeping.service'
TIMER = 'cripta-disk-housekeeping.timer'
FENCE = ROOT / COMPONENT / 'deployment.pending'
PREFIX = 'operations/maintenance/disk_housekeeping/'
CONFIG = Path('/etc/cripta/disk-housekeeping.json')
SETTINGS_FILE = 'settings.json'
SPEC = Component(
    COMPONENT,
    tuple((PREFIX + name, name) for name in (
        'audit.py', 'monitor.py', 'settings.json', SERVICE, TIMER,
    )) + (('operations/maintenance/execution_guard.py', 'execution_guard.py'),),
    '.github/workflows/maintenance-disk-housekeeping.yml', 'disk-audit-postgres',
    ('operations/maintenance/candidate.py', 'operations/maintenance/release_transaction.py',
     'operations/maintenance/host.py', 'operations/maintenance/new_timer_adapter.py',
     'operations/maintenance/systemd_timer_adapter.py',
     PREFIX.rstrip('/'), 'tests/maintenance/disk_housekeeping',
     'tests/maintenance/test_new_timer_adapter.py',
     'tests/maintenance/test_release_transaction.py',
     'tests/maintenance/test_host_entrypoint.py',
     '.github/scripts/workstream-scope.js', '.github/scripts/workstream-scope.test.js'),
)


def policy(stage: Path) -> NewTimerPolicy:
    service = (stage / SERVICE).read_bytes()
    timer = (stage / TIMER).read_bytes()
    root = ROOT / COMPONENT / 'current'
    lines = service.decode().splitlines()
    need([x for x in lines if x.startswith('ExecStart=')] == [
        f'ExecStart=/usr/bin/python3 -B {root}/monitor.py '
        '--config /etc/cripta/disk-housekeeping.json'], 'DISK_MONITOR_COMMAND_MISMATCH')
    need('User=cripta' in lines and 'Group=cripta' in lines
         and 'StateDirectory=cripta/disk_housekeeping' in lines
         and 'ProtectSystem=strict' in lines and 'NoNewPrivileges=true' in lines,
         'DISK_MONITOR_ACTOR_CONTRACT_MISMATCH')
    need(f'Unit={SERVICE}'.encode() in timer.splitlines(), 'DISK_TIMER_TARGET_MISMATCH')
    return NewTimerPolicy(SERVICE, TIMER, 'cripta', 'cripta', service, timer, FENCE)

def preflight_command(dest: Path) -> list[str]:
    return ['/usr/sbin/runuser', '-u', 'cripta', '--', '/usr/bin/python3',
            '-B', str(dest / 'monitor.py'), '--check', '--config', str(CONFIG)]
