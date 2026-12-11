"""Fixed binding of the existing backup service to the shared maintenance Rail.

The legacy schedule and default backup are preserved. Installing does not
authorize or execute a rehearsal. No new service or permanent controller.
"""
from __future__ import annotations

import hashlib
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..candidate import Component
from ..host import protected_bytes
from ..release_transaction import need, sync_dir
from ..systemd_timer_adapter import Systemctl, SystemdTimerAdapter, TimerPolicy
from .binding import ROOT

COMPONENT = 'system_backup'
SERVICE = 'cripta-backup.service'
TIMER = 'cripta-backup.timer'
PREFIX = 'operations/maintenance/disk_housekeeping/'
FENCE = ROOT / COMPONENT / 'deployment.pending'
CURRENT = ROOT / COMPONENT / 'current'
JOB = PREFIX + 'system_backup_job.py'
LEGACY_SCRIPT = 'legacy_backup.sh'
LEGACY_PATH = Path('/srv/cripta/runtime/current/research/server/backup/backup.sh')
LEGACY_COMMIT = 'fda4b716c0a79930e4d6563db7955ee8253badcc'
LEGACY_BLOB = '8092ea3b130e464de016118e38aff686916a5313'
LEGACY_SERVICE = b'''[Unit]
Description=Cripta project, PostgreSQL and configuration backup
After=postgresql.service data-cripta.mount
Requires=data-cripta.mount

[Service]
Type=oneshot
User=root
ExecStart=/usr/bin/bash /srv/cripta/runtime/current/research/server/backup/backup.sh
Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=7
PrivateTmp=true
ProtectHome=true
ReadWritePaths=/data/cripta/backups

'''
LEGACY_TIMER = b'''[Unit]
Description=Daily Cripta operational backup

[Timer]
OnCalendar=*-*-* 03:20:00 UTC
Persistent=true
RandomizedDelaySec=10m
Unit=cripta-backup.service

[Install]
WantedBy=timers.target
'''
MODULES = ('system_backup_candidate.py', 'system_backup_native.py',
           'system_backup_restore.py', 'system_backup_job.py', 'system_backup_request.py')
SHARED = ('operations/maintenance/host.py', 'operations/maintenance/candidate.py',
          'operations/maintenance/release_transaction.py',
          'operations/maintenance/systemd_timer_adapter.py')
SPEC = Component(
    COMPONENT,
    tuple((PREFIX + n, PREFIX + n) for n in MODULES)
    + tuple((p, p) for p in SHARED)
    + tuple((PREFIX + n, n) for n in (SERVICE, TIMER, LEGACY_SCRIPT))
    + (('operations/maintenance/execution_guard.py', 'execution_guard.py'),),
    '.github/workflows/maintenance-disk-housekeeping.yml', 'disk-audit-postgres',
    ('operations/maintenance/disk_housekeeping/entrypoint.py',
     'operations/maintenance/disk_housekeeping/system_backup_binding.py',
     'operations/maintenance/disk_housekeeping/binding.py',
     'operations/maintenance/new_timer_adapter.py',
     'operations/maintenance/disk_housekeeping/readiness_binding.py',
     'operations/maintenance/disk_housekeeping/pg_diagnostics_binding.py',
     'research/server/backup/backup.sh', 'research/server/backup/cripta-backup.service',
     'research/server/backup/cripta-backup.timer', 'tests/maintenance/disk_housekeeping',
     'tests/maintenance/test_candidate.py', 'tests/maintenance/test_systemd_timer_adapter.py',
     'tests/maintenance/test_release_transaction.py', 'tests/maintenance/test_host_entrypoint.py'),
)


def selected_unit() -> bytes:
    unit = LEGACY_SERVICE.decode()
    unit = unit.replace('[Unit]\n', f'[Unit]\nConditionPathExists=!{FENCE}\n')
    guard = f'/usr/bin/python3 -I -B {CURRENT}/execution_guard.py {FENCE}'
    unit = unit.replace('[Service]\n', f'[Service]\nExecCondition={guard}\n')
    return unit.replace(f'ExecStart=/usr/bin/bash {LEGACY_PATH}',
                        f'ExecStart=/usr/bin/python3 -I -S -B {CURRENT}/{JOB}').encode()


