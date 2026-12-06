import hashlib
import os

import pytest

from operations.maintenance.release_transaction import Rail, ReleaseBlocked


class FakeService:
    def __init__(self):
        self.state = {'release': None, 'enabled': False, 'active': True}
        self.fault = None
        self.calls = []

    def snapshot(self):
        return dict(self.state)

    def quiesce(self, snapshot):
        self.calls.append('quiesce')
        self.state['active'] = False

    def select(self, release, snapshot):
        self.calls.append('select')
        self.state = {**snapshot, 'release': release.name}
        if self.fault == 'reload':
            raise OSError('reload')
        if self.fault == 'crash':
            raise SystemExit(99)

    def verify(self, release, snapshot):
        if self.fault == 'acceptance':
            raise ValueError('acceptance')
        assert self.state['active'] == snapshot['active']
        assert self.state['enabled'] == snapshot['enabled']
        return {'installed': release.name, 'loaded': 'wrong' if self.fault == 'loaded' else None,
                'fence_enforced': self.fault != 'fence'}

    def restore(self, snapshot):
        if self.fault == 'rollback':
            raise OSError('rollback')
        self.state = dict(snapshot)

    def verify_restored(self, snapshot):
        assert self.state == snapshot

    def initial_rollback_snapshot(self, initial, current):
        assert initial['release'] is None
        return {**current, 'release': None}


def candidate(root, letter):
    source = root / letter
    source.mkdir()
    content = letter.encode()
    (source / 'worker.py').write_bytes(content)
    return source, {'commit': letter * 40, 'files': {'worker.py': {
        'sha256': hashlib.sha256(content).hexdigest(), 'mode': 0o444,
        'uid': os.geteuid(), 'gid': os.getegid()}}}


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / 'installed'
    root.mkdir()
    service = FakeService()
    rail = Rail(root, 'retention', service)
    first, second = candidate(tmp_path, 'a'), candidate(tmp_path, 'b')
    rail.install(*first)
    return rail, service, first, second


def test_install_and_explicit_rollback(setup):
    rail, service, first, second = setup
    before = service.snapshot()
    result = rail.install(*second)
    assert result['installed'] == 'b' * 40
    assert result['previous'] == 'a' * 40
    assert result['loaded'] is None
    assert (rail.current / 'worker.py').read_bytes() == b'b'
    assert rail.rollback()['installed'] == 'a' * 40
    assert service.snapshot() == before
    assert len(list(rail.history.glob('*.json'))) == 6


@pytest.mark.parametrize('fault', ['reload', 'acceptance', 'loaded', 'fence'])
def test_rollback_on_service_failure(setup, fault):
    rail, service, _, second = setup
    before = service.snapshot()
    service.fault = fault
    with pytest.raises((ReleaseBlocked, OSError, ValueError)):
        rail.install(*second)
    assert rail._state()['last_outcome'] == 'ROLLED_BACK'
    assert rail._selected() == 'a' * 40
    assert service.snapshot() == before


def test_crash_after_switch_requires_explicit_recovery(setup):
    rail, service, _, second = setup
    service.fault = 'crash'
    with pytest.raises(SystemExit):
        rail.install(*second)
    assert rail._selected() == 'b' * 40
    assert rail._state()['phase'] == 'PENDING'
    with pytest.raises(ReleaseBlocked, match='RECOVERY_REQUIRED'):
        rail.install(*second)
    fresh = Rail(rail.root, 'retention', service)
    assert fresh.recover()['installed'] == 'a' * 40
    assert service.state['active'] is True


def test_rollback_failure_is_durable_and_blocks_retry(setup):
    rail, service, _, second = setup
    service.fault = 'crash'
    with pytest.raises(SystemExit):
        rail.install(*second)
    service.fault = 'rollback'
    with pytest.raises(ReleaseBlocked, match='ROLLBACK_FAILED'):
        rail.recover()
    assert rail._state()['phase'] == 'ROLLBACK_FAILED'
    with pytest.raises(ReleaseBlocked, match='RECOVERY_REQUIRED'):
        rail.install(*second)
    service.fault = None
    assert rail.recover()['installed'] == 'a' * 40


