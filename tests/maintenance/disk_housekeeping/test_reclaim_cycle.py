from datetime import UTC, datetime, timedelta

from operations.maintenance.disk_housekeeping import audit
from operations.maintenance.disk_housekeeping import reclaim_cycle as cycle


def root(usage):
    total = 20*1024**3
    used = total*usage//100
    return {'path': '/', 'total_bytes': total, 'used_bytes': used,
            'available_bytes': total-used, 'device': 2}


def sample(now, cfg, row, requested):
    return {'schema_version': 1, 'utc': now.isoformat(), 'mode': 'READ_ONLY_MONITOR',
            'system_ssd_settings': cfg,
            'filesystems': [{**row, 'system_policy': {
                'authorized': False, 'maintenance_requested': requested}}]}


def test_independent_capacity_never_suppressed():
    cfg = audit.load_settings()
    now = datetime.now(UTC)
    signal = cycle.request(sample(now, cfg, root(70), False), cfg, root(81), now)
    assert signal['requested'] and not signal['authorized']


def test_stale_and_forged_signal_cannot_select():
    cfg = audit.load_settings()
    now = datetime.now(UTC)
    signal = cycle.request(sample(now-timedelta(hours=1), cfg, root(81), True),
                           cfg, root(75), now)
    assert signal['monitor_status'] == 'UNVERIFIED'
    assert not signal['requested']
    forged = sample(now, cfg, root(81), True)
    forged['filesystems'][0]['system_policy']['authorized'] = True
    signal = cycle.request(forged, cfg, root(81), now)
    assert signal['requested'] and signal['monitor_status'] == 'UNVERIFIED'


def test_monitor_hysteresis_is_only_advisory():
    cfg = audit.load_settings()
    now = datetime.now(UTC)
    signal = cycle.request(sample(now, cfg, root(81), True), cfg, root(75), now)
    assert signal['requested'] and not signal['authorized']
    signal = cycle.request(sample(now, cfg, root(81), True), cfg, root(70), now)
    assert not signal['requested']


def test_incomplete_diagnostics_cannot_select():
    cfg = audit.load_settings()
    now = datetime.now(UTC)
    signal = cycle.request(sample(now, cfg, root(81), True), cfg, root(81), now)
    result = cycle.select([], cfg, {'min_unused_mib': 128, 'min_unused_pct': 20,
                                   'growth_margin_mib': 256}, signal, now=now)
    assert result['status'] == 'DIAGNOSTICS_INCOMPLETE'
    assert result['candidate'] is None and not result['authorized']


def test_readiness_uses_fresh_groups_and_restore_capacity(monkeypatch):
    from operations.maintenance.disk_housekeeping import reclaim_pg_monitor as pg
    from operations.maintenance.disk_housekeeping import reclaim_readiness as ready
    cfg = audit.load_settings()
    now = datetime.now(UTC)
    r = root(81)
    data = {**root(96), 'path': '/data/cripta', 'device': 3}
    monkeypatch.setattr(ready.audit, 'filesystem', lambda path: r if path == '/' else data)
    monkeypatch.setattr(ready, 'read_monitor', lambda: sample(now, cfg, r, True))
    monkeypatch.setattr(ready, 'backup_metadata', lambda *_: {'restore_status': 'NOT_VERIFIED'})
    monkeypatch.setattr(ready, 'prior_restore_evidence', lambda *_: {'status': 'NO_PROOF'})
    calls = []

    def collect(group):
        calls.append(group)
        at = datetime.now(UTC).isoformat()
        return {'group': group, 'mode': 'READ_ONLY_PHYSICAL_DIAGNOSTICS', 'complete': True,
                'utc': at, 'finished_utc': at, 'database_bytes': 10*1024**3,
                'volumes_before': {'/': r, '/data/cripta': data},
                'volumes_after': {'/': r, '/data/cripta': data},
                'wal_bytes': 0, 'active_index_jobs': 0, 'active_vacuum_jobs': 0, 'tables': []}

    monkeypatch.setattr(pg.reclaim_diagnostics, 'production_collect', collect)
    policy = {'schema_version': 1, 'min_unused_mib': 128, 'min_unused_pct': 20,
              'growth_margin_mib': 256, 'diagnostics_interval_seconds': 900}
    native = pg.cycle(cfg, policy, None, now=now)
    assert native['diagnostics_complete'] and not native['authorized']
    monkeypatch.setattr(ready, 'read_pg_reports', lambda: native)
    result = ready.evaluate(cfg, policy, None)
    assert calls == ['market', 'native_private']
    assert result['pg_monitor_status'] == 'FRESH'
    assert result['selection']['status'] == 'NO_ELIGIBLE_INDEX'
    assert result['restore_capacity_screen']['status'] == (
        'INSUFFICIENT_FOR_FULL_SIZE_PLUS_RESERVE')
    assert result['gates']['BACKUP_RESTORE_PROOF'] == 'NOT_VERIFIED'
    assert not result['authorized']
    second = pg.cycle(cfg, policy, native, now=now+timedelta(seconds=60))
    assert len(calls) == 2 and second['diagnostics_complete']
    stale = {**native, 'utc': (now-timedelta(hours=1)).isoformat()}
    monkeypatch.setattr(ready, 'read_pg_reports', lambda: stale)
    assert ready.evaluate(cfg, policy, result)['selection']['status'] == (
        'DIAGNOSTICS_UNAVAILABLE')


