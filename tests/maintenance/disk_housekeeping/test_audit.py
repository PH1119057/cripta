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


@pytest.mark.parametrize(('used_pct', 'expected'), [
    (69, 'NORMAL'), (70, 'NORMAL'), (71, 'WATCH'), (79, 'WATCH'),
    (80, 'MAINTENANCE'), (89, 'MAINTENANCE'), (90, 'CRITICAL'),
    (94, 'CRITICAL'), (95, 'EMERGENCY'),
])
def test_configured_system_boundaries(used_pct, expected):
    cfg = audit.load_settings()
    capacity = 20 * audit.GIB
    row = {'path': '/', 'device': 1, 'total_bytes': capacity,
           'used_bytes': capacity * used_pct // 100,
           'available_bytes': capacity - capacity * used_pct // 100}
    # GiB division rounds bytes downward; use a capacity divisible by 100 instead.
    capacity = 20_000_000_000
    row.update(total_bytes=capacity, used_bytes=capacity * used_pct // 100,
               available_bytes=capacity * (100-used_pct) // 100)
    result = audit.system_policy(row, cfg)
    assert result['state'] == expected
    assert result['authorized'] is False
    assert result['operation_specific_headroom_required'] is True


def test_settings_change_and_hysteresis(tmp_path):
    import json
    cfg = audit.load_settings()
    cfg.update(target_usage_pct=60, maintenance_trigger_pct=75)
    path = tmp_path / 'settings.json'
    path.write_text(json.dumps({'schema_version': 1, 'system_ssd': cfg}))
    cfg = audit.load_settings(path)
    row = {'path': '/', 'device': 1, 'total_bytes': 21_000_000_000,
           'used_bytes': 15_000_000_000, 'available_bytes': 5_000_000_000}
    active = audit.system_policy(row, cfg)
    assert active['state'] == 'MAINTENANCE' and active['usage_pct'] == 75
    previous = {**row, 'system_policy': active}
    row.update(used_bytes=14_000_000_000, available_bytes=6_000_000_000)
    assert audit.system_policy(row, cfg, previous)['state'] == 'MAINTENANCE'
    assert audit.system_policy(row, cfg)['state'] == 'WATCH'
    row.update(used_bytes=12_000_000_000, available_bytes=8_000_000_000)
    assert audit.system_policy(row, cfg, previous)['state'] == 'NORMAL'


@pytest.mark.parametrize(('key', 'value'), [
    ('target_usage_pct', True), ('target_usage_pct', 80),
    ('critical_usage_pct', 96), ('emergency_reserve_mib', 0),
    ('monitoring_interval_seconds', 0), ('predictive_maintenance', 'false'),
    ('unknown_key', 1),
])
def test_invalid_settings_fail_closed(tmp_path, key, value):
    import json
    cfg = audit.load_settings()
    cfg[key] = value
    path = tmp_path / 'invalid.json'
    path.write_text(json.dumps({'schema_version': 1, 'system_ssd': cfg}))
    with pytest.raises(ValueError):
        audit.load_settings(path)


def test_absolute_reserve_and_forecast():
    cfg = audit.load_settings()
    row = {'path': '/', 'device': 1, 'total_bytes': 20_000_000_000,
           'used_bytes': 15_999_999_999, 'available_bytes': 4_000_000_001}
    assert audit.system_policy(row, cfg)['state'] == 'WATCH'
    assert audit.system_policy(row, cfg, growth_per_day=86400)['state'] == 'MAINTENANCE'
    cfg['predictive_maintenance'] = False
    assert audit.system_policy(row, cfg, growth_per_day=86400)['state'] == 'WATCH'
    cfg['emergency_reserve_mib'] = 5000
    result = audit.system_policy(row, cfg)
    assert result['state'] == 'EMERGENCY' and not result['authorized']
    with pytest.raises(ValueError, match='INCOMPATIBLE_WITH_RESERVE'):
        audit.system_policy({**row, 'used_bytes': audit.GIB,
                             'available_bytes': audit.GIB}, cfg)


def test_proposal_reserve_can_only_tighten():
    row = {'schema': 'analytics', 'table': 'market_minutes',
           'total_bytes': audit.GIB, 'estimated_live_rows': 1, 'estimated_dead_rows': 1}
    assert audit.proposals({'relations': [row]}, 3 * audit.GIB, 3 * audit.GIB)[0][
        'rewrite_screen'] == 'INSUFFICIENT_HEADROOM'
    assert audit.proposals({'relations': [row]}, 3 * audit.GIB, 0)[0][
        'rewrite_screen_bytes'] == 2 * audit.GIB
