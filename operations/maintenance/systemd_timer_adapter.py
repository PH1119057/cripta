"""Fixed-policy oneshot/timer adapter for the maintenance transaction rail.

Construct only from a trusted component binding, never from caller-controlled
unit names, bytes or paths. No entrypoint or production authorization here.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .release_transaction import need, sync_dir


@dataclass(frozen=True)
class TimerPolicy:
    service: str
    timer: str
    actor: str
    group: str
    legacy_unit: bytes
    selected_unit: bytes
    timer_unit: bytes
    fence: Path


class Systemctl:
    """Only the adapter calls this transport; no shell or caller argv."""

    def run(self, *args: str) -> str:
        result = subprocess.run(
            ['/usr/bin/systemctl', *args], check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C', 'LC_ALL': 'C'},
        )
        return result.stdout

    def show(self, unit: str, properties: tuple[str, ...]) -> dict[str, str]:
        output = self.run('show', '--no-pager', '--all',
                          '--property=' + ','.join(properties), unit)
        values: dict[str, str] = {}
        for line in output.splitlines():
            key, sep, value = line.partition('=')
            need(bool(sep) and key in properties, 'SYSTEMD_READBACK_UNEXPECTED')
            if key in values:
                need(key in ('ExecStart', 'ExecCondition'), 'SYSTEMD_READBACK_DUPLICATE')
                values[key] += '\n' + value
            else:
                values[key] = value
        # systemctl omits unset list-valued properties even with --all. A
        # required nonempty command still fails the exact comparison below.
        optional_empty = {'ExecCondition', 'ExecStartPre', 'ExecStartPost',
                          'ExecStop', 'ExecStopPost', 'EnvironmentFiles'}
        for key in optional_empty.intersection(properties):
            values.setdefault(key, '')
        need(set(values) == set(properties), 'SYSTEMD_READBACK_INCOMPLETE')
        return values


COMMON = ('Id', 'LoadState', 'FragmentPath', 'DropInPaths', 'NeedDaemonReload',
          'ActiveState', 'UnitFileState')
SERVICE = COMMON + ('Type', 'User', 'Group', 'MainPID', 'ControlPID', 'ExecStart',
                    'ExecCondition', 'ExecStartPre', 'ExecStartPost', 'ExecStop',
                    'ExecStopPost', 'Environment', 'EnvironmentFiles', 'ProtectSystem',
                    'NoNewPrivileges')


def exact_file(path: Path, expected: bytes) -> None:
    st = path.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()
         and not st.st_mode & 0o022 and path.read_bytes() == expected,
         'SYSTEMD_UNIT_BYTES_OR_METADATA_MISMATCH')


def atomic_unit(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + '.maintenance-new')
    if tmp.exists() or tmp.is_symlink():
        st = tmp.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
             and st.st_nlink == 1 and not st.st_mode & 0o022, 'UNSAFE_UNIT_TEMP')
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, 'wb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)
    sync_dir(path.parent)


def commands(unit_bytes: bytes, key: str) -> tuple[str, ...]:
    prefix = key + '='
    return tuple(line.removeprefix(prefix) for line in unit_bytes.decode().splitlines()
                 if line.startswith(prefix))


def loaded_commands(value: str) -> tuple[str, ...]:
    if not value:
        return ()
    records = re.findall(r'\{ path=([^;]+?) ; argv\[\]=([^;]+?) ; ignore_errors=no ;', value)
    need(bool(records) and len(records) == value.count('{ path='), 'SYSTEMD_EXEC_READBACK_INVALID')
    need(all(argv.split()[0] == path for path, argv in records), 'SYSTEMD_EXECUTABLE_MISMATCH')
    return tuple(argv for _, argv in records)


class SystemdTimerAdapter:
    def __init__(self, policy: TimerPolicy, unit_dir: Path, runtime_dir: Path,
                 transport: Systemctl, *, drain_seconds: float = 240):
        need(re.fullmatch(r'cripta-[a-z0-9-]+\.service', policy.service) is not None
             and policy.timer == policy.service.removesuffix('.service') + '.timer', 'INVALID_UNIT_POLICY')
        need(policy.fence.is_absolute() and policy.fence.name == 'deployment.pending', 'INVALID_FENCE_PATH')
        guard = f'/usr/bin/python3 -I -B {policy.fence.parent}/current/execution_guard.py {policy.fence}'
        need(commands(policy.selected_unit, 'ExecCondition') == (guard,), 'MISSING_EXECUTION_GUARD')
        need(f'ConditionPathExists=!{policy.fence}'.encode() in policy.selected_unit.splitlines(),
             'MISSING_MANAGER_FENCE')
        self.policy = policy
        self.unit_dir = unit_dir
        self.runtime_dir = runtime_dir
        self.transport = transport
        self.drain_seconds = drain_seconds
        self.service_file = unit_dir / policy.service
        self.timer_file = unit_dir / policy.timer
        # Both fences must survive host reboot. The service drop-in is a
        # permanent, inert rail guard when deployment.pending is absent.
        self.drop_dir = unit_dir / (policy.timer + '.d')
        self.service_drop_dir = unit_dir / (policy.service + '.d')
        self.service_drop_file = self.service_drop_dir / '90-maintenance-fence.conf'
        self.drop_file = self.drop_dir / '90-maintenance-fence.conf'
        self.drop_bytes = f'[Unit]\nConditionPathExists=!{policy.fence}\n'.encode()

    def _service_file_states(self) -> tuple[str, ...]:
        return ('enabled', 'disabled')

    def _service_security(self, service: dict[str, str]) -> bool:
        return service['ProtectSystem'] == 'strict' and service['NoNewPrivileges'] == 'yes'

    def _show(self, *, fenced_timer: bool = False) -> tuple[dict[str, str], dict[str, str]]:
        p = self.policy
        service = self.transport.show(p.service, SERVICE)
        timer = self.transport.show(p.timer, COMMON)
        service_drop = ''
        if self.service_drop_file.exists() or self.service_drop_file.is_symlink():
            exact_file(self.service_drop_file, self.drop_bytes)
            service_drop = str(self.service_drop_file)
        need(not fenced_timer or bool(service_drop), 'DURABLE_SERVICE_FENCE_REQUIRED')
        for values, unit, path, drop in ((service, p.service, self.service_file, service_drop),
                                         (timer, p.timer, self.timer_file,
                                          str(self.drop_file) if fenced_timer else '')):
            need(values['Id'] == unit and values['LoadState'] == 'loaded'
                 and values['FragmentPath'] == str(path) and values['DropInPaths'] == drop
                 and values['NeedDaemonReload'] == 'no'
                 and values['UnitFileState'] in (self._service_file_states()
                     if values is service else ('enabled', 'disabled')),
                 'SYSTEMD_UNIT_SCOPE_MISMATCH')
        need(service['Type'] == 'oneshot' and service['User'] == p.actor and service['Group'] == p.group
             and self._service_security(service)
             and all(not service[key] for key in ('ExecStartPre', 'ExecStartPost', 'ExecStop',
                                                   'ExecStopPost', 'Environment', 'EnvironmentFiles')),
             'SYSTEMD_ACTOR_OR_EXEC_CONTRACT_MISMATCH')
        return service, timer

    def _attest(self, selected: bool, *, fenced_timer: bool = False) -> tuple[dict[str, str], dict[str, str]]:
        p = self.policy
        unit = p.selected_unit if selected else p.legacy_unit
        exact_file(self.service_file, unit)
        exact_file(self.timer_file, p.timer_unit)
        service, timer = self._show(fenced_timer=fenced_timer)
        for key in ('ExecStart', 'ExecCondition'):
            need(loaded_commands(service[key]) == commands(unit, key), 'SYSTEMD_EXEC_COMMAND_MISMATCH')
        return service, timer

    def snapshot(self) -> dict[str, Any]:
        selected = self.service_file.read_bytes() == self.policy.selected_unit
        service, timer = self._attest(selected)
        need(timer['ActiveState'] in ('active', 'inactive') and service['ActiveState'] != 'failed',
             'SYSTEMD_BASELINE_NOT_STABLE')
        return {'selected': selected, 'timer_active': timer['ActiveState'] == 'active',
                'timer_state': timer['UnitFileState'], 'service_state': service['UnitFileState']}

    def _temp_fence(self) -> None:
        need(self.policy.fence.is_file(), 'DURABLE_FENCE_REQUIRED')
        for root in (self.unit_dir, self.runtime_dir):
            st = root.lstat()
            need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
                 and not st.st_mode & 0o022, 'UNSAFE_UNIT_DIRECTORY')
        for directory, path in ((self.service_drop_dir, self.service_drop_file),
                                (self.drop_dir, self.drop_file)):
            directory.mkdir(mode=0o755, exist_ok=True)
            st = directory.lstat()
            need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
                 and not st.st_mode & 0o022, 'UNSAFE_DROPIN_DIRECTORY')
            need(set(x.name for x in directory.iterdir()) <= {path.name}, 'UNEXPECTED_DROPIN')
            if path.exists() or path.is_symlink():
                exact_file(path, self.drop_bytes)
            else:
                atomic_unit(path, self.drop_bytes)
            sync_dir(self.unit_dir)
        self.transport.run('daemon-reload')
        self._show(fenced_timer=True)

    def quiesce(self, snapshot: dict[str, Any]) -> None:
        self._temp_fence()
        self.transport.run('stop', self.policy.timer)
        deadline = time.monotonic() + self.drain_seconds
        while True:
            service, timer = self._show(fenced_timer=True)
            need(timer['ActiveState'] == 'inactive', 'TIMER_DID_NOT_QUIESCE')
            if (service['ActiveState'] in ('inactive', 'failed') and service['MainPID'] == '0'
                    and service['ControlPID'] == '0'):
                return
            need(time.monotonic() < deadline, 'NATURAL_DRAIN_TIMEOUT')
            time.sleep(0.2)

    def _resume(self, snapshot: dict[str, Any], *, selected: bool) -> None:
        self._attest(selected, fenced_timer=True)
        exact_file(self.drop_file, self.drop_bytes)
        self.drop_file.unlink()
        sync_dir(self.drop_dir)
        sync_dir(self.unit_dir)
        self.transport.run('daemon-reload')
        # Only a pre-existing active timer is resumed, never the oneshot job.
        self.transport.run('start' if snapshot['timer_active'] else 'stop', self.policy.timer)

    def select(self, release: Path, snapshot: dict[str, Any]) -> None:
        need(self.policy.fence.is_file(), 'DURABLE_FENCE_REQUIRED')
        need(release.parent.parent == self.policy.fence.parent, 'RELEASE_COMPONENT_MISMATCH')
        exact_file(release / self.policy.service, self.policy.selected_unit)
        service, timer = self._show(fenced_timer=True)
        need(service['ActiveState'] == 'inactive' and service['MainPID'] == '0'
             and service['ControlPID'] == '0' and timer['ActiveState'] == 'inactive',
             'SERVICE_NOT_NATURALLY_DRAINED')
        atomic_unit(self.service_file, self.policy.selected_unit)
        self.transport.run('daemon-reload')
        self._resume(snapshot, selected=True)

    def _verify_state(self, snapshot: dict[str, Any], *, selected: bool) -> dict[str, str]:
        service, timer = self._attest(selected)
        if self.policy.fence.exists():
            exact_file(self.service_drop_file, self.drop_bytes)
        need(timer['UnitFileState'] == snapshot['timer_state'] and service['UnitFileState'] == snapshot['service_state']
             and timer['ActiveState'] == ('active' if snapshot['timer_active'] else 'inactive'), 'TIMER_STATE_MISMATCH')
        return service

    def verify(self, release: Path, snapshot: dict[str, Any]) -> dict[str, Any]:
        exact_file(release / self.policy.service, self.policy.selected_unit)
        service = self._verify_state(snapshot, selected=True)
        need(service['ActiveState'] == 'inactive' and service['MainPID'] == '0'
             and service['ControlPID'] == '0', 'ACTIVE_JOB_IDENTITY_NOT_ATTESTED')
        return {'installed': release.name, 'loaded': None, 'loaded_status': 'NOT_EXERCISED',
                'fence_enforced': True}

    def restore(self, snapshot: dict[str, Any]) -> None:
        selected = snapshot['selected']
        unit = self.policy.selected_unit if selected else self.policy.legacy_unit
        atomic_unit(self.service_file, unit)
        self.transport.run('daemon-reload')
        self._resume(snapshot, selected=selected)

    def verify_restored(self, snapshot: dict[str, Any]) -> None:
        service = self._verify_state(snapshot, selected=snapshot['selected'])
        if self.policy.fence.exists():
            need(service['ActiveState'] == 'inactive' and service['MainPID'] == '0'
                 and service['ControlPID'] == '0', 'RESTORED_JOB_NOT_DRAINED')

    def initial_rollback_snapshot(self, initial: dict[str, Any],
                                  current: dict[str, Any]) -> dict[str, Any]:
        need(initial['selected'] is False and current['selected'] is True,
             'INITIAL_UNIT_SNAPSHOT_MISMATCH')
        # Preserve the owner's current timer state, not stale activation state
        # captured at the initial cutover.
        return {**current, 'selected': False}
