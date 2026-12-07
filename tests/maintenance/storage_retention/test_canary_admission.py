from copy import deepcopy

import pytest

from operations.maintenance.storage_retention import canary_admission as A
from operations.maintenance.storage_retention import canary_worker as W
from operations.maintenance.storage_retention.archive_match import compare
from operations.maintenance.storage_retention.attempt_plan import prepare
from operations.maintenance.storage_retention.gate_receipt import digest


def test_approval_pins_full_plan_not_just_count(monkeypatch):
    from dataclasses import asdict

    table = 'runtime.account_state_generations'
    cols = ('generation_id',)
    rows = [b'id1\n', b'id2\n']
    plan = prepare(table, cols, rows, ('id1',))
    match = compare(table, cols, ('id1',), rows[:1],
                    [b'COPY runtime.account_state_generations (generation_id) FROM stdin;\n',
                     *rows, b'\\.\n'])
    monkeypatch.setitem(W.APPROVED, 'generation', ('a'*64, plan.sha256))
    report = dict(family='generation', authorized=False, batch_sha256='a'*64,
                  plan_sha256=plan.sha256, plan=asdict(plan), archive_match=asdict(match),
                  archive_match_sha256=digest(asdict(match)), archive_sha256=A.review.ARCHIVE_SHA,
                  restore_proof_sha256=A.review.PROOF_SHA,
                  db_evidence=dict(temporal_sha256='b'*64, local_financial={},
                                   account_identities={}))
    approval, evidence = A.make_approval(report, 'generation', 'c'*40, 'd'*64, 'e'*64)
    assert approval['plan_sha256'] == plan.sha256
    assert evidence.digests['policy_sha256'] == digest(approval)
    bad = deepcopy(report)
    bad['plan']['delete_ids'] = ('id2',)
    with pytest.raises(RuntimeError, match='ADMISSION_PLAN_DRIFT'):
        A.make_approval(bad, 'generation', 'c'*40, 'd'*64, 'e'*64)


def test_review_does_not_supply_consumer_proof(monkeypatch):
    def missing(_):
        raise FileNotFoundError

    monkeypatch.setattr(A, 'read_protected', missing)
    with pytest.raises(FileNotFoundError):
        A.consumer_contract('generation', 'c'*40)


def test_consumer_proof_wrong_plan_fails_before_read(monkeypatch):
    monkeypatch.setattr(A, 'read_protected', lambda _: {
        'owner_decision': W.OWNER_DECISION, 'family': 'generation', 'installed_sha': 'c'*40,
        'plan_sha256': '0'*64, 'dependency_review_sha256': 'e'*64, 'roots': {}, 'sources': {}})
    with pytest.raises(RuntimeError, match='ADMISSION_CONSUMER_SCOPE'):
        A.consumer_contract('generation', 'c'*40)


def test_configured_consumer_pid_zero_not_a_gate(monkeypatch):
    from types import SimpleNamespace

    responses = iter([
        'cripta-observer.service loaded failed failed\n',
        'WorkingDirectory=/srv/cripta/components/observer/releases/abc\nMainPID=0\n',
    ])
    monkeypatch.setattr(
        A.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout=next(responses)))
    monkeypatch.setattr(A.review, 'protected_directory', lambda _: None)
    assert A.consumer_roots() == {
        'cripta-observer.service': '/srv/cripta/components/observer/releases/abc'}


def test_consumer_inventory_drift_refused(monkeypatch):
    proof = {'owner_decision': W.OWNER_DECISION, 'family': 'generation',
             'installed_sha': 'c'*40, 'plan_sha256': W.APPROVED['generation'][1],
             'dependency_review_sha256': 'e'*64,
             'roots': {'cripta-example.service': '/srv/cripta/components/example/releases/old'},
             'sources': {'/srv/cripta/components/example/releases/old/worker.py': 'a'*64}}
    monkeypatch.setattr(A, 'read_protected', lambda _: proof)
    monkeypatch.setattr(A, 'consumer_roots', lambda: {
        'cripta-example.service': '/srv/cripta/components/example/releases/new'})
    with pytest.raises(RuntimeError, match='ADMISSION_CONSUMER_INVENTORY_DRIFT'):
        A.consumer_contract('generation', 'c'*40)
