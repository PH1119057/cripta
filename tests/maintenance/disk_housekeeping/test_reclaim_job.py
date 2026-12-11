"""Coordinator crash integration: fixtures never authorize production."""
import json
from dataclasses import asdict
from pathlib import Path

import pytest
from test_reclaim_binding import admission, baseline

from operations.maintenance.disk_housekeeping import reclaim_job as J
from operations.maintenance.disk_housekeeping import reclaim_space as S
from operations.maintenance.disk_housekeeping.reclaim_journal import Journal


def test_frozen_observation_survives_recovery_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(J, 'ROOT', tmp_path)
    monkeypatch.setattr(J, 'no_native_workers', lambda: None)
    (tmp_path/'history').mkdir()
    root = tmp_path/'attempts'
    root.mkdir(mode=0o700)
    a = admission()
    request = {'request_id': a.request_id, 'target': asdict(a.target)}
    start = (S.Volume(1, 4*S.GIB), S.Volume(2, 10*S.GIB))
    monkeypatch.setattr(S, 'read_volumes', lambda: start)
    monkeypatch.setattr(J, 'record', lambda p, v: p.write_text(json.dumps(v)))
    monkeypatch.setattr(J, 'protected_json', lambda p: json.loads(p.read_text()))
    calls = []

    class Window:
        marker = tmp_path/'marker'
        record = tmp_path/'window'
        terminal = tmp_path/'terminal'
        original: dict = {}

        def check(self):
            assert self.marker.exists()

        def recover(self):
            assert (tmp_path/'history'/('observation-'+a.request_id+'.json')).exists()
            if not self.terminal.exists():
                self.terminal.touch()
                self.marker.unlink()
                calls.append('crash')
                raise RuntimeError('simulated interruption')
            return {'status': 'ORIGINAL_UNIT_LIVENESS_RESTORED'}

    w = Window()
    w.marker.touch()
    w.record.write_text(json.dumps({'before': {}}))
    observed = {'status': 'REWRITE_IDENTITY_OBSERVED',
                'actual': {**baseline(), 'relfilenode': a.target.relfilenode+1},
                'retry_authorized': False, 'physical_reclaim_verified': False}

    def observe(*args):
        calls.append('observe')
        return observed

    monkeypatch.setattr(J.N, 'run_read_only', observe)
    with Journal(root).locked() as journal:
        journal.begin(a.request_id, a.release, a.sha256, baseline())
        with pytest.raises(RuntimeError, match='simulated interruption'):
            J.finish_window(Path('/fixture'), request, w, journal, start, None)
        assert journal.pending() == (a.request_id,)
        result = J.finish_window(Path('/fixture'), request, w, journal, start, None)
        assert result['status'] == 'REWRITE_IDENTITY_OBSERVED'
        assert not journal.pending()
        assert calls == ['observe', 'crash']



def test_installed_payload_import_closure(tmp_path):
    import shutil
    import subprocess
    import sys

    from operations.maintenance.disk_housekeeping import reclaim_job_binding as binding

    source = Path(binding.__file__).resolve().parents[3]
    payload = tmp_path/'payload'
    for src, dst in binding.SPEC.files:
        target = payload/dst
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source/src, target)
    result = subprocess.run(
        [sys.executable, '-I', '-B', '-c',
         'import sys; sys.path.insert(0,sys.argv[1]); '
         'from operations.maintenance.disk_housekeeping import reclaim_job, reclaim_native; '
         'print(reclaim_job.__file__); print(reclaim_native.__file__)', str(payload)],
        cwd=tmp_path, capture_output=True, text=True, timeout=20, check=True)
    assert all(str(payload) in row for row in result.stdout.splitlines())
    assert len(result.stdout.splitlines()) == 2


