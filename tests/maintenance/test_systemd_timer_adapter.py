import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from operations.maintenance.execution_guard import check
from operations.maintenance.release_transaction import Rail, ReleaseBlocked
from operations.maintenance.systemd_timer_adapter import (
    COMMON,
    SERVICE,
    Systemctl,
    SystemdTimerAdapter,
    TimerPolicy,
    commands,
)


class FakeManager(Systemctl):
    def __init__(self, unit_dir, runtime_dir, policy):
        self.unit_dir = unit_dir
        self.runtime_dir = runtime_dir
        self.policy = policy
        self.unit = policy.legacy_unit
        self.drop = ''
        self.service_drop = ''
        self.active = True
        self.calls = []
        self.fail_reload = False
        self.fail_start = False
        self.service_state = 'inactive'
        self.override_exec = None

    def run(self, *args):
        self.calls.append(args)
        if args == ('daemon-reload',):
            if self.fail_reload:
                self.fail_reload = False
                raise OSError('reload')
            self.unit = (self.unit_dir / self.policy.service).read_bytes()
            drop = self.unit_dir / (self.policy.timer + '.d') / '90-maintenance-fence.conf'
            service_drop = self.unit_dir / (self.policy.service + '.d')
            service_drop = service_drop / '90-maintenance-fence.conf'
            self.service_drop = str(service_drop) if service_drop.exists() else ''
            self.drop = str(drop) if drop.exists() else ''
        else:
            assert args in (('start', self.policy.timer), ('stop', self.policy.timer))
            if args[0] == 'start' and self.fail_start:
                self.fail_start = False
                raise OSError('start timer')
            self.active = args[0] == 'start'
        return ''

    def show(self, unit, properties):
        service = unit == self.policy.service
        assert service or unit == self.policy.timer
        assert properties == (SERVICE if service else COMMON)
        data = dict.fromkeys(properties, '')
        data.update(Id=unit, LoadState='loaded', FragmentPath=str(self.unit_dir / unit),
                    DropInPaths=self.service_drop if service else self.drop, NeedDaemonReload='no',
                    ActiveState=(self.service_state if service else
                                 ('active' if self.active else 'inactive')),
                    UnitFileState='disabled')
        if service:
            data.update(Type='oneshot', User=self.policy.actor, Group=self.policy.group,
                        MainPID='0', ControlPID='0', ProtectSystem='strict', NoNewPrivileges='yes')
            for key in ('ExecStart', 'ExecCondition'):
                data[key] = '\n'.join(
                    '{ path=' + x.split()[0] + ' ; argv[]=' + x + ' ; ignore_errors=no ; pid=0 }'
                    for x in commands(self.unit, key)
                )
            if self.override_exec is not None:
                data['ExecStart'] = self.override_exec
        return data


@pytest.fixture
def host(tmp_path):
    root = tmp_path / 'maintenance'
    root.mkdir()
    unit_dir = tmp_path / 'units'
    unit_dir.mkdir()
    runtime_dir = tmp_path / 'runtime'
    runtime_dir.mkdir()
    component = root / 'retention'
    fence = component / 'deployment.pending'
    service = 'cripta-example-maintenance.service'
    timer = 'cripta-example-maintenance.timer'
    common = ('\n[Service]\nType=oneshot\nUser=postgres\nGroup=postgres\n'
              'ProtectSystem=strict\nNoNewPrivileges=true\n')
    legacy = ('[Unit]\nDescription=old' + common + 'ExecStart=/usr/bin/true\n').encode()
    selected = (f'[Unit]\nDescription=new\nConditionPathExists=!{fence}' + common +
                f'ExecCondition=/usr/bin/python3 -I -B {component}/current/execution_guard.py '
                f'{fence}\n' +
                'ExecStart=/usr/bin/true\n').encode()
    timer_unit = ('[Timer]\nOnActiveSec=30s\nUnit=' + service + '\n').encode()
    policy = TimerPolicy(service, timer, 'postgres', 'postgres',
                         legacy, selected, timer_unit, fence)
    (unit_dir / service).write_bytes(legacy)
    (unit_dir / timer).write_bytes(timer_unit)
    manager = FakeManager(unit_dir, runtime_dir, policy)
    adapter = SystemdTimerAdapter(policy, unit_dir, runtime_dir, manager, drain_seconds=0)
    source = tmp_path / 'source'
    source.mkdir()
    (source / service).write_bytes(selected)
    guard = Path(__file__).resolve().parents[2] / 'operations/maintenance/execution_guard.py'
    # Tests live in tests/maintenance; resolve from the repository root.
    (source / 'execution_guard.py').write_bytes(guard.read_bytes())
    manifest = {'commit': 'a' * 40, 'files': {p.name: {
        'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'mode': 0o444,
        'uid': os.geteuid(), 'gid': os.getegid()} for p in source.iterdir()}}
    return Rail(root, 'retention', adapter), adapter, manager, source, manifest


