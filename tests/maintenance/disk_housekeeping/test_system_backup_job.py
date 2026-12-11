"""Backup binding and one-attempt authorization; disposable fixtures only."""
from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from operations.maintenance.disk_housekeeping import system_backup_binding as H
from operations.maintenance.disk_housekeeping import system_backup_candidate as B
from operations.maintenance.disk_housekeeping import system_backup_job as J
from operations.maintenance.disk_housekeeping import system_backup_request as Q
from operations.maintenance.release_transaction import ReleaseBlocked
from operations.maintenance.systemd_timer_adapter import Systemctl, SystemdTimerAdapter

COMMIT = 'a'*40
NOW = datetime(2026, 12, 10, tzinfo=UTC)


def plan(now=NOW):
    return {
        'schema_version': 1, 'release': COMMIT, 'request_id': 'b'*32,
        'not_after_utc': (now+timedelta(minutes=5)).isoformat(),
        'configuration_paths': sorted(B.REQUIRED | {
            'etc/cripta/credentials/bybit-sub-fixture.cred'}),
        'budget': {**dict.fromkeys(Q.BUDGET, 100), 'source_database_bytes': 1000,
                   'evidence_sha256': 'c'*64},
        'reserve_bytes': B.MIN_RESERVE, 'max_seconds': 120,
    }


def raw(value):
    return json.dumps(value, sort_keys=True).encode()


def test_fixed_binding_preserves_original_timer_and_legacy_script():
    root = Path(H.__file__).parent
    result = H.policy(root)
    legacy = root.parents[2]/'research/server/backup'
    assert (legacy/H.SERVICE).read_bytes() == H.LEGACY_SERVICE
    assert (legacy/H.TIMER).read_bytes() == H.LEGACY_TIMER
    assert (root/H.LEGACY_SCRIPT).read_bytes() == (legacy/'backup.sh').read_bytes()
    assert result.actor == 'root' and result.group == ''
    assert result.timer_unit == H.LEGACY_TIMER
    assert result.selected_unit == H.selected_unit()
    assert (root/H.SERVICE).read_bytes() == H.selected_unit()


def test_only_fixed_backup_adapter_accepts_legacy_static_contract(tmp_path):
    stage = Path(H.__file__).parent
    manager = Systemctl()
    adapter = H.BackupTimerAdapter(stage, tmp_path, tmp_path, manager)
    generic = SystemdTimerAdapter(H.policy(stage), tmp_path, tmp_path, manager)
    assert adapter._service_file_states() == ('static',)
    assert 'static' not in generic._service_file_states()
    legacy = {'ProtectSystem': 'no', 'NoNewPrivileges': 'no'}
    assert adapter._service_security(legacy)
    assert not generic._service_security(legacy)


@pytest.mark.parametrize('field,bad', [
    ('schema_version', True), ('release', 'd'*40), ('request_id', '../escape'),
    ('not_after_utc', '2026-12-09T00:00:00+00:00'), ('reserve_bytes', 1),
    ('max_seconds', B.MAX_REHEARSAL_SECONDS+1),
])
def test_invalid_request_cannot_be_authorized(field, bad):
    value = plan()
    value[field] = bad
    with pytest.raises(RuntimeError, match='BACKUP_REQUEST'):
        Q.parse(raw(value), COMMIT, now=NOW)


def test_backup_terminal_failure_recovery_is_scoped_and_fenced(tmp_path, monkeypatch):
    stage = Path(H.__file__).parent
    failure = {'ActiveState': 'failed', 'MainPID': '0', 'ControlPID': '0', 'Job': '',
               'Result': 'exit-code', 'ExecMainCode': '1', 'ExecMainStatus': '1',
               'ExecMainExitTimestamp': 'Fri 2026-12-11 03:26:23 UTC'}
    current = dict(failure)
    calls = []
    fence = tmp_path/'deployment.pending'
    fence.write_text('fixture')

    class Manager(Systemctl):
        def show(self, unit, properties):
            if unit == H.SERVICE:
                return {key: current[key] for key in properties}
            assert unit == H.TIMER
            return {'ActiveState': 'inactive', 'Job': ''}

        def run(self, *args):
            assert args == ('reset-failed', H.SERVICE)
            calls.append(args)
            current['ActiveState'] = 'inactive'
            return ''

    adapter = H.BackupTimerAdapter(stage, tmp_path, tmp_path, Manager())
    monkeypatch.setattr(H.SystemdTimerAdapter, 'quiesce', lambda *_: None)
    adapter.policy = replace(adapter.policy, fence=fence)
    assert adapter._terminal_service() == failure
    with pytest.raises(ReleaseBlocked, match='BACKUP_FAILED_BASELINE_DRIFT'):
        adapter.quiesce({})
    current['Job'] = '42'
    with pytest.raises(ReleaseBlocked, match='BACKUP_SERVICE_NOT_IDLE'):
        adapter.quiesce({'prior_failure': failure})
    current['Job'] = ''
    current['Result'] = 'timeout'
    with pytest.raises(ReleaseBlocked, match='BACKUP_FAILED_OUTCOME_UNRECONCILED'):
        adapter.quiesce({'prior_failure': failure})
    current['Result'] = 'exit-code'
    fence.unlink()
    with pytest.raises(ReleaseBlocked, match='BACKUP_FAILED_BASELINE_DRIFT'):
        adapter.quiesce({'prior_failure': failure})
    assert calls == []
    fence.write_text('fixture')
    adapter.quiesce({'prior_failure': failure})
    assert calls == [('reset-failed', H.SERVICE)]
    adapter.quiesce({'prior_failure': failure})
    assert len(calls) == 1


def test_budget_and_exact_inventory():
    value = plan()
    checked = Q.parse(raw(value), COMMIT, now=NOW)
    assert Q.peak(checked) == 500
    value['budget']['candidate_bytes'] = True
    with pytest.raises(RuntimeError, match='BACKUP_REQUEST_BUDGET'):
        Q.parse(raw(value), COMMIT, now=NOW)


@pytest.fixture
def job_fixture(tmp_path, monkeypatch):
    root = tmp_path/'component'
    root.mkdir(mode=0o700)
    (root/'history').mkdir(mode=0o700)
    dest = tmp_path/COMMIT
    dest.mkdir()
    monkeypatch.setattr(J, 'COMPONENT', root)
    monkeypatch.setattr(J, 'installed', lambda _: COMMIT)
    monkeypatch.setattr(J, 'idle', lambda _: None)
    monkeypatch.setattr(J, 'timer_window', lambda *_: None)
    monkeypatch.setattr(J, 'review', lambda _: {'status': 'ADMISSION_CHECK', 'authorized': False})
    monkeypatch.setattr(J.N, 'backup_interlock', nullcontext)
    monkeypatch.setattr(J.N, 'require_job_scope', lambda **_: None)
    monkeypatch.setattr(J.os, 'execve', lambda *a: pytest.fail('unexpected legacy rotation'))
    calls = []

    class Manager:
        def run(self, *args):
            calls.append(args)

        def show(self, unit, properties):
            assert unit == 'cripta-state-retention.service'
            return {'LoadState': 'loaded', 'ActiveState': 'inactive',
                    'MainPID': '0', 'ControlPID': '0', 'Job': ''}

    monkeypatch.setattr(J, 'Systemctl', Manager)
    monkeypatch.setattr(Q, 'read_private', lambda path: path.read_bytes())
    config = tmp_path/'config.json'
    data = raw(plan(datetime.now(UTC)))
    config.write_bytes(data)
    monkeypatch.setattr(Q, 'CONFIG', config)
    return root, dest, data, calls



def daily_plan():
    return {
        'schema_version': 1, 'release': COMMIT,
        'configuration_paths': plan()['configuration_paths'],
        'project_paths': sorted(B.PROJECT_FIXED | {
            'srv/cripta/runtime/releases/'+'a'*40,
            'srv/cripta/dashboard-ui/releases/'+'b'*40,
            'srv/cripta/components/entry_main/releases/'+'c'*40,
            'srv/cripta/components/dependencies/'+'d'*64,
        }),
        'source_database_max_bytes': 10*1024**3,
        'previous_archive_max_bytes': 2*1024**3,
        'peak_bytes': 11*1024**3, 'reserve_bytes': B.MIN_RESERVE,
        'margin_bytes': 1024**3, 'max_seconds': 7200,
        'legacy_rollback': None,
    }


