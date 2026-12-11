import json
import os
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta

import pytest

from operations.maintenance.disk_housekeeping import reclaim_binding as B
from operations.maintenance.disk_housekeeping import reclaim_executor as E
from operations.maintenance.disk_housekeeping import reclaim_space as S
from operations.maintenance.disk_housekeeping.reclaim_journal import Journal

TARGET = E.HeapTarget(S.RELATION, 123, 456, 500*S.MIB)


def archive():
    return {'request_id': 'b'*32, 'release': 'c'*40, 'request_sha256': 'd'*64,
            'status': 'SCOPED_HEAP_RESTORE_VERIFIED', 'restart': 'PASS', 'scratch_cleanup': 'PASS',
            'relation': TARGET.relation,
            'production_write': False, 'rotation_authorized': False,
            'physical_reclaim_authorized': False, 'full_database_restore': False,
            'full_server_restore': False, 'scratch_rewrite': {
                'status': 'SCRATCH_HEAP_REWRITE_MEASURED', 'relation': TARGET.relation,
                'production_peak_bound_verified': False, 'physical_reclaim_authorized': False,
                'restart': 'PASS', 'catalog_and_rows_preserved': True,
                'limits': {**asdict(B.LIMITS), 'parallel_workers': 0},
                'after_relation_bytes': 10*S.MIB, 'wal_generated_bytes': 12*S.MIB,
                'sort_temp_peak_sampled_allocated_bytes': 0}}


def admission():
    return B.Admission('a'*32, 'e'*40, TARGET, 'b'*32, 'c'*40, 'd'*64,
                       B.digest(archive()), '1'*64, '2'*64, '3'*64, '4'*64,
                       (datetime.now(UTC)+timedelta(minutes=3)).isoformat())


def screen():
    return S.Screen(TARGET.relation, TARGET.table_oid, TARGET.relfilenode,
                    TARGET.current_bytes, 160*S.MIB, 1, 2, S.GIB, 256*S.MIB, 64*S.MIB)


def signed(a):
    now = datetime.now(UTC).isoformat()
    return {'observed_at': now, 'financial': dict.fromkeys(
        ['mainnet', 'permissions', 'arms', 'account_arms', 'queued', 'running'], 0),
        'signed': {k: {'state': 'FLAT', 'positions': 0, 'orders': 0,
                       'commands': 0, 'observed_at': now} for k in ('MAIN', 'SUB')},
        'recovery_snapshot': {'state': 'SIGNED_EXIT_POSITION_SNAPSHOT_READ_ONLY',
            'immutable_exit_plan_lineage_checked': True,
            'account_position_counts': {'MAIN': 0, 'SUB': 0},
            'account_position_identity_and_protection_sha256': {
                'MAIN': a.main_identity, 'SUB': a.sub_identity},
            'release_authorized': False, 'rollback_ready': False,
            'runtime_behavior_verified': False, 'financial_mutation_authorized': False,
            'observed_at': now}}


class FixtureProviders:
    def __init__(self, failure):
        self.failure = failure

    def verify_authorization(self, admission):
        if self.failure == 'authorization':
            raise E.ReclaimBlocked('FIXTURE_AUTHORIZATION')

    def verify_fence(self, admission):
        if self.failure == 'fence':
            raise E.ReclaimBlocked('FIXTURE_FENCE')

    def sample_fence(self, admission):
        if self.failure == 'monitor':
            raise E.ReclaimBlocked('FIXTURE_FENCE_LOST')

    def verify_archive(self, admission):
        value = archive()
        if self.failure == 'archive':
            value['release'] = '0'*40
        return value

    def verify_budget(self, admission, screen):
        return B.PeakReview(screen.old_relation_bytes,
                            1 if self.failure == 'budget' else screen.old_relation_bytes,
                            screen.temp_limit_kib*1024, screen.growth_margin_bytes,
                            admission.budget_review_sha256)

    def signed_read(self, admission):
        value = signed(admission)
        if self.failure == 'signed':
            value['signed']['SUB']['orders'] = 1
        return value


def baseline():
    return {'relation': TARGET.relation, 'table_oid': TARGET.table_oid,
            'relfilenode': TARGET.relfilenode, 'relation_bytes': TARGET.current_bytes,
            'database_bytes': S.GIB, 'catalog_sha256': '5'*64, 'row_count': 1,
            'row_sha256': '6'*64, 'linked_tables': []}


