"""Actual disposable PostgreSQL 16 dump/restore/restart; no production target.

Executed only by the isolated GitHub runner's explicit root test step.
Both source and restored clusters live below a newly allocated temp root,
listen on private Unix sockets only, and are stopped before cleanup.
"""
from __future__ import annotations

import json
import os
import pwd
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from operations.maintenance.storage_retention import archive_evidence as A
from operations.maintenance.storage_retention import rolling_archive as R
from operations.maintenance.storage_retention.state_retention import CAPACITY_TRIGGER_FUNCTION


@pytest.mark.skipif(os.environ.get('CRIPTA_ROLLING_RESTORE_CI') != '1',
                    reason='explicit disposable root CI step only')
def test_real_scoped_restore_and_restart(monkeypatch):
    assert os.environ.get('GITHUB_ACTIONS') == 'true'
    assert os.geteuid() == os.getegid() == 0
    assert (R.PG/'initdb').is_file() and (R.PG/'pg_dump').is_file()
    actor = pwd.getpwnam('postgres')
    base = Path(tempfile.mkdtemp(prefix='cripta-rolling-ci-', dir='/mnt'))
    base.chmod(0o711)
    source = base/'source'
    source.mkdir(mode=0o700)
    os.chown(source, actor.pw_uid, actor.pw_gid)
    sock = source/'socket'
    sock.mkdir(mode=0o700)
    os.chown(sock, actor.pw_uid, actor.pw_gid)
    data = source/'data'
    archive = base/'archive'
    archive.mkdir(mode=0o700)
    scratch = base/'scratch'
    scratch.mkdir(mode=0o711)
    scratch.chmod(0o711)
    target = ('--host='+str(sock), '--port=5432', '--username=postgres')

    def cmd(binary, *args):
        subprocess.run(['/usr/sbin/runuser', '-u', 'postgres', '--',
                        str(R.PG/binary), *args],
                       check=True, capture_output=True, timeout=30, env=R.ENV)

    try:
        cmd('initdb', '-D', str(data), '--username=postgres', '--auth-local=peer',
            '--auth-host=reject', '--encoding=UTF8', '--locale=C.UTF-8')
        cmd('pg_ctl', '-D', str(data), '-l', str(source/'pg.log'), '-w', 'start',
            '-o', f"-p 5432 -k {sock} -c listen_addresses=''")
        cmd('createdb', *target, 'cripta')
        sql = ';'.join('CREATE SCHEMA '+s for s in R.SCHEMAS)+';'
        for table in R.TABLES:
            sql += f'CREATE TABLE {table} (id text PRIMARY KEY, payload jsonb NOT NULL);'
            sql += f"INSERT INTO {table} VALUES ('row',jsonb_build_object('key','text'));"
        sql += CAPACITY_TRIGGER_FUNCTION
        sql += (';CREATE TRIGGER trading_capacity_snapshots_immutable BEFORE DELETE OR UPDATE '
                'ON dispatcher_v2.trading_capacity_snapshots FOR EACH ROW '
                'EXECUTE FUNCTION dispatcher_v2.reject_mutation();')
        cmd('psql', *target, '--dbname=cripta', '-X', '--set=ON_ERROR_STOP=1',
            '--command='+sql)
        monkeypatch.setattr(R, 'PRODUCTION', target)
        monkeypatch.setattr(R, 'archive_root', lambda: archive)
        monkeypatch.setattr(R, 'SCRATCH_ROOT', scratch)
        result = R.renew(maximum_archive_bytes=16*1024**2, reserve_bytes=1024**3,
                         max_seconds=180)
        final = Path(result['directory'])
        proof = json.loads((final/'proof.json').read_bytes())
        assert result['status'] == A.ROLLING_STATUS and proof['restart'] == 'PASS'
        assert set(proof['rows']) == set(R.TABLES)
        assert all(v['rows'] == 1 for v in proof['rows'].values())
        assert not any(scratch.iterdir())
        assert archive.stat().st_mode & 0o777 == 0o700
        assert {p.name for p in final.iterdir()} == {'rolling.dump', 'proof.json'}
        for table in R.TABLES:
            assert R.psql(target, f'SELECT count(*) FROM {table}', actor='postgres') == b'1\n'
    finally:
        if (data/'postmaster.pid').exists():
            cmd('pg_ctl', '-D', str(data), '-w', '-m', 'fast', 'stop')
        # A failure with a surviving restore postmaster must not delete it.
        for pid in scratch.glob('r-*/data/postmaster.pid'):
            cmd('pg_ctl', '-D', str(pid.parent), '-w', '-m', 'fast', 'stop')
        assert not list(base.rglob('postmaster.pid'))
        shutil.rmtree(base)
