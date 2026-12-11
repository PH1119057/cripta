from __future__ import annotations

import json
import os
import re
import subprocess
import tarfile
import time
from pathlib import Path

import pytest

from operations.maintenance.disk_housekeeping import system_backup_candidate as B
from operations.maintenance.disk_housekeeping import system_backup_restore as R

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



def publication_fixture(tmp_path):
    import hashlib
    from datetime import UTC, datetime

    root, config, names = fixture(tmp_path)
    started = datetime.now(UTC).replace(microsecond=0)
    stamp = started.strftime('%Y%m%dT%H%M%SZ')
    candidate = B.prepare_candidate(root, config, names, fake_capture, stamp=stamp)
    now = datetime.now(UTC)
    archive = B.verify_recorded_candidate(candidate, names)['files']
    db = {'status': 'DATABASE_RESTORE_VERIFIED', 'candidate_origin': 'FRESH_CAPTURE',
          'generation': candidate.name, 'archive': archive, 'restart': 'PASS',
          'scratch_cleanup': 'PASS', 'production_write': False,
          'rotation_authorized': False, 'full_server_restore': False,
          'catalog_sha256': 'a'*64, 'roles_sha256': 'b'*64,
          'tables': {'runtime.fixture': {'rows': 1, 'sum256': 'c'*64,
                                         'sum_square256': 'd'*64}},
          'verified_at': now.isoformat()}
    raw = json.dumps(db).encode()
    project = {'files': 1, 'content_readback': 'PASS', 'metadata': 'PASS',
               'tree_sha256': 'e'*64, 'links_followed': False}
    files = {'status': 'ARCHIVE_FILE_RESTORE_VERIFIED',
             'generation': candidate.name, 'archive': archive,
             'database_receipt_sha256': hashlib.sha256(raw).hexdigest(),
             'release': 'f'*40, 'request_id': '1'*32, 'request_sha256': '2'*64,
             'scratch_cleanup': 'PASS', 'rotation_authorized': False,
             'full_server_restore': False, 'restored_code_executed': False,
             'project': project,
             'configuration': {**project, 'files': len(names), 'symlinks': 0},
             'verified_at': now.isoformat()}

    return root, names, candidate, started, now, db, raw, files


def test_publication_evidence_binds_fresh_capture_and_both_restores(tmp_path):
    from datetime import timedelta

    root, names, candidate, started, now, db, raw, files = publication_fixture(tmp_path)
    project = files['project']

    def check(db_raw=raw, file_proof=None, **kwargs):
        args = {'release': 'f'*40, 'request_id': '1'*32, 'request_sha256': '2'*64,
                'started_at': started, 'now': now}
        args.update(kwargs)
        return B.publication_evidence(
            candidate, names, database_raw=db_raw,
            files_raw=json.dumps(files if file_proof is None else file_proof).encode(),
            **args)

    result = check()
    assert result['status'] == 'PUBLICATION_EVIDENCE_VERIFIED'
    assert result['publication_authorized'] is result['rotation_authorized'] is False
    assert result['table_count'] == 1 and result['configuration_count'] == len(names)
    for field, value in (('candidate_origin', 'REUSED_VERIFIED_BYTES'),
                         ('restart', 'FAIL'), ('production_write', True)):
        changed = json.dumps({**db, field: value}).encode()
        with pytest.raises(RuntimeError, match='BACKUP_PUBLICATION_DATABASE_PROOF'):
            check(db_raw=changed)
    for field, value in (('database_receipt_sha256', '0'*64), ('release', '0'*40),
                         ('request_sha256', '0'*64), ('restored_code_executed', True)):
        with pytest.raises(RuntimeError, match='BACKUP_PUBLICATION_FILE_PROOF'):
            check(file_proof={**files, field: value})
    with pytest.raises(RuntimeError, match='BACKUP_PUBLICATION_STALE_CAPTURE'):
        check(started_at=started+timedelta(seconds=1), now=now+timedelta(seconds=2))
    with pytest.raises(RuntimeError, match='BACKUP_PUBLICATION_CONFIG_COVERAGE'):
        check(file_proof={**files, 'configuration': {**project, 'files': 1, 'symlinks': 0}})
    (candidate/'globals.sql').write_bytes(b'drift')
    with pytest.raises(RuntimeError, match='BACKUP_RECEIPT_MISMATCH'):
        check()
    assert len(list(root.glob('20*'))) == 2
    assert all((d/'protected').read_bytes() == b'old generation' for d in root.glob('20*'))