@pytest.mark.parametrize('failure', ['authorization', 'fence', 'archive', 'budget',
                                    'signed', 'drift', 'expired', 'limits', 'success',
                                    'monitor', 'post_drift'])
def test_combined_gate_requires_every_proof_and_preserves_intent(tmp_path, monkeypatch, failure):
    root = tmp_path/'journal'
    root.mkdir(mode=0o700)
    a = admission()
    if failure == 'expired':
        a = replace(a, not_after_utc=(datetime.now(UTC)-timedelta(seconds=1)).isoformat())
    monkeypatch.setattr(S, 'read_volumes', lambda: (S.Volume(1, 4*S.GIB), S.Volume(2, 12*S.GIB)))
    scope = ['.'.join(x) for x in B.N.HEAP_SCOPE]
    live_drift = [failure == 'drift']
    monkeypatch.setattr(B.N, 'compare_current_heap', lambda *args, **kw: {
        'status': 'SCOPED_LIVE_DRIFT' if live_drift[0] else 'SCOPED_LIVE_EQUAL',
        'drifted': scope if live_drift[0] else [],
        'matched': [] if live_drift[0] else scope})
    monkeypatch.setattr(B, 'fresh_target_preflight', lambda *a, **kw: {'authorized': False})
    with Journal(root).locked() as journal:
        g = B.BoundGate(a, FixtureProviders(failure), object(), journal, screen())
        limits = replace(B.LIMITS, statement_ms=1000) if failure == 'limits' else B.LIMITS
        if failure not in ('success', 'monitor', 'post_drift'):
            with pytest.raises(RuntimeError):
                g.before(TARGET, limits, TARGET.current_bytes)
            assert journal.pending() == ()
            return
        g.before(TARGET, limits, TARGET.current_bytes)
        g.record_attempt(TARGET, baseline())
        assert journal.pending() == (a.request_id,)
        if failure == 'monitor':
            with pytest.raises(RuntimeError, match='FENCE_LOST'):
                g.monitor(TARGET)
            assert journal.pending() == (a.request_id,)
            return
        g.monitor(TARGET)
        evidence = dict.fromkeys(['row_preservation', 'catalog_preservation',
                                  'linked_row_preservation'], True)
        if failure == 'post_drift':
            live_drift[0] = True
            with pytest.raises(RuntimeError, match='LIVE_DRIFT'):
                g.after(TARGET, evidence)
            assert journal.pending() == (a.request_id,)
            return
        g.after(TARGET, evidence)
        assert g.post_evidence['status'] == 'DDL_PRESERVED_RECOVERY_PENDING'
        assert g.post_evidence['production_recovery_verified'] is False
        assert journal.pending() == (a.request_id,)


