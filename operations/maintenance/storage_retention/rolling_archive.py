"""Scoped archive renewal: real PostgreSQL restore, never a production write.

A root publisher owns the output; the existing postgres actor reads the
production snapshot and owns only a private disposable cluster on Data SSD.
All commands have fixed targets. No archive or production row is discarded.
The caller must independently authorize the disk budget and publish the new
archive pointer only after this function returns a verified restore receipt.
"""
from __future__ import annotations

import hashlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from . import archive_evidence as A
from .archive_match import IDENTIFIER, MAX_ROW_BYTES
from .gate_receipt import canonical, digest, need
from .rolling_ledger import sync_dir
from .rolling_runtime import actor_process, actor_run, scratch_start, stop_actor
from .state_retention import (
    CAPACITY_TRIGGER_FUNCTION,
    MODE_REF_FUNCTION_DDL,
    MODE_REF_INDEX_SQL,
)

PG = Path('/usr/lib/postgresql/16/bin')
SCRATCH_ROOT = Path('/data/cripta/rolling_retention_scratch')
PRODUCTION = ('--host=/var/run/postgresql', '--port=5432', '--username=postgres')
TABLES = tuple(sorted(A.ROLLING_SCOPE))
SCHEMAS = ('identity', 'runtime', 'dispatcher_v2')
MOD = 2**256
PORT = 6542
ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
       'PGOPTIONS': '-c timezone=UTC -c datestyle=ISO,YMD -c extra_float_digits=3 '
                    '-c bytea_output=hex -c client_encoding=UTF8'}


def fingerprint(rows: Iterable[bytes]) -> dict:
    """Order-independent full COPY-byte multiset, retaining multiplicity."""
    count = total = square = 0
    for row in rows:
        need(0 < len(row) <= MAX_ROW_BYTES and row.endswith(b'\n'),
             'ROLLING_ARCHIVE_ROW')
        value = int.from_bytes(hashlib.sha256(row).digest(), 'big')
        count += 1
        total = (total+value) % MOD
        square = (square+value*value) % MOD
    return {'rows': count, 'sum256': f'{total:064x}', 'sum_square256': f'{square:064x}'}


def copy_block(table: str, lines: Iterable[bytes]) -> tuple[tuple[str, ...], dict]:
    """Consume exactly one complete pg_restore COPY block, including terminator."""
    need(table in TABLES, 'ROLLING_ARCHIVE_TABLE')
    prefix = f'COPY {table} ('.encode()
    columns = ()
    count = total = square = 0
    closed = False
    for line in lines:
        if line.startswith(b'COPY '):
            need(not columns and not closed and line.startswith(prefix)
                 and line.endswith(b') FROM stdin;\n'), 'ROLLING_ARCHIVE_HEADER')
            columns = tuple(line[len(prefix):-len(b') FROM stdin;\n')].decode().split(', '))
            need(all(IDENTIFIER.fullmatch(c) for c in columns)
                 and len(columns) == len(set(columns)), 'ROLLING_ARCHIVE_COLUMNS')
        elif columns and not closed:
            if line == b'\\.\n':
                closed = True
                continue
            need(0 < len(line) <= MAX_ROW_BYTES and line.endswith(b'\n')
                 and len(line[:-1].split(b'\t')) == len(columns),
                 'ROLLING_ARCHIVE_COPY_ROW')
            value = int.from_bytes(hashlib.sha256(line).digest(), 'big')
            count += 1
            total = (total+value) % MOD
            square = (square+value*value) % MOD
    need(bool(columns) and closed and count > 0, 'ROLLING_ARCHIVE_INCOMPLETE')
    return columns, {'rows': count, 'sum256': f'{total:064x}', 'sum_square256': f'{square:064x}'}


def commands(binary: str, *args: str, actor: str | None = None) -> list[str]:
    need(binary in {'psql', 'pg_dump', 'pg_restore', 'initdb', 'postgres', 'createdb'},
         'ROLLING_ARCHIVE_BINARY')
    need(actor in (None, 'postgres'), 'ROLLING_ARCHIVE_ACTOR')
    return [str(PG/binary), *args]