def staged_publication(tmp_path):
    root, names, candidate, started, now, _, raw, files = publication_fixture(tmp_path)
    root.chmod(0o700)
    for path in root.glob('20*'):
        path.chmod(0o700)
        (path/'protected').unlink()
        for name in B.LEGACY_ARCHIVES:
            B.publication_write(path/name, ('old '+path.name+name).encode())
        B.publication_write(path/'manifest.json', B.publication_json({
            'database': 'cripta', 'created_at_utc': path.name}))
        sums = ''.join(f"{B.file_receipt(path/n)['sha256']}  {n}\n"
                       for n in sorted(B.LEGACY_ARCHIVES))
        B.publication_write(path/'SHA256SUMS', sums.encode())
    stamp = candidate.name.removeprefix('.candidate-')
    B.publication_write(root/('restore-'+stamp+'.json'), raw)
    B.publication_write(root/('files-'+stamp+'.json'), json.dumps(files).encode())
    plan = B.publication_plan(
        root, candidate, names, database_raw=raw, files_raw=json.dumps(files).encode(),
        release='f'*40, request_id='1'*32, request_sha256='2'*64,
        started_at=started, now=now, deadline=time.monotonic()+60)
    return root, candidate, plan


def test_publication_two_generations_and_exact_manifest(tmp_path):
    root, candidate, plan = staged_publication(tmp_path)
    assert len(list(root.glob('20*'))) == 2
    result = B.publication_reconcile(root, deadline=time.monotonic()+60)
    final = root/plan['generation']
    assert result['status'] == 'PUBLICATION_COMMITTED'
    assert not candidate.exists()
    assert sorted(p.name for p in root.glob('20*')) == result['retained']
    assert B.generation_receipt(final, deadline=time.monotonic()+60) == (
        B.publication_expected(plan))
    assert not (root/B.PUBLICATION_PENDING).exists()
    assert json.loads((root/('.publication-'+plan['generation']+'.json')).read_bytes()) == plan


def test_publication_recovers_after_rename_before_retirement(tmp_path, monkeypatch):
    root, candidate, plan = staged_publication(tmp_path)
    old = sorted(plan['previous'])
    real = B.generation_receipt

    def interrupt(path, *, deadline):
        if path.name == plan['generation']:
            raise OSError('simulated interruption after publish')
        return real(path, deadline=deadline)

    with monkeypatch.context() as patch:
        patch.setattr(B, 'generation_receipt', interrupt)
        with pytest.raises(OSError, match='simulated interruption'):
            B.publication_reconcile(root, deadline=time.monotonic()+60)
    assert not candidate.exists()
    assert len(list(root.glob('20*'))) == 3
    assert all(real(root/n, deadline=time.monotonic()+60) == plan['previous'][n] for n in old)
    assert B.publication_reconcile(root, deadline=time.monotonic()+60)['retained'] == [
        old[-1], plan['generation']]


def test_publication_recovers_partial_exact_retirement(tmp_path, monkeypatch):
    root, _, plan = staged_publication(tmp_path)
    old = sorted(plan['previous'])
    real = os.unlink
    removed = []

    def interrupt(path, *, dir_fd=None):
        if removed:
            raise OSError('simulated interruption during retirement')
        real(path, dir_fd=dir_fd)
        removed.append(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'unlink', interrupt)
        with pytest.raises(OSError, match='simulated interruption'):
            B.publication_reconcile(root, deadline=time.monotonic()+60)
    assert len(removed) == 1
    assert (root/('.publication-retire-'+plan['generation']+'.json')).is_file()
    assert len(list((root/old[0]).iterdir())) == len(plan['previous'][old[0]])-1
    assert B.generation_receipt(root/old[-1], deadline=time.monotonic()+60) == (
        plan['previous'][old[-1]])
    assert B.publication_reconcile(root, deadline=time.monotonic()+60)['status'] == (
        'PUBLICATION_COMMITTED')


