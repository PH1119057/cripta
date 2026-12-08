"""Exact approval is independent of an ephemeral signed proof."""
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

import pytest

from operations.maintenance.storage_retention.admission_receipt import build
from operations.maintenance.storage_retention.archive_match import compare
from operations.maintenance.storage_retention.attempt_plan import prepare
from operations.maintenance.storage_retention.gate_receipt import (
    FINANCIAL,
    Evidence,
    batch_digest,
    digest,
)


@dataclass(frozen=True)
class Batch:
    candidate_ids: tuple[int, ...] = (1,)
    page_sha256: str = 'a'*64


def inputs():
    table = 'runtime.reconciliation_runs'
    batch = Batch()
    plan = prepare(table, ('id',), [b'1\n', b'2\n'], ('1',))
    match = compare(table, ('id',), ('1',), [b'1\n'],
                    [b'COPY runtime.reconciliation_runs (id) FROM stdin;\n', b'1\n', b'\\.\n'])
    now = datetime.now(UTC)
    at = now.isoformat()
    identities = {'MAIN': 'a'*64, 'SUB': 'b'*64}
    financial = dict.fromkeys(FINANCIAL, 0)
    signed = {
        'observed_at': at, 'financial': financial,
        'signed': {label: dict(state='FLAT', positions=0, orders=0, commands=0,
                              observed_at=at) for label in identities},
        'recovery_snapshot': {
            'state': 'SIGNED_EXIT_POSITION_SNAPSHOT_READ_ONLY',
            'immutable_exit_plan_lineage_checked': True,
            'account_position_counts': {'MAIN': 0, 'SUB': 0},
            'account_position_identity_and_protection_sha256': identities,
            'release_authorized': False, 'rollback_ready': False,
            'runtime_behavior_verified': False, 'financial_mutation_authorized': False,
            'observed_at': at,
        },
    }
    proofs = {'archive_sha256': 'c'*64, 'restore_proof_sha256': 'd'*64,
              'consumer_proof_sha256': 'e'*64, 'temporal_proof_sha256': 'f'*64}
    approval = dict(schema_version=1, operation='RETENTION_DELETE',
                    authorization='EXACT_BATCH', installed_sha='a'*40,
                    installed_manifest_sha256='1'*64, table=table,
                    batch_sha256=batch_digest(table, batch), plan_sha256=plan.sha256,
                    archive_match_sha256=digest(asdict(match)), **proofs)
    sha = digest(approval)
    evidence = Evidence(match, {**proofs, 'policy_sha256': sha}, financial, identities)
    return approval, dict(expected_approval_sha=sha, table=table, batch=batch, plan=plan,
                          evidence=evidence, signed=signed, installed_sha='a'*40,
                          installed_manifest_sha='1'*64, now=now)


def test_exact_approval_required():
    approval, args = inputs()
    receipt = build(approval, **args)
    assert receipt['policy_sha256'] == digest(approval)
    assert receipt['authorization'] == 'EXACT_BATCH'
    for key in ('plan_sha256', 'batch_sha256', 'installed_sha', 'consumer_proof_sha256',
                'archive_sha256', 'temporal_proof_sha256'):
        changed = dict(approval, **{key: 'bad'})
        with pytest.raises(RuntimeError):
            build(changed, **args)
    with pytest.raises(RuntimeError):
        build(dict(approval, authorized=True), **args)
    with pytest.raises(RuntimeError):
        build(approval, **dict(args, batch=Batch((2,))))


def test_fresh_signed_and_actual_local_financial_required():
    approval, args = inputs()
    with pytest.raises(RuntimeError, match='RECEIPT_SIGNED_STALE'):
        build(approval, **dict(args, now=args['now']+timedelta(seconds=16)))
    signed = deepcopy(args['signed'])
    signed['signed']['SUB']['orders'] = 1
    with pytest.raises(RuntimeError, match='RECEIPT_SIGNED_INVENTORY'):
        build(approval, **dict(args, signed=signed))
    old = args['evidence']
    blocked = Evidence(old.match, old.digests, dict(old.local_financial, arms=1),
                       old.account_identities)
    with pytest.raises(RuntimeError, match='ADMISSION_LOCAL_FINANCIAL'):
        build(approval, **dict(args, evidence=blocked))
