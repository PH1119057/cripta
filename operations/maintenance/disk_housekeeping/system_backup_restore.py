"""Full database restore proof, not a production restore/rotation authorization."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Protocol

from . import system_backup_candidate as B

IDENT = re.compile(r'[a-z_][a-z0-9_]{0,62}')
MAX_ROW = 16*1024**2
MOD = 2**256
TABLE_SQL = """SELECT coalesce(jsonb_agg(jsonb_build_array(n.nspname,c.relname)
 ORDER BY n.nspname,c.relname),'[]'::jsonb)
 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE c.relkind='r' AND n.nspname NOT IN ('pg_catalog','information_schema')
 AND n.nspname NOT LIKE 'pg_%'"""
CATALOG_SQL = """SELECT jsonb_build_object(
 'relations',(SELECT jsonb_agg(jsonb_build_array(n.nspname,c.relname,c.relkind,
 pg_get_userbyid(c.relowner),c.relacl,c.relrowsecurity,c.relforcerowsecurity)
 ORDER BY n.nspname,c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_%'),
 'columns',(SELECT jsonb_agg(jsonb_build_array(n.nspname,c.relname,a.attnum,a.attname,
 format_type(a.atttypid,a.atttypmod),a.attnotnull,a.attidentity,a.attgenerated,
 pg_get_expr(d.adbin,d.adrelid)) ORDER BY n.nspname,c.relname,a.attnum)
 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 JOIN pg_attribute a ON a.attrelid=c.oid LEFT JOIN pg_attrdef d
 ON d.adrelid=c.oid AND d.adnum=a.attnum
 WHERE c.relkind IN ('r','v') AND a.attnum>0 AND NOT a.attisdropped
 AND n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_%'),
 'constraints',(SELECT jsonb_agg(jsonb_build_array(n.nspname,c.relname,k.conname,
 k.convalidated,pg_get_constraintdef(k.oid)) ORDER BY n.nspname,c.relname,k.conname)
 FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
 JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_%'),
 'indexes',(SELECT jsonb_agg(jsonb_build_array(n.nspname,c.relname,
 i.indisvalid,i.indisready,pg_get_indexdef(c.oid)) ORDER BY n.nspname,c.relname)
 FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
 JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_%'),
 'extensions',(SELECT jsonb_agg(jsonb_build_array(extname,extversion)
 ORDER BY extname) FROM pg_extension),
 'db',(SELECT jsonb_build_array(datname,pg_get_userbyid(datdba),
 pg_encoding_to_char(encoding),datcollate,datctype,datlocprovider,datacl)
 FROM pg_database WHERE datname=current_database()))"""
ROLE_SQL = """SELECT jsonb_build_object(
 'roles',(SELECT jsonb_agg(jsonb_build_array(rolname,rolsuper,rolinherit,rolcreaterole,
 rolcreatedb,rolcanlogin,rolreplication,rolbypassrls,rolconnlimit,rolvaliduntil)
 ORDER BY rolname) FROM pg_roles WHERE oid=10 OR oid>=16384),
 'members',(SELECT jsonb_agg(jsonb_build_array(r.rolname,m.rolname,g.rolname,
 a.admin_option,a.inherit_option,a.set_option) ORDER BY r.rolname,m.rolname,g.rolname)
 FROM pg_auth_members a JOIN pg_roles r ON r.oid=a.roleid
 JOIN pg_roles m ON m.oid=a.member JOIN pg_roles g ON g.oid=a.grantor))"""


def json_sha(raw: bytes) -> str:
    return hashlib.sha256(json.dumps(json.loads(raw), sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def names(schema: str, table: str) -> tuple[str, str]:
    B.need(all(IDENT.fullmatch(x) is not None for x in (schema, table)),
           'BACKUP_RESTORE_IDENTIFIER_REVIEW')
    return schema, table


def dump_tables(toc: bytes) -> tuple[tuple[str, str], ...]:
    result = []
    for line in toc.decode('utf-8').splitlines():
        if not line or line.startswith(';'):
            continue
        B.need(not re.search(r'\s(?:BLOB|BLOBS|MATERIALIZED VIEW DATA|FOREIGN TABLE DATA)\s',
                             line), 'BACKUP_RESTORE_UNSUPPORTED_DATA')
        match = re.match(r'^\d+;\s+\d+\s+\d+\s+TABLE DATA\s+(\S+)\s+(\S+)\s+.+$', line)
        if match:
            result.append(names(*match.groups()))
        elif ' TABLE DATA ' in line:
            raise RuntimeError('BACKUP_RESTORE_TOC_FORMAT')
    B.need(0 < len(result) <= 1024 and len(result) == len(set(result)),
           'BACKUP_RESTORE_TOC_TABLES')
    return tuple(sorted(result))


def fingerprint(rows: Iterable[bytes]) -> dict:
    """Exact text COPY byte multiset, including NULLs and multiplicity."""
    count = total = squares = 0
    for row in rows:
        B.need(0 < len(row) <= MAX_ROW and row.endswith(b'\n'), 'BACKUP_RESTORE_ROW_SIZE')
        value = int.from_bytes(hashlib.sha256(row).digest(), 'big')
        count += 1
        total = (total+value) % MOD
        squares = (squares+value*value) % MOD
    return {'rows': count, 'sum256': f'{total:064x}', 'sum_square256': f'{squares:064x}'}


def copy_rows(table: tuple[str, str], lines: Iterable[bytes]) -> tuple[list[str], dict]:
    schema, name = names(*table)
    columns: list[str] = []
    closed = False
    prefixes = tuple(f'COPY {s}.{t} ('.encode()
                     for s in (schema, f'"{schema}"') for t in (name, f'"{name}"'))

    def rows() -> Iterator[bytes]:
        nonlocal columns, closed
        for line in lines:
            B.need(0 < len(line) <= MAX_ROW and line.endswith(b'\n'),
                   'BACKUP_RESTORE_COPY_LINE')
            if columns and not closed:
                if line == b'\\.\n':
                    closed = True
                else:
                    B.need(len(line[:-1].split(b'\t')) == len(columns),
                           'BACKUP_RESTORE_COPY_COLUMNS')
                    yield line
            elif line.startswith(b'COPY '):
                prefix = next((p for p in prefixes if line.startswith(p)), None)
                B.need(not columns and not closed and prefix is not None
                       and line.endswith(b') FROM stdin;\n'), 'BACKUP_RESTORE_COPY_HEADER')
                assert prefix is not None
                columns = [v.strip('"') for v in
                           line[len(prefix):-len(b') FROM stdin;\n')].decode().split(', ')]
                B.need(all(IDENT.fullmatch(c) for c in columns)
                       and len(columns) == len(set(columns)), 'BACKUP_RESTORE_COPY_COLUMNS')
        B.need(bool(columns) and closed, 'BACKUP_RESTORE_COPY_INCOMPLETE')

    proof = fingerprint(rows())
    return columns, proof


class Target(Protocol):
    """Implementation must establish an independent disposable cluster."""
    def identity(self) -> tuple[int, str, bool]: ...
    def fresh_role_count(self) -> int: ...
    def globals(self, payload: bytes) -> None: ...
    def restore(self, dump: Path) -> None: ...
    def query(self, sql: str) -> bytes: ...
    def dump_list(self, dump: Path) -> bytes: ...
    def dump_rows(self, dump: Path, table: tuple[str, str]) -> Iterable[bytes]: ...
    def rows(self, sql: str) -> Iterable[bytes]: ...
    def restart(self) -> None: ...


def restore_verified(candidate: Path, required: list[str], target: Target, *,
                     bootstrap: tuple[int, str, bool],
                     source_catalog_sha256: str, source_roles_sha256: str) -> dict:
    with B.pinned_directory(candidate) as fd:
        proof = _restore_pinned(B.fd_path(fd), candidate.name, required, target,
                                bootstrap=bootstrap, source_catalog_sha256=source_catalog_sha256,
                                source_roles_sha256=source_roles_sha256)
        B.need(B.directory_matches(candidate, fd), 'BACKUP_DIRECTORY_DRIFT')
        return proof


def _restore_pinned(candidate: Path, generation: str, required: list[str], target: Target, *,
                    bootstrap: tuple[int, str, bool], source_catalog_sha256: str,
                    source_roles_sha256: str) -> dict:
    receipt = B._verify_recorded(candidate, required, generation)
    dump = candidate/'cripta.pgdump'
    tables = dump_tables(target.dump_list(dump))
    with B.open_regular(candidate/'globals.sql') as stream:
        raw = stream.read(B.MAX_CONFIG_BYTES+1)
    payload = B.globals_for_fresh_restore(
        raw, source_bootstrap=bootstrap, target_bootstrap=target.identity(),
        target_user_role_count=target.fresh_role_count(),
    )
    target.globals(payload)
    target.restore(dump)
    B.need(json_sha(target.query(CATALOG_SQL)) == source_catalog_sha256,
           'BACKUP_RESTORE_CATALOG_DRIFT')
    B.need(json_sha(target.query(ROLE_SQL)) == source_roles_sha256, 'BACKUP_RESTORE_ROLE_DRIFT')
    actual = tuple(tuple(x) for x in json.loads(target.query(TABLE_SQL)))
    B.need(actual == tables, 'BACKUP_RESTORE_TABLE_COVERAGE')
    expected = {}
    for table in tables:
        columns, proof = copy_rows(table, target.dump_rows(dump, table))
        cols = ','.join(f'"{x}"' for x in columns)
        schema, name = table
        sql = f'COPY (SELECT {cols} FROM "{schema}"."{name}") TO STDOUT'
        B.need(fingerprint(target.rows(sql)) == proof, 'BACKUP_RESTORE_TABLE_DRIFT')
        expected['.'.join(table)] = (sql, proof)
    target.restart()
    B.need(json_sha(target.query(CATALOG_SQL)) == source_catalog_sha256
           and json_sha(target.query(ROLE_SQL)) == source_roles_sha256,
           'BACKUP_RESTORE_RESTART_CATALOG_DRIFT')
    for sql, proof in expected.values():
        B.need(fingerprint(target.rows(sql)) == proof, 'BACKUP_RESTORE_RESTART_ROW_DRIFT')
    B.need(B._verify_recorded(candidate, required, generation) == receipt,
           'BACKUP_RESTORE_CANDIDATE_DRIFT')
    return {'status': 'DATABASE_RESTORE_VERIFIED', 'archive': receipt['files'],
            'catalog_sha256': source_catalog_sha256, 'roles_sha256': source_roles_sha256,
            'tables': {name: proof for name, (_, proof) in expected.items()},
            'restart': 'PASS', 'production_write': False, 'rotation_authorized': False,
            'full_server_restore': False}



def restore_scoped(dump: Path, globals_path: Path, target: Target, *,
                   scope: tuple[tuple[str, str], ...],
                   inventory: tuple[tuple[str, str], ...],
                   bootstrap: tuple[int, str, bool],
                   source_catalog_sha256: str, source_roles_sha256: str) -> dict:
    """Full schema, exact selected data and two passes. Never a full DB receipt."""
    B.need(bool(scope) and scope == tuple(sorted(set(scope)))
           and inventory == tuple(sorted(set(inventory)))
           and set(scope) <= set(inventory), 'SCOPED_RESTORE_INVENTORY')
    B.need(dump_tables(target.dump_list(dump)) == scope, 'SCOPED_RESTORE_DATA_SCOPE')
    with B.open_regular(globals_path) as stream:
        raw = stream.read(B.MAX_CONFIG_BYTES+1)
    payload = B.globals_for_fresh_restore(
        raw, source_bootstrap=bootstrap, target_bootstrap=target.identity(),
        target_user_role_count=target.fresh_role_count())
    target.globals(payload)
    target.restore(dump)

    def verify_catalog() -> None:
        B.need(json_sha(target.query(CATALOG_SQL)) == source_catalog_sha256
               and json_sha(target.query(ROLE_SQL)) == source_roles_sha256
               and tuple(tuple(x) for x in json.loads(target.query(TABLE_SQL))) == inventory,
               'SCOPED_RESTORE_CATALOG')
        # Explicitly verify excluded ordinary tables remain empty. A schema
        # extension/trigger cannot silently enlarge the declared data scope.
        for schema, table in sorted(set(inventory)-set(scope)):
            names(schema, table)
            B.need(target.query(f'SELECT NOT EXISTS(SELECT 1 FROM "{schema}"."{table}")'
                                ).strip() == b't', 'SCOPED_RESTORE_EXCLUDED_DATA')

    verify_catalog()
    expected = {}
    for table in scope:
        columns, proof = copy_rows(table, target.dump_rows(dump, table))
        cols = ','.join(f'"{x}"' for x in columns)
        schema, name = table
        sql = f'COPY (SELECT {cols} FROM "{schema}"."{name}") TO STDOUT'
        B.need(fingerprint(target.rows(sql)) == proof, 'SCOPED_RESTORE_ROW_DRIFT')
        expected['.'.join(table)] = (sql, proof)
    target.restart()
    verify_catalog()
    for sql, proof in expected.values():
        B.need(fingerprint(target.rows(sql)) == proof, 'SCOPED_RESTORE_RESTART_DRIFT')
    return {'status': 'SCOPED_HEAP_RESTORE_VERIFIED',
            'tables': {name: proof for name, (_, proof) in expected.items()},
            'schema_table_count': len(inventory), 'catalog_sha256': source_catalog_sha256,
            'roles_sha256': source_roles_sha256, 'restart': 'PASS',
            'production_write': False, 'rotation_authorized': False,
            'full_database_restore': False, 'full_server_restore': False,
            'physical_reclaim_authorized': False}


def copy_stream_rows(blocks: Iterable[bytes], *, deadline: float,
                     max_bytes: int) -> Iterator[bytes]:
    """Split COPY text blocks without materializing the complete relation."""
    import time

    pending = bytearray()
    size = 0
    for block in blocks:
        B.need(time.monotonic() < deadline, 'SCOPED_LIVE_DEADLINE')
        size += len(block)
        B.need(size <= max_bytes, 'SCOPED_LIVE_BYTE_BUDGET')
        pending.extend(block)
        while (end := pending.find(b'\n')) >= 0:
            B.need(end+1 <= MAX_ROW, 'BACKUP_RESTORE_ROW_SIZE')
            yield bytes(pending[:end+1])
            del pending[:end+1]
        B.need(len(pending) <= MAX_ROW, 'BACKUP_RESTORE_ROW_SIZE')
    B.need(not pending, 'BACKUP_RESTORE_ROW_INCOMPLETE')


def live_scope_fingerprints(conn, scope: tuple[tuple[str, str], ...], *,
                            deadline: float, max_bytes: int) -> dict:
    """Read exact pg_dump data columns in the caller's read-only snapshot.

    Generated columns are not COPY data in pg_dump; their definitions are
    bound separately by the catalog digest. No production authorization.
    """
    from psycopg import sql

    B.need(conn.execute("SELECT current_setting('transaction_read_only'),"
                        "current_setting('transaction_isolation')").fetchone()
           == ('on', 'repeatable read'), 'SCOPED_LIVE_SNAPSHOT_REQUIRED')
    B.need(bool(scope) and scope == tuple(sorted(set(scope))),
           'SCOPED_LIVE_SCOPE')
    remaining = max_bytes
    result = {}
    for schema, table in scope:
        names(schema, table)
        columns = conn.execute(
            "SELECT a.attname FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid "
            "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s "
            "AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped "
            "AND a.attgenerated='' ORDER BY a.attnum", (schema, table)
        ).fetchall()
        B.need(bool(columns) and all(IDENT.fullmatch(x[0]) for x in columns),
               'SCOPED_LIVE_COLUMNS')
        query = sql.SQL('COPY (SELECT {} FROM {}) TO STDOUT').format(
            sql.SQL(',').join(sql.Identifier(x[0]) for x in columns),
            sql.Identifier(schema, table))
        with conn.cursor() as cursor, cursor.copy(query) as copy:
            def blocks():
                nonlocal remaining
                for block in copy:
                    remaining -= len(block)
                    B.need(remaining >= 0, 'SCOPED_LIVE_BYTE_BUDGET')
                    yield bytes(block)

            result[schema+'.'+table] = fingerprint(
                copy_stream_rows(blocks(), deadline=deadline, max_bytes=max_bytes))
    return result


def scope_comparison(expected: dict, actual: dict) -> dict:
    """Exact fingerprints, not counts alone. Never returns write authority."""
    B.need(set(expected) == set(actual) and bool(expected), 'SCOPED_LIVE_SCOPE')
    matches = sorted(name for name in expected if expected[name] == actual[name])
    drift = sorted(set(expected)-set(matches))
    return {'status': 'SCOPED_LIVE_EQUAL' if not drift else 'SCOPED_LIVE_DRIFT',
            'matched': matches, 'drifted': drift,
            'physical_reclaim_authorized': False}

