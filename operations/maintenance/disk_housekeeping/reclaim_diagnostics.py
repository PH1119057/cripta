"""Bounded privileged read-only PostgreSQL physical diagnostics.

No SQL supplied by caller, no arbitrary relation targets, no DDL/DML.
Production runs under the Unix/DB postgres actor, emits JSON to stdout only.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pwd
import time
from datetime import UTC, datetime
from typing import Any

GROUPS = {
    'market': (
        'analytics.public_market_source_seconds', 'analytics.market_minutes',
        'analytics.market_publications', 'mayak_v2.snapshots',
    ),
    'native_source': ('analytics.native_public_trade_source_events',),
    'native_private': (
        'analytics.native_public_trade_events', 'analytics.native_public_trade_source_events',
        'runtime.account_state_generations', 'runtime.position_mode_states',
    ),
}
MAX_INDEXES = 16
BUDGET_SECONDS = 35
# Two observed native_private cycles exhausted 45s on the final index.
# Keep the 12s individual SQL cap and 100s outer systemd deadline.
GROUP_BUDGET_SECONDS = {'market': BUDGET_SECONDS, 'native_private': 55,
                        'native_source': BUDGET_SECONDS}
QUERY_TIMEOUT_MS = 12000
GIB = 1024**3

TABLE_SQL = """
SELECT c.oid::bigint, c.reltoastrelid::bigint, c.relfilenode::bigint,
       pg_relation_size(c.oid), pg_total_relation_size(c.oid),
       pg_indexes_size(c.oid), c.reltablespace::bigint
FROM pg_class c WHERE c.oid=to_regclass(%s) AND c.relkind='r'
"""
INDEX_SQL = """
SELECT i.indexrelid::bigint, i.indrelid::bigint, n.nspname, c.relname,
       am.amname, c.relfilenode::bigint, pg_relation_size(c.oid),
       c.reltablespace::bigint, i.indisvalid, i.indisready, i.indislive,
       pg_get_indexdef(c.oid), i.indisunique, i.indisprimary,
       EXISTS(SELECT 1 FROM pg_constraint k WHERE k.conindid=c.oid),
       i.indisexclusion
FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_am am ON am.oid=c.relam
WHERE i.indrelid IN (%s::oid,%s::oid)
ORDER BY pg_relation_size(c.oid) DESC,c.oid LIMIT 17
"""
INDEX_FIELDS = (
    'oid', 'table_oid', 'schema', 'name', 'am', 'relfilenode', 'bytes',
    'tablespace', 'valid', 'ready', 'live', 'definition', 'unique',
    'primary', 'constraint_backed', 'exclusion',
)


def volume(path: str) -> dict[str, int]:
    st = os.statvfs(path)
    return {'device': os.stat(path).st_dev, 'available_bytes': st.f_bavail * st.f_frsize,
            'used_bytes': (st.f_blocks - st.f_bfree) * st.f_frsize}


class BudgetExhausted(RuntimeError):
    pass


class Reader:
    def __init__(self, conn: Any, seconds: float = BUDGET_SECONDS):
        self.conn = conn
        self.deadline = time.monotonic() + seconds

    def execute(self, query: Any, args: tuple = ()) -> Any:
        remaining = int((self.deadline - time.monotonic()) * 1000)
        if remaining < 100:
            raise BudgetExhausted('DIAGNOSTIC_BUDGET_EXHAUSTED')
        self.conn.execute("SELECT set_config('statement_timeout',%s,false)",
                          (str(min(QUERY_TIMEOUT_MS, remaining)),))
        return self.conn.execute(query, args)


def local_financial_state(reader: Reader) -> dict[str, Any]:
    """Read the canonical SQL gate counts; never substitutes for signed Bybit."""
    import psycopg
    try:
        rows = reader.execute(
            "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
        ).fetchall()
        if (len(rows) != 1 or type(rows[0][0]) not in (bool, int)
                or rows[0][0] not in (0, 1)):
            return {'status': 'UNVERIFIED', 'signed': False}
        counts = {'mainnet': int(rows[0][0])}
        for name, query in (
            ('permissions', 'SELECT count(*) FROM strategy_entry.execution_permissions '
                            'WHERE enabled'),
            ('arms', "SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'"),
            ('account_arms', "SELECT count(*) FROM control.account_live_arm_sessions "
                             "WHERE state='ACTIVE'"),
            ('queued', "SELECT count(*) FROM runtime.trade_commands WHERE state='queued'"),
            ('running', "SELECT count(*) FROM runtime.trade_commands WHERE state='running'"),
        ):
            counts[name] = reader.execute(query).fetchone()[0]
        return {'status': 'LOCAL_GATES_ZERO' if all(v == 0 for v in counts.values())
                else 'LOCAL_GATES_NONZERO', 'counts': counts, 'signed': False}
    except (psycopg.Error, BudgetExhausted):
        return {'status': 'UNVERIFIED', 'signed': False}


def collect(conn: Any, group: str, *, expected_role: str = 'postgres',
            extension_schema: str = 'maintenance_diagnostics') -> dict[str, Any]:
    import psycopg
    from psycopg import sql

    if group not in GROUPS or not conn.autocommit:
        raise ValueError('DIAGNOSTIC_SCOPE_INVALID')
    identity = conn.execute(
        "SELECT current_database(),current_user,session_user,"
        "current_setting('transaction_read_only'),"
        "current_setting('server_version_num')::int,pg_is_in_recovery(),"
        "current_setting('block_size')::int,pg_database_size(current_database())"
    ).fetchone()
    if (identity is None or identity[:4] != ('cripta', expected_role, expected_role, 'on')
            or not 160000 <= identity[4] < 170000 or identity[5]):
        raise RuntimeError('PG_READ_ONLY_IDENTITY_MISMATCH')
    reader = Reader(conn, seconds=GROUP_BUDGET_SECONDS[group])
    ext = reader.execute(
        "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace "
        "WHERE e.extname='pgstattuple'"
    ).fetchone()
    result: dict[str, Any] = {
        'schema_version': 1, 'utc': datetime.now(UTC).isoformat(),
        'mode': 'READ_ONLY_PHYSICAL_DIAGNOSTICS', 'group': group,
        'database_bytes': identity[7], 'block_size': identity[6],
        'wal_bytes': reader.execute('SELECT coalesce(sum(size),0)::bigint '
                                    'FROM pg_ls_waldir()').fetchone()[0],
        'active_index_jobs': reader.execute(
            'SELECT count(*) FROM pg_stat_progress_create_index').fetchone()[0],
        'active_vacuum_jobs': reader.execute(
            'SELECT count(*) FROM pg_stat_progress_vacuum').fetchone()[0],
        'tables': [], 'authorized': False, 'complete': True,
        'local_financial': local_financial_state(reader),
    }
    if ext != (extension_schema,):
        result.update(complete=False, error='PGSTATTUPLE_SCHEMA_MISMATCH')
        return result
    heap_query = sql.SQL(
        'SELECT table_len,scanned_percent,dead_tuple_len,approx_free_space '
        'FROM {}.pgstattuple_approx(%s::oid::regclass)'
    ).format(sql.Identifier(extension_schema))
    index_query = sql.SQL(
        'SELECT index_size,leaf_pages,empty_pages,deleted_pages,avg_leaf_density '
        'FROM {}.pgstatindex(%s::oid::regclass)'
    ).format(sql.Identifier(extension_schema))
    gin_query = sql.SQL(
        'SELECT pending_pages,pending_tuples FROM {}.pgstatginindex(%s::oid::regclass)'
    ).format(sql.Identifier(extension_schema))
    for target in GROUPS[group]:
        table: dict[str, Any] = {'relation': target, 'heaps': [], 'indexes': [],
                                 'complete': True, 'authorized': False}
        result['tables'].append(table)
        try:
            row = reader.execute(TABLE_SQL, (target,)).fetchone()
            if row is None:
                raise ValueError('RELATION_MISSING')
            oid, toast, node, heap_size, total, indexes, tablespace = row
            table.update(oid=oid, relfilenode=node, heap_bytes=heap_size,
                         total_bytes=total, index_bytes=indexes, tablespace=tablespace)
            for heap in (oid, toast):
                if not heap:
                    continue
                size, scanned, dead, free = reader.execute(heap_query, (heap,)).fetchone()
                table['heaps'].append({'oid': heap, 'bytes': size,
                                       'scanned_percent': scanned,
                                       'dead_tuple_bytes': dead,
                                       'approx_free_bytes': free,
                                       'physical_reclaim_bytes': None})
            rows = reader.execute(INDEX_SQL, (oid, toast)).fetchall()
            if len(rows) > MAX_INDEXES:
                raise ValueError('INDEX_INVENTORY_LIMIT')
            for values in rows:
                item = dict(zip(INDEX_FIELDS, values, strict=True))
                item['status'] = 'NOT_MEASURED'
                table['indexes'].append(item)
                if not all(item[k] for k in ('valid', 'ready', 'live')):
                    table['complete'] = False
                    continue
                if item['am'] == 'gin':
                    pending_pages, pending_tuples = reader.execute(
                        gin_query, (item['oid'],)).fetchone()
                    after = reader.execute(
                        'SELECT relfilenode::bigint,pg_relation_size(oid) '
                        'FROM pg_class WHERE oid=%s::oid', (item['oid'],)).fetchone()
                    stable = (after == (item['relfilenode'], item['bytes'])
                              and pending_pages >= 0 and pending_tuples >= 0)
                    # GIN pending-list measurements are not B-tree free-page
                    # measurements and never create a reindex estimate.
                    item.update(status='MEASURED_GIN_PENDING' if stable else 'VOLATILE',
                                measured_bytes=item['bytes'], pending_pages=pending_pages,
                                pending_tuples=pending_tuples, bloat_status='NOT_MEASURED',
                                physical_reclaim_bytes=None)
                    if not stable:
                        table['complete'] = False
                    continue
                if item['am'] != 'btree':
                    table['complete'] = False
                    continue
                size, leaves, empty, deleted, density = reader.execute(
                    index_query, (item['oid'],)).fetchone()
                after = reader.execute(
                    'SELECT relfilenode::bigint,pg_relation_size(oid) '
                    'FROM pg_class WHERE oid=%s::oid', (item['oid'],)).fetchone()
                stable = after == (item['relfilenode'], size) and item['bytes'] == size
                item.update(status='MEASURED' if stable else 'VOLATILE',
                            measured_bytes=size, leaf_pages=leaves, empty_pages=empty,
                            deleted_pages=deleted,
                            leaf_density=density if math.isfinite(density) else None,
                            internal_unused_page_bytes=(empty + deleted) * identity[6],
                            physical_reclaim_bytes=None)
                if not stable:
                    table['complete'] = False
            after_table = reader.execute(TABLE_SQL, (target,)).fetchone()
            if after_table is None or after_table[:3] != row[:3]:
                table['complete'] = False
                table['error'] = 'RELATION_IDENTITY_CHANGED'
        except (psycopg.Error, ValueError, BudgetExhausted) as exc:
            table.update(complete=False, error=getattr(exc, 'sqlstate', None) or str(exc))
        if not table['complete']:
            result['complete'] = False
        if time.monotonic() >= reader.deadline:
            result['complete'] = False
            break
    if len(result['tables']) != len(GROUPS[group]):
        result['complete'] = False
    result['finished_utc'] = datetime.now(UTC).isoformat()
    return result


def production_collect(group: str) -> dict[str, Any]:
    if os.geteuid() != pwd.getpwnam('postgres').pw_uid or os.geteuid() == 0:
        raise RuntimeError('EXACT_POSTGRES_ACTOR_REQUIRED')
    import psycopg
    before = {path: volume(path) for path in ('/', '/data/cripta')}
    with psycopg.connect(host='/var/run/postgresql', port=5432, dbname='cripta',
                         user='postgres', connect_timeout=3, autocommit=True,
                         options='-c default_transaction_read_only=on '
                         '-c statement_timeout=5000 -c lock_timeout=1000 '
                         '-c search_path=pg_catalog') as conn:
        report = collect(conn, group)
    report['volumes_before'] = before
    report['volumes_after'] = {path: volume(path) for path in before}
    return report


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument('group', choices=tuple(GROUPS))
    args = parser.parse_args()
    import psycopg
    try:
        report = production_collect(args.group)
        print(json.dumps(report, sort_keys=True, allow_nan=False))
        return int(not report['complete'])
    except (OSError, ValueError, RuntimeError, psycopg.Error) as exc:
        print(json.dumps({'mode': 'READ_ONLY_PHYSICAL_DIAGNOSTICS',
                          'group': args.group, 'authorized': False, 'complete': False,
                          'error': type(exc).__name__}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
