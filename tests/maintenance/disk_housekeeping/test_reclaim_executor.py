import os

import pytest

from operations.maintenance.disk_housekeeping import reclaim_cycle as cycle
from operations.maintenance.disk_housekeeping import reclaim_executor as engine


class FixtureGate:
    def __init__(self, *, denied=False, fail_after=False):
        self.denied = denied
        self.fail_after = fail_after
        self.calls = []

    def before(self, target, limits, current_bytes):
        self.calls.append('before')
        if self.denied:
            raise engine.ReclaimBlocked('FIXTURE_GATE_DENIED')
        assert current_bytes > 0

    def record_attempt(self, target):
        self.calls.append('record')

    def after(self, target, evidence):
        self.calls.append('after')
        assert evidence['catalog_preservation']
        if self.fail_after:
            raise RuntimeError('fixture post-check failed')


@pytest.mark.parametrize('scenario', ['success', 'denied', 'postcheck_failed'])
def test_pg16_concurrent_reindex_primitive(scenario):
    dsn = os.getenv('CRIPTA_DISK_AUDIT_TEST_DSN')
    if not dsn or not os.getenv('CRIPTA_DISK_AUDIT_EXPECT_EXTENSION'):
        pytest.skip('isolated PostgreSQL fixture only')
    import psycopg
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute('CREATE SCHEMA IF NOT EXISTS runtime')
        conn.execute('DROP TABLE IF EXISTS runtime.position_mode_states')
        conn.execute('CREATE TABLE runtime.position_mode_states (id int PRIMARY KEY, value text)')
        conn.execute("INSERT INTO runtime.position_mode_states "
                     "SELECT i, repeat('a',100) FROM generate_series(1,2000) i")
        conn.execute('DELETE FROM runtime.position_mode_states WHERE id <= 1000')
        conn.execute('VACUUM runtime.position_mode_states')
        table_oid, index_oid, node, definition = conn.execute(
            "SELECT t.oid::bigint,i.oid::bigint,i.relfilenode::bigint,pg_get_indexdef(i.oid) "
            "FROM pg_class t JOIN pg_index x ON t.oid=x.indrelid "
            "JOIN pg_class i ON i.oid=x.indexrelid "
            "WHERE t.oid='runtime.position_mode_states'::regclass"
        ).fetchone()
        target = engine.Target('runtime.position_mode_states', table_oid, index_oid, node,
                               'runtime', 'position_mode_states_pkey', definition)
        before = conn.execute('SELECT * FROM runtime.position_mode_states ORDER BY id').fetchall()
        selection = {'status': 'GATE_PROVIDER_REQUIRED', 'candidate': {
            'relation': target.relation, 'table_oid': table_oid, 'oid': index_oid,
            'relfilenode': node, 'index_schema': target.schema, 'index_name': target.name,
            'definition': definition,
        }}
        gate = FixtureGate(denied=scenario=='denied', fail_after=scenario=='postcheck_failed')
        limits = engine.Limits(1000, 30000, 128*1024, 64*1024)
        if scenario == 'denied':
            with pytest.raises(engine.ReclaimBlocked, match='FIXTURE_GATE_DENIED'):
                cycle.execute_selected(conn, selection, limits, gate, expected_role='cripta')
            assert gate.calls == ['before']
        elif scenario == 'postcheck_failed':
            with pytest.raises(engine.OutcomeUnknown, match='RECONCILIATION_REQUIRED'):
                cycle.execute_selected(conn, selection, limits, gate, expected_role='cripta')
            assert gate.calls == ['before', 'record', 'after']
        else:
            evidence = cycle.execute_selected(conn, selection, limits, gate, expected_role='cripta')
            assert evidence['old_oid'] != evidence['new_oid']
            assert evidence['physical_filesystem_reclaim_bytes'] is None
            assert gate.calls == ['before', 'record', 'after']
        after = conn.execute('SELECT * FROM runtime.position_mode_states ORDER BY id').fetchall()
        assert after == before
        current = conn.execute(
            "SELECT oid::bigint FROM pg_class "
            "WHERE oid='runtime.position_mode_states_pkey'::regclass"
        ).fetchone()[0]
        assert (current == index_oid) == (scenario == 'denied')