def test_daily_policy_and_exact_project_scope():
    value = daily_plan()
    assert J.daily_policy(raw(value), COMMIT) == value
    for extra in ('srv/cripta', 'srv/cripta/components', 'srv/cripta-share/reports',
                  'srv/cripta/source_checkout/.git', 'srv/cripta/source_checkout/archive',
                  'srv/cripta-share/reports/../secrets'):
        with pytest.raises(RuntimeError, match='BACKUP_PROJECT_PATH'):
            J.daily_policy(raw({**value, 'project_paths': value['project_paths']+[extra]}),
                           COMMIT)
    for key, bad in (('release', 'b'*40), ('reserve_bytes', 1), ('margin_bytes', 1),
                     ('peak_bytes', 1), ('max_seconds', B.MAX_REHEARSAL_SECONDS+1)):
        with pytest.raises(RuntimeError, match='BACKUP_DAILY_'):
            J.daily_policy(raw({**value, key: bad}), COMMIT)


def test_daily_project_current_targets_must_be_present(tmp_path):
    value = daily_plan()
    paths = value['project_paths']
    for name in paths:
        if name.endswith('/current'):
            continue
        path = tmp_path/name
        path.mkdir(parents=True)
    for prefix, sha in (('runtime', 'a'*40), ('dashboard-ui', 'b'*40)):
        (tmp_path/'srv/cripta'/prefix/'current').symlink_to('releases/'+sha)
    assert B.project_snapshot(tmp_path, paths)['srv/cripta/runtime/current'] == (
        'releases/'+'a'*40)
    with pytest.raises(RuntimeError, match='BACKUP_PROJECT_CURRENT_CLOSURE'):
        B.project_snapshot(tmp_path, [n for n in paths if not n.endswith('a'*40)])
    link = tmp_path/('srv/cripta/runtime/releases/'+'a'*40)/'dashboard'
    link.symlink_to('/srv/cripta/dashboard-ui/current/index.html')
    assert B.project_internal_links(tmp_path, paths, deadline=time.monotonic()+10)[
        link.relative_to(tmp_path).as_posix()] == '/srv/cripta/dashboard-ui/current/index.html'
    link.unlink()
    link.symlink_to('/srv/cripta/components/obsolete/releases/'+'f'*40)
    with pytest.raises(RuntimeError, match='BACKUP_PROJECT_INTERNAL_LINK_COVERAGE'):
        B.project_internal_links(tmp_path, paths, deadline=time.monotonic()+10)




def test_daily_project_component_marker_and_dependency_closure(tmp_path):
    paths = daily_plan()['project_paths']
    for name in paths:
        if not name.endswith('/current'):
            (tmp_path/name).mkdir(parents=True)
    for prefix, sha in (('runtime', 'a'*40), ('dashboard-ui', 'b'*40)):
        (tmp_path/'srv/cripta'/prefix/'current').symlink_to('releases/'+sha)
    component = 'srv/cripta/components/entry_main'
    manifest = tmp_path/component/'releases'/('c'*40)/'COMPONENT_MANIFEST.json'
    marker_name = component+'/COMPONENT_INSTALLED_COMMIT'
    marker = tmp_path/marker_name
    manifest.write_bytes(raw({'dependency_digest': 'd'*64}))
    marker.write_text('c'*40+'\n')
    with pytest.raises(RuntimeError, match='BACKUP_PROJECT_COMPONENT_MARKER_COVERAGE'):
        B.project_snapshot(tmp_path, paths)
    paths.append(marker_name)
    before = B.project_snapshot(tmp_path, paths)
    assert marker_name in before
    manifest.write_bytes(raw({'dependency_digest': 'e'*64}))
    with pytest.raises(RuntimeError, match='BACKUP_PROJECT_COMPONENT_DEPENDENCY_COVERAGE'):
        B.project_snapshot(tmp_path, paths)
    manifest.write_bytes(raw({'dependency_digest': 'd'*64, 'schema': 1}))
    assert B.project_snapshot(tmp_path, paths) != before
    marker.write_text('f'*40+'\n')
    with pytest.raises(RuntimeError, match='BACKUP_PROJECT_COMPONENT_MARKER_CLOSURE'):
        B.project_snapshot(tmp_path, paths)


def test_daily_project_maintenance_rollback_closure(tmp_path):
    paths = daily_plan()['project_paths']
    for name in paths:
        if not name.endswith('/current'):
            (tmp_path/name).mkdir(parents=True)
    for prefix, sha in (('runtime', 'a'*40), ('dashboard-ui', 'b'*40)):
        (tmp_path/'srv/cripta'/prefix/'current').symlink_to('releases/'+sha)
    prefix = B.MAINTENANCE_ROOT+'/system_backup'
    component = tmp_path/prefix
    selected, previous, initial = 'e'*40, 'f'*40, '1'*40
    for commit in (selected, previous, initial):
        (component/'releases'/commit).mkdir(parents=True)
    (component/'current').symlink_to('releases/'+selected)
    journal = component/'journal.json'
    record = {'phase': 'COMMITTED', 'installed': selected, 'previous': previous,
              'manifest': {'commit': selected}, 'previous_manifest': {'commit': previous},
              'initial_archive': {'commit': initial}}
    journal.write_bytes(raw(record))
    journal.chmod(0o600)
    with pytest.raises(RuntimeError, match='BACKUP_MAINTENANCE_SELECTION_COVERAGE'):
        B.project_snapshot(tmp_path, paths)
    paths.extend((prefix+'/current', prefix+'/journal.json', prefix+'/releases/'+selected))
    with pytest.raises(RuntimeError, match='BACKUP_MAINTENANCE_ROLLBACK_COVERAGE'):
        B.project_snapshot(tmp_path, paths)
    paths.append(prefix+'/releases/'+previous)
    with pytest.raises(RuntimeError, match='BACKUP_MAINTENANCE_ROLLBACK_COVERAGE'):
        B.project_snapshot(tmp_path, paths)
    paths.append(prefix+'/releases/'+initial)
    before = B.project_snapshot(tmp_path, paths)
    assert prefix+'/journal.json' in before
    assert B.project_internal_links(tmp_path, paths, deadline=time.monotonic()+10)[
        prefix+'/current'] == 'releases/'+selected
    journal.write_bytes(raw({**record, 'loaded': selected}))
    assert B.project_snapshot(tmp_path, paths) != before
    (component/'deployment.pending').touch()
    with pytest.raises(RuntimeError, match='BACKUP_MAINTENANCE_DEPLOYMENT_PENDING'):
        B.project_snapshot(tmp_path, paths)
    with pytest.raises(RuntimeError, match='BACKUP_PROJECT_PATH'):
        B.checked_project_inventory(paths+[prefix+'/history'])


def test_daily_project_management_coverage_and_seal(tmp_path):
    names = daily_plan()['project_paths']
    for name in names:
        if not name.endswith('/current'):
            (tmp_path/name).mkdir(parents=True)
    for prefix, sha in (('runtime', 'a'*40), ('dashboard-ui', 'b'*40)):
        (tmp_path/'srv/cripta'/prefix/'current').symlink_to('releases/'+sha)
    broker = 'usr/local/libexec/cripta-real-service-broker/real_service_broker.py'
    path = tmp_path/broker
    path.parent.mkdir(parents=True)
    path.write_text('broker')
    with pytest.raises(RuntimeError, match='BACKUP_MANAGEMENT_COVERAGE'):
        B.project_snapshot(tmp_path, names)
    names.append(broker)
    package_name = B.MAINTENANCE_ROOT+'/first-install-controller-v8'
    package = tmp_path/package_name
    package.mkdir(parents=True)
    names.append(package_name)
    with pytest.raises(RuntimeError, match='BACKUP_MANAGEMENT_PACKAGE_SCOPE'):
        B.project_snapshot(tmp_path, names)
    for name in sorted(B.PROJECT_MANAGEMENT_PACKAGES[package_name]):
        part = package/name
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_text('fixture')
        part.chmod(0o444)
    before = B.project_snapshot(tmp_path, names)
    assert broker in before
    path.write_text('new broker')
    assert B.project_snapshot(tmp_path, names) != before
    part = package/'operations/maintenance/host.py'
    part.rename(part.with_name('unknown.py'))
    with pytest.raises(RuntimeError, match='BACKUP_MANAGEMENT_PACKAGE_SCOPE'):
        B.project_snapshot(tmp_path, names)
    part.with_name('unknown.py').rename(part)
    part.chmod(0o644)
    with pytest.raises(RuntimeError, match='BACKUP_MANAGEMENT_METADATA'):
        B.project_snapshot(tmp_path, names)
    for extra in ('usr/local/libexec', B.MAINTENANCE_ROOT+'/first-install-controller-v6',
                  'usr/local/libexec/cripta-real-service-broker',
                  'usr/local/libexec/cripta-release-controller/unknown'):
        with pytest.raises(RuntimeError, match='BACKUP_PROJECT_PATH'):
            B.checked_project_inventory(names+[extra])


