import os
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from operations.maintenance.disk_housekeeping import audit


def test_scan_deduplicates_hardlinks_and_ignores_symlinks(tmp_path):
    f = tmp_path / 'a'
    f.write_bytes(b'x' * 8192)
    os.link(f, tmp_path / 'b')
    (tmp_path / 'link').symlink_to('/etc')
    result = audit.scan_tree(str(tmp_path))
    assert result['complete'] and result['skipped'] == 1
    assert result['allocated_file_bytes'] == f.stat().st_blocks * 512
    assert result['apparent_file_bytes'] == 8192
    assert result['reclaimable_bytes'] is None


def test_partial_is_never_called_complete(tmp_path):
    for i in range(10):
        (tmp_path / str(i)).touch()
    assert not audit.scan_tree(str(tmp_path), limit=2)['complete']
    assert not audit.scan_tree(str(tmp_path / 'absent'))['complete']
    assert not audit.scan_tree(str(tmp_path), seconds=0)['complete']
    (tmp_path / 'link').symlink_to(tmp_path, target_is_directory=True)
    assert not audit.scan_tree(str(tmp_path / 'link'))['complete']


def test_proposals_never_authorize_rewrite():
    row = {'schema': 'analytics', 'table': 'market_minutes', 'total_bytes': 500_000_000,
           'estimated_live_rows': 238, 'estimated_dead_rows': 0}
    for available in (100, 10 * audit.GIB):
        item = audit.proposals({'relations': [row]}, available)[0]
        assert item['physical_reclaim_bytes'] is None and not item['authorized']
        assert item['rewrite_screen'] == ('INSUFFICIENT_HEADROOM' if available == 100
                                          else 'ADDITIONAL_GATES_REQUIRED')


@pytest.mark.parametrize('identity', [
    ('cripta', 'cripta', 'cripta', 'off', 160015, False, 1),
    ('other', 'cripta', 'cripta', 'on', 160015, False, 1),
    ('cripta', 'postgres', 'postgres', 'on', 160015, False, 1),
    ('cripta', 'cripta', 'cripta', 'on', 160015, True, 1),
    ('cripta', 'cripta', 'cripta', 'on', 150015, False, 1),
])
def test_wrong_db_identity_blocks_before_catalog_reads(identity):
    c = MagicMock()
    c.autocommit = True
    c.execute.return_value.fetchone.return_value = identity
    with pytest.raises(RuntimeError, match='PG_READ_ONLY_IDENTITY_MISMATCH'):
        audit.database(c)
    assert c.execute.call_count == 1


def test_trend_rejects_reversed_and_changed_volume():
    now = datetime.now(UTC)
    row = {'path': '/', 'device': 1, 'total_bytes': 20 * audit.GIB,
           'available_bytes': 3 * audit.GIB}
    old = {'utc': now.isoformat(), 'filesystems': [row]}
    new = {'utc': (now + timedelta(days=1)).isoformat(),
           'filesystems': [{**row, 'available_bytes': 2 * audit.GIB}]}
    result = audit.trend(old, new)[0]
    assert result['consumption_bytes_per_day'] == audit.GIB and result['days_to_1gib'] == 1
    with pytest.raises(ValueError):
        audit.trend(new, old)
    new['filesystems'][0]['device'] = 2
    assert audit.trend(old, new) == []


def test_pg16_read_only_catalog_integration():
    dsn = os.environ.get('CRIPTA_DISK_AUDIT_TEST_DSN')
    if not dsn:
        pytest.skip('requires disposable PostgreSQL16')
    import psycopg
    with psycopg.connect(dsn, autocommit=True, options=(
            '-c default_transaction_read_only=on -c statement_timeout=5000')) as c:
        report = audit.database(c, 'analytics.market_minutes')
        assert report['read_only'] and report['database_bytes'] > 0
        expected = ('HEAP_APPROX_ONLY' if os.environ.get('CRIPTA_DISK_AUDIT_EXPECT_EXTENSION')
                    else 'EXTENSION_NOT_INSTALLED')
        assert report['bloat_probe']['status'] == expected
        if expected == 'HEAP_APPROX_ONLY':
            assert report['bloat_probe']['approx_free_bytes'] >= 0
            assert report['bloat_probe']['dead_tuple_bytes'] >= 0
        assert any(r['table'] == 'audit_fixture' for r in report['relations'])
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            c.execute('CREATE TABLE forbidden_write (id int)')


def test_non_autocommit_refused_before_query():
    c = MagicMock()
    c.autocommit = False
    with pytest.raises(RuntimeError, match='PG_AUTOCOMMIT_REQUIRED'):
        audit.database(c)
    c.execute.assert_not_called()
