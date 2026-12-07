"""Fixed PostgreSQL evidence provider for the existing retention Gate.

This module owns no DELETE or scheduler. It rechecks complete COPY bytes,
current financial controls, registered account routes, and exact historical
pins on the same connection used by the executor. Locks fail immediately
rather than queueing behind active trading writers.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .archive_match import KEYS, MAX_BATCH, MAX_BATCH_BYTES, Match, row_id
from .gate_receipt import digest, need
from .historical_fence import REFS, STRATEGIES, VERSION, Fence, Interval, parse_at, review

FINANCIAL_SQL = """SELECT
    (SELECT count(*) FROM control.execution_gates WHERE mode='mainnet' AND enabled IS DISTINCT FROM 0),
    (SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled),
    (SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'),
    (SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE'),
    (SELECT count(*) FROM runtime.trade_commands WHERE state='queued'),
    (SELECT count(*) FROM runtime.trade_commands WHERE state='running'),
    (SELECT count(*) FROM control.execution_gates WHERE mode='mainnet')"""
FINANCIAL_KEYS = ('mainnet', 'permissions', 'arms', 'account_arms', 'queued', 'running')
FINANCIAL_OWNERS = {'control.execution_gates', 'strategy_entry.execution_permissions',
                    'control.live_arm_sessions', 'control.account_live_arm_sessions',
                    'runtime.trade_commands'}
ROUTE_OWNERS = {'strategy_entry.strategy_activations',
                'strategy_entry.strategy_execution_bindings',
                'identity.trading_accounts', 'identity.account_connectors'}
ROUTE_SQL = """SELECT a.strategy_id,t.account_kind,t.trading_account_id,
    c.account_connector_id,t.external_account_ref,b.execution_leg,b.execution_role,
    b.allocation_mode,t.account_type,t.environment,t.venue_id,t.status,
    c.connector_kind,c.adapter_id,c.status,
    (nullif(btrim(c.credential_ref),'') IS NOT NULL)
    FROM strategy_entry.strategy_activations a
    LEFT JOIN strategy_entry.strategy_execution_bindings b
      ON b.strategy_activation_id=a.activation_id AND b.binding_state='ACTIVE'
      AND b.effective_from<=%s AND (b.effective_to IS NULL OR b.effective_to>%s)
    LEFT JOIN identity.trading_accounts t ON t.trading_account_id=b.trading_account_id
    LEFT JOIN identity.account_connectors c ON c.trading_account_id=t.trading_account_id
      AND c.status='ACTIVE' AND c.retired_at IS NULL
    WHERE a.enabled AND a.strategy_version=%s AND a.strategy_id=ANY(%s)
    ORDER BY a.strategy_id,c.account_connector_id"""
# Exact relations from reconciliation_temporal.SOURCES. Keep this set explicit
# so new upstream pin surfaces require reviewed lock coverage.
TEMPORAL_OWNERS = {'runtime.position_ownership', 'runtime.trade_commands',
    'runtime.executions', 'runtime.exchange_order_history',
    'runtime.exchange_position_slot_claims', 'runtime.capital_reservations',
    'runtime.connection_events', 'runtime.private_events', 'safety.system_events',
    'control.account_mutation_recovery_events', 'control.pre_send_account_recovery_events',
    'strategy_entry.entry_decisions', 'strategy_entry.execution_requests',
    'strategy_exit.exit_decisions', 'strategy_exit.execution_requests',
    'runtime.position_lifecycle_events', 'runtime.trade_lifecycle_events',
    'runtime.protection_events', 'runtime.effective_protection_evidence'}


def financial(connection: Any) -> dict[str, int]:
    row = connection.execute(FINANCIAL_SQL).fetchone()
    need(row is not None and len(row) == 7 and row[-1] == 1
         and all(type(v) is int and v == 0 for v in row[:-1]), 'PG_FINANCIAL_DRIFT')
    return dict(zip(FINANCIAL_KEYS, row[:-1], strict=True))


def routes(connection: Any, now: datetime) -> dict[str, tuple[str, str, str]]:
    need(now.utcoffset() is not None, 'PG_ROUTE_TIME')
    rows = connection.execute(ROUTE_SQL, (now, now, VERSION, list(STRATEGIES.values()))).fetchall()
    need(len(rows) == 2, 'PG_ROUTE_COUNT')
    result = {}
    for row in rows:
        strategy, label, account, connector, uid, *contract = row
        need(label in STRATEGIES and STRATEGIES[label] == strategy and label not in result
             and tuple(contract) == ('PRIMARY', 'PRIMARY', 'DEDICATED_STRATEGY', 'UNIFIED',
                                     'MAINNET', 'venue-bybit', 'ACTIVE', 'CEX_PRIVATE_RUNTIME',
                                     'BYBIT_V5_PRIVATE', 'ACTIVE', True)
             and all(isinstance(x, str) and x for x in (account, connector, uid))
             and uid.isascii() and uid.isdigit() and int(uid) > 0, 'PG_ROUTE_CONTRACT')
        result[label] = (account, connector, uid)
    need(set(result) == set(STRATEGIES)
         and all(len({v[i] for v in result.values()}) == 2 for i in range(3)), 'PG_ROUTE_COLLISION')
    return result


def identity_digests(pair: dict[str, tuple[str, str, str]]) -> dict[str, str]:
    return {label: hashlib.sha256(json.dumps([label, account, uid, []],
             separators=(',', ':'), ensure_ascii=True).encode('ascii')).hexdigest()
            for label, (account, _, uid) in pair.items()}


def intervals(table: str, rows: list[Any]) -> list[Interval]:
    """Use the full page, including KEEP rows, not only candidate timestamps."""
    need(table in KEYS and 0 < len(rows) <= MAX_BATCH, 'PG_PAGE_SCOPE')
    result = []
    for row in rows:
        if table == 'runtime.reconciliation_runs':
            need(row.valid_time, 'PG_RECONCILIATION_TIME')
            result.append(Interval(row.account, row.connector, row.identity,
                          datetime.fromtimestamp(row.started/1000, UTC),
                          datetime.fromtimestamp(row.finished/1000, UTC)))
        else:
            data = json.loads(row[2])
            need(str(data[KEYS[table]]) == str(row[0]), 'PG_PAGE_IDENTITY')
            times = [row[1]]
            for key in ('started_at', 'completed_at', 'observed_at', 'created_at', 'updated_at'):
                if data.get(key) is not None:
                    times.append(parse_at(data[key]))
            need(all(isinstance(t, datetime) and t.utcoffset() is not None for t in times),
                 'PG_STATE_TIME')
            result.append(Interval(data['trading_account_id'], data['account_connector_id'],
                                   data['identity_status'], min(times), max(times)))
    return result


def lock_pin_owners(connection: Any, table: str) -> None:
    """Only inside the exact executor transaction; no arbitrary SQL targets."""
    from psycopg import sql
    need(table in KEYS and connection.info.transaction_status == 2, 'PG_LOCK_TRANSACTION')
    owners = TEMPORAL_OWNERS | FINANCIAL_OWNERS | ROUTE_OWNERS | {
        s+'.'+t for s, t, _ in REFS}
    for name in sorted(owners - {table}):
        connection.execute(sql.SQL('LOCK TABLE {} IN SHARE MODE NOWAIT').format(
            sql.Identifier(*name.split('.'))))


def copy_rows(connection: Any, table: str, ids: tuple[str, ...]) -> tuple[tuple[str, ...], list[bytes]]:
    """Canonical full-row text COPY, explicit column order and bounded output."""
    from psycopg import sql
    need(table in KEYS and 0 < len(ids) <= MAX_BATCH and len(set(ids)) == len(ids), 'PG_COPY_SCOPE')
    columns = tuple(r[0] for r in connection.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass "
        "AND attnum>0 AND NOT attisdropped AND attgenerated='' ORDER BY attnum", (table,)
    ).fetchall())
    need(KEYS[table] in columns and len(set(columns)) == len(columns), 'PG_COPY_COLUMNS')
    query = sql.SQL('COPY (SELECT {} FROM {} WHERE {}=ANY(%s)) TO STDOUT').format(
        sql.SQL(',').join(map(sql.Identifier, columns)), sql.Identifier(*table.split('.')),
        sql.Identifier(KEYS[table]))
    values = [int(i) for i in ids] if table == 'runtime.reconciliation_runs' else list(ids)
    chunks = bytearray()
    with connection.cursor().copy(query, (values,)) as stream:
        for chunk in stream:
            chunks.extend(chunk)
            need(len(chunks) <= MAX_BATCH_BYTES, 'PG_COPY_SIZE')
    need(chunks.endswith(b'\n'), 'PG_COPY_TERMINATOR')
    # Text COPY escapes embedded LF/TAB/CR; only LF is a row separator.
    result = [line+b'\n' for line in bytes(chunks).split(b'\n')[:-1]]
    keys = [row_id(line, columns, table).decode('ascii') for line in result]
    need(len(keys) == len(ids) and set(keys) == set(ids), 'PG_COPY_ID_DRIFT')
    return columns, result


def match_live(table: str, columns: tuple[str, ...], rows: list[bytes],
               match: Match) -> None:
    """Recheck complete archived bytes, without rereading the large dump under lock."""
    hashes = {row_id(line, columns, table): hashlib.sha256(line).digest() for line in rows}
    keys = sorted(hashes)
    need(table == match.table and columns == match.columns
         and len(rows) == len(keys) == match.count
         and hashlib.sha256(b'\n'.join(keys)+b'\n').hexdigest() == match.ids_sha256
         and hashlib.sha256(b''.join(hashes[k] for k in keys)).hexdigest() == match.rows_sha256,
         'PG_ARCHIVE_MATCH_DRIFT')


@dataclass(frozen=True)
class DatabaseEvidence:
    local_financial: dict[str, int]
    account_identities: dict[str, str]
    temporal_sha256: str


def check(connection: Any, *, table: str, rows: list[Any], fence: Fence,
          legacy_id: str, legacy_sha: str, now: datetime) -> DatabaseEvidence:
    """Same check before and inside write transaction, on original page intervals."""
    pair = routes(connection, now)
    need(frozenset((a, c) for a, c, _ in pair.values()) == fence.scopes, 'PG_FENCE_ROUTE_DRIFT')
    proof = review(connection, fence, intervals(table, rows), position_id=legacy_id,
                   expected_row_sha=legacy_sha)
    need(proof['remaining_pins'] == [], 'PG_TEMPORAL_PIN')
    return DatabaseEvidence(financial(connection), identity_digests(pair), digest(proof))
