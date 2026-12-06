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
    from operations.maintenance.disk_housekeeping import reclaim_readiness as ready
    cfg = audit.load_settings()
    now = datetime.now(UTC)
    r = root(81)
    data = {**root(96), 'path': '/data/cripta', 'device': 3}
    monkeypatch.setattr(ready.audit, 'filesystem', lambda path: r if path == '/' else data)
    monkeypatch.setattr(ready, 'read_monitor', lambda: sample(now, cfg, r, True))
    monkeypatch.setattr(ready, 'backup_metadata', lambda *_: {'restore_status': 'NOT_VERIFIED'})
    calls = []

    def collect(group):
        calls.append(group)
        at = datetime.now(UTC).isoformat()
        return {'group': group, 'mode': 'READ_ONLY_PHYSICAL_DIAGNOSTICS', 'complete': True,
                'utc': at, 'finished_utc': at, 'database_bytes': 10*1024**3,
                'volumes_before': {'/': r, '/data/cripta': data},
                'volumes_after': {'/': r, '/data/cripta': data},
                'wal_bytes': 0, 'active_index_jobs': 0, 'active_vacuum_jobs': 0, 'tables': []}

    monkeypatch.setattr(ready, 'collect', collect)
    policy = {'min_unused_mib': 128, 'min_unused_pct': 20, 'growth_margin_mib': 256,
              'diagnostics_interval_seconds': 900}
    result = ready.evaluate(cfg, policy, None)
    assert calls == ['market', 'native_private']
    assert result['selection']['status'] == 'NO_ELIGIBLE_INDEX'
    assert result['restore_capacity_screen']['status'] == (
        'INSUFFICIENT_FOR_FULL_SIZE_PLUS_RESERVE')
    assert result['gates']['BACKUP_RESTORE_PROOF'] == 'NOT_VERIFIED'
    assert not result['authorized']
    second = ready.evaluate(cfg, policy, result)
    assert len(calls) == 2
    assert second['selection']['status'] == 'WAITING_FOR_FRESH_DIAGNOSTICS'
