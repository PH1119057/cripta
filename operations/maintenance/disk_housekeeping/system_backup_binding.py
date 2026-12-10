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
LEGACY_SERVICE = b"[Unit]\nDescription=Cripta project, PostgreSQL and configuration backup\nAfter=postgresql.service data-cripta.mount\nRequires=data-cripta.mount\n\n[Service]\nType=oneshot\nUser=root\nExecStart=/usr/bin/bash /srv/cripta/runtime/current/research/server/backup/backup.sh\nNice=10\nIOSchedulingClass=best-effort\nIOSchedulingPriority=7\nPrivateTmp=true\nProtectHome=true\nReadWritePaths=/data/cripta/backups\n\n"
LEGACY_TIMER = b"[Unit]\nDescription=Daily Cripta operational backup\n\n[Timer]\nOnCalendar=*-*-* 03:20:00 UTC\nPersistent=true\nRandomizedDelaySec=10m\nUnit=cripta-backup.service\n\n[Install]\nWantedBy=timers.target\n"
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
    need(service == LEGACY_SERVICE and timer == LEGACY_TIMER, 'LEGACY_BACKUP_UNIT_DRIFT')
    return {SERVICE: service, TIMER: timer, LEGACY_SCRIPT: legacy_script()}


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

    def snapshot(self) -> dict:
        for name in ('rehearsal.request.json', 'rehearsal.claim.json', 'rehearsal.start.json'):
            p = FENCE.parent / name
            need(not p.exists() and not p.is_symlink(), 'BACKUP_REHEARSAL_PENDING')
        current = self.transport.show(SERVICE, ('ActiveState', 'MainPID', 'ControlPID', 'Job'))
        need(current == {'ActiveState': 'inactive', 'MainPID': '0', 'ControlPID': '0',
                         'Job': ''}, 'BACKUP_SERVICE_NOT_IDLE')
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
        return super().snapshot()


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
        s = os.stat(scratch.name, dir_fd=fd, follow_symlinks=False)
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == s.st_gid == 0
             and stat.S_IMODE(s.st_mode) == 0o711 and s.st_dev == st.st_dev
             and scratch.resolve(strict=True) == scratch
             and not any(scratch.iterdir()), 'BACKUP_SCRATCH_SCOPE')
        sync_dir(data)
    finally:
        os.close(fd)