def test_daily_project_legacy_exit_rollback_closure(tmp_path):
    selected = B.EXIT_ROOT+'/releases/'+'a'*40
    previous = 'b'*40
    old = B.EXIT_ROOT+'/rollback/'+previous
    inputs = B.EXIT_ROOT+'/rollback/.input-'+previous
    binding = B.EXIT_ROOT+'/releases/.unit-binding-'+'a'*40
    journal = B.EXIT_ROOT+'/journal/exit-only-'+'a'*40+'-v3.jsonl'
    names = daily_plan()['project_paths']+[selected, old, inputs, binding,
                                           journal, B.EXIT_CONTROLLER]

    def write(name, data, mode=0o640):
        path = tmp_path/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o750)
        path.write_bytes(data)
        path.chmod(mode)
        return hashlib.sha256(data).hexdigest()

    original = write(inputs+'/legacy_unit.service', b'original')
    pinned = write(old+'/legacy_exit_pinned.service', b'pinned')
    corrected = write(binding+'/pinned_exit_corrected.service', b'corrected')
    archive = write(inputs+'/legacy_runtime.tar', b'archive')
    write(old+'/INSTALLED_COMMIT', previous.encode())
    for name in ('.venv', 'operations', 'src'):
        (tmp_path/old/name).mkdir()
    write(inputs+'/INPUT_SNAPSHOT.json', raw({
        'source_commit': previous, 'archive_bytes': 7, 'archive_sha256': archive,
        'systemd_unit_sha256': original}))
    write(old+'/OLD_EXIT_ROLLBACK_CANDIDATE.json', raw({
        'source_commit': previous, 'input_archive_sha256': archive,
        'source_unit_sha256': original, 'pinned_unit_sha256': pinned}))
    write(selected+'/EXIT_COMPONENT_PREPARED.json', raw({
        'source_commit': 'a'*40, 'payload_sha256': 'c'*64,
        'archive_sha256': 'd'*64, 'unit_sha256': corrected}))
    write(binding+'/UNIT_BINDING_PREPARED.json', raw({
        'component_source_commit': 'a'*40, 'component_payload_sha256': 'c'*64,
        'component_archive_sha256': 'd'*64, 'original_installed_unit_sha256': original,
        'corrected_unit_sha256': corrected}))
    files = {name: write(B.EXIT_CONTROLLER+'/'+name, name.encode())
             for name in B.EXIT_MODULES}
    write(B.EXIT_CONTROLLER+'/SOURCE_MANIFEST.json', raw({
        'schema': 'EXIT_ONLY_ROOT_OWNER_V1', 'component': 'EXIT',
        'authorized_scope': 'UNIT_CUTOVER_NO_ARM_NO_DB_WRITES',
        'source_commit': 'e'*40, 'files': files}), 0o600)
    unit = 'cripta-universal-exit-consumer.service'
    write(journal, raw({'phase': 'BASELINE', 'unit': unit, 'old_sha256': original,
                        'new_sha256': corrected})+b'\n'+raw({
                            'phase': 'ACCEPTANCE_PENDING', 'unit': unit})+b'\n', 0o600)
    (tmp_path/journal).parent.chmod(0o700)
    restored = B.project_exit_legacy_metadata(
        tmp_path, names, selected, deadline=time.monotonic()+10)
    assert restored[inputs+'/legacy_runtime.tar'] == archive
    for missing in (old, inputs, journal, binding, B.EXIT_CONTROLLER):
        with pytest.raises(RuntimeError, match='BACKUP_EXIT_ROLLBACK_COVERAGE'):
            B.project_exit_legacy_metadata(
                tmp_path, [n for n in names if n != missing], selected,
                deadline=time.monotonic()+10)
    write(binding+'/pinned_exit_corrected.service', b'tampered')
    with pytest.raises(RuntimeError, match='BACKUP_EXIT_ROLLBACK_DIGEST'):
        B.project_exit_legacy_metadata(
            tmp_path, names, selected, deadline=time.monotonic()+10)
    write(binding+'/pinned_exit_corrected.service', b'corrected')
    module = sorted(B.EXIT_MODULES)[0]
    write(B.EXIT_CONTROLLER+'/'+module, b'tampered')
    with pytest.raises(RuntimeError, match='BACKUP_EXIT_CONTROLLER_DIGEST'):
        B.project_exit_legacy_metadata(
            tmp_path, names, selected, deadline=time.monotonic()+10)
    write(B.EXIT_CONTROLLER+'/'+module, module.encode())
    write(inputs+'/legacy_runtime.tar', b'changed')
    with pytest.raises(RuntimeError, match='BACKUP_EXIT_ARCHIVE_DIGEST'):
        B.project_exit_legacy_metadata(
            tmp_path, names, selected, deadline=time.monotonic()+10)
    for extra in (B.EXIT_ROOT+'/rollback', B.EXIT_ROOT+'/journal',
                  B.EXIT_ROOT+'/releases/.owner-controller-849-v2'):
        with pytest.raises(RuntimeError, match='BACKUP_PROJECT_PATH'):
            B.checked_project_inventory(names+[extra])


@pytest.mark.parametrize('component', ['entry_observer', 'runtime_recovery_supervisor'])
def test_selected_predecessor_is_immediate_and_digest_bound(tmp_path, component):
    prefix = 'srv/cripta/components/'+component+'/releases/'
    selected, previous = prefix+'1'*40, prefix+'2'*40
    for name in (selected, previous):
        (tmp_path/name).mkdir(parents=True)
    prior = tmp_path/previous/'COMPONENT_MANIFEST.json'
    prior.write_bytes(raw({'previous_component_commit': '3'*40}))
    expected = hashlib.sha256(prior.read_bytes()).hexdigest()
    if component == 'entry_observer':
        unit = tmp_path/previous/'pinned_observer.service'
        unit.write_bytes(b'unit')
        record = {'schema': 'ENTRY_OBSERVER_COMPONENT_SEALED_RECOVERY_V1',
                  'previous_component_commit': '2'*40, 'previous_manifest_sha256': expected,
                  'previous_pinned_unit_sha256': hashlib.sha256(b'unit').hexdigest()}
    else:
        record = {'schema': 1, 'rollback': 'SEALED_PREDECESSOR',
                  'baseline_commit': '2'*40, 'prior_manifest_sha256': expected}
    (tmp_path/selected/'COMPONENT_MANIFEST.json').write_bytes(raw({
        **record, 'source_commit': '1'*40}))
    with pytest.raises(RuntimeError, match='BACKUP_PREDECESSOR_COVERAGE'):
        B.project_selected_predecessor(tmp_path, [selected], selected)
    assert B.project_selected_predecessor(
        tmp_path, [selected, previous], selected)[previous+'/COMPONENT_MANIFEST.json'] == expected
    prior.write_bytes(b'changed')
    with pytest.raises(RuntimeError, match='BACKUP_PREDECESSOR_DIGEST'):
        B.project_selected_predecessor(tmp_path, [selected, previous], selected)


