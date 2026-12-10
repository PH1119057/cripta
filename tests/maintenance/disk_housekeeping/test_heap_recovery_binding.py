"""Exact recovery proof comparison; no production write or authorization."""
from __future__ import annotations

import os
import time

import pytest

from operations.maintenance.disk_housekeeping import system_backup_restore as R


def test_copy_stream_rows_chunks_and_escapes():
    raw = [b'1\tfoo', b'\\nbar\n2\t\\', b'N\n']
    assert list(R.copy_stream_rows(raw, deadline=time.monotonic()+5, max_bytes=100)) == [
        b'1\tfoo\\nbar\n', b'2\t\\N\n']


@pytest.mark.parametrize(('raw', 'budget', 'error'), [
    ([b'abc\n'], 3, 'SCOPED_LIVE_BYTE_BUDGET'),
    ([b'abc'], 10, 'BACKUP_RESTORE_ROW_INCOMPLETE'),
])
def test_copy_stream_fail_closed(raw, budget, error):
    with pytest.raises(RuntimeError, match=error):
        list(R.copy_stream_rows(raw, deadline=time.monotonic()+5, max_bytes=budget))


def test_copy_stream_deadline():
    with pytest.raises(RuntimeError, match='SCOPED_LIVE_DEADLINE'):
        list(R.copy_stream_rows([b'a\n'], deadline=time.monotonic()-1, max_bytes=10))


def test_scope_comparison_not_count_only():
    expected = {'a.b': R.fingerprint([b'1\told\n']), 'a.c': R.fingerprint([b'2\n'])}
    actual = {**expected, 'a.b': R.fingerprint([b'1\tnew\n'])}
    assert R.scope_comparison(expected, actual) == {
        'status': 'SCOPED_LIVE_DRIFT', 'matched': ['a.c'], 'drifted': ['a.b'],
        'physical_reclaim_authorized': False}
    assert R.scope_comparison(expected, expected)['status'] == 'SCOPED_LIVE_EQUAL'
    assert R.scope_comparison(expected, expected)['physical_reclaim_authorized'] is False
    with pytest.raises(RuntimeError, match='SCOPED_LIVE_SCOPE'):
        R.scope_comparison(expected, {'a.b': expected['a.b']})


@pytest.mark.skipif(not os.environ.get('CRIPTA_DISK_AUDIT_TEST_DSN'),
                    reason='disposable PostgreSQL fixture only')
def test_pg16_live_fingerprint_matches_copy_and_detects_drift():
    import psycopg

    with psycopg.connect(os.environ['CRIPTA_DISK_AUDIT_TEST_DSN'], autocommit=True) as conn:
        conn.execute('CREATE SCHEMA heap_recovery_fixture')
        try:
            conn.execute("CREATE TABLE heap_recovery_fixture.parent ("
                         "id int PRIMARY KEY, payload text, "
                         "derived int GENERATED ALWAYS AS (id+1) STORED)")
            conn.execute("INSERT INTO heap_recovery_fixture.parent (id,payload) "
                         "VALUES (1,'a'),(2,NULL)")
            scope = (('heap_recovery_fixture', 'parent'),)
            with conn.transaction():
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                proof = R.live_scope_fingerprints(
                    conn, scope, deadline=time.monotonic()+5, max_bytes=10000)
            assert proof == {'heap_recovery_fixture.parent':
                             R.fingerprint([b'1\ta\n', b'2\t\\N\n'])}
            with pytest.raises(RuntimeError, match='SCOPED_LIVE_SNAPSHOT_REQUIRED'):
                R.live_scope_fingerprints(conn, scope, deadline=time.monotonic()+5,
                                          max_bytes=10000)
            conn.execute("UPDATE heap_recovery_fixture.parent SET payload='b' WHERE id=1")
            with conn.transaction():
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                changed = R.live_scope_fingerprints(
                    conn, scope, deadline=time.monotonic()+5, max_bytes=10000)
            assert R.scope_comparison(proof, changed)['status'] == 'SCOPED_LIVE_DRIFT'
        finally:
            conn.execute('DROP TABLE heap_recovery_fixture.parent')
            conn.execute('DROP SCHEMA heap_recovery_fixture')