def pg_scope(args: list[str]) -> tuple[tuple[Path, ...], dict]:
    """Classify fixed source or disposable restore targets; reject all others."""
    if all(x in args for x in PRODUCTION):
        return (), {**ENV, 'PGOPTIONS': ENV['PGOPTIONS']+
                    ' -c default_transaction_read_only=on'}
    if '-D' in args:
        path = Path(args[args.index('-D')+1]).parent
    else:
        hosts = [x[len('--host='):] for x in args if x.startswith('--host=')]
        need(len(hosts) == 1, 'ROLLING_ARCHIVE_TARGET')
        path = Path(hosts[0]).parent
    need(path.parent == SCRATCH_ROOT, 'ROLLING_ARCHIVE_TARGET')
    return (path,), ENV


def psql(target: tuple[str, ...], query: str, *, actor: str) -> bytes:
    need(actor == 'postgres', 'ROLLING_ARCHIVE_ACTOR')
    args = commands('psql', *target, '--dbname=cripta', '-X', '-A', '-t', '-q',
                    '--set=ON_ERROR_STOP=1', '--command='+query)
    writable, env = pg_scope(args)
    return actor_run('archive', args, env=env, seconds=20, writable=writable)


def catalog(target: tuple[str, ...], *, actor: str) -> dict:
    """Exact table/column/constraint/index/trigger definition inventory."""
    names = ','.join("'" + t + "'" for t in TABLES)
    sql = f"""WITH rel AS (
        SELECT c.oid,n.nspname||'.'||c.relname AS name
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname||'.'||c.relname IN ({names}) AND c.relkind='r'
    ), columns AS (
        SELECT r.name,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod) AS typ,
               a.attnotnull,a.attgenerated,a.attidentity,
               pg_get_expr(d.adbin,d.adrelid) AS default_expr
        FROM rel r JOIN pg_attribute a ON a.attrelid=r.oid
        LEFT JOIN pg_attrdef d ON d.adrelid=r.oid AND d.adnum=a.attnum
        WHERE a.attnum>0 AND NOT a.attisdropped
    ), cons AS (
        SELECT r.name,c.conname,c.contype,c.convalidated,pg_get_constraintdef(c.oid) AS def
        FROM rel r JOIN pg_constraint c ON c.conrelid=r.oid
    ), idx AS (
        SELECT r.name,i.indisvalid,i.indisready,pg_get_indexdef(i.indexrelid) AS def
        FROM rel r JOIN pg_index i ON i.indrelid=r.oid
    ), trig AS (
        SELECT r.name,t.tgname,t.tgenabled,pg_get_triggerdef(t.oid) AS def,
               pg_get_functiondef(t.tgfoid) AS function
        FROM rel r JOIN pg_trigger t ON t.tgrelid=r.oid WHERE NOT t.tgisinternal
    )
    SELECT jsonb_build_object(
        'tables',(SELECT jsonb_agg(name ORDER BY name) FROM rel),
        'columns',(SELECT jsonb_agg(to_jsonb(c) ORDER BY name,attnum) FROM columns c),
        'constraints',(SELECT jsonb_agg(to_jsonb(c) ORDER BY name,conname) FROM cons c),
        'indexes',(SELECT jsonb_agg(to_jsonb(i) ORDER BY name,def) FROM idx i),
        'triggers',(SELECT jsonb_agg(to_jsonb(t) ORDER BY name,tgname) FROM trig t))"""
    data = json.loads(psql(target, sql, actor=actor))
    need(data['tables'] == list(TABLES) and bool(data['constraints'])
         and bool(data['indexes']) and all(i['indisvalid'] and i['indisready']
                                          for i in data['indexes'])
         and len(data['triggers']) == 1
         and data['triggers'][0]['function'] == CAPACITY_TRIGGER_FUNCTION,
         'ROLLING_ARCHIVE_CATALOG')
    mode_index = psql(target, MODE_REF_INDEX_SQL, actor=actor).decode('ascii').strip()
    need(mode_index in ('ABSENT', 'EXACT'), 'ROLLING_ARCHIVE_MODE_INDEX_DRIFT')
    data['mode_reference_index'] = mode_index
    return data


def available(path: Path) -> int:
    st = os.statvfs(path)
    return st.f_bavail*st.f_frsize


def reserve_check(path: Path, reserve: int) -> None:
    need(available(path) >= reserve, 'ROLLING_ARCHIVE_FREE_RESERVE')