def test_market_recovery_archive_exact_scope(tmp_path):
    selected = B.MARKET_ROOT+'/releases/'+'1'*40
    previous = B.MARKET_ROOT+'/releases/'+'2'*40
    journal = B.MARKET_ROOT+'/journal/market-source-recovery-'+'1'*40+'.jsonl'

    def write(name, value, mode=0o440):
        path = tmp_path/name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.chmod(0o600)
        path.write_bytes(value)
        path.chmod(mode)
        return hashlib.sha256(value).hexdigest()

    old_sha = write(previous+'/pinned-market-source.service', b'old')
    new_sha = write(selected+'/pinned-market-source.service', b'new')
    rollback = B.MARKET_ROOT+'/rollback/old-unit-'+old_sha+'.service'
    write(rollback, b'old')
    write(previous+'/COMPONENT_SOURCE_MANIFEST.json', raw({
        'source_commit': '2'*40, 'candidate_unit_sha256': old_sha}))
    write(selected+'/COMPONENT_SOURCE_MANIFEST.json', raw({
        'schema': 'MARKET_SOURCE_COMPONENT_865_RECOVERY_V2', 'source_commit': '1'*40,
        'rollback_source_commit': '2'*40, 'candidate_unit_sha256': new_sha,
        'controller_commit': '3'*40, 'candidate_receipt_sha256': '4'*64}))
    controller_sha = write(B.MARKET_CONTROLLER+'/'+B.MARKET_RECOVERY_FILE, b'controller')
    write(B.MARKET_CONTROLLER+'/RECOVERY_MANIFEST.json', raw({
        'schema': 'MARKET_SOURCE_RECOVERY_CONTROLLER_865_V2', 'payload_commit': '1'*40,
        'controller_commit': '3'*40, 'receipt_sha256': '4'*64,
        'controller_sha256': controller_sha}), 0o400)
    files = {name: write(B.MARKET_HELPERS+'/'+name, name.encode())
             for name in B.MARKET_HELPER_FILES}
    write(B.MARKET_HELPERS+'/SOURCE_MANIFEST.json', raw({
        'schema': 'MARKET_SOURCE_ROOT_CONTROLLER_865_V2',
        'source_commit': '5'*40, 'files': files}), 0o400)
    phases = ['COMPATIBILITY_REQUESTED', 'COMPATIBILITY_VERIFIED', 'CONTAINED_BASELINE',
              'UNIT_REPLACEMENT_REQUESTED', 'NEW_START_REQUESTED', 'ACCEPTED']
    write(journal, b'\n'.join(raw({'phase': phase}) for phase in phases)+b'\n', 0o600)
    for name in ('', '/releases', '/rollback', '/journal'):
        (tmp_path/(B.MARKET_ROOT+name)).chmod(0o750)
    for name in (B.MARKET_CONTROLLER, B.MARKET_HELPERS):
        (tmp_path/name).chmod(0o550)
    names = daily_plan()['project_paths']+[selected, previous, rollback, journal,
                                           B.MARKET_CONTROLLER, B.MARKET_HELPERS]
    assert B.project_market_recovery_metadata(tmp_path, names, selected)[rollback] == old_sha
    for missing in (previous, rollback, journal, B.MARKET_CONTROLLER, B.MARKET_HELPERS):
        with pytest.raises(RuntimeError, match='BACKUP_MARKET_ROLLBACK_COVERAGE'):
            B.project_market_recovery_metadata(
                tmp_path, [n for n in names if n != missing], selected)
    write(rollback, b'wrong')
    with pytest.raises(RuntimeError, match='BACKUP_MARKET_UNIT_DIGEST'):
        B.project_market_recovery_metadata(tmp_path, names, selected)
    write(rollback, b'old')
    write(journal, raw({'phase': 'NEW_START_REQUESTED'})+b'\n', 0o600)
    with pytest.raises(RuntimeError, match='BACKUP_MARKET_JOURNAL_PHASE'):
        B.project_market_recovery_metadata(tmp_path, names, selected)
    for extra in (B.MARKET_ROOT+'/rollback', B.MARKET_ROOT+'/journal',
                  B.MARKET_ROOT+'/.owner-controller-865-recovery-v1'):
        with pytest.raises(RuntimeError, match='BACKUP_PROJECT_PATH'):
            B.checked_project_inventory(names+[extra])


def project_fixture_seal(record):
    canonical = json.dumps(record, sort_keys=True, separators=(',', ':'),
                           ensure_ascii=True).encode()
    return raw({**record, 'seal_sha256': hashlib.sha256(canonical).hexdigest()})


def test_gateway_backup_binds_retained_deploy_and_config(tmp_path):
    selected = B.GATEWAY_ROOT+'/releases/'+'1'*40
    previous = B.GATEWAY_ROOT+'/releases/'+'2'*40
    dependency = 'd'*64
    # Keep an unrelated valid dependency so the Gateway-specific omission gate is exercised.
    paths = daily_plan()['project_paths']+[selected, previous, B.GATEWAY_DEPLOY,
                                           'srv/cripta/components/dependencies/'+'e'*64]
    config = list(B.GATEWAY_UNITS)

    def write(name, value, mode=0o440):
        path = tmp_path/name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.chmod(0o600)
        path.write_bytes(value)
        path.chmod(mode)
        return hashlib.sha256(value).hexdigest()

    prior_sha = write(previous+'/'+B.GATEWAY_MANIFEST, project_fixture_seal({
        'schema': 'CRIPTA_GATEWAY_COMPONENT_V1', 'source_commit': '2'*40}))
    retained_sha = write(selected+'/'+B.GATEWAY_RETAINED, project_fixture_seal({
        'schema': 'CRIPTA_GATEWAY_DEPLOY_V2', 'component_commit': '2'*40,
        'loaded_path': '/'+previous, 'manifest_sha256': prior_sha}))
    manifest_sha = write(selected+'/'+B.GATEWAY_MANIFEST, project_fixture_seal({
        'schema': 'CRIPTA_GATEWAY_COMPONENT_V1', 'source_commit': '1'*40,
        'prior_component_commit': '2'*40, 'dependency_digest': dependency,
        'dependency_origin': '/srv/cripta/components/dependencies/'+dependency,
        'dependency_fingerprint': dependency, 'retained_manifest_sha256': prior_sha,
        'retained_deploy_sha256': retained_sha, 'global_cohort': 'a'*40}))
    operator = selected+'/operations/infrastructure/gateway_prearm_operator.py'
    deploy = {'schema': 'CRIPTA_GATEWAY_DEPENDENCY_DEPLOY_V3', 'component_commit': '1'*40,
              'loaded_path': '/'+selected, 'manifest_sha256': manifest_sha,
              'dependency_digest': dependency, 'retained_deploy_sha256': retained_sha,
              'global_cohort': 'a'*40, 'operator_sha256': write(operator, b'operator')}
    for name, field in B.GATEWAY_UNITS.items():
        deploy[field] = write(name, name.encode(), 0o644)
    write(B.GATEWAY_DEPLOY, project_fixture_seal(deploy), 0o640)
    assert B.project_gateway_metadata(
        tmp_path, paths, config, selected)[previous+'/'+B.GATEWAY_MANIFEST] == prior_sha
    for missing in (previous, B.GATEWAY_DEPLOY, 'srv/cripta/components/dependencies/'+dependency):
        with pytest.raises(RuntimeError, match='BACKUP_GATEWAY_COVERAGE'):
            B.project_gateway_metadata(tmp_path, [n for n in paths if n != missing],
                                       config, selected)
    with pytest.raises(RuntimeError, match='BACKUP_GATEWAY_COVERAGE'):
        B.project_gateway_metadata(tmp_path, paths, config[:1], selected)
    write(previous+'/'+B.GATEWAY_MANIFEST, project_fixture_seal({
        'schema': 'CRIPTA_GATEWAY_COMPONENT_V1', 'source_commit': '2'*40, 'changed': True}))
    with pytest.raises(RuntimeError, match='BACKUP_GATEWAY_RETAINED_DIGEST'):
        B.project_gateway_metadata(tmp_path, paths, config, selected)


def test_release_state_exact_selectors(tmp_path):
    paths = daily_plan()['project_paths']+sorted(B.RELEASE_STATE_FILES)
    gateway = B.GATEWAY_ROOT+'/releases/'+'1'*40
    previous = 'srv/cripta/dashboard-ui/releases/'+'c'*40
    paths += [gateway, previous]
    for prefix, sha in (('runtime', 'a'*40), ('dashboard-ui', 'b'*40)):
        base = tmp_path/'srv/cripta'/prefix
        (base/'releases'/sha).mkdir(parents=True)
        (base/'current').symlink_to('releases/'+sha)
    (tmp_path/previous).mkdir()
    (tmp_path/gateway).mkdir(parents=True)
    state = tmp_path/B.RELEASE_STATE
    state.mkdir(parents=True)
    values = {'INSTALLED_COMMIT': b'a'*40+b'\n', 'DASHBOARD_UI_COMMIT': b'b'*40+b'\n',
              'DASHBOARD_UI_DEPLOY.json': raw({'dashboard_ui_commit': 'b'*40,
                                               'previous_dashboard_ui_commit': 'c'*40}),
              'GATEWAY_COMPONENT_DEPLOY.json': project_fixture_seal({
                  'component_commit': '1'*40, 'loaded_path': '/'+gateway}),
              'MANAGEMENT_CONTROLLER_DEPLOY.json': project_fixture_seal({
                  'schema_version': 2, 'management_controller_commit': '2'*40})}
    for name, value in values.items():
        path = state/name
        path.write_bytes(value)
        path.chmod(0o640)
    assert set(B.project_release_state_metadata(tmp_path, tuple(paths))) == B.RELEASE_STATE_FILES
    for missing in sorted(B.RELEASE_STATE_FILES):
        with pytest.raises(RuntimeError, match='BACKUP_RELEASE_STATE_COVERAGE'):
            B.project_release_state_metadata(tmp_path, tuple(n for n in paths if n != missing))
    with pytest.raises(RuntimeError, match='BACKUP_RELEASE_STATE_DASHBOARD_PREDECESSOR'):
        B.project_release_state_metadata(tmp_path, tuple(n for n in paths if n != previous))
    with pytest.raises(RuntimeError, match='BACKUP_PROJECT_PATH'):
        B.checked_project_inventory(paths+[B.RELEASE_STATE])
    (state/'INSTALLED_COMMIT').write_bytes(b'9'*40+b'\n')
    with pytest.raises(RuntimeError, match='BACKUP_RELEASE_STATE_SELECTION'):
        B.project_release_state_metadata(tmp_path, tuple(paths))


