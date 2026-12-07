import pytest

from operations.maintenance.storage_retention.archive_match import KEYS, compare


@pytest.mark.parametrize('table', tuple(KEYS))
def test_exact_match_and_reordered_rows(table):
    cols = ('payload', KEYS[table])
    header = f'COPY {table} (payload, {KEYS[table]}) FROM stdin;\n'.encode()
    live = [b'first\\tvalue\ta\n', b'other\\nvalue\tb\n']
    archive = [header, live[1], b'ignored\tc\n', live[0], b'\\.\n']
    result = compare(table, cols, ('a', 'b'), live, archive)
    assert result.count == 2
    assert result == compare(table, cols, ('b', 'a'), reversed(live), archive)


def test_archive_denials():
    table = 'runtime.reconciliation_runs'
    cols = ('id', 'error')
    header = b'COPY runtime.reconciliation_runs (id, error) FROM stdin;\n'
    row = b'1\t\\N\n'
    end = b'\\.\n'
    for archive in ([header, end], [header, row], [header, row, row, end],
                    [header, b'1\twrong\n', end], [header, row, end, header],
                    [b'COPY runtime.reconciliation_runs (error, id) FROM stdin;\n', row, end]):
        with pytest.raises(ValueError):
            compare(table, cols, ('1',), [row], archive)
    with pytest.raises(ValueError, match='LIVE_COPY_ID_MISMATCH'):
        compare(table, cols, ('1',), [row, row], [header, row, end])
    with pytest.raises(ValueError, match='LIVE_COPY_MISSING_ID'):
        compare(table, cols, ('1',), [], [header, row, end])