def archive_root() -> Path:
    path = A.ARCHIVE_ROOT
    need(path.resolve() == path and path.is_dir(), 'ROLLING_ARCHIVE_ROOT')
    for part in (path, *path.parents):
        st = part.lstat()
        need(stat.S_ISDIR(st.st_mode) and not st.st_mode & 0o022
             and (part == Path('/data/cripta') or st.st_uid == 0),
             'ROLLING_ARCHIVE_ROOT_OWNER')
    return path


def scratch_root(archive: Path) -> Path:
    """Dedicated postgres-traversable directory; archive ACL stays unchanged."""
    path = SCRATCH_ROOT
    st = path.lstat()
    need(path.resolve() == path and stat.S_ISDIR(st.st_mode)
         and st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o711
         and st.st_dev == archive.stat().st_dev and path != archive,
         'ROLLING_SCRATCH_ROOT_IDENTITY')
    need(not any(path.iterdir()), 'ROLLING_SCRATCH_RECONCILE_REQUIRED')
    return path


def supervised(args: list[str], *, path: Path, reserve: int, deadline: float,
               stdin=None, stdout=None, env: dict | None = None) -> None:
    """Bounded child; stop before exhausting the Data SSD, no automatic retry."""
    writable, actor_env = pg_scope(args)
    seconds = int(deadline-time.monotonic())
    need(seconds > 0, 'ROLLING_ARCHIVE_DEADLINE')
    with actor_process('archive', args, env=actor_env if env is None else env,
                       seconds=seconds, writable=writable,
                       stdin=stdin or subprocess.DEVNULL, stdout=stdout or subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL) as proc:
        while proc.poll() is None:
            reserve_check(path, reserve)
            need(time.monotonic() < deadline, 'ROLLING_ARCHIVE_DEADLINE')
            time.sleep(0.25)
        need(proc.returncode == 0, 'ROLLING_ARCHIVE_CHILD_FAILED')