def test_cutover_only_resumes_existing_timer(host):
    rail, adapter, manager, source, manifest = host
    result = rail.install(source, manifest)
    assert result['loaded'] is None and result['evidence']['loaded_status'] == 'NOT_EXERCISED'
    assert adapter.service_file.read_bytes() == adapter.policy.selected_unit
    assert adapter.timer_file.read_bytes() == adapter.policy.timer_unit
    assert manager.active and not rail.fence.exists() and not adapter.drop_file.exists()
    assert ('start', adapter.policy.timer) in manager.calls
    assert all(args == ('daemon-reload',) or args[1] == adapter.policy.timer
               for args in manager.calls)


def test_inactive_timer_not_started(host):
    rail, adapter, manager, source, manifest = host
    manager.active = False
    rail.install(source, manifest)
    assert not manager.active and ('start', adapter.policy.timer) not in manager.calls


@pytest.mark.parametrize('fault', ['fail_reload', 'fail_start'])
def test_cutover_restores_legacy_on_actuator_error(host, fault):
    rail, adapter, manager, source, manifest = host
    setattr(manager, fault, True)
    with pytest.raises(OSError):
        rail.install(source, manifest)
    assert adapter.service_file.read_bytes() == adapter.policy.legacy_unit
    assert manager.active and rail._selected() is None and not rail.fence.exists()


def test_running_job_is_not_stopped(host):
    rail, adapter, manager, source, manifest = host
    manager.service_state = 'activating'
    with pytest.raises(ReleaseBlocked, match='ROLLBACK_FAILED'):
        rail.install(source, manifest)
    assert adapter.service_file.read_bytes() == adapter.policy.legacy_unit
    assert rail._selected() is None and rail.fence.exists()
    assert all(args == ('daemon-reload',) or args[1] == adapter.policy.timer
               for args in manager.calls)
    manager.service_state = 'inactive'
    assert rail.recover()['installed'] is None
    assert manager.active and not rail.fence.exists()


def test_unknown_loaded_command_blocks_before_mutation(host):
    rail, adapter, manager, source, manifest = host
    manager.override_exec = ('{ path=/usr/bin/false ; argv[]=/usr/bin/false ; '
                             'ignore_errors=no ; pid=0 }')
    with pytest.raises(ReleaseBlocked, match='SYSTEMD_EXEC_COMMAND_MISMATCH'):
        rail.install(source, manifest)
    assert not manager.calls and adapter.service_file.read_bytes() == adapter.policy.legacy_unit


def test_execution_guard_fails_closed(tmp_path):
    fence = tmp_path / 'deployment.pending'
    if os.geteuid() != 0:
        assert check(fence) == 255
        return
    assert check(fence) == 0
    fence.write_text('pending')
    assert check(fence) == 1
    fence.unlink()
    fence.symlink_to(tmp_path / 'missing')
    assert check(fence) == 255
    fence.unlink()
    tmp_path.chmod(0o775)
    assert check(fence) == 255


