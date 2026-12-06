"""One-index concurrent physical rewrite primitive.

Not a production entrypoint or authorization system. A trusted installed
binding must independently implement the gate protocol (fresh signed account
and consumer/lock proof, tested restore, actual peak space budget, exact job
authorization and durable journal). No such production binding is supplied.
The isolated PostgreSQL integration test exercises the real SQL operation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .reclaim_diagnostics import GROUPS, INDEX_FIELDS, INDEX_SQL, TABLE_SQL

# Shared by future physical-reclaim jobs, not a replacement for coordination
# with retention, migrations and other writers.
LOCK_KEY = 642_001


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


def need(condition: bool, reason: str) -> None:
    if not condition:
        raise ReclaimBlocked(reason)


def snapshot(conn: Any, target: Target) -> dict[str, Any]:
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