@pytest.mark.parametrize('changed', [False, True])
@pytest.mark.parametrize('profile', ['first', 'second', 'third'])
def test_pg16_combined_binding_real_scope_and_rewrite(changed, profile, tmp_path, monkeypatch):
    dsn = os.getenv('CRIPTA_DISK_AUDIT_TEST_DSN')
    if not dsn or not os.getenv('CRIPTA_DISK_AUDIT_EXPECT_EXTENSION'):
        pytest.skip('disposable PG16 fixture only')
    import psycopg

    from operations.maintenance.disk_housekeeping import reclaim_journal as J
    from operations.maintenance.disk_housekeeping import system_backup_restore as R

    # Independent namespace: the full CI suite also creates the real-name fixture.
    # Repoint only the selected sealed profile in this isolated fixture.
    relation = 'heap_binding_fixture.market_publications'
    if profile == 'third':
        monkeypatch.setattr(S, 'THIRD_RELATION', relation)
        monkeypatch.setattr(B.N, 'THIRD_HEAP_RELATION', relation)
    elif profile == 'second':
        monkeypatch.setattr(S, 'SECOND_RELATION', relation)
        monkeypatch.setattr(B.N, 'SECOND_HEAP_RELATION', relation)
    else:
        monkeypatch.setattr(S, 'RELATION', relation)
        monkeypatch.setattr(B.N, 'HEAP_RELATION', relation)
        monkeypatch.setattr(B.N, 'HEAP_SCOPE_SQL', B.N.HEAP_SCOPE_SQL.replace(
            'analytics.market_publications', relation))
    monkeypatch.setattr(E, 'HEAP_REWRITE_RELATIONS', {relation})
    monkeypatch.setattr(J, 'HEAP_REWRITE_RELATIONS', {relation})
    root = tmp_path/'journal'
    root.mkdir(mode=0o700)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute('CREATE SCHEMA heap_binding_fixture')
        if profile == 'third':
            conn.execute('CREATE TABLE heap_binding_fixture.bound_child (id int PRIMARY KEY)')
            conn.execute('INSERT INTO heap_binding_fixture.bound_child VALUES (1)')
            conn.execute('CREATE TABLE heap_binding_fixture.market_publications '
                         '(id int PRIMARY KEY, payload text NOT NULL, '
                         'parent_id int NOT NULL DEFAULT 1 '
                         'REFERENCES heap_binding_fixture.bound_child(id))')
        else:
            conn.execute('CREATE TABLE heap_binding_fixture.market_publications '
                         '(id int PRIMARY KEY, payload text NOT NULL)')
        try:
            if profile != 'third':
                conn.execute('CREATE TABLE heap_binding_fixture.bound_child '
                             '(id int PRIMARY KEY, publication_id int '
                             'REFERENCES heap_binding_fixture.market_publications(id))')
            "conn.execute("INSERT INTO heap_binding_fixture.market_publications (id,payload) "
                         "SELECT i, "
                         "repeat(md5(i::text),16) FROM generate_series(1,2000) i")
            conn.execute('DELETE FROM heap_binding_fixture.market_publications WHERE id<1900')
            if profile != 'third':
                conn.execute('INSERT INTO heap_binding_fixture.bound_child VALUES (1,1900)')
            conn.execute("SET search_path='pg_catalog'")
            oid, node, size = conn.execute(
                "SELECT oid::bigint,relfilenode::bigint,pg_total_relation_size(oid) "
                "FROM pg_class WHERE oid='heap_binding_fixture.market_publications'::regclass"
            ).fetchone()
            target = E.HeapTarget(relation, oid, node, size)
            scope = (('heap_binding_fixture', 'bound_child'),
                     ('heap_binding_fixture', 'market_publications'))
            scope_name = {'first': 'HEAP_SCOPE', 'second': 'SECOND_HEAP_SCOPE',
                          'third': 'THIRD_HEAP_SCOPE'}[profile]
            monkeypatch.setattr(B.N, scope_name, scope)
            monkeypatch.setattr(S, 'read_volumes',
                                lambda: (S.Volume(1, 4*S.GIB), S.Volume(2, 12*S.GIB)))
            with conn.transaction():
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                fingerprints = R.live_scope_fingerprints(
                    conn, scope, deadline=time.monotonic()+5, max_bytes=1024**2)
                value = archive()
                value.update(relation=relation, tables=fingerprints,
                             schema_table_count=len(conn.execute(R.TABLE_SQL).fetchone()[0]))
                for key, query in (('catalog_sha256', R.CATALOG_SQL), ('roles_sha256', R.ROLE_SQL)):
                    value[key] = R.json_sha(json.dumps(conn.execute(query).fetchone()[0]).encode())
            value['scratch_rewrite'].update(relation=relation, after_relation_bytes=8192,
                                            wal_generated_bytes=4096)
            a = replace(admission(), target=target, archive_proof_sha256=B.digest(value))
            wal = conn.execute('SELECT coalesce(sum(size),0)::bigint FROM pg_ls_waldir()'
                               ).fetchone()[0]
            s = replace(screen(), relation=relation, table_oid=oid, relfilenode=node,
                        old_relation_bytes=size, wal_bytes=wal+64*S.MIB)

            class Provider(FixtureProviders):
                def verify_archive(self, admission):
                    # Fixture archive bytes only; actual native restore is a separate CI test.
                    return value

            if changed:
                conn.execute("UPDATE heap_binding_fixture.market_publications "
                             "SET payload='changed' WHERE id=1900")
            with Journal(root).locked() as journal:
                gate = B.BoundGate(a, Provider(None), conn, journal, s, expected_role='cripta')
                if changed:
                    with pytest.raises(E.ReclaimBlocked, match='ARCHIVE_LIVE_DRIFT'):
                        E.rewrite_heap_one(conn, target, B.LIMITS, gate, expected_role='cripta')
                    assert not journal.pending()
                else:
                    proof = E.rewrite_heap_one(conn, target, B.LIMITS, gate, expected_role='cripta')
                    assert proof['row_preservation'] is True
                    assert proof['linked_row_preservation'] is True
                    assert gate.post_evidence['production_recovery_verified'] is False
                    assert gate.post_evidence['fresh_preflight']['authorized'] is False
                    assert journal.pending() == (a.request_id,)
                    observation = E.observe_heap_attempt(
                        conn, target, journal.intent(a.request_id)['baseline'],
                        expected_role='cripta')
                    assert observation['status'] == 'REWRITE_IDENTITY_OBSERVED'
            after_node = conn.execute(
                "SELECT relfilenode::bigint FROM pg_class WHERE oid="
                "'heap_binding_fixture.market_publications'::regclass").fetchone()[0]
            assert (after_node == node) == changed
        finally:
            if profile == 'third':
                conn.execute('DROP TABLE heap_binding_fixture.market_publications')
                conn.execute('DROP TABLE heap_binding_fixture.bound_child')
            else:
                conn.execute('DROP TABLE IF EXISTS heap_binding_fixture.bound_child')
                conn.execute('DROP TABLE heap_binding_fixture.market_publications')
            conn.execute('DROP SCHEMA heap_binding_fixture')