def test_systemctl_omits_unset_list_properties_but_not_required_fields(monkeypatch):
    transport = Systemctl()
    monkeypatch.setattr(transport, 'run', lambda *args: 'Id=example.service\nExecStart=command\n')
    assert transport.show('example.service', ('Id', 'ExecStart', 'ExecCondition')) == {
        'Id': 'example.service', 'ExecStart': 'command', 'ExecCondition': ''}
    with pytest.raises(ReleaseBlocked, match='SYSTEMD_READBACK_INCOMPLETE'):
        transport.show('example.service', ('Id', 'ExecStart', 'MainPID'))


def test_legacy_service_fence_survives_reboot_and_rollback_until_commit(host, monkeypatch):
    rail, adapter, manager, source, manifest = host
    restore = adapter.restore
    def guarded_restore(snapshot):
        restore(snapshot)
        assert rail.fence.is_file()
        assert rail._state()['phase'] == 'PENDING'
        assert adapter.service_drop_file.read_bytes() == adapter.drop_bytes
        assert adapter.service_drop_file.is_relative_to(adapter.unit_dir)
        assert not list(adapter.runtime_dir.iterdir())
        # A newly loaded manager after reboot sees the durable guard too.
        rebooted = FakeManager(adapter.unit_dir, adapter.runtime_dir, adapter.policy)
        rebooted.run('daemon-reload')
        assert rebooted.service_drop == str(adapter.service_drop_file)
        assert manager.service_drop == rebooted.service_drop
    monkeypatch.setattr(adapter, 'restore', guarded_restore)
    manager.fail_start = True
    with pytest.raises(OSError, match='start timer'):
        rail.install(source, manifest)
    assert rail._state()['last_outcome'] == 'ROLLED_BACK'
    assert not rail.fence.exists()
    assert adapter.service_file.read_bytes() == adapter.policy.legacy_unit
    # Permanent guard is inert once the transaction fence has been removed.
    assert adapter.snapshot()['selected'] is False


def test_first_migration_rollback_restores_legacy_without_starting_stopped_timer(host, tmp_path):
    rail, adapter, manager, source, manifest = host
    archive = tmp_path / 'legacy-archive'
    archive.mkdir()
    (archive / 'legacy.service').write_bytes(adapter.policy.legacy_unit)
    legacy_manifest = {'commit': 'c' * 40, 'files': {'legacy.service': {
        'sha256': hashlib.sha256(adapter.policy.legacy_unit).hexdigest(),
        'mode': 0o444, 'uid': os.geteuid(), 'gid': os.getegid()}}}
    rail.install(source, manifest, initial_archive=(archive, legacy_manifest))
    manager.active = False
    manager.calls.clear()
    result = rail.rollback()
    assert result['last_outcome'] == 'INITIAL_BASELINE_RESTORED'
    assert adapter.service_file.read_bytes() == adapter.policy.legacy_unit
    assert not manager.active and ('start', adapter.policy.timer) not in manager.calls
    assert not rail.current.exists() and not rail.fence.exists()