def test_copy_failure_leaves_live_release_unchanged(setup, monkeypatch):
    rail, service, _, second = setup
    def fail(*args):
        raise OSError('copy')
    monkeypatch.setattr('shutil.copyfileobj', fail)
    with pytest.raises(OSError, match='copy'):
        rail.install(*second)
    assert rail._selected() == 'a' * 40
    assert rail._state()['phase'] == 'COMMITTED'
    assert service.state['active']
    with pytest.raises(ReleaseBlocked, match='STAGING_RECONCILIATION_REQUIRED'):
        rail.install(*second)


def test_switch_failure_rolls_back(setup, monkeypatch):
    rail, service, _, second = setup
    original = rail._switch
    def fail(commit):
        if commit == 'b' * 40:
            raise OSError('switch')
        original(commit)
    monkeypatch.setattr(rail, '_switch', fail)
    with pytest.raises(OSError, match='switch'):
        rail.install(*second)
    assert rail._selected() == 'a' * 40
    assert service.state['active']


@pytest.mark.parametrize('fault', ['digest', 'extra', 'symlink', 'hardlink'])
def test_reject_untrusted_candidate(setup, fault):
    rail, _, _, second = setup
    path = second[0] / 'worker.py'
    if fault == 'digest':
        path.write_bytes(b'bad')
    elif fault == 'extra':
        (path.parent / 'unexpected').touch()
    elif fault == 'symlink':
        (path.parent / 'link').symlink_to(path)
    else:
        os.link(path, path.parent / 'hardlink')
    with pytest.raises(ReleaseBlocked):
        rail.install(*second)
    assert rail._selected() == 'a' * 40


def test_one_global_lock(setup):
    rail, service, _, second = setup
    with rail.locked(), pytest.raises(ReleaseBlocked, match='DEPLOY_LOCKED'):
        Rail(rail.root, 'other', service).install(*second)


def test_idempotent_install_no_restart(setup):
    rail, service, first, _ = setup
    calls = list(service.calls)
    state = rail._state()
    assert rail.install(*first) == state
    assert service.calls == calls


def test_empty_unexpected_directory_is_rejected(setup):
    rail, _, _, second = setup
    (second[0] / 'unexpected').mkdir()
    with pytest.raises(ReleaseBlocked, match='CANDIDATE_FILE_SET_MISMATCH'):
        rail.install(*second)


def test_corrupt_previous_release_blocks_rollback(setup):
    rail, service, _, second = setup
    rail.install(*second)
    old = rail.releases / ('a' * 40) / 'worker.py'
    old.chmod(0o644)
    old.write_bytes(b'corrupt')
    calls = list(service.calls)
    with pytest.raises(ReleaseBlocked, match='DIGEST_MISMATCH'):
        rail.rollback()
    assert rail._selected() == 'b' * 40
    assert service.calls == calls


def test_initial_install_preserves_inactive_timer(tmp_path):
    root = tmp_path / 'installed'
    root.mkdir()
    service = FakeService()
    service.state.update(active=False, enabled=False)
    rail = Rail(root, 'retention', service)
    rail.install(*candidate(tmp_path, 'a'))
    assert not service.state['active'] and not service.state['enabled']


def test_real_process_exit_after_switch(setup):
    rail, service, _, second = setup
    pid = os.fork()
    if pid == 0:
        # Abrupt termination skips Python exception/finally handlers.
        service.select = lambda *args: os._exit(73)
        try:
            rail.install(*second)
        except BaseException:
            os._exit(74)
        os._exit(75)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 73
    assert rail._state()['phase'] == 'PENDING'
    assert rail._selected() == 'b' * 40
    assert rail.recover()['installed'] == 'a' * 40


