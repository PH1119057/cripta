"""Rolling execution recovery and independent timer contract."""
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from operations.maintenance.storage_retention import rolling_binding as B
from operations.maintenance.storage_retention import rolling_ledger as L
from operations.maintenance.storage_retention import rolling_plan as P
from operations.maintenance.storage_retention import rolling_runtime as R
from operations.maintenance.storage_retention import state_retention as S
from operations.maintenance.storage_retention.attempt_plan import prepare

AT = datetime(2026, 12, 6, tzinfo=UTC)
TABLE = S.SPECS['generation'].table


def test_independent_timer_binding(tmp_path):
    source = Path(B.__file__).parent
    for name in (B.SERVICE, B.TIMER):
        (tmp_path/name).write_bytes((source/name).read_bytes())
    policy = B.policy(tmp_path)
    assert policy.service == 'cripta-state-retention.service'
    assert policy.actor == policy.group == 'root'
    assert policy.fence.parent.name == 'rolling_state_retention'
    assert 'market-hot-retention' not in policy.service_bytes.decode()
    assert '--rolling-tick' in policy.service_bytes.decode()
    assert 'OnUnitInactiveSec=60s' in policy.timer_bytes.decode()


def test_interrupted_worker_never_reconciles_without_terminal_actor(monkeypatch):
    called = []
    def refuse():
        raise RuntimeError('ROLLING_EXISTING_WORKER')
    monkeypatch.setattr(R, 'no_workers', refuse)
    ledger = SimpleNamespace(active_page=lambda: called.append(1))
    with pytest.raises(RuntimeError, match='EXISTING_WORKER'):
        R.reconcile(Path('/unused'), ledger)
    assert not called