class FixtureHeapGate(FixtureGate):
    def verify_quiesced(self, target):
        self.calls.append('quiesced')


@pytest.mark.parametrize('scenario', ['success', 'denied', 'postcheck_failed'])
def test_pg16_offline_heap_rewrite_primitive(scenario):
    dsn = os.getenv('CRIPTA_DISK_AUDIT_TEST_DSN')
    if not dsn or not os.getenv('CRIPTA_DISK_AUDIT_EXPECT_EXTENSION'):
        pytest.skip('isolated PostgreSQL fixture only')
    import psycopg
    relation = 'analytics.public_market_source_seconds'
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute('CREATE SCHEMA IF NOT EXISTS analytics')
        conn.execute('DROP TABLE IF EXISTS analytics.public_market_source_seconds')
        conn.execute('CREATE TABLE analytics.public_market_source_seconds '
                     '(id int PRIMARY KEY, payload text NOT NULL CHECK(length(payload)>0))')
        conn.execute('CREATE INDEX fixture_source_payload_idx '
                     'ON analytics.public_market_source_seconds(payload)')
        conn.execute("INSERT INTO analytics.public_market_source_seconds "
                     "SELECT i, repeat(md5(i::text),16) FROM generate_series(1,4000) i")
        conn.execute('DELETE FROM analytics.public_market_source_seconds WHERE id<=3900')
        before = conn.execute('SELECT * FROM analytics.public_market_source_seconds '
                              'ORDER BY id').fetchall()
        oid, node, size = conn.execute(
            'SELECT oid::bigint,relfilenode::bigint,pg_total_relation_size(oid) '
            'FROM pg_class WHERE oid=%s::regclass', (relation,)).fetchone()
        selection = {'status': 'HEAP_GATE_PROVIDER_REQUIRED', 'heap_candidate': {
            'relation': relation, 'table_oid': oid, 'relfilenode': node,
            'current_bytes': size, 'method': 'VACUUM_FULL_OFFLINE_REVIEW',
            'screen': 'ADDITIONAL_GATES_REQUIRED', 'authorized': False,
        }}
        gate = FixtureHeapGate(denied=scenario=='denied', fail_after=scenario=='postcheck_failed')
        limits = engine.Limits(1000, 30000, 128*1024, 64*1024)
        if scenario == 'denied':
            with pytest.raises(engine.ReclaimBlocked, match='FIXTURE_GATE_DENIED'):
                cycle.execute_heap_selected(conn, selection, limits, gate, expected_role='cripta')
            assert gate.calls == ['before']
        elif scenario == 'postcheck_failed':
            with pytest.raises(engine.OutcomeUnknown, match='HEAP_REWRITE_RECONCILIATION_REQUIRED'):
                cycle.execute_heap_selected(conn, selection, limits, gate, expected_role='cripta')
            assert gate.calls == ['before', 'quiesced', 'quiesced', 'record', 'quiesced', 'after']
        else:
            proof = cycle.execute_heap_selected(
                conn, selection, limits, gate, expected_role='cripta')
            assert proof['row_preservation'] and proof['row_count'] == 100
            assert proof['catalog_preservation'] and proof['new_relfilenode'] != node
            assert proof['new_relation_bytes'] < proof['old_relation_bytes']
            assert proof['physical_filesystem_reclaim_bytes'] is None
            assert gate.calls == ['before', 'quiesced', 'quiesced', 'record', 'quiesced', 'after']
        assert conn.execute('SELECT * FROM analytics.public_market_source_seconds '
                            'ORDER BY id').fetchall() == before
        after = conn.execute('SELECT relfilenode::bigint FROM pg_class '
                             'WHERE oid=%s::regclass', (relation,)).fetchone()[0]
        assert (after == node) == (scenario == 'denied')
