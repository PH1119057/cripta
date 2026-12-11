"""Pure conservative physical-reclaim screening, never grants execution.

The caller supplies validated settings and freshly measured evidence. Sizes
and unused pages are estimates, not promised ext4 reclaim. The eventual
executor must independently verify identity, locks, restore and consumer gates.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

GIB = 1024**3
MIB = 1024**2

# Closed exact heap profiles; canonical native parent and private/financial
# tables remain outside the offline heap path.
HEAP_REWRITE_RELATIONS = frozenset({
    'analytics.public_market_source_seconds', 'analytics.market_publications',
    'analytics.native_public_trade_source_events',
})


def heap_diagnostic_group(relation: str) -> str:
    return ('native_source' if relation == 'analytics.native_public_trade_source_events'
            else 'market')


def plan(report: dict[str, Any], cfg: dict[str, Any], *, now: datetime,
         maintenance_requested: bool, min_unused_bytes: int,
         min_unused_pct: int, growth_margin_bytes: int,
         max_age_seconds: int = 120) -> dict[str, Any]:
    if (type(min_unused_bytes) is not int or min_unused_bytes <= 0
            or type(min_unused_pct) is not int or not 0 < min_unused_pct <= 100
            or type(growth_margin_bytes) is not int or growth_margin_bytes < 0
            or type(max_age_seconds) is not int or not 0 < max_age_seconds <= 300):
        raise ValueError('RECLAIM_POLICY_INVALID')
    result: dict[str, Any] = {'authorized': False, 'candidates': [], 'heap_review': [],
                              'heap_candidates': [], 'status': 'DIAGNOSTICS_REQUIRED'}
    if report.get('mode') != 'READ_ONLY_PHYSICAL_DIAGNOSTICS' or not report.get('complete'):
        return result
    started = datetime.fromisoformat(report['utc'])
    finished = datetime.fromisoformat(report['finished_utc'])
    if not started <= finished <= now or (now-started).total_seconds() > max_age_seconds:
        result['status'] = 'STALE_DIAGNOSTICS'
        return result
    root = report['volumes_after']['/']
    data = report['volumes_after']['/data/cripta']
    if (root['device'] != report['volumes_before']['/']['device']
            or data['device'] != report['volumes_before']['/data/cripta']['device']
            or root['device'] == data['device']):
        result['status'] = 'VOLUME_IDENTITY_UNVERIFIED'
        return result
    wal = report['wal_bytes']
    if type(wal) is not int or wal < 0:
        return result
    reserve = max(GIB, cfg['emergency_reserve_mib'] * MIB)
    if report['active_index_jobs'] or report['active_vacuum_jobs']:
        result['status'] = 'COMPETING_MAINTENANCE'
        return result
    result['status'] = 'REVIEW_REQUIRED' if maintenance_requested else 'WATCH_ONLY'
    for table in report['tables']:
        if not table['complete']:
            continue
        heap_free = sum(h['approx_free_bytes'] for h in table['heaps'])
        result['heap_review'].append({
            'relation': table['relation'], 'internal_approx_free_bytes': heap_free,
            'physical_reclaim_bytes': None, 'method': 'REVIEW_HEAP_RETENTION_AND_REWRITE',
            'authorized': False,
        })
        # Advisory only. Charge the entire old relation size twice for
        # conservative copy/WAL screening; actual peak scratch/WAL and restore
        # evidence must be independently supplied to the execution gate.
        total = table.get('total_bytes')
        if (table['relation'] in HEAP_REWRITE_RELATIONS
                and type(total) is int and total > 0
                and type(table.get('oid')) is int and table['oid'] > 0
                and type(table.get('relfilenode')) is int and table['relfilenode'] > 0
                and table.get('tablespace') == 0
                and min_unused_bytes <= heap_free <= total
                and heap_free * 100 >= total * min_unused_pct):
            required = reserve + 2 * total + wal + growth_margin_bytes
            result['heap_candidates'].append({
                'relation': table['relation'], 'table_oid': table['oid'],
                'relfilenode': table['relfilenode'], 'current_bytes': total,
                'internal_approx_free_bytes': heap_free, 'physical_reclaim_bytes': None,
                'method': 'VACUUM_FULL_OFFLINE_REVIEW',
                'screen_required_root_bytes': required,
                'screen': 'ADDITIONAL_GATES_REQUIRED' if root['available_bytes'] >= required
                else 'INSUFFICIENT_HEADROOM',
                'required_gates': ['FRESH_IDENTITY_AND_LOCKS', 'PROTECTED_CONSUMER_PROOF',
                                   'BACKUP_RESTORE_PROOF', 'SIGNED_ACCOUNT_SAFETY',
                                   'PEAK_WAL_AND_SORT_BUDGET', 'EXACT_JOB_AUTHORIZATION',
                                   'OFFLINE_WRITER_EXCLUSION', 'FULL_ROW_FINGERPRINT'],
                'authorized': False,
            })
        for idx in table['indexes']:
            if (idx.get('status') != 'MEASURED' or idx['am'] != 'btree'
                    or not all(idx[k] for k in ('valid', 'ready', 'live'))
                    or idx['exclusion'] or idx['tablespace'] != 0
                    or idx['table_oid'] != table['oid']):
                continue
            size, unused = idx['measured_bytes'], idx['internal_unused_page_bytes']
            if (size <= 0 or unused < min_unused_bytes or unused > size
                    or unused * 100 < size * min_unused_pct):
                continue
            # Screening only. Two index sizes for new copy and WAL allowance,
            # plus current WAL and growth margin. Scratch sort and WAL peaks
            # must be independently measured by the future executor.
            required = reserve + 2 * size + wal + growth_margin_bytes
            result['candidates'].append({
                'relation': table['relation'], 'index': idx['schema'] + '.' + idx['name'],
                'oid': idx['oid'], 'table_oid': table['oid'], 'relfilenode': idx['relfilenode'],
                'index_schema': idx['schema'], 'index_name': idx['name'],
                'definition': idx['definition'], 'current_bytes': size,
                'internal_unused_page_bytes': unused,
                'physical_reclaim_bytes': None, 'method': 'REINDEX_CONCURRENTLY_REVIEW',
                'screen_required_root_bytes': required,
                'screen': 'ADDITIONAL_GATES_REQUIRED' if root['available_bytes'] >= required
                else 'INSUFFICIENT_HEADROOM',
                'required_gates': ['FRESH_IDENTITY_AND_LOCKS', 'PROTECTED_CONSUMER_PROOF',
                                   'BACKUP_RESTORE_PROOF', 'SIGNED_ACCOUNT_SAFETY',
                                   'PEAK_WAL_AND_SORT_BUDGET', 'EXACT_JOB_AUTHORIZATION'],
                'authorized': False,
            })
    result['candidates'].sort(key=lambda x: x['internal_unused_page_bytes'], reverse=True)
    result['heap_review'].sort(key=lambda x: x['internal_approx_free_bytes'], reverse=True)
    result['heap_candidates'].sort(key=lambda x: x['internal_approx_free_bytes'], reverse=True)
    return result
