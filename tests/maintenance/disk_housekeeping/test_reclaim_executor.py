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