def stream(args: list[str], *, deadline: float, path: Path, reserve: int):
    """Stream only fixed local pg tools, with complete terminal RC checking."""
    remaining = int(deadline-time.monotonic())
    need(remaining > 0, 'ROLLING_ARCHIVE_DEADLINE')
    if args[0] == str(PG/'pg_restore') and '--file=-' in args:
        # Root reads only the sealed archive stream; no production connection.
        context = subprocess.Popen(
            ['/usr/bin/timeout', '--kill-after=10s', str(remaining), *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=ENV, start_new_session=True)
    else:
        writable, actor_env = pg_scope(args)
        context = actor_process('archive', args, env=actor_env, seconds=remaining,
                                writable=writable, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    # Popen and the direct-actor context both provide deterministic cleanup.
    with context as proc:
        try:
            assert proc.stdout is not None
            for index, row in enumerate(A.lines(proc.stdout)):
                if index % 4096 == 0:
                    reserve_check(path, reserve)
                    need(time.monotonic() < deadline, 'ROLLING_ARCHIVE_DEADLINE')
                yield row
            need(proc.wait(timeout=15) == 0, 'ROLLING_ARCHIVE_STREAM_RC')
        finally:
            if proc.poll() is None:
                # A native unit is stopped by actor_process after its CLI joins.
                proc.terminate()
                proc.wait(timeout=15)


def restore_rows(dump: Path, target: tuple[str, ...], *, path: Path,
                 reserve: int, deadline: float) -> dict:
    rows = {}
    for table in TABLES:
        schema, name = table.split('.')
        columns, expected = copy_block(table, stream(
            commands('pg_restore', '--data-only', '--schema='+schema, '--table='+name,
                     '--file=-', str(dump)), path=path, reserve=reserve, deadline=deadline))
        # The column names came from a strictly parsed COPY header. No SQL from
        # the dump is executed here; only the fixed restored table is read.
        cols = ','.join('"'+c+'"' for c in columns)
        query = f'COPY (SELECT {cols} FROM {table}) TO STDOUT'
        actual = fingerprint(stream(
            commands('psql', *target, '--dbname=cripta', '-X', '-q',
                     '--set=ON_ERROR_STOP=1', '--command='+query, actor='postgres'),
            path=path, reserve=reserve, deadline=deadline))
        need(actual == expected, 'ROLLING_ARCHIVE_RESTORE_ROW_DRIFT')
        rows[table] = actual
    return rows


def renew(*, maximum_archive_bytes: int, reserve_bytes: int,
          max_seconds: int = 1800) -> dict:
    """Generate one immutable archive and tested restore proof, no rotation.

    No active production connection is used for restore. Failed scratch is
    preserved if its stop cannot be proved. The caller owns serialization and
    authorizes the budget; this routine cannot update any deletion policy.
    """
    need(os.geteuid() == os.getegid() == 0, 'ROLLING_ARCHIVE_ROOT_ACTOR')
    need(type(maximum_archive_bytes) is int and maximum_archive_bytes > 0
         and type(reserve_bytes) is int and reserve_bytes >= 1024**3
         and 60 <= max_seconds <= 3600, 'ROLLING_ARCHIVE_BUDGET')
    root = archive_root()
    deadline = time.monotonic()+max_seconds
    identity = json.loads(psql(PRODUCTION,
        "SELECT json_build_array(current_user,current_database(),"
        "current_setting('server_version_num')::int,pg_is_in_recovery(),"
        "clock_timestamp(),current_setting('port')::int)", actor='postgres'))
    need(identity[:2] == ['postgres', 'cripta'] and 160000 <= identity[2] < 170000
         and identity[3] is False and identity[5] == 5432, 'ROLLING_ARCHIVE_SOURCE')
    coverage = datetime.fromisoformat(identity[4]).astimezone(UTC)
    size_sql = '+'.join(f"pg_total_relation_size('{t}'::regclass)" for t in TABLES)
    size = int(psql(PRODUCTION, 'SELECT '+size_sql, actor='postgres'))
    # Physical estimate reserves room for restore heap/index/WAL and dump.
    # This is an additional refusal condition, not a promise of exact size.
    reserve_check(root, reserve_bytes+2*size+maximum_archive_bytes)
    source_catalog = catalog(PRODUCTION, actor='postgres')
    actor = pwd.getpwnam('postgres')
    scratch_parent = scratch_root(root)
    stage = Path(tempfile.mkdtemp(prefix='.rolling-642-', dir=root))
    scratch = Path(tempfile.mkdtemp(prefix='r-', dir=scratch_parent))
    os.chown(scratch, actor.pw_uid, actor.pw_gid)
    data, socket = scratch/'data', scratch/'s'
    socket.mkdir(mode=0o700)
    os.chown(socket, actor.pw_uid, actor.pw_gid)
    target = ('--host='+str(socket), '--port='+str(PORT), '--username=postgres')
    dump = stage/'rolling.dump'
    stopped = True
    scratch_unit = None

    def start():
        nonlocal stopped, scratch_unit
        stopped = False
        scratch_unit = scratch_start(scratch, commands(
            'postgres', '-D', str(data), '-p', str(PORT), '-k', str(socket),
            '-c', "listen_addresses=", '-c', 'unix_socket_permissions=0700',
            '-c', 'shared_buffers=64MB'), ENV, int(deadline-time.monotonic()))
        # The server may not have bound its socket yet. Never infer readiness
        # from successful process creation.
        until = min(deadline, time.monotonic()+30)
        while not (socket/f'.s.PGSQL.{PORT}').exists():
            need(time.monotonic() < until, 'ROLLING_ARCHIVE_SCRATCH_READY')
            time.sleep(0.1)
        need((data/'postmaster.pid').exists(), 'ROLLING_ARCHIVE_SCRATCH_READY')

    def stop():
        nonlocal stopped, scratch_unit
        if scratch_unit is not None:
            stop_actor(scratch_unit, 'scratch')
        need(not (data/'postmaster.pid').exists(), 'ROLLING_ARCHIVE_SCRATCH_RUNNING')
        scratch_unit = None
        stopped = True

    try:
        with dump.open('xb') as out:
            os.fchmod(out.fileno(), 0o400)
            args = [*PRODUCTION, '--dbname=cripta', '--format=custom',
                    '--lock-wait-timeout=500ms', '--no-owner', '--no-privileges']
            for table in TABLES:
                args.append('--table='+table)
            supervised(commands('pg_dump', *args, actor='postgres'), path=root,
                       reserve=reserve_bytes, deadline=deadline, stdout=out,
                       env={**ENV, 'PGOPTIONS': ENV['PGOPTIONS']+
                            ' -c default_transaction_read_only=on'})
            out.flush()
            os.fsync(out.fileno())
        need(0 < dump.stat().st_size <= maximum_archive_bytes, 'ROLLING_ARCHIVE_SIZE')
        need(catalog(PRODUCTION, actor='postgres') == source_catalog,
             'ROLLING_ARCHIVE_SOURCE_SCHEMA_DRIFT')
        supervised(commands('initdb', '-D', str(data), '--username=postgres',
                            '--auth-local=peer', '--auth-host=reject', '--encoding=UTF8',
                            '--locale=C.UTF-8', actor='postgres'),
                   path=root, reserve=reserve_bytes, deadline=deadline)
        start()
        supervised(commands('createdb', *target, 'cripta', actor='postgres'),
                   path=root, reserve=reserve_bytes, deadline=deadline)
        psql(target, ';'.join('CREATE SCHEMA '+s for s in SCHEMAS)+';'+
             CAPACITY_TRIGGER_FUNCTION, actor='postgres')
        # pg_dump --table includes the index definition, but not a dependent
        # function. Install only the exact fixed reviewed helper, never SQL
        # extracted from the production catalog, and only on scratch.
        if source_catalog['mode_reference_index'] == 'EXACT':
            psql(target, MODE_REF_FUNCTION_DDL, actor='postgres')
        with dump.open('rb') as src:
            supervised(commands('pg_restore', *target, '--dbname=cripta', '--exit-on-error',
                                '--no-owner', '--no-privileges', actor='postgres'),
                       path=root, reserve=reserve_bytes, deadline=deadline, stdin=src)
        restored_catalog = catalog(target, actor='postgres')
        need(restored_catalog == source_catalog, 'ROLLING_ARCHIVE_RESTORE_SCHEMA_DRIFT')
        first = restore_rows(dump, target, path=root, reserve=reserve_bytes, deadline=deadline)
        stop()
        start()
        need(catalog(target, actor='postgres') == restored_catalog,
             'ROLLING_ARCHIVE_RESTART_SCHEMA_DRIFT')
        second = restore_rows(dump, target, path=root, reserve=reserve_bytes, deadline=deadline)
        need(first == second, 'ROLLING_ARCHIVE_RESTART_ROWS_DRIFT')
        stop()
        with dump.open('rb') as src:
            sha = A.hash_fd(src.fileno())
        proof = {'schema_version': 1, 'status': A.ROLLING_STATUS,
                 'archive_sha256': sha, 'archive_bytes': dump.stat().st_size,
                 'coverage_before': coverage.isoformat(), 'utc': datetime.now(UTC).isoformat(),
                 'scope': list(TABLES), 'rows': first, 'restart': 'PASS',
                 'production_write': False, 'full_cluster_restore': False,
                 'roles_and_acl_restored': False, 'exact_batch_archive_match_required': True,
                 'constraints': len(restored_catalog['constraints']),
                 'indexes': len(restored_catalog['indexes']), 'triggers': 1,
                 'catalog_sha256': digest(restored_catalog)}
        A.validate_rolling_restore(proof, sha, dump.stat().st_size)
        raw = canonical(proof)+b'\n'
        with (stage/'proof.json').open('xb') as out:
            os.fchmod(out.fileno(), 0o400)
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        # Remove only the newly created, stopped disposable cluster.
        shutil.rmtree(scratch)
        sync_dir(SCRATCH_ROOT)
        final = root/('rolling_restore_642_'+coverage.strftime('%Y%m%dT%H%M%SZ'))
        need(not os.path.lexists(final), 'ROLLING_ARCHIVE_GENERATION_EXISTS')
        os.chmod(stage, 0o700)
        sync_dir(stage)
        os.rename(stage, final)
        sync_dir(root)
        return {'directory': str(final), 'archive_sha256': sha,
                'restore_proof_sha256': hashlib.sha256(raw).hexdigest(),
                'coverage_before': coverage.isoformat(), 'archive_bytes': proof['archive_bytes'],
                'status': A.ROLLING_STATUS}
    finally:
        if not stopped:
            # A failed stop is a hard block. Never delete its live PGDATA.
            stop()
        # The staged dump and proof are deliberately retained on any error.
        # Only the private scratch created by this call may be reclaimed.
        if scratch.exists() and stopped:
            need(not (data/'postmaster.pid').exists(), 'ROLLING_ARCHIVE_SCRATCH_RUNNING')
            shutil.rmtree(scratch)
            sync_dir(SCRATCH_ROOT)
