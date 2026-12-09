import os
from datetime import UTC, datetime, timedelta

import pytest

from operations.maintenance.disk_housekeeping import reclaim_diagnostics as diag
from operations.maintenance.disk_housekeeping import reclaim_plan


def fixture_report(now):
    return {
        'mode': 'READ_ONLY_PHYSICAL_DIAGNOSTICS', 'complete': True,
        'utc': (now-timedelta(seconds=10)).isoformat(), 'finished_utc': now.isoformat(),
        'volumes_before': {'/': {'device': 1}, '/data/cripta': {'device': 2}},
        'volumes_after': {'/': {'device': 1, 'available_bytes': 5*diag.GIB},
                          '/data/cripta': {'device': 2, 'available_bytes': 8*diag.GIB}},
        'wal_bytes': 128*1024**2, 'active_index_jobs': 0, 'active_vacuum_jobs': 0,
        'tables': [{'relation': 'analytics.market_minutes', 'oid': 100, 'complete': True,
                    'heaps': [{'approx_free_bytes': 700*1024**2}],
                    'indexes': [{'status': 'MEASURED', 'am': 'btree', 'valid': True,
                                 'ready': True, 'live': True, 'exclusion': False,
                                 'tablespace': 0, 'table_oid': 100, 'oid': 101,
                                 'relfilenode': 102, 'definition': 'fixture definition',
                                 'schema': 'analytics', 'name': 'fixture_idx',
                                 'measured_bytes': diag.GIB,
                                 'internal_unused_page_bytes': 500*1024**2}]}],
    }


def screen(report, now, requested=True):
    return reclaim_plan.plan(report, {'emergency_reserve_mib': 1024}, now=now,
                             maintenance_requested=requested,
                             min_unused_bytes=128*1024**2, min_unused_pct=20,
                             growth_margin_bytes=256*1024**2)


def test_plan_never_authorizes_and_heap_not_reindex():
    now = datetime.now(UTC)
    report = fixture_report(now)
    result = screen(report, now)
    assert result['status'] == 'REVIEW_REQUIRED' and not result['authorized']
    candidate = result['candidates'][0]
    assert candidate['screen'] == 'ADDITIONAL_GATES_REQUIRED'
    assert candidate['physical_reclaim_bytes'] is None and not candidate['authorized']
    assert result['heap_review'][0]['internal_approx_free_bytes'] == 700*1024**2
    assert result['heap_review'][0]['physical_reclaim_bytes'] is None
    assert screen(report, now, False)['status'] == 'WATCH_ONLY'


def test_plan_stale_partial_competing_and_low_headroom():
    now = datetime.now(UTC)
    report = fixture_report(now)
    assert screen(report, now+timedelta(minutes=3))['status'] == 'STALE_DIAGNOSTICS'
    report['complete'] = False
    assert not screen(report, now)['candidates']
    report['complete'] = True
    report['active_index_jobs'] = 1
    assert screen(report, now)['status'] == 'COMPETING_MAINTENANCE'
    report['active_index_jobs'] = 0
    report['volumes_after']['/']['available_bytes'] = diag.GIB
    assert screen(report, now)['candidates'][0]['screen'] == 'INSUFFICIENT_HEADROOM'


@pytest.mark.parametrize('field,value', [
    ('status', 'VOLATILE'), ('valid', False), ('ready', False),
    ('exclusion', True), ('tablespace', 123), ('table_oid', 99),
    ('internal_unused_page_bytes', 1),
])
def test_ineligible_index_excluded(field, value):
    now = datetime.now(UTC)
    report = fixture_report(now)
    report['tables'][0]['indexes'][0][field] = value
    assert not screen(report, now)['candidates']


def test_pg16_physical_diagnostics():
    dsn = os.getenv('CRIPTA_DISK_AUDIT_TEST_DSN')
    if not dsn or not os.getenv('CRIPTA_DISK_AUDIT_EXPECT_EXTENSION'):
        pytest.skip('isolated PostgreSQL extension fixture only')
    import psycopg
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute('CREATE INDEX IF NOT EXISTS fixture_minutes_idx '
                     'ON analytics.market_minutes(id)')
        for schema in ('control', 'strategy_entry', 'runtime'):
            conn.execute('CREATE SCHEMA IF NOT EXISTS ' + schema)
        conn.execute('CREATE TABLE control.execution_gates (mode text, enabled smallint)')
        conn.execute("INSERT INTO control.execution_gates VALUES ('mainnet', 0)")
        conn.execute('CREATE TABLE strategy_entry.execution_permissions (enabled boolean)')
        conn.execute('CREATE TABLE control.live_arm_sessions (state text)')
        conn.execute('CREATE TABLE control.account_live_arm_sessions (state text)')
        conn.execute('CREATE TABLE runtime.trade_commands (state text)')
        for name in diag.GROUPS['market']:
            conn.execute('CREATE SCHEMA IF NOT EXISTS ' + name.split('.')[0])
            conn.execute('CREATE TABLE IF NOT EXISTS ' + name + ' (id int)')
    with psycopg.connect(dsn, autocommit=True,
                         options='-c default_transaction_read_only=on '
                         '-c statement_timeout=5000 -c lock_timeout=1000 '
                         '-c search_path=pg_catalog') as conn:
        report = diag.collect(conn, 'market', expected_role='cripta',
                              extension_schema='public')
        assert report['complete'] and not report['authorized']
        row = next(t for t in report['tables'] if t['relation']=='analytics.market_minutes')
        assert row['heaps'][0]['bytes'] > 0
        assert row['indexes'][0]['status'] == 'MEASURED'
        assert report['wal_bytes'] >= 0
        assert report['local_financial']['status'] == 'LOCAL_GATES_ZERO'
        assert report['local_financial']['signed'] is False
        assert report['local_financial']['counts']['mainnet'] == 0
        assert conn.execute("SHOW transaction_read_only").fetchone() == ('on',)


def test_native_private_group_budget_keeps_individual_query_cap(monkeypatch):
    from unittest.mock import Mock, call

    now = [100.0]
    monkeypatch.setattr(diag.time, 'monotonic', lambda: now[0])
    assert diag.GROUP_BUDGET_SECONDS == {'market': 35, 'native_private': 45}
    assert sum(diag.GROUP_BUDGET_SECONDS.values()) == 80
    conn = Mock()
    reader = diag.Reader(conn, seconds=diag.GROUP_BUDGET_SECONDS['native_private'])
    reader.execute('SELECT 1')
    assert conn.execute.call_args_list == [
        call("SELECT set_config('statement_timeout',%s,false)", ('12000',)),
        call('SELECT 1', ()),
    ]
    now[0] = 136.0
    reader.execute('SELECT 2')
    assert conn.execute.call_args_list[-2:] == [
        call("SELECT set_config('statement_timeout',%s,false)", ('9000',)),
        call('SELECT 2', ()),
    ]
    now[0] = 145.0
    with pytest.raises(diag.BudgetExhausted, match='DIAGNOSTIC_BUDGET_EXHAUSTED'):
        reader.execute('SELECT 3')
    assert conn.execute.call_count == 4