def test_exact_worker_collects_fresh_before_dispatch(monkeypatch):
    a = admission()
    read_conn, write_conn = object(), object()
    events = []
    providers = FixtureProviders(None)
    gate = B.BoundGate(a, providers, write_conn, None, screen(), expected_role='cripta')
    cfg = B.audit.load_settings()
    policy = {'schema_version': 1, 'min_unused_mib': 128, 'min_unused_pct': 20,
              'growth_margin_mib': 256, 'diagnostics_interval_seconds': 900}
    monkeypatch.setattr(B.audit, 'filesystem', lambda _: {})
    monkeypatch.setattr(B.reclaim_diagnostics, 'volume', lambda _: {})
    monkeypatch.setattr(B.reclaim_cycle, 'request', lambda *args: {'requested': True})

    def collect(conn, group, *, expected_role):
        assert conn is read_conn and group == 'market' and expected_role == 'cripta'
        events.append('fresh')
        return {'group': 'market'}

    def select(report, cfg, policy, signal, target, *, now):
        assert report['group'] == 'market' and target == a.target
        events.append('select')
        return {'status': 'HEAP_GATE_PROVIDER_REQUIRED'}

    def execute(conn, selection, limits, bound, *, expected_role):
        assert conn is write_conn and bound is gate and limits == B.LIMITS
        events.append('dispatch')
        return {'fixture': True}

    monkeypatch.setattr(B.reclaim_diagnostics, 'collect', collect)
    monkeypatch.setattr(B.reclaim_cycle, 'select_exact_heap', select)
    monkeypatch.setattr(B.reclaim_cycle, 'execute_heap_selected', execute)
    assert B.execute_exact_heap(gate, read_conn, {}, cfg, policy) == {'fixture': True}
    assert events == ['fresh', 'select', 'dispatch']
    with pytest.raises(E.ReclaimBlocked, match='DIAGNOSTIC_CONNECTION'):
        B.execute_exact_heap(gate, write_conn, {}, cfg, policy)



