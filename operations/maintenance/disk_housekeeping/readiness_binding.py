"""Fixed binding for the read-only reclaim readiness companion."""
from __future__ import annotations

from pathlib import Path

from ..candidate import Component
from ..new_timer_adapter import NewTimerPolicy
from ..release_transaction import need
from .binding import PREFIX, ROOT

COMPONENT = 'disk_reclaim_readiness'
SERVICE = 'cripta-disk-reclaim-readiness.service'
TIMER = 'cripta-disk-reclaim-readiness.timer'
FENCE = ROOT / COMPONENT / 'deployment.pending'
CONFIG = Path('/etc/cripta/disk-reclaim-readiness.json')
SETTINGS_FILE = 'reclaim_settings.json'
SPEC = Component(
    COMPONENT,
    tuple((PREFIX + name, name) for name in (
        'audit.py', 'monitor.py', 'reclaim_diagnostics.py', 'reclaim_plan.py',
        'reclaim_cycle.py', 'reclaim_readiness.py', SETTINGS_FILE, SERVICE, TIMER,
    )) + (('operations/maintenance/execution_guard.py', 'execution_guard.py'),),
    '.github/workflows/maintenance-disk-housekeeping.yml', 'disk-audit-postgres',
    ('operations/maintenance/candidate.py', 'operations/maintenance/release_transaction.py',
     'operations/maintenance/host.py', 'operations/maintenance/new_timer_adapter.py',
     'operations/maintenance/systemd_timer_adapter.py', PREFIX.rstrip('/'),
     'tests/maintenance/disk_housekeeping', 'tests/maintenance/test_new_timer_adapter.py',
     'tests/maintenance/test_release_transaction.py', 'tests/maintenance/test_host_entrypoint.py',
     '.github/scripts/workstream-scope.js', '.github/scripts/workstream-scope.test.js'),
)


def policy(stage: Path) -> NewTimerPolicy:
    service = (stage / SERVICE).read_bytes()
    timer = (stage / TIMER).read_bytes()
    root = ROOT / COMPONENT / 'current'
    lines = service.decode().splitlines()
    need([x for x in lines if x.startswith('ExecStart=')] == [
        f'ExecStart=/usr/bin/python3 -I -S -B {root}/reclaim_readiness.py'],
        'READINESS_COMMAND_MISMATCH')
    need(all(x in lines for x in ('User=root', 'Group=root', 'ProtectSystem=strict',
                                  'NoNewPrivileges=true', 'StateDirectoryMode=0700',
                                  'StateDirectory=cripta-reclaim-readiness',
                                  'RestrictAddressFamilies=AF_UNIX AF_NETLINK')),
         'READINESS_ACTOR_CONTRACT_MISMATCH')
    need(f'Unit={SERVICE}'.encode() in timer.splitlines(), 'READINESS_TIMER_TARGET_MISMATCH')
    return NewTimerPolicy(SERVICE, TIMER, 'root', 'root', service, timer, FENCE)


def preflight_command(dest: Path) -> list[str]:
    return ['/usr/bin/python3', '-I', '-S', '-B', str(dest / 'reclaim_readiness.py'), '--check']
