import os
from threading import current_thread

import pytest

from operations.maintenance.disk_housekeeping import reclaim_cycle as cycle
from operations.maintenance.disk_housekeeping import reclaim_executor as engine
from operations.maintenance.disk_housekeeping.reclaim_journal import Journal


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
    def __init__(self, *, journal_root, mutate_after=None, **kwargs):
        super().__init__(**kwargs)
        self.mutate_after = mutate_after
        self.baseline = None
        self.journal_root = journal_root

    def record_attempt(self, target, baseline):
        super().record_attempt(target)
        self.baseline = baseline
        assert baseline['table_oid'] == target.table_oid
        assert baseline['relfilenode'] == target.relfilenode
        assert len(baseline['catalog_sha256']) == 64
        with Journal(self.journal_root).locked() as journal:
            journal.begin('a'*32, 'b'*40, 'c'*64, baseline)

    def monitor(self, target):
        pass

    def verify_quiesced(self, target):
        self.calls.append('quiesced')
        if self.mutate_after and self.calls.count('quiesced') == 3:
            self.mutate_after()


@pytest.mark.parametrize('scenario', [
    'success', 'denied', 'postcheck_failed', 'linked_changed', 'linked_no_pk',
])
def test_pg16_offline_heap_rewrite_primitive(scenario, tmp_path):
    dsn = os.getenv('CRIPTA_DISK_AUDIT_TEST_DSN')
    if not dsn or not os.getenv('CRIPTA_DISK_AUDIT_EXPECT_EXTENSION'):
        pytest.skip('isolated PostgreSQL fixture only')
    import psycopg
    relation = 'analytics.public_market_source_seconds'
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute('CREATE SCHEMA IF NOT EXISTS analytics')
        conn.execute('DROP TABLE IF EXISTS analytics.fixture_source_child')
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
        pk = '' if scenario == 'linked_no_pk' else ', PRIMARY KEY (id, kind)'
        conn.execute('CREATE TABLE analytics.fixture_source_child (id int, kind int, '
                     'source_id int REFERENCES analytics.public_market_source_seconds(id), '
                     'other_id int REFERENCES analytics.public_market_source_seconds(id), '
                     'payload text'+pk+')')
        conn.execute("INSERT INTO analytics.fixture_source_child VALUES "
                     "(1,1,3901,3902,'linked'),(2,1,NULL,NULL,'unlinked')")
        child_before = conn.execute(
            'SELECT * FROM analytics.fixture_source_child ORDER BY id,kind').fetchall()
        oid, node, size = conn.execute(
            'SELECT oid::bigint,relfilenode::bigint,pg_total_relation_size(oid) '
            'FROM pg_class WHERE oid=%s::regclass', (relation,)).fetchone()
        selection = {'status': 'HEAP_GATE_PROVIDER_REQUIRED', 'heap_candidate': {
            'relation': relation, 'table_oid': oid, 'relfilenode': node,
            'current_bytes': size, 'method': 'VACUUM_FULL_OFFLINE_REVIEW',
            'screen': 'ADDITIONAL_GATES_REQUIRED', 'authorized': False,
        }}
        def mutate_child():
            conn.execute("UPDATE analytics.fixture_source_child SET payload='changed' WHERE id=1")

        journal_root = tmp_path/'heap-journal'
        journal_root.mkdir(mode=0o700)
        gate = FixtureHeapGate(journal_root=journal_root, denied=scenario=='denied',
                               fail_after=scenario=='postcheck_failed',
                               mutate_after=mutate_child if scenario=='linked_changed' else None)
        limits = engine.Limits(1000, 30000, 128*1024, 64*1024)
        if scenario == 'denied':
            with pytest.raises(engine.ReclaimBlocked, match='FIXTURE_GATE_DENIED'):
                cycle.execute_heap_selected(conn, selection, limits, gate, expected_role='cripta')
            assert gate.calls == ['before']
        elif scenario == 'linked_no_pk':
            with pytest.raises(engine.ReclaimBlocked, match='HEAP_LINKED_PRIMARY_KEY_REQUIRED'):
                cycle.execute_heap_selected(conn, selection, limits, gate, expected_role='cripta')
            assert gate.calls == ['before', 'quiesced']
        elif scenario == 'linked_changed':
            with pytest.raises(
                engine.OutcomeUnknown, match='HEAP_REWRITE_RECONCILIATION_REQUIRED'
            ) as exc:
                cycle.execute_heap_selected(conn, selection, limits, gate, expected_role='cripta')
            assert str(exc.value.__cause__) == 'POST_HEAP_LINKED_PRESERVATION_FAILED'
            assert gate.calls == ['before', 'quiesced', 'quiesced', 'record', 'quiesced']
        elif scenario == 'postcheck_failed':
            with pytest.raises(engine.OutcomeUnknown, match='HEAP_REWRITE_RECONCILIATION_REQUIRED'):
                cycle.execute_heap_selected(conn, selection, limits, gate, expected_role='cripta')
            assert gate.calls == ['before', 'quiesced', 'quiesced', 'record', 'quiesced', 'after']
        else:
            proof = cycle.execute_heap_selected(
                conn, selection, limits, gate, expected_role='cripta')
            assert proof['row_preservation'] and proof['row_count'] == 100
            assert proof['linked_row_preservation']
            assert len(proof['linked_tables']) == 1
            child = proof['linked_tables'][0]
            assert child['row_count'] == 2 and child['primary_key'] == ['id', 'kind']
            assert child['relation'] == 'fixture_source_child'
            assert len(child['row_sha256']) == 64
            assert proof['catalog_preservation'] and proof['new_relfilenode'] != node
            assert proof['new_relation_bytes'] < proof['old_relation_bytes']
            assert proof['physical_filesystem_reclaim_bytes'] is None
            assert gate.calls == ['before', 'quiesced', 'quiesced', 'record', 'quiesced', 'after']
        assert conn.execute('SELECT * FROM analytics.public_market_source_seconds '
                            'ORDER BY id').fetchall() == before
        after = conn.execute('SELECT relfilenode::bigint FROM pg_class '
                             'WHERE oid=%s::regclass', (relation,)).fetchone()[0]
        assert (after == node) == (scenario in ('denied', 'linked_no_pk'))
        child_after = conn.execute(
            'SELECT * FROM analytics.fixture_source_child ORDER BY id,kind').fetchall()
        assert (child_after == child_before) == (scenario != 'linked_changed')
        if gate.baseline is not None:
            target = engine.HeapTarget(relation, oid, node, size)
            with Journal(journal_root).locked() as journal:
                assert journal.pending() == ('a'*32,)
                saved = journal.intent('a'*32)['baseline']
                assert saved == gate.baseline
                observation = engine.observe_heap_attempt(
                    conn, target, saved, expected_role='cripta')
                if scenario == 'success':
                    # Fixture-only independent postcheck receipt; production
                    # binding must verify the actual external evidence.
                    journal.seal_reconciled('a'*32, observation, 'd'*64)
                    assert journal.pending() == ()
                else:
                    assert journal.pending() == ('a'*32,)
            assert observation['retry_authorized'] is False
            assert observation['physical_reclaim_verified'] is False
            assert observation['status'] == (
                'PRESERVATION_DIVERGED' if scenario == 'linked_changed'
                else 'REWRITE_IDENTITY_OBSERVED')



