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
