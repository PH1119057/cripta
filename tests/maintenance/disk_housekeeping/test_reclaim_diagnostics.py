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
        conn.execute("CREATE INDEX IF NOT EXISTS fixture_minutes_gin "
                     "ON analytics.market_minutes USING gin(to_tsvector('simple',data))")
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
        assert any(i['status'] == 'MEASURED' for i in row['indexes'])
        gin = next(i for i in row['indexes'] if i['am'] == 'gin')
        assert gin['status'] == 'MEASURED_GIN_PENDING'
        assert gin['bloat_status'] == 'NOT_MEASURED' and gin['pending_pages'] >= 0
        assert 'internal_unused_page_bytes' not in gin
        assert gin['physical_reclaim_bytes'] is None
        assert report['wal_bytes'] >= 0
        assert report['local_financial']['status'] == 'LOCAL_GATES_ZERO'
        assert report['local_financial']['signed'] is False
        assert report['local_financial']['counts']['mainnet'] == 0
        assert conn.execute("SHOW transaction_read_only").fetchone() == ('on',)


def test_native_private_group_budget_keeps_individual_query_cap(monkeypatch):
    from unittest.mock import Mock, call

    now = [100.0]
    monkeypatch.setattr(diag.time, 'monotonic', lambda: now[0])
    assert diag.GROUP_BUDGET_SECONDS == {'market': 35, 'native_private': 55,
                                         'native_source': 35}
    assert sum(diag.GROUP_BUDGET_SECONDS[g] for g in ('market', 'native_private')) == 90
    assert diag.QUERY_TIMEOUT_MS == 12000
    conn = Mock()
    reader = diag.Reader(conn, seconds=diag.GROUP_BUDGET_SECONDS['native_private'])
    reader.execute('SELECT 1')
    assert conn.execute.call_args_list == [
        call("SELECT set_config('statement_timeout',%s,false)", ('12000',)),
        call('SELECT 1', ()),
    ]
    now[0] = 146.0
    reader.execute('SELECT 2')
    assert conn.execute.call_args_list[-2:] == [
        call("SELECT set_config('statement_timeout',%s,false)", ('9000',)),
        call('SELECT 2', ()),
    ]
    now[0] = 155.0
    with pytest.raises(diag.BudgetExhausted, match='DIAGNOSTIC_BUDGET_EXHAUSTED'):
        reader.execute('SELECT 3')
    assert conn.execute.call_count == 4
    # The market group retains its old deadline independently.
    market = diag.Reader(conn, seconds=diag.GROUP_BUDGET_SECONDS['market'])
    now[0] += 35.0
    with pytest.raises(diag.BudgetExhausted, match='DIAGNOSTIC_BUDGET_EXHAUSTED'):
        market.execute('SELECT 4')
    assert conn.execute.call_count == 4


def test_heap_screen_is_offline_and_advisory_only():
    now = datetime.now(UTC)
    report = fixture_report(now)
    table = report['tables'][0]
    table.update(relation='analytics.public_market_source_seconds',
                 relfilenode=123, tablespace=0, total_bytes=diag.GIB)
    result = screen(report, now)
    item = result['heap_candidates'][0]
    assert item['method'] == 'VACUUM_FULL_OFFLINE_REVIEW'
    assert item['screen'] == 'ADDITIONAL_GATES_REQUIRED'
    assert item['physical_reclaim_bytes'] is None and not item['authorized']
    assert 'OFFLINE_WRITER_EXCLUSION' in item['required_gates']
    table['relation'] = 'runtime.account_state_generations'
    assert not screen(report, now)['heap_candidates']
    table['relation'] = 'analytics.public_market_source_seconds'
    report['volumes_after']['/']['available_bytes'] = diag.GIB
    assert screen(report, now)['heap_candidates'][0]['screen'] == 'INSUFFICIENT_HEADROOM'


def test_heap_selection_does_not_authorize_offline_ddl():
    from operations.maintenance.disk_housekeeping import reclaim_cycle as cycle
    cfg = {'emergency_reserve_mib': 1024}
    now = datetime.now(UTC)
    market = fixture_report(now)
    market['group'] = 'market'
    table = market['tables'][0]
    table.update(relation='analytics.public_market_source_seconds',
                 relfilenode=123, tablespace=0, total_bytes=diag.GIB, indexes=[])
    other = {**market, 'group': 'native_private', 'tables': []}
    signal = {'requested': True, 'monitor_status': 'FRESH_ADVISORY', 'authorized': False}
    result = cycle.select([market, other], cfg, {'min_unused_mib': 128,
                          'min_unused_pct': 20, 'growth_margin_mib': 256}, signal, now=now)
    assert result['status'] == 'HEAP_GATE_PROVIDER_REQUIRED'
    assert result['heap_candidate']['relation'] == table['relation']
    assert result['candidate'] is None and not result['authorized']


def test_third_exact_selection_never_substitutes_parent_or_market():
    from operations.maintenance.disk_housekeeping import reclaim_cycle as cycle
    from operations.maintenance.disk_housekeeping.reclaim_executor import HeapTarget

    now = datetime.now(UTC)
    report = fixture_report(now)
    name = 'analytics.native_public_trade_source_events'
    report['group'] = 'native_source'
    report['tables'][0].update(relation=name, oid=100, relfilenode=123,
                               tablespace=0, total_bytes=diag.GIB, indexes=[])
    cfg = {'emergency_reserve_mib': 1024}
    policy = {'min_unused_mib': 128, 'min_unused_pct': 20, 'growth_margin_mib': 256}
    signal = {'requested': True, 'monitor_status': 'FRESH_ADVISORY'}
    target = HeapTarget(name, 100, 123, diag.GIB)
    result = cycle.select_exact_heap(report, cfg, policy, signal, target, now=now)
    assert result['status'] == 'HEAP_GATE_PROVIDER_REQUIRED' and not result['authorized']
    report['group'] = 'market'
    assert cycle.select_exact_heap(report, cfg, policy, signal, target,
                                   now=now)['status'] == 'EXACT_HEAP_NOT_ELIGIBLE'
    report['group'] = 'native_source'
    report['tables'][0]['relation'] = 'analytics.native_public_trade_events'
    assert cycle.select_exact_heap(report, cfg, policy, signal, target,
                                   now=now)['status'] == 'EXACT_HEAP_NOT_ELIGIBLE'