@pytest.mark.parametrize('legacy', [False, True])
def test_pg16_guarded_heap_cancels_only_own_statement(legacy, monkeypatch):
    dsn = os.getenv('CRIPTA_DISK_AUDIT_TEST_DSN')
    if not dsn or not os.getenv('CRIPTA_DISK_AUDIT_EXPECT_EXTENSION'):
        pytest.skip('isolated PostgreSQL fixture only')
    import psycopg

    if legacy:
        monkeypatch.setattr(psycopg.Connection, 'cancel_safe', None, raising=False)
    with (psycopg.connect(dsn, autocommit=True) as conn,
          psycopg.connect(dsn, autocommit=True) as holder):
        conn.execute('CREATE TABLE analytics.cancel_heap_fixture (id int PRIMARY KEY)')
        try:
            conn.execute('INSERT INTO analytics.cancel_heap_fixture VALUES (1)')
            node = conn.execute("SELECT relfilenode FROM pg_class WHERE oid="
                                "'analytics.cancel_heap_fixture'::regclass").fetchone()[0]
            conn.execute("SET statement_timeout='5s'")
            with holder.transaction():
                holder.execute('LOCK TABLE analytics.cancel_heap_fixture IN ACCESS EXCLUSIVE MODE')
                def check():
                    if current_thread().name == 'heap-space-watch':
                        raise RuntimeError('fixture free space exhausted')

                with pytest.raises(engine.ReclaimBlocked, match='HEAP_MONITOR_STOP_RECONCILE'):
                    engine.guarded_heap_sql(
                        conn, 'VACUUM (FULL, ANALYZE) analytics.cancel_heap_fixture', check)
                assert holder.execute('SELECT 1').fetchone() == (1,)
            assert conn.execute('SELECT * FROM analytics.cancel_heap_fixture').fetchall() == [(1,)]
            assert conn.execute("SELECT relfilenode FROM pg_class WHERE oid="
                                "'analytics.cancel_heap_fixture'::regclass").fetchone()[0] == node
        finally:
            conn.execute('DROP TABLE analytics.cancel_heap_fixture')
