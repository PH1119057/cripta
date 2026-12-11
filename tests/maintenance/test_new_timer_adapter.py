import hashlib
import os

import pytest

from operations.maintenance.new_timer_adapter import NewTimerAdapter, NewTimerPolicy
from operations.maintenance.release_transaction import Rail, ReleaseBlocked
from operations.maintenance.systemd_timer_adapter import commands


class Manager:
    def __init__(self, directory, policy):
        self.directory, self.policy = directory, policy
        self.loaded = {}
        self.calls = []
        self.active = False
        self.enabled = False
        self.fail = False

    def run(self, *args):
        self.calls.append(args)
        if args != ('daemon-reload',):
            assert args[1] == self.policy.timer
            if args[0] in ('start', 'stop'):
                self.active = args[0] == 'start'
            elif args[0] in ('enable', 'disable'):
                self.enabled = args[0] == 'enable'
            else:
                pytest.fail('unexpected command')
            return ''
        if self.fail:
            self.fail = False
            raise OSError('reload')
        self.loaded = {p.name: p.read_bytes() for p in self.directory.iterdir()
                       if p.name in (self.policy.service, self.policy.timer)}
        return ''

    def show(self, name, props):
        service = name == self.policy.service
        data = dict.fromkeys(props, '')
        unit = self.loaded.get(name)
        exists = unit is not None
        data.update(Id=name, LoadState='loaded' if exists else 'not-found',
                    FragmentPath=str(self.directory / name) if exists else '',
                    NeedDaemonReload='no',
                    ActiveState='active' if not service and self.active else 'inactive',
                    UnitFileState=('static' if service else
                                   'enabled' if self.enabled else 'disabled')
                    if exists else '')
        if service:
            data.update(MainPID='0', ControlPID='0', Type='oneshot', User=self.policy.actor,
                        Group=self.policy.group, ProtectSystem='strict', NoNewPrivileges='yes')
            for key in ('ExecStart', 'ExecCondition'):
                data[key] = '\n'.join('{ path=' + x.split()[0] + ' ; argv[]=' + x +
                                      ' ; ignore_errors=no ; pid=0 }'
                                      for x in commands(unit or b'', key))
        return {k: data[k] for k in props}


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / 'root'
    root.mkdir()
    units = tmp_path / 'units'
    units.mkdir()
    component = root / 'disk'
    fence = component / 'deployment.pending'
    service = 'cripta-disk.service'
    timer = 'cripta-disk.timer'
    service_bytes = (f'[Unit]\nConditionPathExists=!{fence}\n[Service]\n'
                     'Type=oneshot\nUser=cripta\nGroup=cripta\n'
                     'ProtectSystem=strict\nNoNewPrivileges=true\n'
                     f'ExecCondition=/usr/bin/python3 -I -B {component}/current/'
                     f'execution_guard.py {fence}\n'
                     'ExecStart=/usr/bin/true\n').encode()
    timer_bytes = (f'[Unit]\nConditionPathExists=!{fence}\n[Timer]\n'
                   f'OnActiveSec=60s\nUnit={service}\n').encode()
    policy = NewTimerPolicy(service, timer, 'cripta', 'cripta', service_bytes, timer_bytes, fence)
    manager = Manager(units, policy)
    adapter = NewTimerAdapter(policy, units, manager)
    rail = Rail(root, 'disk', adapter)
    source = tmp_path / 'source'
    source.mkdir()
    for name, data in ((service, service_bytes), (timer, timer_bytes)):
        (source / name).write_bytes(data)
    manifest = {'commit': 'a' * 40, 'files': {f.name: {
        'sha256': hashlib.sha256(f.read_bytes()).hexdigest(), 'mode': 0o444,
        'uid': os.geteuid(), 'gid': os.getegid()} for f in source.iterdir()}}
    return rail, adapter, manager, source, manifest


def test_install_then_rollback_to_absence(setup):
    rail, adapter, manager, source, manifest = setup
    result = rail.install(source, manifest)
    assert result['installed'] == manifest['commit']
    assert result['service']['initial_absence'] is True
    assert result['loaded'] is None and not rail.fence.exists()
    assert not manager.active and not manager.enabled
    result = rail.rollback()
    assert result['installed'] is None and not rail.current.exists()
    assert not list(adapter.unit_dir.iterdir()) and not rail.fence.exists()
    assert rail.rollback()['installed'] == manifest['commit']


