"""Scoped historical flat boundary; never an inferred position close time.

Only exact current account/connector scopes after a verified historical
MAIN/SUB flat boundary may be screened against a named legacy CLOSED row.
Keep the row and its linked evidence. Review is not DELETE authorization.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .gate_receipt import HEX, digest, need, validate_signed

STRATEGIES = {'MAIN': 'p90l90_legacy_main_ltc_inj', 'SUB': 'p90l90_legacy_sub_dot_arb_apt'}
VERSION = '2.0-p90l90-real-main-sub-20261028'
# Exact direct-reference inventory for the currently reviewed legacy pin.
REFS = {
    ('control', 'account_mutation_recovery_events', 'strategy_position_id'),
    ('control', 'owner_full_contour_diagnostic_runs', 'strategy_position_id'),
    ('runtime', 'capital_reservations', 'strategy_position_id'),
    ('runtime', 'effective_protection_evidence', 'strategy_position_id'),
    ('runtime', 'exchange_position_slot_claims', 'strategy_position_id'),
    ('runtime', 'lifecycle_faults', 'strategy_position_id'),
    ('runtime', 'owner_manual_interventions', 'position_id'),
    ('runtime', 'owner_manual_interventions', 'trade_id'),
    ('runtime', 'position_exit_attribution', 'position_id'),
    ('runtime', 'position_exit_attribution', 'trade_id'),
    ('runtime', 'position_exit_claims', 'strategy_position_id'),
    ('runtime', 'position_lifecycle_events', 'position_id'),
    ('runtime', 'position_lifecycle_events', 'trade_id'),
    ('runtime', 'position_ownership', 'position_id'),
    ('runtime', 'position_ownership', 'trade_id'),
    ('runtime', 'protection_events', 'position_id'),
    ('runtime', 'protection_events', 'trade_id'),
    ('runtime', 'trade_lifecycle_events', 'strategy_position_id'),
    ('strategy_entry', 'reverse_transitions', 'strategy_position_id'),
    ('strategy_exit', 'execution_materialization_blocks', 'strategy_position_id'),
    ('strategy_exit', 'execution_requests', 'strategy_position_id'),
    ('strategy_exit', 'exit_decisions', 'strategy_position_id'),
    ('strategy_exit', 'exit_observations', 'strategy_position_id'),
    ('strategy_exit', 'shadow_evaluations', 'strategy_position_id'),
    ('supervisor', 'account_position_snapshots', 'position_id'),
    ('supervisor', 'dispatcher_hold_context', 'position_id'),
    ('supervisor', 'exit_decisions', 'position_id'),
    ('supervisor', 'exit_economics_snapshots', 'position_id'),
    ('supervisor', 'position_structure_handoff', 'position_id'),
    ('supervisor', 'snapshots', 'position_id'),
    ('supervisor', 'transitions', 'position_id'),
}


@dataclass(frozen=True)
class Fence:
    at: datetime
    scopes: frozenset[tuple[str, str]]
    audit_sha256: str


@dataclass(frozen=True)
class Interval:
    account: str
    connector: str
    identity: str
    started: datetime
    finished: datetime


def parse_at(value: str) -> datetime:
    at = datetime.fromisoformat(value)
    need(at.utcoffset() is not None, 'HISTORICAL_FENCE_TIME')
    return at.astimezone(UTC)


def from_audit(raw: bytes, expected_sha: str,
               routes: dict[str, tuple[str, str, str]]) -> Fence:
    """Verify bytes from a protected release audit, pinned independently.

    Routes are the independently read current registered account, connector,
    and exchange UID. The UID is hashed locally and is never returned.
    """
    need(0 < len(raw) <= 8*1024**2 and HEX.fullmatch(expected_sha) is not None
         and hashlib.sha256(raw).hexdigest() == expected_sha, 'HISTORICAL_AUDIT_HASH')
    need(set(routes) == set(STRATEGIES)
         and all(len(v) == 3 and all(isinstance(x, str) and x for x in v)
                 for v in routes.values())
         and all(len({v[i] for v in routes.values()}) == 2 for i in range(3)),
         'HISTORICAL_ROUTE_SCOPE')
    identities = {label: hashlib.sha256(json.dumps(
        [label, account, uid, []], separators=(',', ':'), ensure_ascii=True,
    ).encode('ascii')).hexdigest() for label, (account, _, uid) in routes.items()}
    rows = [json.loads(line) for line in raw.splitlines()]
    need(len(rows) >= 4 and [r['phase'] for r in rows[-4:]] == [
        'RETAINED_STABILITY_SAMPLE', 'RETAINED_STABILITY_ACCEPTED',
        'COMPONENT_RUNTIME_ACCEPTED', 'OBSERVER_RELEASE_COMMITTED',
    ], 'HISTORICAL_AUDIT_NOT_TERMINAL')
    event = rows[-4]
    at = parse_at(event['at'])
    times = [parse_at(r['at']) for r in rows[-4:]]
    need(times == sorted(times) and (times[-1]-at).total_seconds() <= 60,
         'HISTORICAL_AUDIT_TIMELINE')
    sample = event['sample']
    need(event['state'] == 'STABILITY_ACCEPTED' and sample['observer_ready'] is True
         and type(sample['owner_count']) is int and sample['owner_count'] == 1
         and len(sample['owners']) == 1
         and sample['owners'][0]['commit'] == rows[-1]['loaded_commit']
         and HEX.fullmatch(rows[-1]['receipt_sha256']) is not None,
         'HISTORICAL_OWNER_UNVERIFIED')
    validate_signed({**sample, 'observed_at': event['at']}, at, identities)
    # Use the later terminal commit boundary, not the earliest account read.
    return Fence(times[-1], frozenset((a, c) for a, c, _ in routes.values()), expected_sha)


def verify_intervals(fence: Fence, intervals: list[Interval]) -> tuple[int, int]:
    need(0 < len(intervals) <= 1000, 'HISTORICAL_PAGE_SIZE')
    for row in intervals:
        need(row.identity == 'PROVEN' and (row.account, row.connector) in fence.scopes
             and row.started.utcoffset() is not None and row.finished.utcoffset() is not None
             and fence.at < row.started <= row.finished, 'HISTORICAL_PAGE_OUT_OF_SCOPE')
    return (int(min(r.started for r in intervals).timestamp()*1000),
            int(max(r.finished for r in intervals).timestamp()*1000)+1)


def verify_legacy_row(raw: str, expected_row_sha: str, fence: Fence) -> dict[str, Any]:
    """Preserve exact unbound row bytes, not a legacy identity-status fallback.

    The independently pinned full-row digest includes the original status.
    No historical identity label is interpreted as an account assignment.
    """
    need(hashlib.sha256(raw.encode()).hexdigest() == expected_row_sha,
         'HISTORICAL_LEGACY_ROW_DRIFT')
    row = json.loads(raw)
    need(row['state'] == 'CLOSED' and row['identity_status'] != 'PROVEN'
         and row['close_link_status'] == 'UNRESOLVED_EXACT_LINK'
         and row['closed_at'] is None
         and parse_at(row['fill_at']) < fence.at and parse_at(row['created_at']) < fence.at
         and all(row[k] is None for k in ('trading_account_id',
                    'strategy_execution_binding_id', 'execution_leg', 'position_mode_state_ref',
                    'entry_decision_id', 'entry_execution_request_id',
                    'exchange_position_slot_claim_id')),
         'HISTORICAL_LEGACY_STATE')
    return row


def legacy_proof(connection: Any, fence: Fence, position_id: str,
                 expected_row_sha: str) -> dict[str, Any]:
    """Re-read exact legacy row and all known direct-reference surfaces.

    Caller owns a repeatable-read snapshot (and, for a future write, locks
    of all pin owners). No attribution or close timestamp is synthesized.
    """
    from psycopg import sql

    result = connection.execute(
        'SELECT to_jsonb(x)::text FROM runtime.position_ownership x WHERE position_id=%s',
        (position_id,),
    ).fetchall()
    need(len(result) == 1, 'HISTORICAL_LEGACY_ROW_MISSING')
    row = verify_legacy_row(result[0][0], expected_row_sha, fence)
    inventory = connection.execute(
        """SELECT table_schema,table_name,column_name FROM information_schema.columns
            WHERE column_name IN ('position_id','strategy_position_id','position_ownership_id',
                                  'trade_id')
              AND table_schema IN ('runtime','control','strategy_entry','strategy_exit',
                                   'safety','supervisor')"""
    ).fetchall()
    need(set(inventory) == REFS, 'HISTORICAL_REFERENCE_CONTRACT_CHANGED')
    observed = {}
    for schema, table, column in sorted(REFS):
        key = schema+'.'+table+'.'+column
        value = row['trade_id'] if column == 'trade_id' else position_id
        rel = sql.Identifier(schema, table)
        col = sql.Identifier(column)
        if schema == 'supervisor' and table in ('snapshots', 'transitions',
                                                'dispatcher_hold_context'):
            # Keep all linked records and refuse a null or later observation.
            when = (sql.SQL('assessment_observed_at IS NULL OR consumed_at IS NULL OR '
                            'assessment_observed_at >= %s OR consumed_at >= %s')
                    if table == 'dispatcher_hold_context' else
                    sql.SQL('observed_at_epoch_ms IS NULL OR '
                            'to_timestamp(observed_at_epoch_ms/1000.0) >= %s'))
            params = ((fence.at, fence.at, value) if table == 'dispatcher_hold_context'
                      else (fence.at, value))
            count, unsafe = connection.execute(sql.SQL(
                'SELECT count(*),count(*) FILTER (WHERE {}) FROM {} WHERE {}=%s'
            ).format(when, rel, col), params).fetchone()
            need(unsafe == 0, 'HISTORICAL_SUPERVISOR_PIN')
        else:
            count = connection.execute(sql.SQL('SELECT count(*) FROM {} WHERE {}=%s')
                                       .format(rel, col), (value,)).fetchone()[0]
            need(count == int(schema == 'runtime' and table == 'position_ownership'),
                 'HISTORICAL_LINKED_POSITION_EVIDENCE')
        observed[key] = count
    return {'legacy_position_id': position_id, 'legacy_row_sha256': expected_row_sha,
            'historical_audit_sha256': fence.audit_sha256, 'boundary': fence.at.isoformat(),
            'reference_counts': observed, 'disposition': 'KEEP_LEGACY_AND_LINKED_EVIDENCE'}


def review(connection: Any, fence: Fence, intervals: list[Interval], *, position_id: str,
           expected_row_sha: str) -> dict[str, Any]:
    """Screen exactly one hypothetical page, still no DELETE authorization."""
    from .reconciliation_temporal import SOURCES

    lo, hi = verify_intervals(fence, intervals)
    proof = legacy_proof(connection, fence, position_id, expected_row_sha)
    query = ' UNION ALL '.join(
        f"SELECT '{name}' AS pin WHERE EXISTS ({predicate}"
        + (' AND position_id<>%(legacy)s' if name == 'position_ownership' else '') + ')'
        for name, predicate in SOURCES
    )
    pins = connection.execute(query, {'lo': lo, 'hi': hi, 'legacy': position_id}).fetchall()
    found = sorted(str(r[0]) for r in pins)
    need(len(set(found)) == len(found) and set(found) <= {n for n, _ in SOURCES},
         'HISTORICAL_PIN_RESULT')
    result = {**proof, 'lo_ms': lo, 'hi_ms': hi, 'remaining_pins': found,
              'authorized': False}
    return {**result, 'review_sha256': digest(result)}
