import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from operations.maintenance.candidate import API
from operations.maintenance.host import GitHub, global_interlock
from operations.maintenance.release_transaction import ReleaseBlocked
from operations.maintenance.storage_retention import entrypoint as entry


def test_legacy_units_are_exact_observed_baseline():
    assert hashlib.sha256(entry.LEGACY_SERVICE).hexdigest() == (
        '8f8473be177ff9b1cba33cbe7427bd9a6eb60711dc5d9c7b41c0e57c02d08783'
    )
    assert hashlib.sha256(entry.LEGACY_TIMER).hexdigest() == (
        '65f985783b5e46fa14ae6b9245c9b3c4ca180cf8b365d38c9f6fd60550f3749e'
    )


@pytest.mark.parametrize('path', ['/user', API + '/../../user', API + '/pulls/1?other=1',
                                  API + '/git/ref/heads/main/extra'])
def test_api_rejects_noncontract_endpoints(path):
    api = GitHub()
    api.opener = MagicMock()
    with pytest.raises(ReleaseBlocked, match='INVALID_GITHUB_PATH'):
        api(path)
    api.opener.open.assert_not_called()


def test_api_gets_fixed_host_and_caches_only_immutable_reads():
    api = GitHub()
    api.opener = MagicMock()
    response = api.opener.open.return_value.__enter__.return_value
    response.status = 200
    response.geturl.side_effect = lambda: api.opener.open.call_args.args[0].full_url
    response.read.return_value = b'{"object": {"sha": "test"}}'
    compare = API + '/compare/' + 'a' * 40 + '...' + 'b' * 40
    assert api(compare)['object']['sha'] == 'test'
    blob = API + '/git/blobs/' + 'a' * 40
    api(blob)
    api(blob)
    api(API + '/git/ref/heads/main')
    api(API + '/git/ref/heads/main')
    assert api.opener.open.call_count == 4
    request = api.opener.open.call_args.args[0]
    assert request.full_url == 'https://api.github.com' + API + '/git/ref/heads/main'
    assert request.get_method() == 'GET' and not request.has_header('Authorization')


def test_api_refuses_changed_response_identity():
    api = GitHub()
    api.opener = MagicMock()
    response = api.opener.open.return_value.__enter__.return_value
    response.status = 200
    response.geturl.return_value = 'https://other.example/'
    with pytest.raises(ReleaseBlocked, match='GITHUB_RESPONSE_IDENTITY'):
        api(API + '/git/ref/heads/main')


@pytest.mark.skipif(os.geteuid() != 0, reason='exact root-owned lock fixture')
def test_interlock_excludes_controller_and_second_installer(tmp_path):
    lock = tmp_path / 'lock'
    lock.touch(mode=0o600)
    manager = MagicMock()
    manager.show.return_value = {'ActiveState': 'activating', 'MainPID': '42',
                                 'ControlPID': '0', 'Job': '12'}
    with pytest.raises(ReleaseBlocked, match='LEGACY_CONTROLLER_ACTIVE'), global_interlock(
            manager, lock):
        pytest.fail('active controller admitted')
    manager.show.return_value = {'ActiveState': 'inactive', 'MainPID': '0',
                                 'ControlPID': '0', 'Job': ''}
    with global_interlock(manager, lock), pytest.raises(
            ReleaseBlocked, match='LEGACY_RELEASE_LOCKED'), global_interlock(manager, lock):
        pytest.fail('concurrent installer admitted')
    with global_interlock(manager, lock):
        pass


def test_main_movement_blocks_before_host_switch(monkeypatch):
    main = 'a' * 40
    monkeypatch.setattr(entry, 'mirror_identity', lambda: (main, True))
    with pytest.raises(ReleaseBlocked, match='MAIN_MOVED'):
        entry.checked_main(lambda _: {'object': {'sha': 'b' * 40}}, main)
    monkeypatch.setattr(entry, 'mirror_identity', lambda: (main, False))
    with pytest.raises(ReleaseBlocked, match='SOURCE_MIRROR_NOT_CURRENT_CLEAN'):
        entry.checked_main(lambda _: {'object': {'sha': main}}, main)