def test_one_time_protected_open_does_not_require_flat():
    a = admission()
    snapshot = signed(a)['recovery_snapshot']
    now = datetime.now(UTC)
    snapshot['account_position_counts'] = {'MAIN': 1, 'SUB': 2}
    proof = {'status': 'ONE_TIME_PROTECTED_PAUSE', 'window_sha256': '7'*64,
             'captured_at': now.isoformat(), 'snapshot': snapshot,
             'local_financial': signed(a)['financial'],
             'account_open_orders': {'MAIN': 0, 'SUB': 0}}
    a = replace(a, mode='ONE_TIME', pause_proof_sha256=B.digest(proof))
    a.validate(now=now)
    B.validate_account_safety(a, proof, now)
    # No FLAT re-query during a legitimate protected maintenance outage.
    B.validate_account_safety(a, proof, now+timedelta(minutes=10))
    with pytest.raises(E.ReclaimBlocked, match='PAUSE_PROOF_AGE'):
        B.validate_account_safety(a, proof, now+timedelta(minutes=41))
    proof['snapshot']['immutable_exit_plan_lineage_checked'] = False
    a = replace(a, pause_proof_sha256=B.digest(proof))
    with pytest.raises(E.ReclaimBlocked, match='PAUSE_PROTECTION'):
        B.validate_account_safety(a, proof, now)


def test_native_selection_preview_never_dispatches(monkeypatch):
    a = admission()
    conn = object()
    cfg = B.audit.load_settings()
    policy = {'schema_version': 1, 'min_unused_mib': 128, 'min_unused_pct': 20,
              'growth_margin_mib': 256, 'diagnostics_interval_seconds': 900}
    monkeypatch.setattr(B.audit, 'filesystem', lambda _: {})
    monkeypatch.setattr(B.reclaim_diagnostics, 'volume', lambda _: {})
    monkeypatch.setattr(B.reclaim_cycle, 'request',
                        lambda *args: {'requested': True, 'monitor_status': 'FRESH_ADVISORY'})
    monkeypatch.setattr(B.reclaim_diagnostics, 'collect',
                        lambda c, g, **kw: {'group': 'market'} if c is conn else None)
    monkeypatch.setattr(B.reclaim_cycle, 'select_exact_heap',
                        lambda *args, **kw: {'status': 'HEAP_GATE_PROVIDER_REQUIRED'})
    monkeypatch.setattr(B.reclaim_cycle, 'execute_heap_selected',
                        lambda *args, **kw: pytest.fail('preview reached execution'))
    assert B.native_heap_selection(conn, a.target, {}, cfg, policy) == {
        'selection': {'status': 'HEAP_GATE_PROVIDER_REQUIRED'},
        'monitor_status': 'FRESH_ADVISORY', 'requested': True, 'authorized': False}


@pytest.mark.parametrize('drift', [False, True])
def test_native_selection_supplies_actual_planner_volume_contract(monkeypatch, drift):
    # The connection-scoped collect() result deliberately lacks the volume
    # envelope. Do not mock the real request, selector or planner here.
    cfg = B.audit.load_settings()
    policy = {'schema_version': 1, 'min_unused_mib': 128, 'min_unused_pct': 20,
              'growth_margin_mib': 256, 'diagnostics_interval_seconds': 900}
    now = datetime.now(UTC).isoformat()
    root = {'path': '/', 'total_bytes': 20*S.GIB, 'used_bytes': 16*S.GIB+S.MIB,
            'available_bytes': 4*S.GIB-S.MIB, 'device': 1}
    monitor = {'schema_version': 1, 'utc': now, 'mode': 'READ_ONLY_MONITOR',
               'system_ssd_settings': cfg,
               'filesystems': [{**root, 'system_policy': {
                   'authorized': False, 'maintenance_requested': True}}]}
    events = []

    def volume(path):
        events.append(path)
        device = 1 if path == '/' else 2
        if drift and len(events) > 3 and path == '/':
            device = 3
        return {'device': device, 'available_bytes': 4*S.GIB, 'used_bytes': 16*S.GIB}

    def collect(conn, group, *, expected_role):
        assert group == 'market' and expected_role == 'postgres'
        events.append('collect')
        return {'group': group, 'mode': 'READ_ONLY_PHYSICAL_DIAGNOSTICS',
                'complete': True, 'utc': now, 'finished_utc': now,
                'wal_bytes': 80*S.MIB, 'active_index_jobs': 0, 'active_vacuum_jobs': 0,
                'tables': [{'relation': TARGET.relation, 'oid': TARGET.table_oid,
                            'relfilenode': TARGET.relfilenode, 'complete': True,
                            'tablespace': 0, 'total_bytes': TARGET.current_bytes,
                            'heaps': [{'approx_free_bytes': 400*S.MIB}], 'indexes': []}]}

    monkeypatch.setattr(B.audit, 'filesystem', lambda _: root)
    monkeypatch.setattr(B.reclaim_diagnostics, 'volume', volume)
    monkeypatch.setattr(B.reclaim_diagnostics, 'collect', collect)
    result = B.native_heap_selection(object(), TARGET, monitor, cfg, policy)
    assert events == ['/', '/data/cripta', 'collect', '/', '/data/cripta']
    assert result['monitor_status'] == 'FRESH_ADVISORY' and not result['authorized']
    selected = result['selection']
    if drift:
        assert selected['status'] == 'EXACT_HEAP_NOT_ELIGIBLE'
        assert selected['plan_status'] == 'VOLUME_IDENTITY_UNVERIFIED'
    else:
        assert selected['status'] == 'HEAP_GATE_PROVIDER_REQUIRED'
        assert selected['heap_candidate']['relfilenode'] == TARGET.relfilenode
    assert not selected['authorized']