@pytest.mark.parametrize(('stage', 'object_name'), [
    ('UNIT_FRAGMENT', 'cripta-test.service'),
    ('UNIT_DROPIN', '99-release.conf'),
    ('COMPONENT_DIRECTORY', 'fixture'),
    ('COMPONENT_MANIFEST', 'COMPONENT_MANIFEST.json'),
    ('LOADED_PROCESS_CWD', '123'),
    ('ROOT_SCRIPT', 'fixture.py'),
])
def test_unit_missing_context_fails_closed(monkeypatch, stage, object_name):
    unit = 'cripta-test.service'
    cwd = '/srv/cripta/components/test/releases/fixture'
    fragment = '/etc/systemd/system/'+unit
    dropin = fragment+'.d/99-release.conf'
    script = '/usr/local/libexec/cripta-test/fixture.py'
    monkeypatch.setattr(J.F, 'command', lambda *args: '\n'.join((
        'FragmentPath='+fragment, 'DropInPaths='+dropin,
        'WorkingDirectory='+cwd, 'MainPID=123', 'ExecStart=fixture')))
    monkeypatch.setattr(J, 'loaded_commands', lambda _: ['/usr/bin/python3 '+script])

    def missing():
        raise FileNotFoundError('PRIVATE_EXCEPTION_TEXT')

    def read(p):
        if ((stage == 'UNIT_FRAGMENT' and str(p) == fragment)
                or (stage == 'UNIT_DROPIN' and str(p) == dropin)
                or (stage == 'ROOT_SCRIPT' and str(p) == script)):
            missing()
        return b'fixture'

    monkeypatch.setattr(J, 'protected_bytes', read)
    monkeypatch.setattr(J.C, 'component_directory',
                        lambda _: missing() if stage == 'COMPONENT_DIRECTORY' else None)
    monkeypatch.setattr(J.C, 'source_hash',
                        lambda _: missing() if stage == 'COMPONENT_MANIFEST' else 'hash')
    monkeypatch.setattr(J.os, 'readlink',
                        lambda _: missing() if stage == 'LOADED_PROCESS_CWD' else cwd)

    with pytest.raises(J.MissingObject) as caught:
        J.unit_identity(unit)
    report = J.failure_result(caught.value)
    assert report == {'status': 'HEAP_JOB_BLOCKED', 'reason': 'HEAP_JOB_MISSING_OBJECT',
                      'completion_verified': False, 'missing_context': {
                          'stage': stage, 'unit': unit, 'object': object_name}}
    assert 'PRIVATE_EXCEPTION_TEXT' not in json.dumps(report)


def test_missing_context_does_not_weaken_other_failures():
    with pytest.raises(PermissionError), J.missing_context('UNIT_FRAGMENT', 'cripta-test.service'):
        raise PermissionError('fixture')
    assert J.failure_result(RuntimeError('HEAP_JOB_CONSUMER_DRIFT')) == {
        'status': 'HEAP_JOB_BLOCKED', 'reason': 'HEAP_JOB_CONSUMER_DRIFT',
        'completion_verified': False}


def test_missing_context_keeps_innermost_phase():
    with (pytest.raises(J.MissingObject) as caught,
          J.missing_context('PREVIEW_INTERLOCK'),
          J.missing_context('PREVIEW_INSPECT')):
        raise FileNotFoundError('fixture')
    assert caught.value.details == {'stage': 'PREVIEW_INSPECT'}


@pytest.mark.parametrize(('component', 'name'), [
    ('gateway', 'GATEWAY_COMPONENT_MANIFEST.json'),
    ('exit', 'EXIT_COMPONENT_PREPARED.json'),
    ('market_source', 'COMPONENT_SOURCE_MANIFEST.json'),
    ('private_runtime', 'COMPONENT_MANIFEST.json'),
])
def test_inventory_uses_exact_provider_marker(monkeypatch, component, name):
    unit = 'cripta-test.service'
    root = Path('/srv/cripta/components')/component/'releases'/('a'*40)
    monkeypatch.setattr(J.F, 'command', lambda *args: '\n'.join((
        'FragmentPath=/etc/systemd/system/'+unit, 'DropInPaths=',
        'WorkingDirectory='+str(root), 'MainPID=123', 'ExecStart=')))
    monkeypatch.setattr(J, 'protected_bytes', lambda _: b'unit')
    monkeypatch.setattr(J.C, 'component_directory', lambda p: None)
    monkeypatch.setattr(J.os, 'readlink', lambda _: str(root))
    reads = []

    def source_hash(p):
        reads.append(p)
        assert p == root/name
        return 'a'*64

    monkeypatch.setattr(J.C, 'source_hash', source_hash)
    assert J.unit_identity(unit)['manifest_sha256'] == 'a'*64
    assert reads == [root/name]

    def absent(p):
        reads.append(p)
        raise FileNotFoundError('fixture')

    monkeypatch.setattr(J.C, 'source_hash', absent)
    with pytest.raises(J.MissingObject) as caught:
        J.unit_identity(unit)
    assert caught.value.details == {'stage': 'COMPONENT_MANIFEST', 'unit': unit, 'object': name}
    assert reads == [root/name, root/name]  # no alternate-marker fallback