def test_partial_publish_crash_recovery(setup, monkeypatch):
    rail, adapter, manager, source, manifest = setup
    from operations.maintenance import new_timer_adapter as module
    original = module.atomic_unit
    def crash(path, data):
        original(path, data)
        raise SystemExit(99)
    monkeypatch.setattr(module, 'atomic_unit', crash)
    with pytest.raises(SystemExit):
        rail.install(source, manifest)
    assert rail.fence.exists() and len(list(adapter.unit_dir.iterdir())) == 1
    monkeypatch.setattr(module, 'atomic_unit', original)
    assert rail.recover()['installed'] is None
    assert not list(adapter.unit_dir.iterdir()) and not rail.fence.exists()


def test_foreign_unit_and_active_timer_refused(setup):
    rail, adapter, manager, source, manifest = setup
    path = adapter.unit_dir / adapter.policy.service
    path.write_bytes(b'foreign')
    with pytest.raises(ReleaseBlocked):
        rail.install(source, manifest)
    assert path.read_bytes() == b'foreign' and not manager.calls
    path.unlink()
    rail.install(source, manifest)
    manager.active = True
    with pytest.raises(ReleaseBlocked, match='UNIT_NOT_INACTIVE'):
        rail.rollback()
    manager.active = False
    manager.enabled = True
    with pytest.raises(ReleaseBlocked, match='UNIT_SCOPE_OR_ENABLE_STATE_MISMATCH'):
        rail.rollback()


def test_failed_reload_restores_absence(setup):
    rail, adapter, manager, source, manifest = setup
    manager.fail = True
    with pytest.raises(OSError):
        rail.install(source, manifest)
    assert rail._state()['installed'] is None and not rail.fence.exists()
    assert not list(adapter.unit_dir.iterdir())


def test_interrupted_removal_restores_installed_pair(setup, monkeypatch):
    rail, adapter, manager, source, manifest = setup
    rail.install(source, manifest)
    original = adapter.restore
    def crash(snapshot):
        if snapshot['initial_absence']:
            (adapter.unit_dir / adapter.policy.service).unlink()
            raise SystemExit(98)
        original(snapshot)
    monkeypatch.setattr(adapter, 'restore', crash)
    with pytest.raises(SystemExit):
        rail.rollback()
    monkeypatch.setattr(adapter, 'restore', original)
    assert rail.recover()['installed'] == manifest['commit']
    assert len(list(adapter.unit_dir.iterdir())) == 2
    assert not rail.fence.exists()


def test_explicit_activation_and_deactivation(setup):
    rail, adapter, manager, source, manifest = setup
    rail.install(source, manifest)
    assert not manager.active and not manager.enabled
    assert all(args == ('daemon-reload',) for args in manager.calls)
    adapter.activate()
    assert manager.active and manager.enabled
    adapter.deactivate()
    assert not manager.active and not manager.enabled
    assert rail.rollback()['installed'] is None
    assert all(len(args) == 1 or args[1] == adapter.policy.timer for args in manager.calls)


def test_initial_absence_preserved_after_second_install(setup):
    rail, adapter, manager, source, manifest = setup
    rail.install(source, manifest)
    second = {**manifest, 'commit': 'b' * 40}
    rail.install(source, second)
    result = rail.rollback()
    assert result['installed'] == manifest['commit']
    assert result['initial_absence_snapshot']['initial_absence'] is True



def test_manual_service_install_never_activates_or_schedules(setup):
    from dataclasses import replace

    rail, adapter, manager, source, manifest = setup
    policy = replace(adapter.policy, timer=None, timer_bytes=None)
    manager.policy = policy
    (source/adapter.policy.timer).unlink()
    del manifest['files'][adapter.policy.timer]
    manual = NewTimerAdapter(policy, adapter.unit_dir, manager)
    rail.adapter = manual
    state = rail.install(source, manifest)
    assert state['installed'] == manifest['commit']
    assert set(manager.loaded) == {policy.service}
    assert manager.calls == [('daemon-reload',), ('daemon-reload',)]
    with pytest.raises(ReleaseBlocked, match='MANUAL_SERVICE_NO_TIMER'):
        manual.activate()
    with pytest.raises(ReleaseBlocked, match='MANUAL_SERVICE_NO_TIMER'):
        manual.deactivate()
    assert rail.rollback()['installed'] is None
    assert not manager.loaded
