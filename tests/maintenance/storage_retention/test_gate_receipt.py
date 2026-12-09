from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from operations.maintenance.storage_retention.archive_match import compare
from operations.maintenance.storage_retention.attempt_plan import prepare
from operations.maintenance.storage_retention.gate_receipt import (
    EVIDENCE_KEYS,
    Evidence,
    ExactBatchGate,
    batch_digest,
    digest,
    record_attempt,
    signed_lock_window,
    validate,
)

TABLE = 'runtime.reconciliation_runs'
PLAN = prepare(TABLE, ('id',), [b'1\n', b'2\n'], ('1',))


@dataclass(frozen=True)
class Batch:
    candidate_ids: tuple[int, ...] = (1,)
    page_sha256: str = '1' * 64


def fixture():
    now = datetime.now(UTC)
    at = now.isoformat()
    identities = {'MAIN': 'a' * 64, 'SUB': 'b' * 64}
    signed = {label: {'state': 'FLAT', 'positions': 0, 'orders': 0, 'commands': 0,
                      'observed_at': at} for label in identities}
    recovery = {'state': 'SIGNED_EXIT_POSITION_SNAPSHOT_READ_ONLY',
                'immutable_exit_plan_lineage_checked': True,
                'account_position_counts': {'MAIN': 0, 'SUB': 0},
                'account_position_identity_and_protection_sha256': identities,
                'observed_at': at, 'release_authorized': False, 'rollback_ready': False,
                'runtime_behavior_verified': False, 'financial_mutation_authorized': False}
    match = compare(TABLE, ('id',), ('1',), [b'1\n'],
                    [b'COPY runtime.reconciliation_runs (id) FROM stdin;\n', b'1\n', b'\\.\n'])
    receipt = dict(schema_version=1, operation='RETENTION_DELETE', authorization='EXACT_BATCH',
                   installed_sha='a'*40, installed_manifest_sha256='c'*64, table=TABLE,
                   batch_sha256=batch_digest(TABLE, Batch()),
                   archive_match_sha256=digest(asdict(match)), plan_sha256=PLAN.sha256,
                   issued_at=at, account_identities=identities,
                   signed_proof=dict(signed=signed, recovery_snapshot=recovery, observed_at=at,
                                     financial=dict.fromkeys(('mainnet', 'permissions', 'arms',
                                                        'account_arms', 'queued', 'running'), 0)))
    receipt.update(dict.fromkeys(('archive_sha256', 'restore_proof_sha256', 'consumer_proof_sha256',
                                 'temporal_proof_sha256', 'policy_sha256'), 'd'*64))
    args = dict(table=TABLE, batch=Batch(), match=match, installed_sha='a'*40,
                installed_manifest_sha='c'*64, now=now,
                evidence={key: receipt[key] for key in EVIDENCE_KEYS},
                account_identities=identities, plan_sha256=PLAN.sha256)
    return receipt, args


def test_exact_scope_and_staleness():
    receipt, args = fixture()
    assert validate(receipt, **args) == digest(receipt)
    for key in ('archive_match_sha256', 'batch_sha256', 'installed_sha', 'authorization',
                'temporal_proof_sha256', 'consumer_proof_sha256', 'restore_proof_sha256',
                'plan_sha256'):
        wrong = dict(receipt, **{key: 'wrong'})
        with pytest.raises(RuntimeError):
            validate(wrong, **args)
    with pytest.raises(RuntimeError):
        validate(receipt, **dict(args, batch=Batch((2,))))
    with pytest.raises(RuntimeError):
        validate(receipt, **dict(args, now=args['now']+timedelta(seconds=16)))


def test_signed_lock_window_uses_oldest_timestamp_and_reserve():
    receipt, args = fixture()
    now = args['now']
    assert signed_lock_window(receipt, now) == 4.0
    receipt['signed_proof']['signed']['MAIN']['observed_at'] = (
        now-timedelta(seconds=9)).isoformat()
    assert signed_lock_window(receipt, now) == 3.0
    receipt['signed_proof']['recovery_snapshot']['observed_at'] = (
        now-timedelta(seconds=11)).isoformat()
    assert signed_lock_window(receipt, now) == 1.0
    receipt['issued_at'] = (now-timedelta(seconds=12)).isoformat()
    assert signed_lock_window(receipt, now) == 0.0
    receipt['issued_at'] = (now-timedelta(seconds=16)).isoformat()
    with pytest.raises(RuntimeError, match='GATE_LOCK_WINDOW_STALE'):
        signed_lock_window(receipt, now)
    with pytest.raises(RuntimeError):
        validate(receipt, **args)


