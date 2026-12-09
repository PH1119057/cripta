from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from operations.maintenance.storage_retention import rolling_plan as R
from operations.maintenance.storage_retention import state_retention as S
from operations.maintenance.storage_retention.attempt_plan import prepare

CUTOFF = datetime(2026, 12, 6, tzinfo=UTC)


@pytest.mark.parametrize('family,instrument', [
    ('generation', None), ('capacity', None), ('mode', 'LTCUSDT'),
    ('reconciliation', None),
])
def test_cursor_explicit_scope(family, instrument):
    cursor = R.Cursor.first(family, CUTOFF, 100, instrument)
    assert cursor.cutoff == CUTOFF
    assert cursor.before == (R.MAX_PK if family == 'reconciliation' else CUTOFF)
    assert R.cursor_wire(cursor)['cutoff'] == CUTOFF.isoformat()
    assert len(R.cursor_digest(cursor)) == 64


def test_invalid_scope():
    with pytest.raises(RuntimeError):
        R.Cursor.first('other', CUTOFF, 100)
    with pytest.raises(RuntimeError):
        R.Cursor.first('mode', CUTOFF, 100)
    with pytest.raises(RuntimeError):
        R.Cursor.first('generation', CUTOFF, 100, 'LTCUSDT')
    with pytest.raises(RuntimeError):
        R.Cursor.first('generation', CUTOFF.replace(tzinfo=None), 100)
    with pytest.raises(RuntimeError):
        R.Cursor.first('generation', CUTOFF, 1001)


def test_terminal_advance_only():
    cursor = R.Cursor.first('generation', CUTOFF, 3)
    earlier = CUTOFF-timedelta(seconds=1)
    nxt = R._next(cursor, earlier, 3, 'last')
    batch = S.Batch('generation', CUTOFF, CUTOFF, 3, None, 'a'*64, ('middle',))
    plan = prepare('runtime.account_state_generations', ('generation_id',),
                   [b'first\n', b'middle\n', b'last\n'], ('middle',))
    page = R.Page(cursor, plan.table, batch, plan, nxt, 3, 'REVIEW_CANDIDATE')
    assert R.advance(page, disposition='BATCH_COMMIT_OBSERVED',
                     observed_plan_sha=plan.sha256) == nxt
    assert R.advance(page, disposition='DEFERRED_PRE_DELETE',
                     observed_plan_sha=plan.sha256) == nxt
    for status in ('OUTCOME_UNKNOWN', 'RUNNING', 'KEEP_PAGE'):
        with pytest.raises(RuntimeError):
            R.advance(page, disposition=status)
    with pytest.raises(RuntimeError):
        R.advance(page, disposition='BATCH_COMMIT_OBSERVED',
                  observed_plan_sha='0'*64)
    assert R._next(cursor, earlier, 2, 'last') is None
    assert R._next(nxt, earlier, 3, 'another').before_id == 'another'
    with pytest.raises(RuntimeError, match='NO_PROGRESS'):
        R._next(cursor, CUTOFF, 3)
    assert page.report()['authorized'] is False


def test_readonly_identity_and_no_mutation():
    connection = SimpleNamespace(autocommit=False,
                                 info=SimpleNamespace(transaction_status=0))
    with pytest.raises(RuntimeError, match='FRESH_READER'):
        R.inspect(connection, R.Cursor.first('generation', CUTOFF, 100))


def test_keyset_digest_preserves_old_canary_contract():
    from dataclasses import asdict, replace

    from operations.maintenance.storage_retention.gate_receipt import batch_digest, digest

    table = S.SPECS['generation'].table
    batch = S.Batch('generation', CUTOFF, CUTOFF, 3, None, 'a'*64, ('middle',))
    original = asdict(batch)
    del original['before_id']
    original['before'] = original['cutoff'] = CUTOFF.isoformat()
    assert batch_digest(table, batch) == digest({'table': table, 'batch': original})
    keyset = replace(batch, before=CUTOFF-timedelta(seconds=1), before_id='last')
    assert batch_digest(table, keyset) != batch_digest(table, replace(keyset, before_id=None))