def test_inventory_preserves_all_systemd_execstart_commands(monkeypatch):
    scripts = [
        '/usr/local/libexec/cripta-test/first.py',
        '/usr/local/libexec/cripta-test/second.py',
        '/usr/local/libexec/cripta-test/third.py',
    ]
    commands = ['/usr/bin/python3 '+p for p in scripts]
    records = ['ExecStart={ path=/usr/bin/python3 ; argv[]='+cmd
               +' ; ignore_errors=no ; pid=0 ; }' for cmd in commands]
    monkeypatch.setattr(J.F, 'command', lambda *args: '\n'.join((
        'FragmentPath=/etc/systemd/system/cripta-test.service', 'DropInPaths=',
        'WorkingDirectory=', 'MainPID=0', *records)))
    monkeypatch.setattr(J, 'protected_bytes', lambda p: str(p).encode())
    identity = J.unit_identity('cripta-test.service')
    assert identity['exec_start'] == commands
    assert set(identity['root_scripts']) == set(scripts)


@pytest.mark.parametrize('modern', [False, True])
def test_signed_client_uses_common_no_argument_abi(monkeypatch, capsys, modern):
    import sys
    import types

    module = types.ModuleType('component_release_exit_signed_preflight')
    expected = {'state': 'fixture-read-only'}

    def legacy():
        return expected

    def newer(*, proof_timeout=8.0, parallel_accounts=False):
        assert proof_timeout == 8.0 and parallel_accounts is False
        return expected

    module.collect_current_signed_exit_preflight_once = newer if modern else legacy
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec(J.SIGNED_SOURCE, {})
    assert json.loads(capsys.readouterr().out) == expected


def test_primary_failure_is_preserved_and_sanitized(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(J, 'record', lambda p, v: p.write_text(json.dumps(v)))
    rid = 'a'*32
    J.record_primary_failure(tmp_path, rid, 'FROZEN_DIAGNOSTICS',
                             RuntimeError('HEAP_JOB_DIAGNOSTICS'))
    expected = {'request_id': rid, 'stage': 'FROZEN_DIAGNOSTICS',
                'status': 'HEAP_JOB_BLOCKED', 'reason': 'HEAP_JOB_DIAGNOSTICS',
                'completion_verified': False}
    assert json.loads(capsys.readouterr().out) == expected
    assert json.loads((tmp_path/('failure-'+rid+'.json')).read_text()) == expected


def test_second_exact_request_binds_dependency_review_to_same_target():
    from datetime import UTC, datetime, timedelta

    a = admission()
    dep = {'relation': S.SECOND_RELATION, 'units': {}, 'external_writer_review_sha256': '1'*64}
    request = {'owner': J.OWNER, 'request_id': a.request_id, 'release': a.release,
               'target': {'relation': S.SECOND_RELATION, 'table_oid': 4678022,
                          'relfilenode': 5652786, 'current_bytes': 1118347264},
               'not_after_utc': (datetime.now(UTC)+timedelta(minutes=5)).isoformat(),
               'review': {'dependency_review_sha256': J.B.digest(dep)},
               'dependencies': dep,
               'peak_review': {'relation_copy_bytes': 1118347264,
                               'additional_wal_bytes': 1118347264,
                               'sort_bytes': 128*S.MIB, 'unobserved_growth_bytes': 256*S.MIB}}
    path = Path(a.release)
    assert J.validate_request(path, request, fresh=True) == request
    dep['relation'] = S.RELATION
    request['review']['dependency_review_sha256'] = J.B.digest(dep)
    for fresh in (True, False):
        with pytest.raises(RuntimeError, match='HEAP_JOB_TARGET'):
            J.validate_request(path, request, fresh=fresh)


def test_legacy_backup_payload_import_closure(tmp_path):
    import shutil
    import subprocess
    import sys

    from operations.maintenance.disk_housekeeping import system_backup_binding as binding

    source = Path(binding.__file__).resolve().parents[3]
    payload = tmp_path/'payload'
    for src, dst in binding.SPEC.files:
        target = payload/dst
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source/src, target)
    result = subprocess.run(
        [sys.executable, '-I', '-B', '-c',
         'import sys; sys.path.insert(0,sys.argv[1]); '
         'from operations.maintenance.disk_housekeeping import system_backup_native as N; '
         'assert N.heap_scope_limit(N.HEAP_RELATION) == 1024**3; '
         'assert N.heap_scope(N.HEAP_RELATION) == N.HEAP_SCOPE; print(N.__file__)',
         str(payload)], cwd=tmp_path, capture_output=True, text=True, timeout=20, check=True)
    assert str(payload) in result.stdout