def test_project_tar_restores_parent_modes_without_siblings(tmp_path):
    import subprocess
    import tarfile

    source = tmp_path/'source'
    source.mkdir()
    names = daily_plan()['project_paths']
    for name in names:
        if not name.endswith('/current'):
            (source/name).mkdir(parents=True)
    for prefix, sha in (('runtime', 'a'*40), ('dashboard-ui', 'b'*40)):
        (source/'srv/cripta'/prefix/'current').symlink_to('releases/'+sha)
    parent = source/'srv/cripta/components'
    parent.chmod(0o750)
    (parent/'excluded').write_bytes(b'not archived')
    payload = source/'srv/cripta/components/entry_main/releases'/('c'*40)/'payload'
    payload.write_bytes(b'archived')
    archive = tmp_path/'project.tar.gz'
    subprocess.run(['/usr/bin/tar', '-czf', str(archive), '-C', str(source),
                    *B.project_tar_arguments(names)], check=True)
    with tarfile.open(archive) as stream:
        entries = {item.name: item for item in stream}
    assert 'srv/cripta/components/excluded' not in entries
    assert entries['srv/cripta/components'].mode == 0o750
    target = tmp_path/'restored'
    target.mkdir(mode=0o700)
    B.restore_file_tree(archive, target, roots=tuple(names), required=tuple(names),
                        parents=B.project_parent_names(names), check=lambda: None)
    assert (target/'srv/cripta/components').stat().st_mode & 0o777 == 0o750
    assert (target/payload.relative_to(source)).read_bytes() == b'archived'
    refused = tmp_path/'refused'
    refused.mkdir(mode=0o700)
    with pytest.raises(RuntimeError, match='BACKUP_FILE_RESTORE_MEMBER_PATH'):
        B.restore_file_tree(archive, refused, roots=tuple(names), required=tuple(names),
                            check=lambda: None)


def test_daily_missing_selection_does_not_hide_pending_deployment(tmp_path):
    names = daily_plan()['project_paths']
    for name in names:
        if not name.endswith('/current'):
            (tmp_path/name).mkdir(parents=True)
    for prefix, sha in (('runtime', 'a'*40), ('dashboard-ui', 'b'*40)):
        (tmp_path/'srv/cripta'/prefix/'current').symlink_to('releases/'+sha)
    component = tmp_path/B.MAINTENANCE_ROOT/'system_backup'
    component.mkdir(parents=True)
    (component/'deployment.pending').touch()
    with pytest.raises(RuntimeError, match='BACKUP_MAINTENANCE_SELECTION_MISSING'):
        B.project_snapshot(tmp_path, names)


def test_daily_loaded_unit_configuration_coverage(monkeypatch):
    value = daily_plan()
    unit = 'cripta-gateway-prearm@evidence.service'
    template = 'etc/systemd/system/cripta-gateway-prearm@.service'

    class Manager:
        def run(self, *args):
            assert args[0] == 'list-units'
            return unit+' loaded inactive dead fixture'

        def show(self, name, properties):
            assert name == unit
            return {'LoadState': 'loaded', 'WorkingDirectory': '',
                    'FragmentPath': '/'+template, 'DropInPaths': ''}

    monkeypatch.setattr(J, 'Systemctl', Manager)
    monkeypatch.setattr(B, 'project_snapshot', lambda *a: {})
    monkeypatch.setattr(B, 'project_internal_links', lambda *a, **k: {})
    monkeypatch.setattr(J.N, 'preflight_inventory', lambda *a: 0)
    with pytest.raises(RuntimeError, match='BACKUP_DAILY_UNIT_CONFIG_COVERAGE'):
        J.daily_source_snapshot(value, deadline=time.monotonic()+10)
    value['configuration_paths'].append(template)
    snapshot = J.daily_source_snapshot(value, deadline=time.monotonic()+10)
    assert list(snapshot['units']) == [unit]


@pytest.fixture
def daily_job(job_fixture, tmp_path, monkeypatch):
    root, dest, _, _ = job_fixture
    backup = tmp_path/'daily-backups'
    scratch = tmp_path/'scratch'
    backup.mkdir(mode=0o700)
    scratch.mkdir()
    monkeypatch.setattr(B, 'ROOT', backup)
    monkeypatch.setattr(J.N, 'SCRATCH', scratch)
    policy_path = root/'daily-policy.json'
    monkeypatch.setattr(J, 'DAILY_POLICY', policy_path)
    # Test orchestration separately from root policy metadata and native
    # PostgreSQL restore. No fixture touches the actual production paths.
    previous = {'20261208T000000Z': {'candidate.json': {'bytes': 1}},
                '20261209T000000Z': {'candidate.json': {'bytes': 1}}}
    monkeypatch.setattr(J, 'old_generations', lambda _: previous)
    return root, dest, backup, policy_path, previous


@pytest.mark.parametrize('changed', [
    {'ActiveState': 'activating', 'MainPID': '17248', 'Job': '5956548'},
    {'ActiveState': 'active'}, {'MainPID': '1'}, {'ControlPID': '1'},
    {'Job': '1'}, {'LoadState': 'not-found'},
])
def test_daily_blocks_rolling_archive_before_claim(daily_job, monkeypatch, changed):
    root, dest, backup, _, _ = daily_job

    class BusyManager(Systemctl):
        def show(self, unit, properties):
            assert unit == 'cripta-state-retention.service'
            assert properties == ('LoadState', 'ActiveState', 'MainPID', 'ControlPID', 'Job')
            return {'LoadState': 'loaded', 'ActiveState': 'inactive',
                    'MainPID': '0', 'ControlPID': '0', 'Job': '', **changed}

    monkeypatch.setattr(J, 'Systemctl', BusyManager)
    monkeypatch.setattr(J.N, '_execute_rehearsal',
                        lambda *a, **kw: pytest.fail('unexpected scratch allocation'))
    with pytest.raises(RuntimeError, match='BACKUP_DAILY_ROLLING_RESTORE_ACTIVE'):
        J.dispatch_daily(dest)
    assert not (root/J.DAILY_CLAIM).exists()
    assert not list(backup.glob('.candidate-*'))


def test_daily_interrupted_capture_reconciles_without_retry(daily_job, monkeypatch):
    root, dest, backup, _, previous = daily_job
    stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
    claim = {'release': COMMIT, 'request_id': 'b'*32, 'generation': stamp,
             'legacy_rollback': None, 'previous': previous}
    B.publication_write(root/J.DAILY_CLAIM, B.publication_json(claim))
    candidate = backup/('.candidate-'+stamp)
    candidate.mkdir()
    (candidate/'partial').write_bytes(b'preserve')
    monkeypatch.setattr(J.N, '_execute_rehearsal',
                        lambda *a, **k: pytest.fail('duplicate capture'))
    with pytest.raises(RuntimeError, match='BACKUP_DAILY_CAPTURE_INTERRUPTED_RECONCILED'):
        J.dispatch(dest)
    assert not (root/J.DAILY_CLAIM).exists()
    result = json.loads((root/'history'/('daily-interrupted-'+stamp[:8]+'.json')).read_bytes())
    assert result['candidate_preserved'] is True
    assert result['protected_generations'] == 'UNCHANGED'
    assert (candidate/'partial').read_bytes() == b'preserve'


def test_daily_recovery_blocks_if_predecessor_changes(daily_job, monkeypatch):
    root, dest, _, _, previous = daily_job
    stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
    B.publication_write(root/J.DAILY_CLAIM, B.publication_json({
        'release': COMMIT, 'request_id': 'b'*32, 'generation': stamp,
        'legacy_rollback': None, 'previous': previous}))
    monkeypatch.setattr(J, 'old_generations', lambda _: {})
    with pytest.raises(RuntimeError, match='BACKUP_DAILY_CAPTURE_RECONCILIATION_REQUIRED'):
        J.dispatch(dest)
    assert (root/J.DAILY_CLAIM).exists()


