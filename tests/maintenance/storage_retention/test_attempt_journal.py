import json
from pathlib import Path

import pytest

from operations.maintenance.storage_retention.attempt_journal import load, reconcile
from operations.maintenance.storage_retention.attempt_plan import prepare
from operations.maintenance.storage_retention.gate_receipt import record_attempt

TABLE = 'runtime.reconciliation_runs'
PLAN = prepare(TABLE, ('id', 'error'), [b'1\t\n', b'2\t\n', b'3\t\n'], ('2',))


def test_pending_roundtrip_and_tamper(tmp_path: Path):
    tmp_path.chmod(0o700)
    path = record_attempt(tmp_path, 'a'*64, 'b'*64, PLAN)
    record, plan = load(tmp_path)
    assert plan == PLAN and record['plan_sha256'] == PLAN.sha256
    assert path.exists()
    record['plan']['delete_ids'] = ['1']
    path.write_text(json.dumps(record))
    with pytest.raises(RuntimeError, match='JOURNAL_RECORD_DRIFT'):
        load(tmp_path)


def test_no_replay_after_interruption(tmp_path: Path):
    tmp_path.chmod(0o700)
    path = record_attempt(tmp_path, 'a'*64, 'b'*64, PLAN)
    with pytest.raises(FileExistsError):
        record_attempt(tmp_path, 'a'*64, 'b'*64, PLAN)
    assert path.exists()
    path.write_text('{')
    with pytest.raises(ValueError):
        load(tmp_path)
    assert path.exists()


def test_reconcile_scope_and_snapshot(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from operations.maintenance.storage_retention import attempt_journal as J

    class Connection:
        autocommit = True
        info = SimpleNamespace(transaction_status=0)

        def transaction(self):
            return nullcontext()

        def execute(self, query):
            return SimpleNamespace(fetchone=lambda: ('cripta', 'on', 160015, False))

    tmp_path.chmod(0o700)
    path = record_attempt(tmp_path, 'a'*64, 'b'*64, PLAN)
    monkeypatch.setattr(J, 'observe', lambda *_: 'EXACT_DELETE_AND_KEEP_PRESENT')
    kw = dict(expected_receipt_sha='a'*64, expected_batch_sha='b'*64,
              expected_plan_sha=PLAN.sha256)
    result = reconcile(Connection(), tmp_path, **kw)
    assert result['disposition'] == 'EXACT_DELETE_AND_KEEP_PRESENT'
    assert result['authorized'] is False and path.exists()
    with pytest.raises(RuntimeError, match='JOURNAL_RECONCILIATION_SCOPE'):
        reconcile(Connection(), tmp_path, **dict(kw, expected_plan_sha='c'*64))