def test_third_inspect_uses_only_exact_read_only_group(monkeypatch):
    calls = []

    def read(path, job):
        calls.append(job)
        return {'complete': True, 'group': 'native_source',
                'local_financial': {'status': 'LOCAL_GATES_ZERO'}}

    monkeypatch.setattr(J.N, 'run_read_only', read)
    assert J.inspect(Path('/fixture'), S.THIRD_RELATION)['group'] == 'native_source'
    assert calls == [{'release': 'fixture', 'action': 'inspect', 'relation': S.THIRD_RELATION}]
    with pytest.raises(RuntimeError, match='HEAP_JOB_TARGET'):
        J.inspect(Path('/fixture'), 'analytics.native_public_trade_events')
    assert len(calls) == 1


@pytest.mark.parametrize('drift', [False, True])
def test_third_frozen_scope_reconciliation_before_recovery(tmp_path, monkeypatch, drift):
    from dataclasses import replace

    monkeypatch.setattr(J, 'ROOT', tmp_path)
    monkeypatch.setattr(J, 'no_native_workers', lambda: None)
    (tmp_path/'history').mkdir()
    root = tmp_path/'attempts'
    root.mkdir(mode=0o700)
    a = admission()
    target = replace(a.target, relation=S.THIRD_RELATION)
    a = replace(a, target=target)
    original = {**baseline(), 'relation': S.THIRD_RELATION}
    request = {'request_id': a.request_id, 'target': asdict(target)}
    start = (S.Volume(1, 5*S.GIB), S.Volume(2, 15*S.GIB))
    monkeypatch.setattr(S, 'read_volumes', lambda: start)
    monkeypatch.setattr(J, 'record', lambda p, v: p.write_text(json.dumps(v)))
    monkeypatch.setattr(J, 'protected_json', lambda p: json.loads(p.read_text()))
    monkeypatch.setattr(J.A, 'verify_heap_archive', lambda *args, **kw: {'fixture': True})
    calls = []
    matched = ['.'.join(x) for x in J.A.heap_scope(S.THIRD_RELATION)]

    class Window:
        marker = tmp_path/'marker'
        record = tmp_path/'window'
        terminal = tmp_path/'terminal'
        original: dict = {}

        def check(self):
            assert self.marker.exists()

        def recover(self):
            calls.append('recover')
            assert (tmp_path/'history'/('observation-'+a.request_id+'.json')).exists()
            return {'status': 'ORIGINAL_UNIT_LIVENESS_RESTORED'}

    w = Window()
    w.marker.touch()
    w.record.write_text(json.dumps({'before': {}}))

    def read(path, job):
        calls.append(job['action'])
        if job['action'] == 'observe':
            return {'status': 'REWRITE_IDENTITY_OBSERVED',
                    'actual': {**original, 'relfilenode': target.relfilenode+1},
                    'retry_authorized': False, 'physical_reclaim_verified': False}
        assert job['action'] == 'compare'
        return {'status': 'SCOPED_LIVE_DRIFT' if drift else 'SCOPED_LIVE_EQUAL',
                'matched': matched[1:] if drift else matched,
                'drifted': matched[:1] if drift else []}

    monkeypatch.setattr(J.N, 'run_read_only', read)
    with Journal(root).locked() as journal:
        journal.begin(a.request_id, a.release, a.sha256, original)
        if drift:
            with pytest.raises(RuntimeError, match='HEAP_JOB_PRESERVATION_UNKNOWN'):
                J.finish_window(Path(a.release), request, w, journal, start, None)
            assert journal.pending() == (a.request_id,)
            assert calls == ['observe', 'compare']
        else:
            result = J.finish_window(Path(a.release), request, w, journal, start, None)
            assert result['scope_comparison']['matched'] == matched
            assert calls == ['observe', 'compare', 'recover']
            assert not journal.pending()