@pytest.mark.skipif(os.geteuid() != 0, reason='protected daily policy metadata')
def test_daily_dispatch_binds_one_claim_to_both_restores_and_publication(
        daily_job, monkeypatch):
    root, dest, backup, policy, previous = daily_job
    value = daily_plan()
    B.publication_write(policy, raw(value))
    monkeypatch.setattr(J, 'daily_source_snapshot',
                        lambda *a, **k: {'projects': {}, 'links': {}, 'units': {}})
    monkeypatch.setattr(J, 'previous_archive_bytes', lambda: 100)
    monkeypatch.setattr(J.N, 'source_query', lambda _: b'1000')
    monkeypatch.setattr(J.N, '_filesystem_preflight', lambda *a: None)
    calls = []

    class Guard:
        def __init__(self, *args):
            assert args == (backup, value['peak_bytes'], value['reserve_bytes'],
                            value['margin_bytes'])

        def check(self):
            calls.append('space')

    monkeypatch.setattr(J.N, 'SpaceGuard', Guard)

    def database(required, **kwargs):
        claim = json.loads((root/J.DAILY_CLAIM).read_bytes())
        assert claim['previous'] == previous
        assert kwargs['stamp'] == claim['generation']
        assert required == value['configuration_paths']
        path = backup/('restore-'+kwargs['stamp']+'.json')
        B.publication_write(path, b'{}')
        calls.append('database')
        return path

    def files(_, digest, identity, candidate, *args, **kwargs):
        claim_raw = (root/J.DAILY_CLAIM).read_bytes()
        assert digest == Q.sha(claim_raw)
        assert identity['request_id'] == json.loads(claim_raw)['request_id']
        assert kwargs['project_paths'] == value['project_paths']
        stamp = candidate.name.removeprefix('.candidate-')
        B.publication_write(backup/('files-'+stamp+'.json'), b'{}')
        calls.append('files')

    def publication(_, candidate, required, **kwargs):
        assert calls[:2] == ['database', 'files']
        assert required == value['configuration_paths']
        assert kwargs['expected_previous'] == previous
        assert kwargs['request_sha256'] == Q.sha((root/J.DAILY_CLAIM).read_bytes())
        assert candidate.name.startswith('.candidate-')
        calls.append('publication')

    def recover(_, **kwargs):
        assert calls[-1] == 'publication'
        return {'status': 'PUBLICATION_COMMITTED'}

    monkeypatch.setattr(J.N, '_execute_rehearsal', database)
    monkeypatch.setattr(J, 'restore_files', files)
    monkeypatch.setattr(B, 'publication_plan', publication)
    monkeypatch.setattr(J, 'daily_recover', recover)
    assert J.dispatch(dest)['status'] == 'PUBLICATION_COMMITTED'
    assert calls == ['database', 'files', 'space', 'publication']


def test_authorize_and_start_separate_and_no_cancel_after_issue(job_fixture):
    root, dest, data, calls = job_fixture
    digest = Q.sha(data)
    assert J.controls(dest, 'review', digest)['authorized'] is False
    assert not (root/Q.PENDING).exists() and not calls
    assert J.controls(dest, 'authorize', digest)['status'] == 'AUTHORIZED_NOT_STARTED'
    assert (root/Q.PENDING).read_bytes() == data and not calls
    assert J.controls(dest, 'start', digest)['status'] == 'START_REQUESTED'
    assert calls == [('start', '--no-block', J.N.PARENT)]
    with pytest.raises(RuntimeError, match='BACKUP_START_ALREADY_ISSUED'):
        J.controls(dest, 'start', digest)
    with pytest.raises(RuntimeError, match='BACKUP_START_OUTCOME_RECONCILIATION_REQUIRED'):
        J.controls(dest, 'cancel', digest)
    assert (root/Q.START).exists() and len(calls) == 1


def test_cancel_unstarted_is_terminal(job_fixture):
    root, dest, data, calls = job_fixture
    digest = Q.sha(data)
    J.controls(dest, 'authorize', digest)
    assert J.controls(dest, 'cancel', digest)['status'] == 'CANCELED_UNEXECUTED'
    assert not (root/Q.PENDING).exists() and not calls
    with pytest.raises(RuntimeError, match='BACKUP_REQUEST_ALREADY_EXISTS'):
        J.controls(dest, 'authorize', digest)


def test_claim_before_restore_and_failure_never_retries(job_fixture, monkeypatch):
    root, dest, data, _ = job_fixture
    digest = Q.sha(data)
    J.controls(dest, 'authorize', digest)
    J.controls(dest, 'start', digest)
    monkeypatch.setattr(J, 'old_generations', lambda _: {'old': True})

    def fail(*args, **kwargs):
        assert (root/Q.CLAIM).read_bytes() == data
        assert not (root/Q.PENDING).exists()
        raise RuntimeError('FIXTURE_RESTORE_FAILED')

    monkeypatch.setattr(J.N, '_run_locked', fail)
    with pytest.raises(RuntimeError, match='FIXTURE_RESTORE_FAILED'):
        J.dispatch(dest)
    with pytest.raises(RuntimeError, match='BACKUP_CLAIM_RECONCILIATION_REQUIRED'):
        J.dispatch(dest)
    assert (root/Q.CLAIM).exists() and (root/Q.START).exists()


def test_complete_removes_claim_only_after_terminal_receipt(job_fixture, monkeypatch):
    root, dest, data, _ = job_fixture
    digest = Q.sha(data)
    J.controls(dest, 'authorize', digest)
    J.controls(dest, 'start', digest)
    monkeypatch.setattr(J, 'old_generations', lambda _: {'old': True})
    monkeypatch.setattr(J.N, '_run_locked', lambda *a, **k: Path('restore-fixture.json'))
    result = J.dispatch(dest)
    assert result['status'] == 'DATABASE_RESTORE_VERIFIED'
    terminal = json.loads(next((root/'history').iterdir()).read_bytes())
    assert terminal['request_sha256'] == digest
    assert terminal['rotation_authorized'] is False
    assert not any((root/name).exists() for name in (Q.PENDING, Q.START, Q.CLAIM))
    with pytest.raises(RuntimeError, match='BACKUP_REQUEST_ALREADY_EXISTS'):
        J.controls(dest, 'authorize', digest)


def test_default_blocks_unverified_legacy_rotation(job_fixture):
    root, dest, _, _ = job_fixture
    with pytest.raises(RuntimeError, match='BACKUP_AUTOMATIC_PUBLICATION_NOT_READY'):
        J.dispatch(dest)
    (root/Q.START).write_bytes(b'incomplete')
    with pytest.raises(FileNotFoundError):
        J.dispatch(dest)


@pytest.mark.skipif(os.geteuid() != 0, reason='native root fixture')
def test_private_request_exact_metadata(tmp_path):
    path = tmp_path/'request'
    Q.exclusive(path, b'fixture')
    assert Q.read_private(path) == b'fixture'
    path.chmod(0o644)
    with pytest.raises(RuntimeError, match='BACKUP_REQUEST_METADATA'):
        Q.read_private(path)


def test_binding_rejects_timer_drift(tmp_path):
    root = Path(H.__file__).parent
    for name in (H.SERVICE, H.TIMER, H.LEGACY_SCRIPT):
        (tmp_path/name).write_bytes((root/name).read_bytes())
    (tmp_path/H.TIMER).write_bytes(b'other schedule')
    with pytest.raises(ReleaseBlocked, match='BACKUP_BINDING_DRIFT'):
        H.policy(tmp_path)