def test_install_is_bound_to_verified_controller_before_actuation(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(entry, 'ROOT', tmp_path)
    monkeypatch.setattr(entry.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(entry.os, 'getegid', lambda: 0)
    monkeypatch.setattr(entry, 'protected_directory', lambda _: None)
    monkeypatch.setattr(entry, 'legacy_preflight', lambda: calls.append('legacy'))
    monkeypatch.setattr(entry, 'GitHub', lambda: object())
    monkeypatch.setattr(entry, 'Systemctl', lambda: object())

    @contextmanager
    def lock(_):
        calls.append('lock')
        yield

    def prepare(api, component, commit, pr, runs, stage):
        calls.append('prepare')
        stage.mkdir()
        (stage / 'SOURCE_PROOF.json').write_text(json.dumps({'tree': 'c' * 40}))
        return SimpleNamespace(reviewed_main=commit, manifest={})

    def fail(*args):
        calls.append('verify_controller')
        raise ReleaseBlocked('CONTROLLER_SOURCE_MISMATCH')

    monkeypatch.setattr(entry, 'global_interlock', lock)
    monkeypatch.setattr(entry, 'prepare', prepare)
    monkeypatch.setattr(entry, 'verify_controller', fail)
    monkeypatch.setattr(entry, 'Rail', lambda *a: pytest.fail('unverified actuator'))
    with pytest.raises(ReleaseBlocked, match='CONTROLLER_SOURCE_MISMATCH'):
        entry.install('a' * 40, 1, {})
    assert calls == ['lock', 'legacy', 'prepare', 'verify_controller']
    assert not list(Path(tmp_path).iterdir())


def test_unsealed_package_is_not_admitted(tmp_path):
    with pytest.raises(RuntimeError, match='CONTROLLER_DIRECTORY_NOT_PROTECTED'):
        entry.check_sealed_package(tmp_path)


def test_stage_legacy_seals_exact_file_manifest(tmp_path):
    files = {entry.SERVICE: entry.LEGACY_SERVICE, entry.TIMER: entry.LEGACY_TIMER}
    files.update({name: name.encode() for name in entry.LEGACY_FILES})
    stage = tmp_path / 'legacy'
    manifest = entry.stage_legacy(stage, files)
    assert manifest['commit'] == entry.LEGACY_COMMIT
    assert set(manifest['files']) == set(files)
    for name, data in files.items():
        assert (stage / name).read_bytes() == data
        assert manifest['files'][name] == {
            'sha256': hashlib.sha256(data).hexdigest(), 'mode': 0o444, 'uid': 0, 'gid': 0}
    with pytest.raises(ReleaseBlocked, match='LEGACY_ARCHIVE_FILE_SET'):
        entry.stage_legacy(tmp_path / 'invalid', {})


@pytest.mark.skipif(os.geteuid() != 0, reason='exact root-owned lock fixture')
def test_terminal_failed_controller_is_not_active_writer(tmp_path):
    lock = tmp_path / 'lock'
    lock.touch(mode=0o600)
    manager = MagicMock()
    state = {'ActiveState': 'failed', 'MainPID': '0', 'ControlPID': '0', 'Job': ''}
    manager.show.return_value = state
    with global_interlock(manager, lock):
        pass
    for key, value in (('MainPID', '42'), ('ControlPID', '43'), ('Job', '12')):
        manager.show.return_value = {**state, key: value}
        with pytest.raises(ReleaseBlocked, match='LEGACY_CONTROLLER_ACTIVE'), global_interlock(
                manager, lock):
            pytest.fail('live or queued writer admitted')

def test_disk_binding_exact_units_and_payload():
    from operations.maintenance.disk_housekeeping import binding
    stage = Path(binding.__file__).parent
    result = binding.policy(stage)
    assert result.actor == 'cripta'
    assert result.fence == binding.FENCE
    assert set(dict(binding.SPEC.files).values()) == {
        'audit.py', 'monitor.py', 'settings.json', 'execution_guard.py',
        binding.SERVICE, binding.TIMER,
    }


def test_disk_binding_refuses_changed_exec(tmp_path):
    from operations.maintenance.disk_housekeeping import binding
    stage = Path(binding.__file__).parent
    for name in (binding.SERVICE, binding.TIMER):
        (tmp_path / name).write_bytes((stage / name).read_bytes())
    unit = tmp_path / binding.SERVICE
    unit.write_bytes(unit.read_bytes().replace(b'/monitor.py', b'/other.py'))
    with pytest.raises(ReleaseBlocked, match='DISK_MONITOR_COMMAND_MISMATCH'):
        binding.policy(tmp_path)


def test_reclaim_readiness_binding_excludes_write_executor():
    from operations.maintenance.disk_housekeeping import readiness_binding as binding
    stage = Path(binding.__file__).parent
    result = binding.policy(stage)
    assert result.actor == 'root' and result.group == 'root'
    assert result.fence == binding.FENCE
    assert 'reclaim_executor.py' not in dict(binding.SPEC.files).values()
    assert binding.preflight_command(stage)[-1] == '--check'


def test_reclaim_controller_binding_is_fixed():
    from operations.maintenance.disk_housekeeping import entrypoint
    assert set(entrypoint.BINDINGS) == {
        'disk_housekeeping', 'disk_reclaim_readiness', 'disk_reclaim_pg_diagnostics',
        'system_backup', 'disk_reclaim',
    }
    assert entrypoint.BINDINGS['disk_housekeeping'].CONFIG != (
        entrypoint.BINDINGS['disk_reclaim_readiness'].CONFIG)


def test_native_pg_binding_and_readiness_have_no_write_executor():
    from operations.maintenance.disk_housekeeping import pg_diagnostics_binding as pg
    from operations.maintenance.disk_housekeeping import readiness_binding as ready
    stage = Path(pg.__file__).parent
    policy = pg.policy(stage)
    assert policy.actor == 'postgres' and policy.group == 'postgres'
    assert policy.fence == pg.FENCE
    assert 'reclaim_executor.py' not in dict(pg.SPEC.files).values()
    assert 'reclaim_executor.py' not in dict(ready.SPEC.files).values()
    assert 'reclaim_diagnostics.py' not in dict(ready.SPEC.files).values()
    assert pg.preflight_command(stage)[-1] == '--check'


def test_review_cli_accepts_exact_installed_generation():
    parser = entry.cli_parser()
    for action in ('recover', 'rollback', 'review'):
        args = parser.parse_args([action, 'a'*40])
        assert args.action == action and args.commit == 'a'*40
    with pytest.raises(SystemExit):
        parser.parse_args(['review'])
    with pytest.raises(SystemExit):
        parser.parse_args(['review', 'a'*40, '--apply'])
    with pytest.raises(SystemExit):
        parser.parse_args(['apply', 'a'*40])


def test_review_cli_dispatches_without_installer_or_rollback(monkeypatch, capsys):
    commit = 'a'*40
    monkeypatch.setattr(entry, 'PACKAGE', Path(entry.__file__).resolve().parents[3])
    monkeypatch.setattr(entry.sys, 'flags', SimpleNamespace(isolated=True, no_site=True))
    monkeypatch.setattr(entry.sys, 'dont_write_bytecode', True)
    monkeypatch.setattr(entry.sys, 'argv', ['entrypoint.py', 'review', commit])
    monkeypatch.setattr(entry, 'install', lambda *a: pytest.fail('unexpected install'))
    monkeypatch.setattr(entry, 'recover_or_rollback', lambda *a: pytest.fail('unexpected recovery'))
    monkeypatch.setattr(entry, 'review_installed', lambda c: {'commit': c, 'authorized': False})
    assert entry.main() == 0
    assert json.loads(capsys.readouterr().out) == {'commit': commit, 'authorized': False}


@pytest.fixture(params=['rolling', 'disk'])
def github_read_controller(request):
    if request.param == 'rolling':
        from operations.maintenance.storage_retention import rolling_entrypoint

        return rolling_entrypoint
    from operations.maintenance.disk_housekeeping import entrypoint as disk

    return disk


def test_maintenance_auth_is_fixed_repository_get_only(monkeypatch, github_read_controller):
    import urllib.request

    rolling = github_read_controller

    # Synthetic token. No host credential or live network access in tests.
    monkeypatch.setattr(rolling, 'read_credential', lambda: 'github_pat_'+'A'*40)
    handler = rolling.RepositoryReadAuthorization()
    request = urllib.request.Request('https://api.github.com'+API+'/git/ref/heads/main')
    assert handler.https_request(request) is request
    assert request.has_header('Authorization')
    assert 'Authorization' in request.unredirected_hdrs
    assert 'Authorization' not in request.headers
    for url, method in [('https://example.com'+API+'/git/ref/heads/main', 'GET'),
                        ('https://api.github.com'+API+'/git/ref/heads/main', 'POST'),
                        ('https://api.github.com/repos/other/repo/git/ref/heads/main', 'GET')]:
        bad = urllib.request.Request(url, method=method)
        with pytest.raises(ReleaseBlocked, match='AUTH_SCOPE'):
            handler.https_request(bad)
        assert not bad.has_header('Authorization')


def test_maintenance_authenticated_api_retains_base_endpoint_guard(
        monkeypatch, github_read_controller):
    rolling = github_read_controller

    monkeypatch.setattr(rolling, 'read_credential', lambda: pytest.fail('invalid endpoint'))
    api = rolling.authenticated_api()
    assert any(isinstance(h, rolling.RepositoryReadAuthorization)
               for h in api.opener.handlers)
    with pytest.raises(ReleaseBlocked, match='INVALID_GITHUB_PATH'):
        api('/user')


def test_maintenance_credential_metadata_and_no_fallback(
        tmp_path, monkeypatch, github_read_controller):
    rolling = github_read_controller

    # Synthetic root fixture; exercise protected file checks without secrets.
    monkeypatch.setattr(rolling, 'credential_directory', lambda _: None)
    monkeypatch.setattr(rolling.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(rolling.os, 'getegid', lambda: 0)
    path = tmp_path/'test.pat'
    monkeypatch.setattr(rolling, 'READ_CREDENTIAL', path)
    with pytest.raises(ReleaseBlocked, match='AUTH_UNAVAILABLE'):
        rolling.read_credential()
    path.write_text('github_pat_'+'A'*40)
    path.chmod(0o644)
    with pytest.raises(ReleaseBlocked, match='AUTH_PERMISSIONS'):
        rolling.read_credential()
    if path.stat().st_uid == path.stat().st_gid == 0:
        path.chmod(0o600)
        assert rolling.read_credential() == 'github_pat_'+'A'*40
        path.write_text('not-a-fine-grained-credential')
        with pytest.raises(ReleaseBlocked, match='AUTH_FORMAT'):
            rolling.read_credential()
    path.unlink()
    path.symlink_to(tmp_path/'absent')
    with pytest.raises(ReleaseBlocked, match='AUTH_UNAVAILABLE'):
        rolling.read_credential()


def test_authenticated_rolling_controller_has_separate_sealed_generation():
    from operations.maintenance.storage_retention import rolling_entrypoint as rolling

    assert str(rolling.PACKAGE) == '/usr/local/libexec/cripta-maintenance/rolling-controller-v2'
    assert rolling.CONTROLLER_FILES[-1].endswith('/storage_retention/rolling_entrypoint.py')


@pytest.mark.parametrize('uid,gid,mode,valid', [
    (0, 109, 0o40750, True),
    (0, 0, 0o40700, True),
    (0, 109, 0o40770, False),
    (0, 110, 0o40750, False),
    (107, 109, 0o40750, False),
    (0, 109, 0o120750, False),
])
def test_maintenance_auth_directory_exact_protected_host_contract(
        monkeypatch, uid, gid, mode, valid, github_read_controller):
    rolling = github_read_controller

    path = Path('/etc/cripta')
    original_lstat = Path.lstat
    original_resolve = Path.resolve
    checked = []

    def lstat(self):
        if self == path:
            return SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=mode)
        return original_lstat(self)

    def resolve(self, *args, **kwargs):
        return path if self == path else original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'lstat', lstat)
    monkeypatch.setattr(Path, 'resolve', resolve)
    monkeypatch.setattr(rolling, 'protected_directory', checked.append)
    monkeypatch.setattr(rolling.pwd, 'getpwnam', lambda _: SimpleNamespace(pw_gid=109))
    if valid:
        rolling.credential_directory(path)
    else:
        with pytest.raises(ReleaseBlocked, match='AUTH_DIRECTORY'):
            rolling.credential_directory(path)
    assert checked == [Path('/etc')]
    with pytest.raises(ReleaseBlocked, match='AUTH_DIRECTORY'):
        rolling.credential_directory(Path('/tmp'))


@pytest.fixture
def sealed_reclaim_cache(tmp_path, monkeypatch):
    """Synthetic local baseline, never reads actual host releases."""
    from operations.maintenance.candidate import REPOSITORY, Component
    from operations.maintenance.disk_housekeeping import entrypoint as disk

    commit = 'a'*40
    spec = Component('disk_reclaim', (
        ('operations/maintenance/one.py', 'one.py'),
        ('operations/maintenance/two.py', 'two.py'),
    ), 'workflow', 'job')
    base = tmp_path/spec.name
    prior = base/'releases'/commit
    prior.mkdir(parents=True)
    source_blobs = {}
    files = {}

    def write(name, data):
        p = prior/name
        p.write_bytes(data)
        p.chmod(0o444)
        files[name] = {'sha256': hashlib.sha256(data).hexdigest(), 'mode': 0o444,
                       'uid': os.geteuid(), 'gid': os.getegid()}

    for source, name in spec.files:
        data = name.encode()
        sha = hashlib.sha1(f'blob {len(data)}\0'.encode()+data,
                           usedforsecurity=False).hexdigest()
        source_blobs[source] = sha
        write(name, data)
    write('SOURCE_PROOF.json', json.dumps({'repository': REPOSITORY,
          'component': spec.name, 'commit': commit, 'source_blobs': source_blobs}).encode())
    prior.chmod(0o555)
    journal = base/'journal.json'
    journal.write_text(json.dumps({'phase': 'COMMITTED', 'installed': commit,
                       'manifest': {'commit': commit, 'files': files}}))
    journal.chmod(0o600)
    (base/'current').symlink_to('releases/'+commit)
    monkeypatch.setattr(disk, 'protected_directory', lambda p: None)
    # Real installed-manifest validation still checks owner, mode, hashes,
    # hardlinks, symlinks and exact file set. Stub only host-specific root
    # ancestors for the unprivileged CI fixture.
    monkeypatch.setattr(disk, 'protected_bytes', lambda p, **kw: p.read_bytes())
    api = GitHub()
    api.opener = MagicMock()
    return disk, spec, api, base, prior, source_blobs


def test_reclaim_cache_preserves_remote_checks_and_avoids_blob_reads(sealed_reclaim_cache):
    from operations.maintenance.candidate import source_files

    disk, spec, api, base, _, shas = sealed_reclaim_cache
    assert disk.seed_reclaim_blobs(api, base.parent, spec) == 2
    # Exact new tree is still obtained independently. Only matching blobs
    # can be reused; the new source bytes use the original API transport.
    changed = b'new-two'
    changed_sha = hashlib.sha1(f'blob {len(changed)}\0'.encode()+changed,
                               usedforsecurity=False).hexdigest()
    tree = 'b'*40
    rows = [{'path': p, 'type': 'blob', 'mode': '100644', 'size': len(data), 'sha': sha}
            for (p, _), data, sha in zip(spec.files, (b'one.py', changed),
                                       (shas[spec.files[0][0]], changed_sha), strict=True)]
    response = api.opener.open.return_value.__enter__.return_value
    response.status = 200
    response.geturl.side_effect = lambda: api.opener.open.call_args.args[0].full_url
    import base64
    response.read.side_effect = [
        json.dumps({'sha': tree, 'truncated': False, 'tree': rows}).encode(),
        json.dumps({'sha': changed_sha, 'size': len(changed), 'encoding': 'base64',
                    'content': base64.b64encode(changed).decode()}).encode(),
    ]
    actual = source_files(api, tree, set(dict(spec.files)))
    assert actual[spec.files[0][0]][1] == b'one.py'
    assert actual[spec.files[1][0]][1] == changed
    assert api.opener.open.call_count == 2
    assert api.opener.open.call_args.args[0].full_url.endswith('/git/blobs/'+changed_sha)


@pytest.mark.parametrize('fault', ['digest', 'pointer', 'pending', 'symlink', 'journal'])
def test_reclaim_cache_refuses_invalid_baseline(sealed_reclaim_cache, fault):
    disk, spec, api, base, prior, _ = sealed_reclaim_cache
    if fault == 'digest':
        target = prior/'two.py'
        target.chmod(0o644)
        target.write_bytes(b'bad')
        target.chmod(0o444)
    elif fault == 'pointer':
        (base/'current').unlink()
        (base/'current').symlink_to('releases/'+'b'*40)
    elif fault == 'pending':
        (base/'deployment.pending').touch()
    elif fault == 'journal':
        (base/'journal.json').chmod(0o644)
    else:
        prior.chmod(0o755)
        (prior/'two.py').unlink()
        (prior/'two.py').symlink_to('one.py')
        prior.chmod(0o555)
    with pytest.raises(ReleaseBlocked):
        disk.seed_reclaim_blobs(api, base.parent, spec)
    assert not api.cache
    api.opener.open.assert_not_called()


def test_reclaim_cache_first_install_and_wrong_component(tmp_path):
    from operations.maintenance.candidate import Component
    from operations.maintenance.disk_housekeeping import entrypoint as disk

    api = GitHub()
    assert disk.seed_reclaim_blobs(api, tmp_path, Component(
        'disk_reclaim', (), 'workflow', 'job')) == 0
    with pytest.raises(ReleaseBlocked, match='BLOB_CACHE_COMPONENT'):
        disk.seed_reclaim_blobs(api, tmp_path, Component(
            'system_backup', (), 'workflow', 'job'))
    assert not api.cache


def test_disk_install_requires_authenticated_api_before_actuation(tmp_path, monkeypatch):
    from operations.maintenance.disk_housekeeping import entrypoint as disk

    monkeypatch.setattr(disk, 'ROOT', tmp_path)
    monkeypatch.setattr(disk.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(disk.os, 'getegid', lambda: 0)
    monkeypatch.setattr(disk, 'protected_directory', lambda _: None)
    monkeypatch.setattr(disk, 'Systemctl', lambda: pytest.fail('unexpected host actuator'))
    monkeypatch.setattr(disk, 'GitHub', lambda: pytest.fail('unexpected anonymous API'))

    def unavailable():
        raise ReleaseBlocked('DISK_GITHUB_AUTH_UNAVAILABLE')

    monkeypatch.setattr(disk, 'authenticated_api', unavailable)
    with pytest.raises(ReleaseBlocked, match='DISK_GITHUB_AUTH_UNAVAILABLE'):
        disk.install('disk_reclaim', 'a'*40, 1, {})
    assert not list(tmp_path.iterdir())


def test_disk_controller_new_seal_preserves_rolling_generation():
    from operations.maintenance.disk_housekeeping import entrypoint as disk

    assert disk.PACKAGE.name == 'first-install-controller-v8'
    assert disk.CONTROLLER_FILES[-1].endswith('/disk_housekeeping/entrypoint.py')