def git_blob(data: bytes) -> str:
    return hashlib.sha1(f'blob {len(data)}\0'.encode() + data,
                        usedforsecurity=False).hexdigest()


def legacy_script(path: Path = LEGACY_PATH) -> bytes:
    with path.open('rb') as source:
        data = source.read(65537)
    need(len(data) <= 65536 and git_blob(data) == LEGACY_BLOB, 'LEGACY_BACKUP_SCRIPT_DRIFT')
    return data


def legacy_preflight(unit_dir: Path) -> dict[str, bytes]:
    service = protected_bytes(unit_dir / SERVICE)
    timer = protected_bytes(unit_dir / TIMER)
    need(service in (LEGACY_SERVICE, selected_unit()) and timer == LEGACY_TIMER,
         'LEGACY_BACKUP_UNIT_DRIFT')
    return {SERVICE: LEGACY_SERVICE, TIMER: timer, LEGACY_SCRIPT: legacy_script()}


def stage_legacy(stage: Path, files: dict[str, bytes]) -> dict:
    need(set(files) == {SERVICE, TIMER, LEGACY_SCRIPT}, 'LEGACY_BACKUP_ARCHIVE_SCOPE')
    stage.mkdir(mode=0o700)
    manifest: dict = {'commit': LEGACY_COMMIT, 'files': {}}
    for name, data in files.items():
        with (stage / name).open('xb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        manifest['files'][name] = {'sha256': hashlib.sha256(data).hexdigest(),
                                  'mode': 0o444, 'uid': 0, 'gid': 0}
    return manifest


def policy(stage: Path) -> TimerPolicy:
    need((stage / SERVICE).read_bytes() == selected_unit()
         and (stage / TIMER).read_bytes() == LEGACY_TIMER
         and git_blob((stage / LEGACY_SCRIPT).read_bytes()) == LEGACY_BLOB,
         'BACKUP_BINDING_DRIFT')
    return TimerPolicy(SERVICE, TIMER, 'root', '', LEGACY_SERVICE,
                       selected_unit(), LEGACY_TIMER, FENCE)