def test_budget_requires_actual_evidence_and_conservative_floor():
    value = plan()
    value['budget']['scratch_data_bytes'] = 1000
    value['budget']['candidate_bytes'] = 1000+2*B.MAX_CONFIG_BYTES
    proof = {
        'schema_version': 1, 'release': COMMIT, 'request_id': value['request_id'],
        'observed_utc': NOW.isoformat(), 'method': 'CONSERVATIVE_PHYSICAL_SOURCE_BOUND',
        'source_database_bytes': 1000, 'largest_previous_archive_bytes': 1000,
        'budget': {key: value['budget'][key] for key in Q.BUDGET},
        'reserve_bytes': value['reserve_bytes'],
    }
    evidence = raw(proof)
    value['budget']['evidence_sha256'] = Q.sha(evidence)
    Q.check_budget(value, evidence, database_bytes=1000,
                   previous_archive_bytes=1000, now=NOW)
    for database, archive in ((1001, 1000), (1000, 1001)):
        with pytest.raises(RuntimeError, match='BACKUP_BUDGET_BELOW_MEASURED_FLOOR'):
            Q.check_budget(value, evidence, database_bytes=database,
                           previous_archive_bytes=archive, now=NOW)
    with pytest.raises(RuntimeError, match='BACKUP_BUDGET_EVIDENCE_DIGEST'):
        Q.check_budget(value, evidence+b' ', database_bytes=1000,
                       previous_archive_bytes=1000, now=NOW)
    with pytest.raises(RuntimeError, match='BACKUP_BUDGET_EVIDENCE_STALE'):
        Q.check_budget(value, evidence, database_bytes=1000,
                       previous_archive_bytes=1000, now=NOW+timedelta(minutes=16))
    # Even an exact digest over a small plan is not sufficient admission.
    value['budget']['scratch_data_bytes'] = 999
    proof['budget']['scratch_data_bytes'] = 999
    evidence = raw(proof)
    value['budget']['evidence_sha256'] = Q.sha(evidence)
    with pytest.raises(RuntimeError, match='BACKUP_BUDGET_BELOW_MEASURED_FLOOR'):
        Q.check_budget(value, evidence, database_bytes=1000,
                       previous_archive_bytes=1000, now=NOW)


def test_bounded_trial_is_not_physical_peak_proof():
    value = plan()
    budget = value['budget']
    budget['candidate_bytes'] = 1000+2*B.MAX_CONFIG_BYTES
    budget['margin_bytes'] = Q.MIN_GUARD_MARGIN
    proof = {
        'schema_version': 1, 'release': COMMIT, 'request_id': value['request_id'],
        'observed_utc': NOW.isoformat(), 'method': Q.BOUNDED_METHOD,
        'source_database_bytes': 1000, 'largest_previous_archive_bytes': 1000,
        'budget': {key: budget[key] for key in Q.BUDGET},
        'reserve_bytes': value['reserve_bytes'],
    }
    evidence = raw(proof)
    budget['evidence_sha256'] = Q.sha(evidence)
    assert budget['scratch_data_bytes'] < 1000
    assert Q.check_budget(value, evidence, database_bytes=1000,
                          previous_archive_bytes=1000, now=NOW) == Q.BOUNDED_METHOD
    budget['margin_bytes'] -= 1
    proof['budget']['margin_bytes'] = budget['margin_bytes']
    evidence = raw(proof)
    budget['evidence_sha256'] = Q.sha(evidence)
    with pytest.raises(RuntimeError, match='BACKUP_BOUNDED_GUARD_MARGIN'):
        Q.check_budget(value, evidence, database_bytes=1000,
                       previous_archive_bytes=1000, now=NOW)


def test_known_space_abort_keeps_old_backups_and_allows_next_timer(job_fixture, monkeypatch):
    root, dest, data, _ = job_fixture
    scratch = root/'scratch'
    scratch.mkdir()
    monkeypatch.setattr(J.N, 'SCRATCH', scratch)
    digest = Q.sha(data)
    J.controls(dest, 'authorize', digest)
    J.controls(dest, 'start', digest)
    monkeypatch.setattr(J, 'old_generations', lambda _: {'old': True})

    def fail(*args, **kwargs):
        raise RuntimeError('BACKUP_GUARDED_SPACE_LIMIT')

    monkeypatch.setattr(J.N, '_run_locked', fail)
    with pytest.raises(RuntimeError, match='BACKUP_GUARDED_SPACE_LIMIT'):
        J.dispatch(dest)
    terminal = json.loads(next((root/'history').iterdir()).read_bytes())
    assert terminal['status'] == 'FAILED_BOUNDED_SPACE'
    assert terminal['restore_status'] == 'NOT_VERIFIED'
    assert terminal['rotation_authorized'] is False
    assert not any((root/name).exists() for name in (Q.PENDING, Q.START, Q.CLAIM))
    with pytest.raises(RuntimeError, match='BACKUP_AUTOMATIC_PUBLICATION_NOT_READY'):
        J.dispatch(dest)


def test_space_abort_with_unknown_scratch_retains_claim(job_fixture, monkeypatch):
    root, dest, data, _ = job_fixture
    scratch = root/'scratch'
    scratch.mkdir()
    (scratch/'unknown').touch()
    monkeypatch.setattr(J.N, 'SCRATCH', scratch)
    digest = Q.sha(data)
    J.controls(dest, 'authorize', digest)
    J.controls(dest, 'start', digest)
    monkeypatch.setattr(J, 'old_generations', lambda _: {'old': True})

    def fail(*args, **kwargs):
        raise RuntimeError('BACKUP_GUARDED_SPACE_LIMIT')

    monkeypatch.setattr(J.N, '_run_locked', fail)
    with pytest.raises(RuntimeError, match='BACKUP_RESTORE_STOP_UNKNOWN'):
        J.dispatch(dest)
    assert (root/Q.CLAIM).exists() and (root/Q.START).exists()
    assert not list((root/'history').iterdir())



def test_reuse_is_bound_to_failed_terminal_and_exact_candidate_receipt(tmp_path, monkeypatch):
    root = tmp_path/'component'
    history = root/'history'
    history.mkdir(parents=True)
    backups = tmp_path/'backups'
    candidate = backups/'.candidate-20261210T051747Z'
    candidate.mkdir(parents=True)
    receipt = candidate/'candidate.json'
    receipt.write_bytes(b'fixture candidate')
    receipt.chmod(0o600)
    digest = Q.sha(receipt.read_bytes())
    reuse = {'generation': candidate.name, 'receipt_sha256': digest,
             'previous_request_id': 'd'*32, 'previous_request_sha256': 'e'*64}
    previous = {'request_id': reuse['previous_request_id'],
                'request_sha256': reuse['previous_request_sha256'],
                'status': 'FAILED_RECONCILED', 'restore_status': 'NOT_VERIFIED',
                'rotation_authorized': False, 'scratch_cleanup': 'VERIFIED_EMPTY',
                'candidate_generation': candidate.name, 'candidate_receipt_sha256': digest}
    terminal = history/('rehearsal-'+reuse['previous_request_id']+'.json')
    terminal.write_bytes(raw(previous))
    monkeypatch.setattr(J, 'COMPONENT', root)
    monkeypatch.setattr(B, 'ROOT', backups)
    monkeypatch.setattr(Q, 'read_private', lambda p: p.read_bytes())
    value = plan()
    value.update(schema_version=2, reuse_candidate=reuse, max_seconds=10800)
    checked = Q.parse(raw(value), COMMIT, now=NOW)
    assert J.candidate_for_plan(checked) == candidate
    previous['rotation_authorized'] = True
    terminal.write_bytes(raw(previous))
    with pytest.raises(RuntimeError, match='BACKUP_REUSE_TERMINAL_PROOF'):
        J.candidate_for_plan(checked)
    previous['rotation_authorized'] = False
    terminal.write_bytes(raw(previous))
    receipt.write_bytes(b'drift')
    with pytest.raises(RuntimeError, match='BACKUP_REUSE_RECEIPT_DRIFT'):
        J.candidate_for_plan(checked)


def test_reuse_budget_excludes_already_allocated_archive_but_not_reserve():
    value = plan()
    reuse = {'generation': '.candidate-20261210T051747Z',
             'receipt_sha256': 'd'*64, 'previous_request_id': 'e'*32,
             'previous_request_sha256': 'f'*64}
    value.update(schema_version=2, reuse_candidate=reuse, max_seconds=10800)
    budget = value['budget']
    budget['candidate_bytes'] = 2*B.MAX_CONFIG_BYTES
    budget['margin_bytes'] = Q.MIN_GUARD_MARGIN
    proof = {
        'schema_version': 2, 'release': COMMIT, 'request_id': value['request_id'],
        'observed_utc': NOW.isoformat(), 'method': Q.BOUNDED_METHOD,
        'source_database_bytes': 1000, 'largest_previous_archive_bytes': 1000,
        'budget': {key: budget[key] for key in Q.BUDGET},
        'reserve_bytes': value['reserve_bytes'], 'reuse_candidate': reuse,
    }
    evidence = raw(proof)
    budget['evidence_sha256'] = Q.sha(evidence)
    assert Q.check_budget(Q.parse(raw(value), COMMIT, now=NOW), evidence,
                          database_bytes=1000, previous_archive_bytes=1000,
                          now=NOW) == Q.BOUNDED_METHOD
    assert Q.peak(value) == sum(budget[k] for k in Q.BUDGET)
    proof['reuse_candidate'] = {**reuse, 'receipt_sha256': 'a'*64}
    evidence = raw(proof)
    budget['evidence_sha256'] = Q.sha(evidence)
    with pytest.raises(RuntimeError, match='BACKUP_BUDGET_EVIDENCE_IDENTITY'):
        Q.check_budget(value, evidence, database_bytes=1000,
                       previous_archive_bytes=1000, now=NOW)