def test_rolling_reconcile_exact_predelete_and_checkpoint(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(L, 'read_record', lambda p: json.loads(p.read_bytes()))
    monkeypatch.setattr(R, 'no_workers', lambda: None)
    cursor = P.Cursor.first('generation', AT, 3)
    nxt = P.Cursor('generation', AT, AT.replace(day=5), 3, None, 'last')
    batch = S.Batch('generation', AT, AT, 3, None, 'a'*64, ('middle',))
    plan = prepare(TABLE, ('generation_id',),
                   [b'first\n', b'middle\n', b'last\n'], ('middle',))
    page = P.Page(cursor, TABLE, batch, plan, nxt, 3, 'REVIEW_CANDIDATE')
    ledger = L.Ledger(tmp_path)
    ledger.begin(page, 'b'*64)
    monkeypatch.setattr(R, 'reader', lambda *args: {
        'disposition': 'OUTCOME_UNKNOWN', 'plan_sha256': plan.sha256, 'authorized': False})
    with pytest.raises(RuntimeError, match='OUTCOME_UNKNOWN'):
        R.reconcile(Path('/unused'), ledger)
    assert ledger.active.exists()
    assert ledger.progress('generation', 'b'*64) is None
    monkeypatch.setattr(R, 'reader', lambda *args: {
        'disposition': 'ORIGINAL_PAGE_PRESENT', 'plan_sha256': plan.sha256, 'authorized': False})
    result = R.reconcile(Path('/unused'), ledger)
    assert result['disposition'] == 'DEFERRED_PRE_DELETE'
    assert not ledger.active.exists()
    assert ledger.progress('generation', 'b'*64) == nxt
    assert ledger.progress('generation', 'c'*64) is None


def test_native_roles_keep_hardening_and_cannot_select_root(monkeypatch):
    release = R.COMPONENT/'releases'/('a'*40)
    original = Path.resolve

    def resolved(path, *args, **kwargs):
        if path == R.COMPONENT/'current':
            return release
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', resolved)
    command = ['/usr/bin/python3', '-I', '-B', str(release/'canary_review.py'),
               '--rolling-read']
    unit = R.actor_unit('reader')
    argv = R.actor_arguments(unit, 'reader', command, R.ENV, 60)
    assert '--property=User=cripta' in argv
    assert '--property=Group=cripta' in argv
    assert '--property=BindsTo='+R.PARENT_UNIT in argv
    assert all('--property='+flag in argv for flag in R.HARDENING)
    assert not any('ReadWritePaths=' in x for x in argv)
    assert '/usr/sbin/runuser' not in argv
    with pytest.raises(RuntimeError, match='NATIVE_SCOPE'):
        R.actor_arguments(unit, 'root', command, R.ENV, 60)
    with pytest.raises(RuntimeError, match='NATIVE_READER_COMMAND'):
        R.actor_arguments(unit, 'reader', command[:-1]+['--rolling-worker'], R.ENV, 60)
    with pytest.raises(RuntimeError, match='NATIVE_JOURNAL_SCOPE'):
        R.actor_arguments(unit, 'reader', command, R.ENV, 60, (Path('/etc'),))


def _refinement_scope(family='generation'):
    from operations.maintenance.storage_retention.rolling_policy import Scope
    from operations.maintenance.storage_retention.rolling_prepare import ArchivePin

    return Scope(family, 'LTCUSDT' if family == 'mode' else None, 90, 1000,
                 ArchivePin(Path('/unused'), 'a'*64, 'b'*64), AT)


def _refinement_response(cursor, disposition):
    from datetime import timedelta

    from operations.maintenance.storage_retention.db_evidence import DatabaseEvidence

    keys = tuple(f'row-{i:04}' for i in range(cursor.limit))
    ids = keys[1:-1]
    batch = S.Batch(cursor.family, cursor.cutoff, cursor.before, cursor.limit,
                    cursor.instrument, 'a'*64, ids, cursor.before_id)
    copies = [f'{key}\n'.encode() for key in keys]
    spec = S.SPECS[cursor.family]
    plan = prepare(spec.table, (spec.key,), copies, ids)
    nxt = P._next(cursor, cursor.before-timedelta(seconds=1), len(keys), keys[-1])
    page = P.Page(cursor, spec.table, batch, plan, nxt, len(keys), 'REVIEW_CANDIDATE')
    candidate = disposition == 'REVIEW_CANDIDATE'
    return R.rolling_wire.encode(R.rolling_prepare.ReadPage(
        page, tuple(copies[1:-1]) if candidate else (),
        DatabaseEvidence({}, {}, 'b'*64) if candidate else None, disposition))


@pytest.mark.parametrize('dispositions,limits', [
    (['REVIEW_CANDIDATE'], [1000]),
    (['PINNED_KEEP', 'REVIEW_CANDIDATE'], [1000, 128]),
    (['PINNED_KEEP', 'PINNED_KEEP', 'REVIEW_CANDIDATE'], [1000, 128, 32]),
    (['PINNED_KEEP', 'PINNED_KEEP', 'PINNED_KEEP'], [1000, 128, 32]),
])
@pytest.mark.parametrize('family', ['generation', 'mode'])
def test_refines_only_pinned_page(monkeypatch, dispositions, limits, family):
    from dataclasses import replace

    scope = _refinement_scope(family)
    now = AT.replace(day=8)
    saved = replace(scope.first(now), before=AT.replace(day=5),
                    before_id='saved-key', limit=32)
    calls = []

    def fake_reader(path, action, data):
        assert action == '--rolling-read'
        cursor = R.rolling_wire.cursor(data['cursor'])
        calls.append(cursor)
        assert cursor == replace(saved, limit=limits[len(calls)-1])
        return _refinement_response(cursor, dispositions[len(calls)-1])

    monkeypatch.setattr(R, 'reader', fake_reader)
    read = R.read_scope_page(Path('/unused'), scope, saved, now, b'audit')
    assert [cursor.limit for cursor in calls] == limits
    assert read.disposition == dispositions[-1]
    assert read.page.cursor == calls[-1]
    assert read.page.next_cursor.limit == limits[-1]
    assert read.page.next_cursor.before_id == f'row-{limits[-1]-1:04}'
    assert len(read.page.batch.candidate_ids) == limits[-1]-2
    assert 'row-0000' not in read.page.plan.delete_ids
    assert read.page.next_cursor.before_id not in read.page.plan.delete_ids
    assert scope.covers(read.page.cursor, now)
    assert scope.covers(read.page.next_cursor, now)


@pytest.mark.parametrize('family', ['generation', 'mode'])
def test_reader_failure_does_not_refine(monkeypatch, family):
    scope = _refinement_scope(family)
    now = AT.replace(day=8)
    calls = []

    def fail(*args):
        calls.append(args)
        raise RuntimeError('ROLLING_NATIVE_READER_FAILED')

    monkeypatch.setattr(R, 'reader', fail)
    with pytest.raises(RuntimeError, match='ROLLING_NATIVE_READER_FAILED'):
        R.read_scope_page(Path('/unused'), scope, scope.first(now), now, b'audit')
    assert len(calls) == 1


@pytest.mark.parametrize('family', ['generation', 'mode'])
def test_refinement_rejects_wrong_wire_cursor(monkeypatch, family):
    scope = _refinement_scope(family)
    now = AT.replace(day=8)
    calls = []

    def wrong(path, action, data):
        calls.append(data)
        return _refinement_response(scope.first(now) if len(calls) == 1 else
                                    P.Cursor.first(family, AT, 32, scope.instrument),
                                    'PINNED_KEEP')

    monkeypatch.setattr(R, 'reader', wrong)
    with pytest.raises(RuntimeError, match='ROLLING_WIRE_SCOPE'):
        R.read_scope_page(Path('/unused'), scope, scope.first(now), now, b'audit')
    assert len(calls) == 2


def _schedule_policy():
    from dataclasses import replace

    generation = _refinement_scope()
    capacity = replace(generation, family='capacity', limit=32)
    reconciliation = replace(generation, family='reconciliation')
    mode = tuple(replace(generation, family='mode', instrument=f'COIN{i}USDT')
                 for i in range(20))
    return SimpleNamespace(sha256='a'*64, scopes=(generation, capacity, *mode, reconciliation))


def test_family_fair_schedule_and_restart():
    import json
    from collections import Counter

    policy = _schedule_policy()
    state = {}
    selected = []
    for _ in range(80):
        scope, state = R.next_scope(policy, json.loads(json.dumps(state)))
        selected.append(scope)
    assert Counter(s.family for s in selected) == dict.fromkeys(
        ('generation', 'capacity', 'mode', 'reconciliation'), 20)
    assert len({s.key for s in selected if s.family == 'mode'}) == 20
    assert len({s.family for s in selected[:4]}) == 4
    scope, _ = R.next_scope(policy, state)
    assert scope == selected[0]


def test_family_schedule_accepts_legacy_checkpoint_and_policy_change():
    policy = _schedule_policy()
    legacy = {'policy_sha256': policy.sha256, 'scope': 'mode-COIN7USDT'}
    scope, state = R.next_scope(policy, legacy)
    assert scope.family == 'reconciliation'
    for _ in range(3):
        scope, state = R.next_scope(policy, state)
    assert scope.key == 'mode-COIN8USDT'
    scope, state = R.next_scope(policy, {**state, 'policy_sha256': 'b'*64})
    assert scope.family == 'generation'
    assert state['family_scopes'] == {'generation': 'generation'}


def test_family_schedule_preserves_single_family_rotation_and_rejects_drift():
    policy = _schedule_policy()
    modes = tuple(s for s in policy.scopes if s.family == 'mode')
    policy = SimpleNamespace(sha256=policy.sha256, scopes=modes)
    scope, state = R.next_scope(policy, {})
    assert scope == modes[0]
    scope, state = R.next_scope(policy, state)
    assert scope == modes[1]
    with pytest.raises(RuntimeError, match='FAMILY_DRIFT'):
        R.next_scope(policy, {**state, 'family_scopes': {'mode': 'capacity'}})
    with pytest.raises(RuntimeError, match='SCOPE_DRIFT'):
        R.next_scope(policy, {**state, 'scope': 'generation'})