class BackupTimerAdapter(SystemdTimerAdapter):
    """Only this fixed legacy root/static service has the legacy contract."""

    def __init__(self, stage: Path, unit_dir: Path, runtime_dir: Path, manager: Systemctl):
        super().__init__(policy(stage), unit_dir, runtime_dir, manager)

    def _service_file_states(self) -> tuple[str, ...]:
        return ('static',)

    def _service_security(self, service: dict[str, str]) -> bool:
        return service['ProtectSystem'] == 'no' and service['NoNewPrivileges'] == 'no'

    def _terminal_service(self) -> dict[str, str]:
        state = self.transport.show(SERVICE, ('ActiveState', 'MainPID', 'ControlPID', 'Job',
                                              'Result', 'ExecMainCode', 'ExecMainStatus',
                                              'ExecMainExitTimestamp'))
        need(state['ActiveState'] in ('inactive', 'failed')
             and state['MainPID'] == state['ControlPID'] == '0' and not state['Job'],
             'BACKUP_SERVICE_NOT_IDLE')
        if state['ActiveState'] == 'failed':
            need(state['Result'] == 'exit-code' and state['ExecMainCode'] == '1'
                 and state['ExecMainStatus'].isdecimal()
                 and 0 < int(state['ExecMainStatus']) <= 255
                 and bool(state['ExecMainExitTimestamp']),
                 'BACKUP_FAILED_OUTCOME_UNRECONCILED')
        return state

    def snapshot(self) -> dict:
        for name in ('rehearsal.request.json', 'rehearsal.claim.json', 'rehearsal.start.json',
                     'file-rehearsal.start.json', 'file-rehearsal.claim.json',
                     'heap-proof.start.json', 'heap-proof.claim.json',
                     'daily.claim.json', 'daily.claim.json.tmp'):
            p = FENCE.parent / name
            need(not p.exists() and not p.is_symlink(), 'BACKUP_REHEARSAL_PENDING')
        for name in ('.publication.pending.json', '.publication.pending.json.tmp'):
            p = Path('/data/cripta/backups/system') / name
            need(not p.exists() and not p.is_symlink(), 'BACKUP_PUBLICATION_PENDING')
        current = self._terminal_service()
        timer = self.transport.show(TIMER, ('ActiveState', 'Job', 'NextElapseUSecRealtime'))
        need(not timer['Job'], 'BACKUP_TIMER_JOB_PENDING')
        if timer['ActiveState'] == 'active':
            # Do not stop/restart a persistent calendar timer across its due time.
            try:
                due = datetime.strptime(timer['NextElapseUSecRealtime'],
                                        '%a %Y-%m-%d %H:%M:%S UTC').replace(tzinfo=UTC)
            except ValueError as exc:
                raise RuntimeError('BACKUP_TIMER_DUE_UNKNOWN') from exc
            need(due > datetime.now(UTC) + timedelta(seconds=self.drain_seconds + 120),
                 'BACKUP_TIMER_CUTOVER_WINDOW')
        if current['ActiveState'] == 'inactive':
            return super().snapshot()
        # Only the fixed backup service may recover a recorded terminal failure.
        selected = self.service_file.read_bytes() == self.policy.selected_unit
        service, timer = self._attest(selected)
        need(service['ActiveState'] == 'failed' and self._terminal_service() == current
             and timer['ActiveState'] in ('active', 'inactive'),
             'BACKUP_FAILED_BASELINE_DRIFT')
        return {'selected': selected, 'timer_active': timer['ActiveState'] == 'active',
                'timer_state': timer['UnitFileState'], 'service_state': service['UnitFileState'],
                'prior_failure': current}

    def quiesce(self, snapshot: dict) -> None:
        # Rail persists the snapshot and execution fence before entering here.
        # Never reset a newly observed failure or a running/queued job.
        super().quiesce(snapshot)
        state = self._terminal_service()
        if state['ActiveState'] == 'failed':
            need(self.policy.fence.is_file() and not self.policy.fence.is_symlink()
                 and snapshot.get('prior_failure') == state,
                 'BACKUP_FAILED_BASELINE_DRIFT')
            timer = self.transport.show(TIMER, ('ActiveState', 'Job'))
            need(timer == {'ActiveState': 'inactive', 'Job': ''},
                 'BACKUP_TIMER_NOT_QUIESCED')
            self.transport.run('reset-failed', SERVICE)
            need(self._terminal_service()['ActiveState'] == 'inactive',
                 'BACKUP_FAILED_RESET_NOT_ATTESTED')


def provision_scratch() -> None:
    """Inert installer provisioning only; do not change existing owner/ACL."""
    data = Path('/data/cripta')
    backup = data / 'backups/system'
    scratch = data / 'system_backup_restore_scratch'
    need(data.is_mount() and data.resolve(strict=True) == data
         and backup.resolve(strict=True) == backup, 'BACKUP_DATA_MOUNT_IDENTITY')
    st = backup.lstat()
    need(stat.S_ISDIR(st.st_mode) and st.st_uid == st.st_gid == 0
         and stat.S_IMODE(st.st_mode) == 0o700
         and st.st_dev == data.stat().st_dev != Path('/').stat().st_dev,
         'BACKUP_ROOT_IDENTITY')
    fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            os.mkdir(scratch.name, 0o711, dir_fd=fd)
        except FileExistsError:
            pass
        else:
            child = os.open(scratch.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=fd)
            try:
                os.fchmod(child, 0o711)
                os.fsync(child)
            finally:
                os.close(child)
        s = os.stat(scratch.name, dir_fd=fd, follow_symlinks=False)
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == s.st_gid == 0
             and stat.S_IMODE(s.st_mode) == 0o711 and s.st_dev == st.st_dev
             and scratch.resolve(strict=True) == scratch
             and not any(scratch.iterdir()), 'BACKUP_SCRATCH_SCOPE')
        sync_dir(data)
    finally:
        os.close(fd)