def test_signed_pair_mandatory():
    receipt, args = fixture()
    for mutation in ('mainnet', 'missing_pair', 'positions', 'identity'):
        wrong = deepcopy(receipt)
        proof = wrong['signed_proof']
        if mutation == 'mainnet':
            proof['financial']['mainnet'] = 1
        elif mutation == 'missing_pair':
            del proof['signed']['SUB']
        elif mutation == 'positions':
            proof['signed']['MAIN']['positions'] = 1
        else:
            wrong['account_identities'] = {'MAIN': 'e'*64, 'SUB': 'f'*64}
        with pytest.raises(RuntimeError):
            validate(wrong, **args)


def test_pending_is_durable_and_prevents_other_batch(tmp_path: Path):
    tmp_path.chmod(0o700)
    path = record_attempt(tmp_path, 'a'*64, 'b'*64, PLAN)
    assert path.is_file() and path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        record_attempt(tmp_path, 'c'*64, 'd'*64, PLAN)
    assert b'DELETE_PENDING' in path.read_bytes()


def test_phase_checks_and_live_financial_drift(tmp_path, monkeypatch):
    from operations.maintenance.storage_retention import gate_receipt as G

    receipt, args = fixture()
    tmp_path.chmod(0o700)
    monkeypatch.setattr(G, 'read_protected', lambda path: receipt)
    seen = []

    def verifier(batch, phase):
        seen.append(phase)
        local = dict(receipt['signed_proof']['financial'])
        if phase == 'after':
            local['running'] = 1
        return Evidence(args['match'], args['evidence'], local, args['account_identities'])

    gate = ExactBatchGate(table=TABLE, receipt_path=tmp_path / 'receipt.json',
                          journal=tmp_path, installed_sha=args['installed_sha'],
                          installed_manifest_sha=args['installed_manifest_sha'],
                          verifier=verifier, plan=PLAN)
    with pytest.raises(RuntimeError, match='GATE_PHASE'):
        gate.verify(Batch(), phase='locked')
    gate.verify(Batch(), phase='before')
    gate.verify(Batch(), phase='locked')
    gate.record_attempt(Batch())
    with pytest.raises(RuntimeError, match='GATE_LOCAL_FINANCIAL_DRIFT'):
        gate.verify(Batch(), phase='after')
    assert seen == ['before', 'locked', 'after']
    assert (tmp_path / 'pending.json').exists()


def test_acquire_external_locks_preserves_gate_phase(tmp_path, monkeypatch):
    from operations.maintenance.storage_retention import db_evidence
    from operations.maintenance.storage_retention import gate_receipt as G

    receipt, args = fixture()
    conn = object()
    seen = []
    monkeypatch.setattr(G, 'read_protected', lambda path: receipt)
    monkeypatch.setattr(db_evidence, 'lock_pin_owners',
                        lambda connection, table: seen.append((connection, table)))
    evidence = Evidence(args['match'], args['evidence'],
                        receipt['signed_proof']['financial'], args['account_identities'])

    class Verifier:
        connection = conn

        def __call__(self, batch, phase):
            return evidence

    gate = ExactBatchGate(table=TABLE, receipt_path=tmp_path / 'receipt.json',
                          journal=tmp_path, installed_sha=args['installed_sha'],
                          installed_manifest_sha=args['installed_manifest_sha'],
                          verifier=Verifier(), plan=PLAN)
    with pytest.raises(RuntimeError, match='GATE_LOCK_SCOPE'):
        gate.acquire_pin_locks(conn, Batch())
    gate.verify(Batch(), phase='before')
    with pytest.raises(RuntimeError, match='GATE_LOCK_SCOPE'):
        gate.acquire_pin_locks(object(), Batch())
    with pytest.raises(RuntimeError, match='GATE_LOCK_SCOPE'):
        gate.acquire_pin_locks(conn, Batch((2,)))
    gate.acquire_pin_locks(conn, Batch())
    assert seen == [(conn, TABLE)] and gate.phase == 'before'
    assert not (tmp_path / 'pending.json').exists()