def test_file_start_is_short_durable_and_single_attempt(job_fixture, monkeypatch):
    root, dest, data, calls = job_fixture
    digest = Q.sha(data)
    identity = {'release': COMMIT, 'database_request_id': 'b'*32,
                'database_request_sha256': digest, 'candidate': '.candidate-20261210T051747Z',
                'database_receipt_sha256': 'a'*64, 'candidate_receipt_sha256': 'd'*64}
    terminal = root/'history'/('file-rehearsal-'+'b'*32+'.json')
    monkeypatch.setattr(J, 'file_state', lambda *_: (identity, terminal))
    monkeypatch.setattr(J.N, '_filesystem_preflight', lambda *_: None)
    monkeypatch.setattr(J, 'old_generations', lambda _: {'old': True})
    result = J.start_files(dest, digest)
    assert result['status'] == 'FILE_RESTORE_START_REQUESTED'
    assert (root/J.FILE_START).exists() and not (root/J.FILE_CLAIM).exists()
    assert calls == [('start', '--no-block', J.N.PARENT)]
    with pytest.raises(RuntimeError, match='BACKUP_FILE_REHEARSAL_PENDING'):
        J.start_files(dest, digest)
    with pytest.raises(RuntimeError, match='BACKUP_FILE_REHEARSAL_PENDING'):
        J.controls(dest, 'authorize', digest)

    def restore(*args, **kwargs):
        assert (root/J.FILE_CLAIM).exists() and not (root/J.FILE_START).exists()
        return {'status': 'ARCHIVE_FILE_RESTORE_VERIFIED', 'receipt': 'files-fixture.json',
                'receipt_sha256': 'e'*64, 'rotation_authorized': False,
                'full_server_restore': False}

    monkeypatch.setattr(J, 'file_rehearsal', restore)
    assert J.dispatch(dest)['status'] == 'ARCHIVE_FILE_RESTORE_VERIFIED'
    assert json.loads(terminal.read_bytes())['receipt_sha256'] == 'e'*64
    assert not any((root/n).exists() for n in (J.FILE_START, J.FILE_CLAIM))
    with pytest.raises(RuntimeError, match='BACKUP_FILE_REQUEST_ALREADY_CONSUMED'):
        J.start_files(dest, digest)


def test_file_worker_failure_fences_next_start(job_fixture, monkeypatch):
    root, dest, data, _ = job_fixture
    digest = Q.sha(data)
    identity = {'release': COMMIT, 'database_request_sha256': digest}
    terminal = root/'history'/'fixture.json'
    monkeypatch.setattr(J, 'file_state', lambda *_: (identity, terminal))
    monkeypatch.setattr(J.N, '_filesystem_preflight', lambda *_: None)
    monkeypatch.setattr(J, 'old_generations', lambda _: {'old': True})
    J.start_files(dest, digest)

    def fail(*args, **kwargs):
        raise RuntimeError('FIXTURE_FILE_FAILURE')

    monkeypatch.setattr(J, 'file_rehearsal', fail)
    with pytest.raises(RuntimeError, match='FIXTURE_FILE_FAILURE'):
        J.dispatch(dest)
    assert (root/J.FILE_CLAIM).exists() and not terminal.exists()
    with pytest.raises(RuntimeError, match='BACKUP_FILE_CLAIM_RECONCILIATION_REQUIRED'):
        J.dispatch(dest)


def test_expired_file_intent_does_not_run(job_fixture, monkeypatch):
    root, dest, data, _ = job_fixture
    digest = Q.sha(data)
    identity = {'release': COMMIT, 'database_request_sha256': digest}
    terminal = root/'history'/'fixture.json'
    monkeypatch.setattr(J, 'file_state', lambda *_: (identity, terminal))
    (root/J.FILE_START).write_bytes(raw({**identity,
        'not_after_utc': (datetime.now(UTC)-timedelta(seconds=1)).isoformat()}))
    monkeypatch.setattr(J, 'file_rehearsal', lambda *a, **k: pytest.fail('unexpected restore'))
    with pytest.raises(RuntimeError, match='BACKUP_FILE_REQUEST_EXPIRED'):
        J.dispatch(dest)
    assert (root/J.FILE_START).exists() and not (root/J.FILE_CLAIM).exists()



def heap_plan(now=NOW):
    return {'schema_version': 1, 'release': COMMIT, 'request_id': 'd'*32,
            'relation': J.N.HEAP_RELATION,
            'not_after_utc': (now+timedelta(minutes=5)).isoformat()}


@pytest.mark.parametrize('field,bad', [
    ('schema_version', True), ('release', 'd'*40), ('relation', 'runtime.position_mode_states'),
    ('request_id', '../escape'), ('not_after_utc', '2026-12-09T00:00:00+00:00'),
])
def test_heap_request_exact_scope(field, bad):
    value = heap_plan()
    value[field] = bad
    with pytest.raises(RuntimeError, match='SCOPED_HEAP_REQUEST'):
        J.heap_request(raw(value), COMMIT, now=NOW)


def test_scoped_dump_excludes_data_not_schema():
    scope = (('evidence', 'child'), ('evidence', 'parent'))
    inventory = (*scope, ('evidence', 'unrelated'))
    assert J.N.scoped_dump_args(inventory, scope) == ['--exclude-table-data=evidence.unrelated']
    with pytest.raises(RuntimeError, match='SCOPED_HEAP_INVENTORY'):
        J.N.scoped_dump_args(inventory, (('other', 'missing'),))


def test_heap_proof_claim_and_terminal(job_fixture, monkeypatch):
    root, dest, _, calls = job_fixture
    cfg = root/'heap-config'
    data = raw(heap_plan(datetime.now(UTC)))
    cfg.write_bytes(data)
    monkeypatch.setattr(J, 'HEAP_CONFIG', cfg)
    monkeypatch.setattr(B, 'ROOT', root)
    monkeypatch.setattr(J.N, '_filesystem_preflight', lambda *_: None)
    monkeypatch.setattr(J, 'old_generations', lambda _: {'old': True})
    assert J.start_heap_proof(dest, Q.sha(data))['status'] == 'SCOPED_HEAP_START_REQUESTED'
    assert calls == [('start', '--no-block', J.N.PARENT)]
    with pytest.raises(RuntimeError, match='SCOPED_HEAP_PENDING'):
        J.start_heap_proof(dest, Q.sha(data))

    def run(*args, **kwargs):
        assert (root/J.HEAP_CLAIM).read_bytes() == data
        assert not (root/J.HEAP_START).exists()
        return {'status': 'SCOPED_HEAP_RESTORE_VERIFIED',
                'physical_reclaim_authorized': False, 'rotation_authorized': False,
                'full_database_restore': False, 'full_server_restore': False}

    monkeypatch.setattr(J.N, 'scoped_heap_proof', run)
    assert J.dispatch(dest)['status'] == 'SCOPED_HEAP_RESTORE_VERIFIED'
    assert not (root/J.HEAP_CLAIM).exists()
    proof = json.loads(next((root/'history').iterdir()).read_bytes())
    assert proof['request_sha256'] == Q.sha(data)
    with pytest.raises(RuntimeError, match='SCOPED_HEAP_CONSUMED'):
        J.start_heap_proof(dest, Q.sha(data))


def test_heap_failure_preserves_claim(job_fixture, monkeypatch):
    root, dest, _, _ = job_fixture
    cfg = root/'heap-config'
    data = raw(heap_plan(datetime.now(UTC)))
    cfg.write_bytes(data)
    monkeypatch.setattr(J, 'HEAP_CONFIG', cfg)
    monkeypatch.setattr(B, 'ROOT', root)
    monkeypatch.setattr(J.N, '_filesystem_preflight', lambda *_: None)
    monkeypatch.setattr(J, 'old_generations', lambda _: {'old': True})
    J.start_heap_proof(dest, Q.sha(data))
    def fail(*args, **kwargs):
        raise RuntimeError('FIXTURE_SCOPE_FAILURE')
    monkeypatch.setattr(J.N, 'scoped_heap_proof', fail)
    with pytest.raises(RuntimeError, match='FIXTURE_SCOPE_FAILURE'):
        J.dispatch(dest)
    assert (root/J.HEAP_CLAIM).exists()
    with pytest.raises(RuntimeError, match='SCOPED_HEAP_RECONCILIATION_REQUIRED'):
        J.dispatch(dest)
