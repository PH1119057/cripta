from dataclasses import replace

import pytest

from operations.maintenance.storage_retention import canary_worker as W
from operations.maintenance.storage_retention import state_retention as S
from operations.maintenance.storage_retention.attempt_plan import prepare
from operations.maintenance.storage_retention.gate_receipt import batch_digest


def fixture(family):
    table = S.SPECS[family].table
    key = S.SPECS[family].key
    count = W.PAGES[family][1]
    plan = prepare(table, (key,), [f'id{i}\n'.encode() for i in range(10)],
                   tuple(f'id{i}' for i in range(count)))
    batch = S.Batch(family, W.CUTOFF, W.CUTOFF, 10, None, W.PAGES[family][0], plan.delete_ids)
    return batch, plan


@pytest.mark.parametrize('family', ['generation', 'capacity'])
def test_fixed_owner_manifest(monkeypatch, family):
    batch, plan = fixture(family)
    with pytest.raises(RuntimeError, match='CANARY_OWNER_SCOPE_DRIFT'):
        W.approved(family, batch, plan)
    monkeypatch.setitem(W.APPROVED, family, (batch_digest(plan.table, batch), plan.sha256))
    W.approved(family, batch, plan)
    with pytest.raises(RuntimeError, match='CANARY_OWNER_SCOPE_DRIFT'):
        W.approved(family, replace(batch, limit=100), plan)
    with pytest.raises(RuntimeError, match='CANARY_OWNER_SCOPE_DRIFT'):
        W.approved(family, batch, replace(plan, delete_ids=('id9',)))
    with pytest.raises(RuntimeError, match='CANARY_APPROVED_FAMILY'):
        W.approved('mode', batch, plan)


def test_worker_refuses_caller_context_before_database_access():
    with pytest.raises(RuntimeError, match='CANARY_CONTEXT_SCOPE'):
        W.verifier(None, 'generation', {'authorized': True}, {}, b'', 'a'*40)


def test_owner_scope_not_a_rolling_policy():
    assert W.OWNER_DECISION == 7493128290
    assert set(W.APPROVED) == {'generation', 'capacity'}
    assert sum(count for _, count in W.PAGES.values()) == 15


def test_postgres_actor_uid_and_gid_are_independent(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(W.pwd, 'getpwnam', lambda _: SimpleNamespace(pw_uid=106, pw_gid=108))
    monkeypatch.setattr(W.os, 'geteuid', lambda: 106)
    monkeypatch.setattr(W.os, 'getegid', lambda: 106)
    # Actor mismatch is checked before any context or DB connection.
    with pytest.raises(RuntimeError, match='CANARY_POSTGRES_ACTOR'):
        W.execute(None, 'generation')


def test_prepared_before_rechecks_scope_and_keeps_locked_after(monkeypatch):
    from types import SimpleNamespace

    from operations.maintenance.storage_retention import attempt_plan, db_evidence
    from operations.maintenance.storage_retention.bound_gate import BoundVerifier
    from operations.maintenance.storage_retention.gate_receipt import Evidence

    batch, plan = fixture('generation')
    v = W.PreparedCanaryVerifier.__new__(W.PreparedCanaryVerifier)
    v.batch, v.plan, v.table = batch, plan, plan.table
    v.exact = batch_digest(plan.table, batch)
    v.connection = SimpleNamespace(autocommit=True,
                                   info=SimpleNamespace(transaction_status=0))
    evidence = Evidence(None, {}, {'mainnet': 0}, {'MAIN': 'a', 'SUB': 'b'})
    phases = []

    def actual(self, _batch, phase):
        phases.append(phase)
        return evidence

    monkeypatch.setattr(BoundVerifier, '__call__', actual)
    monkeypatch.setattr(attempt_plan, 'observe', lambda *_: 'ORIGINAL_PAGE_PRESENT')
    monkeypatch.setattr(db_evidence, 'routes', lambda *_, **kw: {})
    monkeypatch.setattr(db_evidence, 'identity_digests', lambda _: evidence.account_identities)
    monkeypatch.setattr(db_evidence, 'financial', lambda _: evidence.local_financial)
    v.prepare_before()
    assert phases == ['before']
    assert v(batch, 'before') is evidence
    with pytest.raises(RuntimeError, match='CANARY_PREPARED_SCOPE'):
        v(batch, 'before')
    v.connection.info.transaction_status = 2
    assert v(batch, 'locked') is evidence
    assert v(batch, 'after') is evidence
    assert phases == ['before', 'locked', 'after']


def test_prepared_before_refuses_current_drift(monkeypatch):
    from types import SimpleNamespace

    from operations.maintenance.storage_retention import attempt_plan

    batch, plan = fixture('generation')
    v = W.PreparedCanaryVerifier.__new__(W.PreparedCanaryVerifier)
    v.batch, v.plan, v.table = batch, plan, plan.table
    v.exact = batch_digest(plan.table, batch)
    v.connection = SimpleNamespace(info=SimpleNamespace(transaction_status=0))
    v._prepared = object()
    monkeypatch.setattr(attempt_plan, 'observe', lambda *_: 'OUTCOME_UNKNOWN')
    with pytest.raises(RuntimeError, match='CANARY_PREPARED_PAGE_DRIFT'):
        v(batch, 'before')