def test_publication_drift_blocks_retirement(tmp_path, monkeypatch):
    root, candidate, plan = staged_publication(tmp_path)
    old = sorted(plan['previous'])
    real = B.generation_receipt

    def interrupt(path, *, deadline):
        if path.name == plan['generation']:
            raise OSError('simulated interruption')
        return real(path, deadline=deadline)

    with monkeypatch.context() as patch:
        patch.setattr(B, 'generation_receipt', interrupt)
        with pytest.raises(OSError, match='simulated interruption'):
            B.publication_reconcile(root, deadline=time.monotonic()+60)
    assert not candidate.exists()
    (root/plan['generation']/'globals.sql').write_bytes(b'tamper')
    with pytest.raises(RuntimeError, match='BACKUP_PUBLICATION_CHECKSUM_DRIFT'):
        B.publication_reconcile(root, deadline=time.monotonic()+60)
    assert all(real(root/n, deadline=time.monotonic()+60) == plan['previous'][n] for n in old)


def test_publication_receipt_drift_preserves_both_generations(tmp_path):
    root, candidate, plan = staged_publication(tmp_path)
    receipt = root/('files-'+plan['generation']+'.json')
    receipt.write_bytes(b'{"status":"different"}')
    with pytest.raises(RuntimeError, match='BACKUP_PUBLICATION_RESTORE_RECEIPT_DRIFT'):
        B.publication_reconcile(root, deadline=time.monotonic()+60)
    assert candidate.is_dir()
    assert len(list(root.glob('20*'))) == 2


def test_publication_unexpected_old_file_preserved(tmp_path, monkeypatch):
    root, _, plan = staged_publication(tmp_path)
    old = sorted(plan['previous'])
    real = B.generation_receipt

    def interrupt(path, *, deadline):
        if path.name == plan['generation']:
            raise OSError('simulated interruption')
        return real(path, deadline=deadline)

    with monkeypatch.context() as patch:
        patch.setattr(B, 'generation_receipt', interrupt)
        with pytest.raises(OSError, match='simulated interruption'):
            B.publication_reconcile(root, deadline=time.monotonic()+60)
    (root/old[0]/'unexpected').write_bytes(b'not admitted')
    with pytest.raises(RuntimeError, match='BACKUP_PUBLICATION_GENERATION_FILES'):
        B.publication_reconcile(root, deadline=time.monotonic()+60)
    assert (root/old[0]/'unexpected').read_bytes() == b'not admitted'
    assert len(list(root.glob('20*'))) == 3


def test_publication_unexplained_predecessor_loss_is_not_recovery(tmp_path, monkeypatch):
    root, _, plan = staged_publication(tmp_path)
    old = sorted(plan['previous'])
    real = B.generation_receipt

    def interrupt(path, *, deadline):
        if path.name == plan['generation']:
            raise OSError('simulated interruption')
        return real(path, deadline=deadline)

    with monkeypatch.context() as patch:
        patch.setattr(B, 'generation_receipt', interrupt)
        with pytest.raises(OSError, match='simulated interruption'):
            B.publication_reconcile(root, deadline=time.monotonic()+60)
    (root/old[0]/'cripta.pgdump').unlink()
    with pytest.raises(RuntimeError, match='BACKUP_PUBLICATION_GENERATION_FILES'):
        B.publication_reconcile(root, deadline=time.monotonic()+60)
    assert (root/old[0]/'project.tar.gz').is_file()
    assert not (root/('.publication-retire-'+plan['generation']+'.json')).exists()
    assert (root/B.PUBLICATION_PENDING).is_file()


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


