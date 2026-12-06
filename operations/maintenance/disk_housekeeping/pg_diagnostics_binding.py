"""Fixed native postgres diagnostic timer binding (no write executor)."""
from __future__ import annotations

from pathlib import Path

from ..candidate import Component
from ..new_timer_adapter import NewTimerPolicy
from ..release_transaction import need
from .binding import PREFIX, ROOT
from .readiness_binding import CONFIG, SETTINGS_FILE
from .readiness_binding import SPEC as READINESS_SPEC

COMPONENT = 'disk_reclaim_pg_diagnostics'
SERVICE = 'cripta-disk-reclaim-pg-diagnostics.service'
TIMER = 'cripta-disk-reclaim-pg-diagnostics.timer'
FENCE = ROOT / COMPONENT / 'deployment.pending'
SPEC = Component(
    COMPONENT,
    tuple((PREFIX + name, name) for name in (
        'audit.py', 'monitor.py', 'reclaim_diagnostics.py', 'reclaim_plan.py',
        'reclaim_cycle.py', 'reclaim_pg_monitor.py', SETTINGS_FILE, SERVICE, TIMER,
    )) + (('operations/maintenance/execution_guard.py', 'execution_guard.py'),),
    READINESS_SPEC.workflow, READINESS_SPEC.job, READINESS_SPEC.contract_paths,
)


def policy(stage: Path) -> NewTimerPolicy:
    service = (stage / SERVICE).read_bytes()
    timer = (stage / TIMER).read_bytes()
    root = ROOT / COMPONENT / 'current'
    lines = service.decode().splitlines()
    need([x for x in lines if x.startswith('ExecStart=')] == [
        f'ExecStart=/usr/bin/python3 -I -B {root}/reclaim_pg_monitor.py'],
        'PG_DIAGNOSTIC_COMMAND_MISMATCH')
    need(all(x in lines for x in ('User=postgres', 'Group=postgres',
                                  'ProtectSystem=strict', 'NoNewPrivileges=true',
                                  'StateDirectory=cripta-reclaim-pg-diagnostics',
                                  'StateDirectoryMode=0750', 'RestrictAddressFamilies=AF_UNIX')),
         'PG_DIAGNOSTIC_ACTOR_CONTRACT_MISMATCH')
    need([x for x in lines if x.startswith('LoadCredential=')] == [
        'LoadCredential=disk-settings:/etc/cripta/disk-housekeeping.json',
        'LoadCredential=reclaim-settings:/etc/cripta/disk-reclaim-readiness.json'],
        'PG_DIAGNOSTIC_CREDENTIAL_CONTRACT_MISMATCH')
    need(f'Unit={SERVICE}'.encode() in timer.splitlines(), 'PG_TIMER_TARGET_MISMATCH')
    return NewTimerPolicy(SERVICE, TIMER, 'postgres', 'postgres', service, timer, FENCE)


def preflight_command(dest: Path) -> list[str]:
    return ['/usr/bin/python3', '-I', '-B', str(dest / 'reclaim_pg_monitor.py'), '--check']
