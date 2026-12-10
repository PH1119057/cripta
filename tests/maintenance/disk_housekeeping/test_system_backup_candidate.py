from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest

from operations.maintenance.disk_housekeeping import system_backup_candidate as B

STAMP = '20261210T000000Z'
SUB = 'etc/cripta/credentials/bybit-sub-fixture.cred'


def fixture(tmp_path: Path):
    root = tmp_path/'backups'
    config = tmp_path/'config'
    root.mkdir()
    config.mkdir()
    for stamp in ('20261208T000000Z', '20261209T000000Z'):
        path = root/stamp
        path.mkdir()
        (path/'protected').write_bytes(b'old generation')
    names = sorted(B.REQUIRED | {SUB})
    for name in names:
        path = config/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fixture only')
        path.chmod(0o600)
    return root, config, names


def fake_capture(path: Path):
    for name in B.FILES[:-1]:
        target = path/name
        target.write_bytes(b'fixture '+name.encode())
        target.chmod(0o600)


def test_candidate_preserves_old_backups_and_does_not_authorize_rotation(tmp_path):
    root, config, names = fixture(tmp_path)
    dest = B.prepare_candidate(root, config, names, fake_capture, stamp=STAMP)
    receipt = json.loads((dest/'candidate.json').read_bytes())
    assert receipt['status'] == 'CANDIDATE_BYTES_VERIFIED'
    assert receipt['restore_status'] == 'NOT_VERIFIED'
    assert receipt['rotation_authorized'] is False
    assert set(receipt['files']) == set(B.FILES)
    assert B.verify_recorded_candidate(dest, names) == receipt
    assert dest.name == '.candidate-'+STAMP
    assert len(list(root.glob('20*'))) == 2
    assert all((d/'protected').read_bytes() == b'old generation' for d in root.glob('20*'))
    with tarfile.open(dest/'configuration.tar.gz', 'r:gz') as archive:
        assert sorted(archive.getnames()) == names
        assert archive.getmember(SUB).mode == 0o600
    with pytest.raises(FileExistsError):
        B.prepare_candidate(root, config, names, fake_capture, stamp=STAMP)


@pytest.mark.parametrize('missing', [
    SUB, 'etc/postgresql/16/main/postgresql.conf',
    'etc/systemd/system/cripta-state-retention.service',
])
def test_missing_required_config_refused_before_capture(tmp_path, missing):
    root, config, names = fixture(tmp_path)
    with pytest.raises(RuntimeError, match='BACKUP_.*MISSING'):
        B.prepare_candidate(root, config, [n for n in names if n != missing],
                            fake_capture, stamp=STAMP)
    assert not list(root.glob('.candidate-*'))


def test_missing_globals_does_not_publish_receipt(tmp_path):
    root, config, names = fixture(tmp_path)

    def incomplete(path):
        fake_capture(path)
        (path/'globals.sql').unlink()

    with pytest.raises(FileNotFoundError):
        B.prepare_candidate(root, config, names, incomplete, stamp=STAMP)
    assert not (root/('.candidate-'+STAMP)/'candidate.json').exists()
    assert len(list(root.glob('20*'))) == 2


def test_config_symlink_rejected_and_originals_preserved(tmp_path):
    root, config, names = fixture(tmp_path)
    path = config/SUB
    path.unlink()
    path.symlink_to(config/'etc/fstab')
    with pytest.raises(RuntimeError, match='BACKUP_CONFIG_SYMLINK_REVIEW'):
        B.prepare_candidate(root, config, names, fake_capture, stamp=STAMP)
    assert len(list(root.glob('20*'))) == 2


def test_file_tamper_changes_receipt(tmp_path):
    root, config, names = fixture(tmp_path)
    dest = B.prepare_candidate(root, config, names, fake_capture, stamp=STAMP)
    before = json.loads((dest/'candidate.json').read_bytes())
    (dest/'globals.sql').write_bytes(b'changed')
    assert B.verify_candidate(dest, names)['files'] != before['files']
    with pytest.raises(RuntimeError, match='BACKUP_RECEIPT_MISMATCH'):
        B.verify_recorded_candidate(dest, names)


def test_inventory_rejects_path_escape_and_unreviewed_roots(tmp_path):
    _, _, names = fixture(tmp_path)
    for invalid in ('etc/cripta/../shadow', '/etc/shadow', 'etc/cripta/*', 'var/log/syslog'):
        with pytest.raises(RuntimeError, match='BACKUP_CONFIG_PATH'):
            B.checked_inventory([*names, invalid])