@pytest.mark.skipif(
    not os.environ.get('CRIPTA_BACKUP_FIXTURE_SOURCE')
    or not os.environ.get('CRIPTA_BACKUP_FIXTURE_DEST'),
    reason='requires two disposable CI PostgreSQL containers',
)
def test_pg16_restore_candidate_into_independent_cluster(tmp_path):
    """Exercise real pg_dump, globals, pg_restore, row and role preservation.

    Neither a production DSN nor production credentials are accepted. The
    two service containers are explicitly provided by the isolated CI job.
    """
    source = os.environ['CRIPTA_BACKUP_FIXTURE_SOURCE']
    target = os.environ['CRIPTA_BACKUP_FIXTURE_DEST']
    assert os.environ.get('GITHUB_ACTIONS') == 'true'
    assert source != target and all(
        re.fullmatch(r'[0-9a-f]{64}', x) for x in (source, target)
    )
    for container in (source, target):
        inspected = json.loads(subprocess.check_output(
            ['docker', 'inspect', container], timeout=10,
        ))
        assert inspected[0]['Config']['Image'] == 'postgres:16'
        assert inspected[0]['State']['Running'] is True

    def docker(container, *args, payload=None):
        result = subprocess.run(
            ['docker', 'exec', '-i', container, *args], input=payload,
            capture_output=True, timeout=60, check=False,
        )
        assert result.returncode == 0, result.stderr.decode(errors='replace')[-2000:]
        return result.stdout

    def query(container, user, database, statement):
        return docker(container, 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1',
                      '-U', user, '-d', database, '-c', statement).strip()

    db = 'backup_fixture'
    owner = 'backup_fixture_owner'
    reader = 'backup_fixture_reader'
    member = 'backup_fixture_member'
    bootstrap = 'cripta'
    assert query(source, 'cripta', 'postgres', 'SHOW server_version_num').startswith(b'16')
    assert query(target, bootstrap, 'postgres', 'SHOW server_version_num').startswith(b'16')
    query(source, 'cripta', 'postgres', f'CREATE ROLE {owner} NOLOGIN')
    query(source, 'cripta', 'postgres', f'CREATE ROLE {reader} NOLOGIN')
    query(source, 'cripta', 'postgres', f'CREATE ROLE {member} LOGIN')
    query(source, 'cripta', 'postgres', f'GRANT {reader} TO {member}')
    query(source, 'cripta', 'postgres', f'CREATE DATABASE {db} OWNER {owner}')
    query(source, 'cripta', db, f"""
        CREATE SCHEMA evidence AUTHORIZATION {owner};
        SET ROLE {owner};
        CREATE TABLE evidence.parent (id int PRIMARY KEY, payload text NOT NULL);
        CREATE TABLE evidence.child (
            id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            parent_id int REFERENCES evidence.parent(id), note text
        );
        INSERT INTO evidence.parent VALUES (1,'main'),(2,'sub');
        INSERT INTO evidence.child(parent_id,note) VALUES (1,'signed'),(2,'linked'),(NULL,NULL);
        GRANT USAGE ON SCHEMA evidence TO {reader};
        GRANT SELECT ON evidence.parent,evidence.child TO {reader};
    """)
    root, config, names = fixture(tmp_path)

    def capture(candidate):
        dump = docker(source, 'pg_dump', '-U', 'cripta', '--format=custom', db)
        globals_sql = docker(source, 'pg_dumpall', '-U', 'cripta', '--globals-only')
        for name, raw in (('cripta.pgdump', dump), ('globals.sql', globals_sql)):
            assert raw
            out = candidate/name
            out.write_bytes(raw)
            out.chmod(0o600)
        project = candidate/'project.tar.gz'
        with tarfile.open(project, 'w:gz') as archive:
            archive.add(config/'etc/fstab', arcname='fixture/project.txt')
        project.chmod(0o600)

    candidate = B.prepare_candidate(root, config, names, capture, stamp=STAMP)
    receipt = B.verify_recorded_candidate(candidate, names)
    assert receipt['rotation_authorized'] is False
    class ContainerTarget:
        def identity(self):
            row = query(target, bootstrap, 'postgres',
                        "SELECT oid,rolname,rolsuper FROM pg_roles WHERE oid=10")
            oid, name, superuser = row.decode().split('|')
            return int(oid), name, superuser == 't'

        def fresh_role_count(self):
            return int(query(target, bootstrap, 'postgres',
                             "SELECT count(*) FROM pg_roles WHERE oid>=16384"))

        def globals(self, payload):
            docker(target, 'psql', '-X', '-q', '-v', 'ON_ERROR_STOP=1',
                   '--single-transaction', '-U', bootstrap, '-d', 'postgres',
                   payload=payload)

        def restore(self, dump):
            docker(target, 'pg_restore', '--exit-on-error', '--create',
                   '-U', bootstrap, '-d', 'postgres', payload=dump.read_bytes())

        def query(self, sql):
            return query(target, bootstrap, db, sql)

        def dump_list(self, dump):
            return docker(source, 'pg_restore', '--list', payload=dump.read_bytes())

        def dump_rows(self, dump, table):
            return docker(source, 'pg_restore', '--data-only', '--schema='+table[0],
                          '--table='+table[1], '--file=-',
                          payload=dump.read_bytes()).splitlines(keepends=True)

        def rows(self, sql):
            return docker(target, 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1',
                          '-U', bootstrap, '-d', db, '-c', sql).splitlines(keepends=True)

        def restart(self):
            subprocess.run(['docker', 'restart', target], timeout=30, check=True,
                           capture_output=True)
            deadline = time.monotonic()+30
            while True:
                ready = subprocess.run(
                    ['docker', 'exec', target, 'pg_isready', '-U', bootstrap, '-d', db],
                    timeout=5, capture_output=True,
                )
                if ready.returncode == 0:
                    break
                assert time.monotonic() < deadline
                time.sleep(0.5)

    proof = R.restore_verified(
        candidate, names, ContainerTarget(), bootstrap=(10, bootstrap, True),
        source_catalog_sha256=R.json_sha(query(source, bootstrap, db, R.CATALOG_SQL)),
        source_roles_sha256=R.json_sha(query(source, bootstrap, db, R.ROLE_SQL)),
    )
    assert proof['status'] == 'DATABASE_RESTORE_VERIFIED'
    assert proof['tables']['evidence.parent']['rows'] == 2
    assert proof['tables']['evidence.child']['rows'] == 3
    assert not proof['rotation_authorized'] and proof['restart'] == 'PASS'
    checks = [
        "SELECT jsonb_agg(to_jsonb(p) ORDER BY id) FROM evidence.parent p",
        "SELECT jsonb_agg(to_jsonb(c) ORDER BY id) FROM evidence.child c",
        "SELECT last_value,is_called FROM evidence.child_id_seq",
        "SELECT pg_get_userbyid(relowner) FROM pg_class "
        "WHERE oid='evidence.parent'::regclass",
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid='evidence.child'::regclass ORDER BY conname",
        f"SELECT pg_has_role('{member}','{reader}','MEMBER'), "
        f"has_table_privilege('{member}','evidence.child','SELECT'), "
        f"has_table_privilege('{member}','evidence.child','INSERT')",
        "SELECT r.rolname,m.rolname,g.rolname,a.admin_option,a.inherit_option,a.set_option "
        "FROM pg_auth_members a JOIN pg_roles r ON r.oid=a.roleid "
        "JOIN pg_roles m ON m.oid=a.member JOIN pg_roles g ON g.oid=a.grantor "
        "WHERE r.rolname LIKE 'backup_fixture_%' ORDER BY 1,2,3",
    ]
    expected = [query(source, 'cripta', db, sql) for sql in checks]
    assert expected[-2] == b't|t|f'
    assert expected[-1] == b'backup_fixture_reader|backup_fixture_member|cripta|f|t|t'
    assert [query(target, bootstrap, db, sql) for sql in checks] == expected
    with tarfile.open(candidate/'configuration.tar.gz', 'r:gz') as archive:
        for name in names:
            member_info = archive.getmember(name)
            stream = archive.extractfile(member_info)
            assert stream is not None
            with stream:
                assert stream.read() == (config/name).read_bytes()
            assert member_info.mode == ((config/name).stat().st_mode & 0o777)
    assert B.verify_recorded_candidate(candidate, names) == receipt
    assert all((d/'protected').read_bytes() == b'old generation' for d in root.glob('20*'))


