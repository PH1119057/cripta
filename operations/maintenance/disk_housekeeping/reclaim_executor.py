"""Bounded physical rewrite primitives.

Not a production entrypoint or authorization system. A trusted installed
binding must independently implement the gate protocol (fresh signed account
and consumer/lock proof, tested restore, actual peak space budget, exact job
authorization and durable journal). No such production binding is supplied.
The isolated PostgreSQL integration test exercises the real SQL operation.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from contextlib import contextmanager
from threading import Event, Thread
from dataclasses import dataclass
from typing import Any, Protocol

from .reclaim_diagnostics import GROUPS, INDEX_FIELDS, INDEX_SQL, TABLE_SQL
from .reclaim_plan import HEAP_REWRITE_RELATIONS

# Shared by future physical-reclaim jobs, not a replacement for coordination
# with retention, migrations and other writers.
LOCK_KEY = 642_001
MAX_LINKED_TABLES = 16
MAX_LINKED_BYTES = 256*1024**2


class ReclaimBlocked(RuntimeError):
    pass


class OutcomeUnknown(RuntimeError):
    """Reconcile catalog, transaction journal and disk before any next attempt."""


@dataclass(frozen=True)
class Target:
    relation: str
    table_oid: int
    index_oid: int
    relfilenode: int
    schema: str
    name: str
    definition: str


@dataclass(frozen=True)
class HeapTarget:
    relation: str
    table_oid: int
    relfilenode: int
    current_bytes: int


@dataclass(frozen=True)
class Limits:
    lock_ms: int
    statement_ms: int
    temp_kib: int
    work_mem_kib: int


class Gate(Protocol):
    def before(self, target: Target, limits: Limits, current_bytes: int) -> None:
        """Raise unless all independently verified execution gates pass."""

    def record_attempt(self, target: Target) -> None:
        """Durably record intent before DDL, or raise without executing."""

    def after(self, target: Target, evidence: dict[str, Any]) -> None:
        """Independently verify preservation and actual filesystem/PG reclaim."""


class HeapGate(Protocol):
    def before(self, target: HeapTarget, limits: Limits, current_bytes: int) -> None:
        """Verify exact authorization, restored backup, signed and capacity proofs."""

    def verify_quiesced(self, target: HeapTarget) -> None:
        """Require externally held writer/reader exclusion until after() returns."""

    def record_attempt(self, target: HeapTarget, baseline: dict[str, Any]) -> None:
        """Durably persist exact pre-DDL identity, contract and row fingerprints."""

    def monitor(self, target: HeapTarget) -> None:
        """Sample independent held fence and space; never use the DDL connection."""

    def after(self, target: HeapTarget, evidence: dict[str, Any]) -> None:
        """Verify independent restore/preservation, disk and service recovery evidence."""


def need(condition: bool, reason: str) -> None:
    if not condition:
        raise ReclaimBlocked(reason)


def snapshot(conn: Any, target: Target | HeapTarget) -> dict[str, Any]:
    row = conn.execute(TABLE_SQL, (target.relation,)).fetchone()
    need(row is not None and row[0] == target.table_oid, 'TABLE_IDENTITY_MISMATCH')
    oid, toast, node, _, _, _, tablespace = row
    need(tablespace == 0, 'TABLESPACE_REVIEW_REQUIRED')
    rows = conn.execute(INDEX_SQL, (oid, toast)).fetchall()
    need(0 < len(rows) <= 16, 'INDEX_INVENTORY_LIMIT')
    indexes = [dict(zip(INDEX_FIELDS, r, strict=True)) for r in rows]
    need(all(i['valid'] and i['ready'] and i['live'] for i in indexes),
         'INVALID_OR_PENDING_INDEX_PRESENT')
    constraints = conn.execute(
        "SELECT oid::bigint,conname,pg_get_constraintdef(oid),convalidated "
        "FROM pg_constraint WHERE conrelid=%s::oid OR confrelid=%s::oid ORDER BY oid",
        (oid, oid),
    ).fetchall()
    return {'table_node': node, 'indexes': indexes, 'constraints': constraints,
            'database_bytes': conn.execute(
                'SELECT pg_database_size(current_database())').fetchone()[0]}


def find_index(state: dict[str, Any], target: Target) -> dict[str, Any]:
    matches = [i for i in state['indexes']
               if (i['schema'], i['name']) == (target.schema, target.name)]
    need(len(matches) == 1, 'INDEX_IDENTITY_MISMATCH')
    item = matches[0]
    need(item['table_oid'] == target.table_oid and item['definition'] == target.definition
         and item['am'] == 'btree' and item['tablespace'] == 0 and not item['exclusion'],
         'INDEX_CONTRACT_MISMATCH')
    return item


def preserved(before: dict[str, Any], after: dict[str, Any], target: Target) -> bool:
    def contract(state: dict[str, Any]) -> list[tuple]:
        return sorted((i['schema'], i['name'], i['table_oid'], i['definition'], i['unique'],
                       i['primary'], i['constraint_backed'], i['exclusion'], i['tablespace'])
                      for i in state['indexes'])

    def neighbors(state: dict[str, Any]) -> list[tuple]:
        return sorted((i['schema'], i['name'], i['oid'], i['relfilenode'])
                      for i in state['indexes']
                      if (i['schema'], i['name']) != (target.schema, target.name))

    return (before['table_node'] == after['table_node']
            and before['constraints'] == after['constraints']
            and contract(before) == contract(after)
            and neighbors(before) == neighbors(after))


def reindex_one(conn: Any, target: Target, limits: Limits, gate: Gate, *,
                expected_role: str = 'postgres') -> dict[str, Any]:
    """Run exactly one REINDEX INDEX CONCURRENTLY, with no automatic retry.

    Caller owns the connection, exclusive host coordination and durable job
    authorization. This library's checks are additional, not substitutes.
    """
    from psycopg import sql

    need(target.relation in {name for group in GROUPS.values() for name in group},
         'RELATION_NOT_IN_REVIEW_SCOPE')
    need(conn.autocommit, 'AUTOCOMMIT_REQUIRED')
    need(all(type(v) is int for v in (limits.lock_ms, limits.statement_ms,
                                      limits.temp_kib, limits.work_mem_kib))
         and 0 < limits.lock_ms <= 5000 and limits.lock_ms < limits.statement_ms <= 900000
         and 0 < limits.temp_kib <= 16*1024**2 and 1024 <= limits.work_mem_kib <= 512*1024,
         'BOUNDED_LIMITS_REQUIRED')
    identity = conn.execute(
        "SELECT current_database(),current_user,session_user,"
        "current_setting('transaction_read_only'),"
        "current_setting('server_version_num')::int,pg_is_in_recovery()"
    ).fetchone()
    need(identity is not None
         and identity[:4] == ('cripta', expected_role, expected_role, 'off')
         and 160000 <= identity[4] < 170000 and not identity[5], 'PG_ACTOR_MISMATCH')
    need(conn.execute('SELECT pg_try_advisory_lock(%s)', (LOCK_KEY,)).fetchone() == (True,),
         'PHYSICAL_RECLAIM_LOCKED')
    attempted = False
    try:
        for key, value in (
            ('lock_timeout', f'{limits.lock_ms}ms'),
            ('statement_timeout', f'{limits.statement_ms}ms'),
            ('temp_file_limit', f'{limits.temp_kib}kB'),
            ('maintenance_work_mem', f'{limits.work_mem_kib}kB'),
            ('search_path', 'pg_catalog'),
        ):
            conn.execute('SELECT set_config(%s,%s,false)', (key, value))
        before = snapshot(conn, target)
        item = find_index(before, target)
        need((item['oid'], item['relfilenode']) == (target.index_oid, target.relfilenode),
             'INDEX_PHYSICAL_IDENTITY_CHANGED')
        need(conn.execute(
            'SELECT count(*) FROM pg_stat_progress_create_index').fetchone() == (0,),
             'COMPETING_INDEX_JOB')
        gate.before(target, limits, item['bytes'])
        # Re-read physical identity immediately after potentially lengthy gates.
        fresh = snapshot(conn, target)
        checked = find_index(fresh, target)
        need((checked['oid'], checked['relfilenode'], checked['bytes']) ==
             (item['oid'], item['relfilenode'], item['bytes'])
             and preserved(before, fresh, target), 'PREFLIGHT_DRIFT')
        gate.record_attempt(target)
        attempted = True
        conn.execute(sql.SQL('REINDEX INDEX CONCURRENTLY {}.{}').format(
            sql.Identifier(target.schema), sql.Identifier(target.name)))
        after = snapshot(conn, target)
        replacement = find_index(after, target)
        need(replacement['oid'] != item['oid'] and preserved(fresh, after, target),
             'POST_REINDEX_PRESERVATION_FAILED')
        evidence = {
            'relation': target.relation, 'index': target.schema + '.' + target.name,
            'old_oid': item['oid'], 'new_oid': replacement['oid'],
            'old_index_bytes': item['bytes'], 'new_index_bytes': replacement['bytes'],
            'index_delta_bytes': item['bytes'] - replacement['bytes'],
            'database_before_bytes': fresh['database_bytes'],
            'database_after_bytes': after['database_bytes'],
            'physical_filesystem_reclaim_bytes': None,
            'catalog_preservation': True,
        }
        gate.after(target, evidence)
        return evidence
    except Exception as exc:
        if attempted:
            raise OutcomeUnknown('REINDEX_RECONCILIATION_REQUIRED') from exc
        raise
    finally:
        # A failed connection closes the session lock automatically. Do not
        # mask the original outcome with an unlock failure; caller closes it.
        if not conn.closed:
            try:
                conn.execute('SELECT pg_advisory_unlock(%s)', (LOCK_KEY,))
            except Exception:
                conn.close()


def heap_snapshot(conn: Any, target: HeapTarget) -> dict[str, Any]:
    row = conn.execute(TABLE_SQL, (target.relation,)).fetchone()
    need(row is not None and row[0] == target.table_oid and row[6] == 0,
         'HEAP_IDENTITY_MISMATCH')
    state = snapshot(conn, target)
    need(state['table_node'] == row[2], 'HEAP_IDENTITY_DRIFT')
    need(all(i['tablespace'] == 0 for i in state['indexes']),
         'HEAP_INDEX_TABLESPACE_REVIEW_REQUIRED')
    oid = target.table_oid
    pk = conn.execute(
        "SELECT a.attname FROM pg_constraint k "
        "JOIN unnest(k.conkey) WITH ORDINALITY AS x(attnum,ord) ON true "
        "JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=x.attnum "
        "WHERE k.conrelid=%s::oid AND k.contype='p' ORDER BY x.ord", (oid,)
    ).fetchall()
    need(bool(pk) and len(pk) <= 16, 'HEAP_PRIMARY_KEY_REQUIRED')
    metadata = conn.execute(
        "SELECT relowner::bigint,relacl::text,relpersistence,relrowsecurity,"
        "relforcerowsecurity,reloptions::text FROM pg_class WHERE oid=%s::oid", (oid,)
    ).fetchone()
    need(metadata is not None and metadata[2] == 'p', 'HEAP_PERSISTENCE_REQUIRED')
    columns = conn.execute(
        "SELECT a.attnum,a.attname,a.atttypid::bigint,a.atttypmod,a.attnotnull,"
        "a.attidentity,a.attgenerated,a.attisdropped,pg_get_expr(d.adbin,d.adrelid) "
        "FROM pg_attribute a LEFT JOIN pg_attrdef d "
        "ON d.adrelid=a.attrelid AND d.adnum=a.attnum "
        "WHERE a.attrelid=%s::oid AND a.attnum>0 ORDER BY a.attnum", (oid,)
    ).fetchall()
    triggers = conn.execute(
        "SELECT oid::bigint,tgname,tgenabled,pg_get_triggerdef(oid) "
        "FROM pg_trigger WHERE tgrelid=%s::oid ORDER BY oid", (oid,)
    ).fetchall()
    state.update(total_bytes=row[4], toast_oid=row[1], pk=[x[0] for x in pk],
                 metadata=metadata, columns=columns, triggers=triggers)
    return state


def heap_contract(state: dict[str, Any]) -> tuple:
    # VACUUM FULL may replace the internal TOAST relation and its index.
    # Preserve user index identities/definitions and separately compare the
    # TOAST index contract, not its replaceable physical OIDs.
    indexes = sorted((i['oid'], i['schema'], i['name'], i['table_oid'], i['am'],
                      i['definition'], i['unique'], i['primary'], i['constraint_backed'],
                      i['exclusion'], i['tablespace']) for i in state['indexes']
                     if i['table_oid'] != state['toast_oid'])
    toast = sorted((i['schema'], i['am'], i['unique'], i['primary'],
                    i['constraint_backed'], i['exclusion'], i['tablespace'])
                   for i in state['indexes'] if i['table_oid'] == state['toast_oid'])
    return (bool(state['toast_oid']), state['pk'], state['metadata'], state['columns'],
            state['triggers'], state['constraints'], indexes, toast)


def relation_fingerprint(conn: Any, relation: tuple[str, ...],
                         pk: list[str]) -> tuple[int, str]:
    """Stream the full logical row set, ordered by the actual primary key."""
    from psycopg import sql

    name = sql.Identifier(*relation)
    order = sql.SQL(',').join(sql.Identifier(column) for column in pk)
    query = sql.SQL('COPY (SELECT * FROM {} ORDER BY {}) TO STDOUT (FORMAT binary)').format(
        name, order)
    digest = hashlib.sha256()
    with conn.cursor() as cursor, cursor.copy(query) as copy:
        for block in copy:
            digest.update(block)
    count = conn.execute(sql.SQL('SELECT count(*) FROM {}').format(name)).fetchone()[0]
    return count, digest.hexdigest()


def heap_fingerprint(conn: Any, target: HeapTarget, pk: list[str]) -> tuple[int, str]:
    return relation_fingerprint(conn, tuple(target.relation.split('.')), pk)


def inbound_fingerprints(conn: Any, target: HeapTarget) -> list[dict[str, Any]]:
    """Preserve all rows of every direct FK child, not just catalog definitions.

    Called only under the existing external quiescence gate. No SQL identifier
    is accepted from a caller: child relations and primary keys come from the
    live catalog. Whole-child coverage includes NULL/unlinked rows and avoids
    guessing FK equality, composite keys, or event pin semantics.
    """
    rows = conn.execute(
        "SELECT DISTINCT n.nspname,t.relname,t.oid::bigint,t.relkind,"
        "t.relpersistence,t.reltablespace::bigint,pg_total_relation_size(t.oid),"
        "EXISTS(SELECT 1 FROM pg_inherits h WHERE h.inhrelid=t.oid "
        "OR h.inhparent=t.oid) "
        "FROM pg_constraint f JOIN pg_class t ON t.oid=f.conrelid "
        "JOIN pg_namespace n ON n.oid=t.relnamespace "
        "WHERE f.contype='f' AND f.confrelid=%s::oid AND t.oid<>%s::oid "
        "ORDER BY 1,2 LIMIT %s",
        (target.table_oid, target.table_oid, MAX_LINKED_TABLES+1),
    ).fetchall()
    need(len(rows) <= MAX_LINKED_TABLES
         and sum(r[6] for r in rows) <= MAX_LINKED_BYTES,
         'HEAP_LINKED_FINGERPRINT_BUDGET')
    need(all(r[3] == 'r' and r[4] == 'p' and r[5] == 0 and not r[7]
             for r in rows), 'HEAP_LINKED_RELATION_REVIEW_REQUIRED')
    result = []
    for schema, name, oid, *_ in rows:
        pk = conn.execute(
            "SELECT a.attname FROM pg_constraint k "
            "JOIN unnest(k.conkey) WITH ORDINALITY x(attnum,ord) ON true "
            "JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=x.attnum "
            "WHERE k.conrelid=%s::oid AND k.contype='p' AND k.convalidated "
            "ORDER BY x.ord", (oid,),
        ).fetchall()
        need(bool(pk) and len(pk) <= 16, 'HEAP_LINKED_PRIMARY_KEY_REQUIRED')
        columns = [x[0] for x in pk]
        count, sha = relation_fingerprint(conn, (schema, name), columns)
        result.append({'schema': schema, 'relation': name, 'oid': oid,
                       'primary_key': columns, 'row_count': count, 'row_sha256': sha})
    return result


def heap_baseline(target: HeapTarget, state: dict[str, Any], proof: tuple[int, str],
                  linked: list[dict[str, Any]]) -> dict[str, Any]:
    """Serializable exact pre-DDL evidence, including unaffected linked rows."""
    encoded = json.dumps(heap_contract(state), sort_keys=True, separators=(',', ':'),
                         ensure_ascii=True).encode('ascii')
    return {
        'relation': target.relation, 'table_oid': target.table_oid,
        'relfilenode': state['table_node'], 'relation_bytes': state['total_bytes'],
        'database_bytes': state['database_bytes'], 'catalog_sha256': hashlib.sha256(encoded).hexdigest(),
        'row_count': proof[0], 'row_sha256': proof[1], 'linked_tables': linked,
    }


def observe_heap_attempt(conn: Any, target: HeapTarget, baseline: dict[str, Any], *,
                         expected_role: str = 'postgres') -> dict[str, Any]:
    """Independent, read-only reconciliation. Never retries DDL or releases a fence.

    Caller must hold the reviewed external exclusion and verify service,
    signed account, archive and filesystem evidence independently.
    """
    need(target.relation in HEAP_REWRITE_RELATIONS and conn.autocommit
         and conn.info.transaction_status == 0, 'HEAP_RECONCILE_CONNECTION')
    need((baseline['relation'], baseline['table_oid'], baseline['relfilenode'],
          baseline['relation_bytes']) == (target.relation, target.table_oid,
                                          target.relfilenode, target.current_bytes),
         'HEAP_RECONCILE_TARGET')
    with conn.transaction():
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        for key, value in (('statement_timeout', '60s' if target.relation ==
                            'analytics.native_public_trade_source_events' else '20s'),
                           ('lock_timeout', '1s'),
                           ('row_security', 'off'), ('search_path', 'pg_catalog')):
            conn.execute('SELECT set_config(%s,%s,true)', (key, value))
        identity = conn.execute(
            "SELECT current_database(),current_user,session_user,"
            "current_setting('transaction_read_only'),"
            "current_setting('server_version_num')::int,pg_is_in_recovery()"
        ).fetchone()
        need(identity is not None and identity[:4] == ('cripta', expected_role,
                                                        expected_role, 'on')
             and 160000 <= identity[4] < 170000 and not identity[5],
             'HEAP_RECONCILE_ACTOR')
        need(conn.execute('SELECT pg_try_advisory_xact_lock(%s)', (LOCK_KEY,)).fetchone()
             == (True,), 'HEAP_RECONCILE_LOCKED')
        state = heap_snapshot(conn, target)
        proof = heap_fingerprint(conn, target, state['pk'])
        linked = inbound_fingerprints(conn, target)
        actual = heap_baseline(target, state, proof, linked)
        matches = all(baseline[key] == actual[key] for key in (
            'relation', 'table_oid', 'catalog_sha256', 'row_count', 'row_sha256', 'linked_tables'))
        if not matches:
            status = 'PRESERVATION_DIVERGED'
        elif actual['relfilenode'] != baseline['relfilenode']:
            status = 'REWRITE_IDENTITY_OBSERVED'
        elif actual['relation_bytes'] == baseline['relation_bytes']:
            status = 'ORIGINAL_IDENTITY_OBSERVED'
        else:
            status = 'PHYSICAL_IDENTITY_AMBIGUOUS'
        return {'status': status, 'actual': actual, 'retry_authorized': False,
                'physical_reclaim_verified': False}


@contextmanager
def own_session_cancel(conn: Any, statement: str):
    """PG16 + psycopg 3.1 compatible, fixed own-session cancellation.

    Prefer the native bounded cancel API when available. Otherwise use a
    separate connection to the SAME server/role/database and require the
    original backend's PID, start time, role, database and exact active DDL.
    Never take a PID from a request. No later SQL may run until join().
    """
    native = getattr(conn, 'cancel_safe', None)
    if callable(native):
        yield lambda: native(timeout=2.0)
        return

    import psycopg

    identity_sql = ("SELECT pg_postmaster_start_time(),current_database(),"
                    "current_user,session_user,inet_server_addr(),inet_server_port(),"
                    "current_setting('server_version_num')::int,pg_is_in_recovery()")
    identity = conn.execute(identity_sql).fetchone()
    need(identity is not None and identity[2] == identity[3]
         and 160000 <= identity[6] < 170000 and not identity[7], 'HEAP_CANCEL_IDENTITY')
    pid, started = conn.execute(
        'SELECT pid,backend_start FROM pg_stat_activity WHERE pid=pg_backend_pid()'
    ).fetchone()
    need(pid == conn.info.backend_pid and started is not None, 'HEAP_CANCEL_BACKEND')
    # libpq connection parameters are derived from the already authenticated
    # session; credentials never enter receipts/logs or caller input.
    with psycopg.connect(conn.info.dsn, password=conn.info.password,
                         connect_timeout=3, autocommit=True,
                         options='-c default_transaction_read_only=on '
                                 '-c statement_timeout=2000 -c lock_timeout=500 '
                                 '-c search_path=pg_catalog') as observer:
        need(observer.execute(identity_sql).fetchone() == identity
             and observer.info.backend_pid != pid, 'HEAP_CANCEL_OBSERVER_IDENTITY')

        def cancel() -> None:
            observer.execute(
                "SELECT pg_cancel_backend(pid) FROM pg_stat_activity "
                "WHERE pid=%s AND backend_start=%s AND datname=current_database() "
                "AND usename=current_user AND backend_type='client backend' "
                "AND state='active' AND query=%s AND pid<>pg_backend_pid()",
                (pid, started, statement)).fetchall()

        yield cancel


def guarded_heap_sql(conn: Any, query: Any, check: Callable[[], None]) -> None:
    """Monitor one SQL command and cancel only its own PostgreSQL session.

    No subsequent SQL may run until the monitor has stopped. A cancellation
    race (including successful SQL before cancellation arrived) is UNKNOWN,
    never a retry or successful terminal. The caller sets statement_timeout.
    """
    statement = query if isinstance(query, str) else query.as_string(conn)
    # This helper is deliberately restricted to the physical heap command,
    # not a generic backend-cancellation or arbitrary-SQL interface.
    need(statement.startswith('VACUUM (FULL, ANALYZE) '), 'HEAP_MONITOR_SQL_SCOPE')
    check()
    done = Event()
    errors: list[Exception] = []

    with own_session_cancel(conn, statement) as cancel:
        def watch() -> None:
            while not done.wait(0.25):
                if not errors:
                    try:
                        check()
                    except Exception as exc:
                        errors.append(exc)
                if errors and not done.is_set():
                    try:
                        # The same statement is still outstanding. A cancel
                        # can race initial command dispatch.
                        cancel()
                    except Exception:
                        # Statement timeout remains the independent backstop.
                        # Never report success if cancel delivery failed.
                        pass

        worker = Thread(target=watch, name='heap-space-watch', daemon=False)
        worker.start()
        try:
            conn.execute(query)
        finally:
            done.set()
            worker.join()
            if errors:
                raise ReclaimBlocked('HEAP_MONITOR_STOP_RECONCILE') from errors[0]
    check()


def rewrite_heap_one(conn: Any, target: HeapTarget, limits: Limits, gate: HeapGate, *,
                     expected_role: str = 'postgres') -> dict[str, Any]:
    """Offline physical-only rewrite; no DELETE, automatic retry or online fallback.

    The trusted caller must hold an external exclusion of every affected
    reader/writer for the entire operation, independently of the DB advisory
    lock. This library deliberately exposes no CLI or production binding.
    """
    from psycopg import sql

    need(target.relation in HEAP_REWRITE_RELATIONS, 'HEAP_RELATION_NOT_IN_REVIEW_SCOPE')
    need(conn.autocommit, 'AUTOCOMMIT_REQUIRED')
    need(all(type(v) is int for v in (target.table_oid, target.relfilenode,
                                     target.current_bytes)) and
         min(target.table_oid, target.relfilenode, target.current_bytes) > 0,
         'HEAP_TARGET_INVALID')
    need(all(type(v) is int for v in (limits.lock_ms, limits.statement_ms,
                                     limits.temp_kib, limits.work_mem_kib))
         and 0 < limits.lock_ms <= 5000 and limits.lock_ms < limits.statement_ms <= 900000
         and 0 < limits.temp_kib <= 16*1024**2 and 1024 <= limits.work_mem_kib <= 512*1024,
         'BOUNDED_LIMITS_REQUIRED')
    identity = conn.execute(
        "SELECT current_database(),current_user,session_user,"
        "current_setting('transaction_read_only'),"
        "current_setting('server_version_num')::int,pg_is_in_recovery()"
    ).fetchone()
    need(identity is not None
         and identity[:4] == ('cripta', expected_role, expected_role, 'off')
         and 160000 <= identity[4] < 170000 and not identity[5], 'PG_ACTOR_MISMATCH')
    need(conn.execute('SELECT pg_try_advisory_lock(%s)', (LOCK_KEY,)).fetchone() == (True,),
         'PHYSICAL_RECLAIM_LOCKED')
    attempted = False
    try:
        for key, value in (
            ('lock_timeout', f'{limits.lock_ms}ms'),
            ('statement_timeout', f'{limits.statement_ms}ms'),
            ('temp_file_limit', f'{limits.temp_kib}kB'),
            ('maintenance_work_mem', f'{limits.work_mem_kib}kB'),
            ('max_parallel_maintenance_workers', '0'),
            ('search_path', 'pg_catalog'),
            ('row_security', 'off'),
        ):
            conn.execute('SELECT set_config(%s,%s,false)', (key, value))
        before = heap_snapshot(conn, target)
        need((before['table_node'], before['total_bytes']) ==
             (target.relfilenode, target.current_bytes), 'HEAP_PHYSICAL_IDENTITY_CHANGED')
        gate.before(target, limits, before['total_bytes'])
        gate.verify_quiesced(target)
        proof = heap_fingerprint(conn, target, before['pk'])
        linked_before = inbound_fingerprints(conn, target)
        fresh = heap_snapshot(conn, target)
        need(heap_contract(before) == heap_contract(fresh)
             and (fresh['table_node'], fresh['total_bytes']) ==
             (before['table_node'], before['total_bytes']), 'HEAP_PREFLIGHT_DRIFT')
        need(conn.execute(
            'SELECT (SELECT count(*) FROM pg_stat_progress_create_index) + '
            '(SELECT count(*) FROM pg_stat_progress_vacuum) + '
            '(SELECT count(*) FROM pg_stat_progress_cluster)').fetchone() == (0,),
            'COMPETING_PHYSICAL_JOB')
        gate.verify_quiesced(target)
        gate.record_attempt(target, heap_baseline(target, fresh, proof, linked_before))
        attempted = True
        guarded_heap_sql(conn, sql.SQL('VACUUM (FULL, ANALYZE) {}').format(
            sql.Identifier(*target.relation.split('.'))), lambda: gate.monitor(target))
        gate.verify_quiesced(target)
        after = heap_snapshot(conn, target)
        after_proof = heap_fingerprint(conn, target, after['pk'])
        linked_after = inbound_fingerprints(conn, target)
        need(linked_before == linked_after, 'POST_HEAP_LINKED_PRESERVATION_FAILED')
        need(after['table_node'] != fresh['table_node']
             and heap_contract(fresh) == heap_contract(after)
             and proof == after_proof, 'POST_HEAP_PRESERVATION_FAILED')
        evidence = {
            'relation': target.relation, 'table_oid': target.table_oid,
            'old_relfilenode': fresh['table_node'], 'new_relfilenode': after['table_node'],
            'old_relation_bytes': fresh['total_bytes'],
            'new_relation_bytes': after['total_bytes'],
            'relation_delta_bytes': fresh['total_bytes'] - after['total_bytes'],
            'database_before_bytes': fresh['database_bytes'],
            'database_after_bytes': after['database_bytes'],
            'row_count': proof[0], 'row_sha256': proof[1],
            'physical_filesystem_reclaim_bytes': None,
            'catalog_preservation': True, 'row_preservation': True,
            'linked_row_preservation': True, 'linked_tables': linked_after,
        }
        gate.after(target, evidence)
        return evidence
    except Exception as exc:
        if attempted:
            raise OutcomeUnknown('HEAP_REWRITE_RECONCILIATION_REQUIRED') from exc
        raise
    finally:
        if not conn.closed:
            try:
                conn.execute('SELECT pg_advisory_unlock(%s)', (LOCK_KEY,))
            except Exception:
                conn.close()