def test_native_monitor_remeasures_on_transition_and_preserves_partial(monkeypatch):
    from operations.maintenance.disk_housekeeping import reclaim_pg_monitor as pg
    cfg = audit.load_settings()
    now = datetime.now(UTC)
    policy = {'schema_version': 1, 'min_unused_mib': 128, 'min_unused_pct': 20,
              'growth_margin_mib': 256, 'diagnostics_interval_seconds': 900}
    usage = [70]
    calls = []
    monkeypatch.setattr(pg.audit, 'filesystem', lambda _: root(usage[0]))

    def collect(group):
        calls.append(group)
        if group == 'native_private':
            raise RuntimeError('fixture')
        return {'group': group, 'complete': True}

    monkeypatch.setattr(pg.reclaim_diagnostics, 'production_collect', collect)
    first = pg.cycle(cfg, policy, None, now=now)
    assert not first['diagnostics_complete'] and not first['authorized']
    assert first['reports'][1]['error'] == 'RuntimeError'
    second = pg.cycle(cfg, policy, first, now=now+timedelta(seconds=60))
    assert len(calls) == 2
    usage[0] = 81
    third = pg.cycle(cfg, policy, second, now=now+timedelta(seconds=120))
    assert len(calls) == 4 and third['requested'] and not third['authorized']



def test_exact_heap_selection_does_not_substitute_larger_relation(monkeypatch):
    from operations.maintenance.disk_housekeeping.reclaim_executor import HeapTarget
    cfg = audit.load_settings()
    now = datetime.now(UTC)
    signal = cycle.request(sample(now, cfg, root(81), True), cfg, root(81), now)
    target = HeapTarget('analytics.market_publications', 11, 12, 512*1024**2)
    item = {'relation': target.relation, 'table_oid': 11, 'relfilenode': 12,
            'current_bytes': target.current_bytes, 'screen': 'ADDITIONAL_GATES_REQUIRED'}
    other = {**item, 'relation': 'analytics.public_market_source_seconds',
             'internal_approx_free_bytes': 1024**3}
    plan = {'status': 'REVIEW_REQUIRED', 'heap_candidates': [other, item]}
    monkeypatch.setattr(cycle.reclaim_plan, 'plan', lambda *a, **kw: plan)
    policy = {'min_unused_mib': 128, 'min_unused_pct': 20, 'growth_margin_mib': 256}
    selected = cycle.select_exact_heap({'group': 'market'}, cfg, policy, signal, target, now=now)
    assert selected['heap_candidate'] == item and not selected['authorized']
    plan['heap_candidates'] = [other, {**item, 'relfilenode': 13}]
    selected = cycle.select_exact_heap({'group': 'market'}, cfg, policy, signal, target, now=now)
    assert selected['heap_candidate'] is None
    plan['status'] = 'STALE_DIAGNOSTICS'
    plan['heap_candidates'] = [item]
    selected = cycle.select_exact_heap({'group': 'market'}, cfg, policy, signal, target, now=now)
    assert selected['heap_candidate'] is None