def test_globals_restore_reconciles_only_exact_bootstrap_create():
    raw = (b'-- original dump\nCREATE ROLE postgres;\n'
           b'ALTER ROLE postgres WITH SUPERUSER;\nCREATE ROLE reader;\n'
           b'GRANT reader TO member GRANTED BY postgres;\n')
    bootstrap = (10, 'postgres', True)
    result = B.globals_for_fresh_restore(
        raw, source_bootstrap=bootstrap, target_bootstrap=bootstrap,
        target_user_role_count=0,
    )
    assert result == raw.replace(b'CREATE ROLE postgres;\n', b'', 1)
    assert b'GRANTED BY postgres;' in result
    for target, count in (((10, 'other', True), 0), ((11, 'postgres', True), 0),
                          (bootstrap, 1), ((10, 'postgres', False), 0)):
        with pytest.raises(RuntimeError, match='BOOTSTRAP_DRIFT'):
            B.globals_for_fresh_restore(raw, source_bootstrap=bootstrap,
                                        target_bootstrap=target, target_user_role_count=count)
    for invalid in (raw.replace(b'CREATE ROLE postgres;\n', b''),
                    raw+b'CREATE ROLE postgres;\n'):
        with pytest.raises(RuntimeError, match='BOOTSTRAP_CREATE_DRIFT'):
            B.globals_for_fresh_restore(invalid, source_bootstrap=bootstrap,
                                        target_bootstrap=bootstrap, target_user_role_count=0)


