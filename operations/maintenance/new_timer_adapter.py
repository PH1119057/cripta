"""Initial installation of a new fixed oneshot/timer pair using the shared Rail.

Only disabled, inactive units may be switched. Activation/deactivation is an
explicit, separately attested host operation. No jobs are started by Rail.
Unknown units, drop-ins, symlinks, changed bytes or active jobs fail closed.
"""
from __future__ import annotations

import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .release_transaction import need, sync_dir
from .systemd_timer_adapter import (
    COMMON, SERVICE, Systemctl, atomic_unit, commands, exact_file, loaded_commands,
)


@dataclass(frozen=True)
class NewTimerPolicy:
    service: str
    timer: str | None
    actor: str
    group: str
    service_bytes: bytes
    timer_bytes: bytes | None
    fence: Path


class NewTimerAdapter:
    """Fixed component binding; cannot be constructed from untrusted input."""

    def __init__(self, policy: NewTimerPolicy, unit_dir: Path, transport: Systemctl):
        need(re.fullmatch(r'cripta-[a-z0-9-]+\.service', policy.service) is not None
             and (policy.timer is None and policy.timer_bytes is None or
                  policy.timer == policy.service.removesuffix('.service') + '.timer'
                  and policy.timer_bytes is not None),
             'INVALID_UNIT_POLICY')
        need(policy.fence.is_absolute() and policy.fence.name == 'deployment.pending',
             'INVALID_FENCE_PATH')
        guard = (f'/usr/bin/python3 -I -B {policy.fence.parent}/current/'
                 f'execution_guard.py {policy.fence}')
        need(commands(policy.service_bytes, 'ExecCondition') == (guard,)
             and all(f'ConditionPathExists=!{policy.fence}'.encode() in data.splitlines()
                     for data in (policy.service_bytes, policy.timer_bytes) if data is not None),
             'MISSING_EXECUTION_GUARD')
        self.policy = policy
        self.unit_dir = unit_dir
        self.transport = transport
        self.files = {unit_dir / policy.service: policy.service_bytes}
        if policy.timer is not None:
            assert policy.timer_bytes is not None
            self.files[unit_dir / policy.timer] = policy.timer_bytes

    def _files(self) -> set[str]:
        st = self.unit_dir.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
             and not st.st_mode & 0o022, 'UNSAFE_UNIT_DIRECTORY')
        present = set()
        for path, expected in self.files.items():
            drop = path.with_name(path.name + '.d')
            need(not drop.exists() and not drop.is_symlink(), 'UNEXPECTED_DROPIN')
            temp = path.with_name(path.name + '.maintenance-new')
            # A partial atomic write after interruption must never be mistaken
            # for a selected unit. Only our exact regular temp is recoverable.
            if temp.exists() or temp.is_symlink():
                need(self.policy.fence.is_file(), 'UNEXPECTED_UNIT_TEMP')
                st = temp.lstat()
                need(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
                     and st.st_nlink == 1 and not st.st_mode & 0o022,
                     'UNSAFE_UNIT_TEMP')
            if path.exists() or path.is_symlink():
                exact_file(path, expected)
                present.add(path.name)
        return present

    def _status(self, name: str, *, present: bool, strict: bool,
                allow_active_timer: bool = False,
                allow_running_service: bool = False) -> dict[str, str]:
        is_service = name == self.policy.service
        # Missing units need only the common properties. No PID is inferred
        # from an absent fragment; systemd's actual state and Job are checked.
        props = COMMON + ('Job', 'MainPID', 'ControlPID') if is_service else COMMON + ('Job',)
        values = self.transport.show(name, props)
        expected_path = str(self.unit_dir / name)
        need(values['Id'] == name and not values['DropInPaths']
             and (not values['Job'] or (is_service and allow_running_service)),
             'UNIT_IDENTITY_OR_JOB_MISMATCH')
        need(values['ActiveState'] == 'inactive' or
             (allow_active_timer and not is_service and values['ActiveState'] == 'active') or
             (allow_running_service and is_service and
              values['ActiveState'] in ('activating', 'active', 'deactivating', 'failed')),
             'UNIT_NOT_INACTIVE')
        if is_service and not allow_running_service:
            need(values['MainPID'] == values['ControlPID'] == '0', 'SERVICE_NOT_DRAINED')
        if values['LoadState'] == 'not-found':
            need(not values['FragmentPath'] and not values['UnitFileState']
                 and (not present or not strict), 'UNIT_ABSENCE_MISMATCH')
        else:
            allowed = ('static', 'disabled') if is_service else (
                ('disabled', 'enabled') if allow_active_timer else ('disabled',))
            need(values['LoadState'] == 'loaded' and values['FragmentPath'] == expected_path
                 and values['UnitFileState'] in allowed and (present or not strict),
                 'UNIT_SCOPE_OR_ENABLE_STATE_MISMATCH')
            if strict:
                need(values['NeedDaemonReload'] == 'no', 'UNIT_RELOAD_REQUIRED')
        return values

    def _attest(self, *, absent: bool = False, allow_active_timer: bool = False,
                allow_running_service: bool = False) -> None:
        present = self._files()
        names = {p.name for p in self.files}
        need(present == (set() if absent else names),
             'UNIT_FILE_SET_MISMATCH')
        for name in (p.name for p in self.files):
            self._status(name, present=name in present, strict=True,
                         allow_active_timer=allow_active_timer,
                         allow_running_service=allow_running_service)
        if not absent:
            p = self.policy
            values = self.transport.show(p.service, SERVICE)
            need(values['Type'] == 'oneshot' and values['User'] == p.actor
                 and values['Group'] == p.group and values['ProtectSystem'] == 'strict'
                 and values['NoNewPrivileges'] == 'yes'
                 and all(not values[key] for key in ('ExecStartPre', 'ExecStartPost',
                     'ExecStop', 'ExecStopPost', 'Environment', 'EnvironmentFiles')),
                 'SERVICE_ACTOR_OR_EXEC_CONTRACT_MISMATCH')
            for key in ('ExecStart', 'ExecCondition'):
                need(loaded_commands(values[key]) == commands(p.service_bytes, key),
                     'SYSTEMD_EXEC_COMMAND_MISMATCH')

    def snapshot(self) -> dict[str, Any]:
        present = self._files()
        absent = not present
        self._attest(absent=absent)
        return {'initial_absence': absent, 'timer_active': False, 'timer_enabled': False}

    def quiesce(self, snapshot: dict[str, Any]) -> None:
        need(self.policy.fence.is_file(), 'DURABLE_FENCE_REQUIRED')
        # Handles interrupted first install/removal, where only one exact unit
        # may be on disk and the manager has not yet reloaded.
        present = self._files()
        for name in (p.name for p in self.files):
            self._status(name, present=name in present, strict=False)
        self.transport.run('daemon-reload')
        for name in (p.name for p in self.files):
            self._status(name, present=name in present, strict=True)

    def _publish(self) -> None:
        need(self.policy.fence.is_file(), 'DURABLE_FENCE_REQUIRED')
        self._files()
        for path, data in self.files.items():
            atomic_unit(path, data)
        self.transport.run('daemon-reload')
        self._attest()

    def select(self, release: Path, snapshot: dict[str, Any]) -> None:
        need(release.parent.parent == self.policy.fence.parent, 'RELEASE_COMPONENT_MISMATCH')
        for path, data in self.files.items():
            exact_file(release / path.name, data)
        self._publish()

    def verify(self, release: Path, snapshot: dict[str, Any]) -> dict[str, Any]:
        for path, data in self.files.items():
            exact_file(release / path.name, data)
        self._attest()
        return {'installed': release.name, 'loaded': None, 'loaded_status': 'NOT_EXERCISED',
                'fence_enforced': True}

    def restore(self, snapshot: dict[str, Any]) -> None:
        need(self.policy.fence.is_file(), 'DURABLE_FENCE_REQUIRED')
        if snapshot['initial_absence']:
            present = self._files()
            for path in self.files:
                if path.name in present:
                    path.unlink()
                temp = path.with_name(path.name + '.maintenance-new')
                if temp.exists():
                    temp.unlink()
            sync_dir(self.unit_dir)
            self.transport.run('daemon-reload')
            self._attest(absent=True)
        else:
            self._publish()

    def verify_restored(self, snapshot: dict[str, Any]) -> None:
        self._attest(absent=snapshot['initial_absence'])

    def initial_rollback_snapshot(self, initial: dict[str, Any],
                                  current: dict[str, Any]) -> dict[str, Any]:
        need(initial.get('initial_absence') is True and current.get('initial_absence') is False,
             'INITIAL_ABSENCE_PROOF_REQUIRED')
        return initial

    def activate(self) -> None:
        """Explicit job authorization, never called by the install transaction."""
        need(self.policy.timer is not None, 'MANUAL_SERVICE_NO_TIMER')
        assert self.policy.timer is not None
        need(not self.policy.fence.exists() and not self.policy.fence.is_symlink(),
             'RECOVERY_REQUIRED')
        self._attest(allow_active_timer=True, allow_running_service=True)
        self.transport.run('enable', self.policy.timer)
        self.transport.run('start', self.policy.timer)
        self._attest(allow_active_timer=True, allow_running_service=True)
        timer = self._status(self.policy.timer, present=True, strict=True,
                             allow_active_timer=True)
        need(timer['UnitFileState'] == 'enabled' and timer['ActiveState'] == 'active',
             'TIMER_ACTIVATION_NOT_VERIFIED')

    def deactivate(self, *, drain_seconds: float = 90) -> None:
        """Prevent new samples and wait naturally for the current read-only job."""
        need(self.policy.timer is not None, 'MANUAL_SERVICE_NO_TIMER')
        assert self.policy.timer is not None
        need(not self.policy.fence.exists() and not self.policy.fence.is_symlink(),
             'RECOVERY_REQUIRED')
        self._attest(allow_active_timer=True, allow_running_service=True)
        self.transport.run('stop', self.policy.timer)
        self.transport.run('disable', self.policy.timer)
        deadline = time.monotonic() + drain_seconds
        while True:
            state = self._status(self.policy.service, present=True, strict=True,
                                 allow_running_service=True)
            if (state['ActiveState'] == 'inactive' and not state['Job']
                    and state['MainPID'] == state['ControlPID'] == '0'):
                break
            need(time.monotonic() < deadline, 'NATURAL_DRAIN_TIMEOUT')
            time.sleep(0.2)
        self._attest()