@pytest.mark.parametrize('failed_baseline', [False, True])
def test_existing_backup_static_timer_cutover_and_rollback(tmp_path, monkeypatch, failed_baseline):
    from operations.maintenance.disk_housekeeping import system_backup_binding as H

    root = tmp_path/'maintenance'
    units = tmp_path/'units'
    runtime = tmp_path/'runtime'
    stage = tmp_path/'stage'
    archive = tmp_path/'legacy'
    for path in (root, units, runtime, stage, archive):
        path.mkdir()
    component = root/H.COMPONENT
    monkeypatch.setattr(H, 'FENCE', component/'deployment.pending')
    monkeypatch.setattr(H, 'CURRENT', component/'current')
    legacy_script = (Path(H.__file__).parent/H.LEGACY_SCRIPT).read_bytes()
    for path, files in (
        (units, {H.SERVICE: H.LEGACY_SERVICE, H.TIMER: H.LEGACY_TIMER}),
        (archive, {H.SERVICE: H.LEGACY_SERVICE, H.TIMER: H.LEGACY_TIMER,
                   H.LEGACY_SCRIPT: legacy_script}),
        (stage, {H.SERVICE: H.selected_unit(), H.TIMER: H.LEGACY_TIMER,
                 H.LEGACY_SCRIPT: legacy_script, 'execution_guard.py': b'fixture guard'}),
    ):
        for name, data in files.items():
            (path/name).write_bytes(data)

    class BackupManager(FakeManager):
        def run(self, *args):
            if args == ('reset-failed', H.SERVICE):
                assert self.service_state == 'failed' and not self.active
                assert H.FENCE.is_file()
                self.calls.append(args)
                self.service_state = 'inactive'
                return ''
            return super().run(*args)

        def show(self, unit, props):
            if unit == H.SERVICE and 'Job' in props:
                values = {'ActiveState': self.service_state, 'MainPID': '0',
                          'ControlPID': '0', 'Job': '',
                          'Result': 'exit-code' if self.service_state == 'failed' else 'success',
                          'ExecMainCode': '1', 'ExecMainStatus': '1',
                          'ExecMainExitTimestamp': 'Fri 2026-12-11 03:26:23 UTC'}
                return {key: values[key] for key in props}
            if unit == H.TIMER and props == ('ActiveState', 'Job'):
                return {'ActiveState': 'active' if self.active else 'inactive', 'Job': ''}
            if props == ('ActiveState', 'Job', 'NextElapseUSecRealtime'):
                due = (datetime.now(UTC)+timedelta(hours=1)).strftime('%a %Y-%m-%d %H:%M:%S UTC')
                return {'ActiveState': 'active' if self.active else 'inactive',
                        'Job': '', 'NextElapseUSecRealtime': due}
            data = super().show(unit, props)
            if unit == H.SERVICE:
                data.update(UnitFileState='static', ProtectSystem='no', NoNewPrivileges='no')
            else:
                data['UnitFileState'] = 'enabled'
            return data

    policy = H.policy(stage)
    manager = BackupManager(units, runtime, policy)
    if failed_baseline:
        manager.service_state = 'failed'
    adapter = H.BackupTimerAdapter(stage, units, runtime, manager)
    rail = Rail(root, H.COMPONENT, adapter)

    def manifest(path, commit):
        return {'commit': commit, 'files': {p.name: {
            'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'mode': 0o444,
            'uid': os.geteuid(), 'gid': os.getegid()} for p in path.iterdir()}}

    state = rail.install(stage, manifest(stage, 'a'*40),
                         initial_archive=(archive, manifest(archive, 'b'*40)))
    assert state['installed'] == 'a'*40 and state['loaded'] is None
    assert manager.calls.count(('reset-failed', H.SERVICE)) == int(failed_baseline)
    if failed_baseline:
        assert state['service']['prior_failure']['Result'] == 'exit-code'
        assert state['service']['prior_failure']['ExecMainStatus'] == '1'
    assert (units/H.SERVICE).read_bytes() == H.selected_unit()
    assert (units/H.TIMER).read_bytes() == H.LEGACY_TIMER and manager.active
    assert not rail.fence.exists()
    assert all(call in (('daemon-reload',), ('reset-failed', H.SERVICE))
               or call[1] == H.TIMER for call in manager.calls)
    assert manager.calls.count(('reset-failed', H.SERVICE)) == int(failed_baseline)
    state = rail.rollback()
    assert state['last_outcome'] == 'INITIAL_BASELINE_RESTORED'
    assert (units/H.SERVICE).read_bytes() == H.LEGACY_SERVICE
    assert (units/H.TIMER).read_bytes() == H.LEGACY_TIMER and manager.active
    assert not rail.fence.exists() and not rail.current.exists()
    assert all(call in (('daemon-reload',), ('reset-failed', H.SERVICE))
               or call[1] == H.TIMER for call in manager.calls)
    assert manager.calls.count(('reset-failed', H.SERVICE)) == int(failed_baseline)