def test_copy_fingerprints_preserve_nulls_duplicates_and_empty():
    table = ('evidence', 'child')
    header = b'COPY evidence.child (id, note) FROM stdin;\n'
    first = b'1\t\\N\n'
    second = b'2\tvalue\\ttext\n'
    rows = [first, second, first]
    columns, proof = R.copy_rows(table, [header, *rows, b'\\.\n'])
    assert columns == ['id', 'note'] and proof['rows'] == 3
    assert proof == R.fingerprint(reversed(rows))
    assert proof != R.fingerprint([first, second])
    assert R.copy_rows(table, [header, b'\\.\n'])[1]['rows'] == 0
    with pytest.raises(RuntimeError, match='COPY_INCOMPLETE'):
        R.copy_rows(table, [header, first])
    with pytest.raises(RuntimeError, match='COPY_COLUMNS'):
        R.copy_rows(table, [header, b'1\n', b'\\.\n'])
    assert R.dump_tables(b'1; 0 123 TABLE DATA evidence child owner\n') == (table,)
    with pytest.raises(RuntimeError, match='UNSUPPORTED_DATA'):
        R.dump_tables(b'1; 0 123 MATERIALIZED VIEW DATA evidence child owner\n')

def test_candidate_capture_remains_pinned_after_parent_rename(tmp_path):
    root, config, names = fixture(tmp_path)
    moved = tmp_path/'moved'

    def replace_parent(anchor):
        root.rename(moved)
        root.mkdir()
        fake_capture(anchor)

    with pytest.raises(RuntimeError, match='BACKUP_RECEIPT_READBACK'):
        B.prepare_candidate(root, config, names, replace_parent, stamp=STAMP)
    assert not list(root.iterdir())
    assert (moved/('.candidate-'+STAMP)/'globals.sql').read_bytes() == b'fixture globals.sql'