def test_fence_exists_before_any_service_change(setup, monkeypatch):
    rail, service, _, second = setup
    quiesce, select = service.quiesce, service.select
    def guarded_quiesce(snapshot):
        assert rail.fence.is_file()
        assert rail._state()['phase'] == 'PENDING'
        quiesce(snapshot)
    def guarded_select(release, snapshot):
        assert rail.fence.is_file()
        assert rail._state()['phase'] == 'PENDING'
        select(release, snapshot)
    monkeypatch.setattr(service, 'quiesce', guarded_quiesce)
    monkeypatch.setattr(service, 'select', guarded_select)
    rail.install(*second)
    assert not rail.fence.exists()


def test_crash_after_commit_keeps_fence_until_readback(setup, monkeypatch):
    rail, service, _, second = setup
    clear = rail._clear_fence
    def crash(_):
        raise SystemExit(99)
    monkeypatch.setattr(rail, '_clear_fence', crash)
    with pytest.raises(SystemExit):
        rail.install(*second)
    assert rail._state()['phase'] == 'COMMITTED'
    assert rail._selected() == 'b' * 40
    assert rail.fence.is_file()
    with pytest.raises(ReleaseBlocked, match='RECOVERY_REQUIRED'):
        rail.install(*second)
    monkeypatch.setattr(rail, '_clear_fence', clear)
    service.fault = 'loaded'
    with pytest.raises(ReleaseBlocked, match='LOADED_IDENTITY_MISMATCH'):
        rail.recover()
    assert rail.fence.is_file()
    service.fault = None
    assert rail.recover()['installed'] == 'b' * 40
    assert not rail.fence.exists()


@pytest.fixture
def first_migration(tmp_path):
    root = tmp_path / 'installed'
    root.mkdir()
    service = FakeService()
    rail = Rail(root, 'retention', service)
    archive = candidate(tmp_path, 'c')
    first = candidate(tmp_path, 'a')
    rail.install(*first, initial_archive=archive)
    return rail, service


def test_first_success_can_return_to_sealed_legacy(first_migration):
    rail, service = first_migration
    assert (rail.releases / ('c' * 40) / 'worker.py').read_bytes() == b'c'
    service.state['active'] = False
    result = rail.rollback()
    assert result['last_outcome'] == 'INITIAL_BASELINE_RESTORED'
    assert result['installed'] is None and result['previous'] == 'a' * 40
    assert rail._selected() is None and not rail.fence.exists()
    assert service.state == {'release': None, 'enabled': False, 'active': False}
    assert rail.rollback()['installed'] == 'a' * 40
    assert not service.state['active']


def test_corrupt_initial_archive_blocks_rollback(first_migration):
    rail, service = first_migration
    old = rail.releases / ('c' * 40) / 'worker.py'
    old.chmod(0o644)
    old.write_bytes(b'wrong')
    calls = list(service.calls)
    with pytest.raises(ReleaseBlocked, match='DIGEST_MISMATCH'):
        rail.rollback()
    assert rail._selected() == 'a' * 40 and service.calls == calls


def test_initial_rollback_interruption_restores_installed_candidate(first_migration, monkeypatch):
    rail, service = first_migration
    restore = service.restore
    def crash(snapshot):
        if snapshot['release'] is None:
            raise SystemExit(77)
        restore(snapshot)
    monkeypatch.setattr(service, 'restore', crash)
    with pytest.raises(SystemExit):
        rail.rollback()
    assert rail._selected() is None and rail.fence.is_file()
    assert rail._state()['phase'] == 'PENDING'
    assert rail.recover()['installed'] == 'a' * 40
    assert service.state['release'] == 'a' * 40 and not rail.fence.exists()


def test_initial_rollback_commit_before_fence_clear(first_migration, monkeypatch):
    rail, _ = first_migration
    clear = rail._clear_fence
    def crash(_):
        raise SystemExit(77)
    monkeypatch.setattr(rail, '_clear_fence', crash)
    with pytest.raises(SystemExit):
        rail.rollback()
    assert rail._state()['last_outcome'] == 'INITIAL_BASELINE_RESTORED'
    assert rail.fence.is_file()
    monkeypatch.setattr(rail, '_clear_fence', clear)
    assert rail.recover()['installed'] is None
    assert not rail.fence.exists()
