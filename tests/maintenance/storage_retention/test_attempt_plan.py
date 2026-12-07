import pytest

from operations.maintenance.storage_retention.attempt_plan import classify, prepare

TABLE = 'runtime.reconciliation_runs'
COLUMNS = ('id', 'error')
ROWS = [b'1\t\n', b'2\t\n', b'3\t\n']


def test_exact_post_transaction_state_never_assumes_partial_success():
    plan = prepare(TABLE, COLUMNS, ROWS, ('2',))
    assert classify(plan, COLUMNS, ROWS) == 'ORIGINAL_PAGE_PRESENT'
    assert classify(plan, COLUMNS, [ROWS[0], ROWS[2]]) == 'EXACT_DELETE_AND_KEEP_PRESENT'
    assert classify(plan, COLUMNS, [ROWS[0]]) == 'OUTCOME_UNKNOWN'
    assert classify(plan, COLUMNS, [b'1\tchanged\n', ROWS[2]]) == 'OUTCOME_UNKNOWN'
    assert classify(plan, COLUMNS, [*ROWS, b'4\t\n']) == 'OUTCOME_UNKNOWN'
    with pytest.raises(RuntimeError):
        classify(plan, ('id', 'other'), ROWS)


def test_manifest_preserves_at_least_one_keep_and_exact_scope():
    for selected in ((), ('4',), ('1', '2', '3'), ('2', '2')):
        with pytest.raises(RuntimeError):
            prepare(TABLE, COLUMNS, ROWS, selected)
    a = prepare(TABLE, COLUMNS, ROWS, ('2',))
    b = prepare(TABLE, COLUMNS, list(reversed(ROWS)), ('2',))
    assert a.sha256 == b.sha256
    assert a.sha256 != prepare(TABLE, COLUMNS, ROWS, ('1',)).sha256
