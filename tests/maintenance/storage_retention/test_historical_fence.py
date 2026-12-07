import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest

from operations.maintenance.storage_retention.historical_fence import (
    Interval,
    from_audit,
    verify_intervals,
)


def fixture():
    routes = {'MAIN': ('a', 'ca', '1'), 'SUB': ('b', 'cb', '2')}
    now = datetime.now(UTC)
    at = now.isoformat()
    ids = {label: hashlib.sha256(json.dumps([label, account, uid, []],
           separators=(',', ':')).encode()).hexdigest()
           for label, (account, _, uid) in routes.items()}
    sample = {'observer_ready': True, 'owner_count': 1, 'owners': [{'commit': 'c'*40}],
              'financial': dict.fromkeys(('mainnet', 'permissions', 'arms',
                                          'account_arms', 'queued', 'running'), 0),
              'signed': {k: {'state': 'FLAT', 'positions': 0, 'orders': 0,
                            'commands': 0, 'observed_at': at} for k in routes},
              'recovery_snapshot': {'state': 'SIGNED_EXIT_POSITION_SNAPSHOT_READ_ONLY',
                   'immutable_exit_plan_lineage_checked': True,
                   'account_position_counts': {'MAIN': 0, 'SUB': 0},
                   'account_position_identity_and_protection_sha256': ids,
                   'observed_at': at, 'release_authorized': False, 'rollback_ready': False,
                   'runtime_behavior_verified': False, 'financial_mutation_authorized': False}}
    rows = [dict(phase='RETAINED_STABILITY_SAMPLE', at=at,
                 state='STABILITY_ACCEPTED', sample=sample),
            dict(phase='RETAINED_STABILITY_ACCEPTED', at=at),
            dict(phase='COMPONENT_RUNTIME_ACCEPTED', at=at),
            dict(phase='OBSERVER_RELEASE_COMMITTED', at=(now+timedelta(seconds=1)).isoformat(),
                 loaded_commit='c'*40, receipt_sha256='d'*64)]
    return routes, rows


def build(routes, rows):
    raw = '\n'.join(json.dumps(x) for x in rows).encode()
    return from_audit(raw, hashlib.sha256(raw).hexdigest(), routes)


def test_exact_historical_boundary_and_pair():
    routes, rows = fixture()
    fence = build(routes, rows)
    start = fence.at+timedelta(seconds=1)
    lo, hi = verify_intervals(fence, [Interval('a', 'ca', 'PROVEN', start, start)])
    assert hi == lo+1
    for bad in (Interval('a', 'ca', 'PROVEN', fence.at, start),
                Interval('b', 'other', 'PROVEN', start, start),
                Interval('b', 'cb', 'LEGACY_UNKNOWN', start, start),
                Interval('third', 'cc', 'PROVEN', start, start)):
        with pytest.raises(RuntimeError):
            verify_intervals(fence, [bad])


def test_signed_and_terminal_receipts_mandatory():
    routes, rows = fixture()
    with pytest.raises(RuntimeError):
        build(routes, rows[:-1])
    with pytest.raises(RuntimeError):
        build(dict(routes, SUB=('third', 'cc', '3')), rows)
    rows[0]['sample']['signed']['SUB']['positions'] = 1
    with pytest.raises(RuntimeError):
        build(routes, rows)