def test_exact_second_scope_and_cross_target_denial():
    scope = B.N.heap_scope(S.SECOND_RELATION)
    assert set(scope) == {('analytics', 'public_market_source_seconds'),
                          ('analytics', 'native_public_trade_source_sessions'),
                          ('identity', 'instruments'), ('identity', 'market_sources'),
                          ('identity', 'venues')}
    assert 'analytics.market_publications' not in B.N.heap_scope_sql(S.SECOND_RELATION)
    assert B.N.heap_scope(S.RELATION) == B.N.HEAP_SCOPE
    with pytest.raises(RuntimeError, match='SCOPED_HEAP_RELATION'):
        B.N.heap_scope('runtime.position_mode_states')
    second = replace(admission(), target=E.HeapTarget(S.SECOND_RELATION, 123, 456, 1118347264))
    second.validate(now=datetime.now(UTC))
    with pytest.raises(E.ReclaimBlocked, match='HEAP_ADMISSION_TARGET'):
        wrong = replace(second, target=replace(second.target, relation=S.RELATION))
        wrong.validate(now=datetime.now(UTC))


def test_second_profile_rejects_first_profile_archive_before_fingerprint(tmp_path):
    proof = archive()
    second = replace(admission(), target=E.HeapTarget(S.SECOND_RELATION, 123, 456, 1118347264),
                     archive_proof_sha256=B.digest(proof))
    second_screen = replace(screen(), relation=S.SECOND_RELATION,
                            old_relation_bytes=second.target.current_bytes)
    root = tmp_path/'journal'
    root.mkdir(mode=0o700)
    with Journal(root).locked() as journal:
        gate = B.BoundGate(second, FixtureProviders(None), object(), journal, second_screen)
        with pytest.raises(E.ReclaimBlocked, match='HEAP_BOUND_ARCHIVE_IDENTITY'):
            gate.before(second.target, B.LIMITS, second.target.current_bytes)
        assert not journal.pending()


def test_third_profile_scope_and_preserved_budgets():
    n = B.N
    assert n.heap_scope(S.THIRD_RELATION) == (
        ('analytics', 'native_public_trade_events'),
        ('analytics', 'native_public_trade_source_events'),
        ('analytics', 'native_public_trade_source_sessions'))
    assert n.heap_scope_limit(S.THIRD_RELATION) == 3584*S.MIB
    assert n.heap_scope_limit(S.RELATION) == S.GIB
    assert n.heap_scope_limit(S.SECOND_RELATION) == S.SECOND_MAX_BYTES
    assert n.heap_peak(S.THIRD_RELATION) == 6*S.GIB
    assert n.heap_peak(S.RELATION) == n.heap_peak(S.SECOND_RELATION) == 2*S.GIB
    assert n.heap_compare_seconds(S.THIRD_RELATION) == 90
    assert n.heap_compare_seconds(S.RELATION) == n.heap_compare_seconds(S.SECOND_RELATION) == 30
    assert n.heap_seconds(S.THIRD_RELATION) == 900
    assert n.heap_seconds(S.RELATION) == n.heap_seconds(S.SECOND_RELATION) == 1800
    assert S.THIRD_RELATION in n.heap_scope_sql(S.THIRD_RELATION)
    with pytest.raises(RuntimeError, match='SCOPED_HEAP_RELATION'):
        n.heap_scope('analytics.native_public_trade_events')
