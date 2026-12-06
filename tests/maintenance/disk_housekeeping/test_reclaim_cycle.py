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
