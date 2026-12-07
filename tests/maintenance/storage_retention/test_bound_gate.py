import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from operations.maintenance.storage_retention import attempt_plan, db_evidence
from operations.maintenance.storage_retention.archive_evidence import ArchiveEvidence
from operations.maintenance.storage_retention.archive_match import compare
from operations.maintenance.storage_retention.bound_gate import BoundVerifier
from operations.maintenance.storage_retention.historical_fence import Fence

TABLE = 'runtime.reconciliation_runs'
COLS = ('id', 'error')
ROWS = [b'1\t\n', b'2\t\n', b'3\t\n']


@dataclass(frozen=True)
class Row:
    id: int


PAGE = [Row(i) for i in (3, 2, 1)]
PAGE_SHA = hashlib.sha256(json.dumps([asdict(row) for row in PAGE], sort_keys=True,
                                    separators=(',', ':'), ensure_ascii=True).encode('ascii')).hexdigest()


@dataclass(frozen=True)
class Batch:
    candidate_ids: tuple[int, ...] = (2,)
    page_sha256: str = PAGE_SHA


def test_actual_bound_verifier_uses_locked_and_after_checks(monkeypatch):
    plan = attempt_plan.prepare(TABLE, COLS, ROWS, ('2',))
    archive = ArchiveEvidence(compare(TABLE, COLS, ('2',), [ROWS[1]],
                    [b'COPY runtime.reconciliation_runs (id, error) FROM stdin;\n',
                     *ROWS, b'\\.\n']), 'a'*64, 'b'*64)
    conn = SimpleNamespace(info=SimpleNamespace(transaction_status=2))
    calls = []
    state = ['ORIGINAL_PAGE_PRESENT']
    monkeypatch.setattr(attempt_plan, 'observe', lambda *a: state[0])
    monkeypatch.setattr(db_evidence, 'lock_pin_owners', lambda *a: calls.append('locked'))
    monkeypatch.setattr(db_evidence, 'copy_rows', lambda *a: (COLS, [ROWS[1]]))
    monkeypatch.setattr(db_evidence, 'check', lambda *a, **kw: db_evidence.DatabaseEvidence(
        {'mainnet': 0}, {'MAIN': 'd'*64, 'SUB': 'e'*64}, 'f'*64))
    verifier = BoundVerifier(conn, table=TABLE, batch=Batch(), page=PAGE, archive=archive,
                 fence=Fence(datetime.now(UTC), frozenset(), 'a'*64), legacy_id='legacy',
                 legacy_sha='c'*64, consumer_sha='d'*64, policy_sha='e'*64, plan=plan)
    assert verifier(Batch(), 'before') == verifier(Batch(), 'locked')
    assert calls == ['locked']
    with pytest.raises(RuntimeError, match='BOUND_PAGE_DRIFT'):
        verifier(Batch(), 'after')
    state[0] = 'EXACT_DELETE_AND_KEEP_PRESENT'
    assert verifier(Batch(), 'after').match == archive.match
    assert verifier.attempt_manifest()['plan']['delete_ids'] == ('2',)
    with pytest.raises(RuntimeError, match='BOUND_BATCH_DRIFT'):
        verifier(Batch((1,)), 'locked')
