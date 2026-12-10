"""Offline archive restoration: exact data, metadata and no link traversal."""
from __future__ import annotations

import io
import os
import tarfile
from pathlib import Path

import pytest

from operations.maintenance.disk_housekeeping import system_backup_candidate as B


def fixture(path: Path, entries):
    with tarfile.open(path, 'w:gz') as tar:
        for name, kind, payload in entries:
            m = tarfile.TarInfo(name)
            m.type = kind
            m.uid, m.gid = os.geteuid(), os.getegid()
            m.mode = 0o750 if kind == tarfile.DIRTYPE else 0o640
            m.mtime = 1700000000
            if kind == tarfile.REGTYPE:
                m.size = len(payload)
                tar.addfile(m, io.BytesIO(payload))
            else:
                if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                    m.linkname = payload.decode()
                tar.addfile(m)


def restore(tmp_path, entries, required=('srv/cripta/a',)):
    archive = tmp_path/'fixture.tar.gz'
    fixture(archive, entries)
    target = tmp_path/'scratch'
    target.mkdir(mode=0o700)
    return target, B.restore_file_tree(archive, target, roots=('srv/cripta',),
                                       required=required, check=lambda: None)


def test_restore_contents_metadata_and_links_without_following(tmp_path):
    entries = [('srv/cripta', tarfile.DIRTYPE, b''),
               ('srv/cripta/a', tarfile.REGTYPE, b'test payload'),
               ('srv/cripta/link', tarfile.SYMTYPE, b'/outside/do-not-follow')]
    target, result = restore(tmp_path, entries)
    assert result['files'] == 1 and result['bytes'] == 12
    assert result['directories'] == result['symlinks'] == 1
    assert result['metadata'] == result['content_readback'] == 'PASS'
    assert result['links_followed'] is False
    assert (target/'srv/cripta/a').read_bytes() == b'test payload'
    assert (target/'srv/cripta/a').stat().st_mode & 0o777 == 0o640
    assert os.readlink(target/'srv/cripta/link') == '/outside/do-not-follow'


@pytest.mark.parametrize('entries', [
    [('../escape', tarfile.REGTYPE, b'bad')],
    [('/srv/cripta/a', tarfile.REGTYPE, b'bad')],
    [('srv/other/a', tarfile.REGTYPE, b'bad')],
    [('srv/cripta/a', tarfile.LNKTYPE, b'/outside')],
    [('srv/cripta/a', tarfile.FIFOTYPE, b'')],
    [('srv/cripta/a', tarfile.SYMTYPE, b'/outside'),
     ('srv/cripta/a/b', tarfile.REGTYPE, b'bad')],
    [('srv/cripta/a/b', tarfile.REGTYPE, b'bad'),
     ('srv/cripta/a', tarfile.SYMTYPE, b'/outside')],
    [('srv/cripta/a', tarfile.REGTYPE, b'first'),
     ('srv/cripta/a', tarfile.REGTYPE, b'duplicate')],
])
def test_unsafe_archive_rejected(tmp_path, entries):
    with pytest.raises(RuntimeError, match='BACKUP_FILE_RESTORE'):
        restore(tmp_path, entries)
    assert not (tmp_path/'escape').exists()


def test_required_file_missing_is_not_verified(tmp_path):
    with pytest.raises(RuntimeError, match='BACKUP_FILE_RESTORE_COVERAGE'):
        restore(tmp_path, [('srv/cripta/b', tarfile.REGTYPE, b'wrong')])
