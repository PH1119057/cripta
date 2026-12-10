import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from operations.maintenance.disk_housekeeping import audit, monitor


@pytest.fixture
def settings(tmp_path):
    cfg = audit.load_settings()
    path = tmp_path / 'settings.json'
    path.write_text(json.dumps({'schema_version': 1, 'system_ssd': cfg}))
    return path


@pytest.fixture
def state(tmp_path):
    directory = tmp_path / 'state'
    directory.mkdir(mode=0o750)
    return directory


def measured(percent):
    def measure(path):
        capacity = 20_000_000_000
        used = capacity * (percent if path == '/' else 96) // 100
        return {'path': path, 'device': 1 if path == '/' else 2,
                'total_bytes': capacity, 'used_bytes': used,
                'available_bytes': capacity - used, 'level': 'OK' if path == '/' else 'CRITICAL'}
    return measure


def test_persistent_hysteresis_and_bounded_diagnostics(state, settings):
    calls = []
    def collect(config):
        calls.append(config)
        return {'mode': 'READ_ONLY', 'system_ssd_settings': audit.load_settings(config)}
    now = datetime.now(UTC)
    first = monitor.cycle(state, settings, now=now, measure=measured(79), collect=collect)
    assert first['sample']['filesystems'][0]['system_policy']['state'] == 'WATCH'
    assert monitor.cycle(state, settings, now=now + timedelta(seconds=30),
                         measure=measured(80), collect=collect)['status'] == 'NOT_DUE'
    second = monitor.cycle(state, settings, now=now + timedelta(seconds=60),
                           measure=measured(81), collect=collect)
    assert second['sample']['filesystems'][0]['system_policy']['maintenance_requested']
    assert len(calls) == 2
    third = monitor.cycle(state, settings, now=now + timedelta(seconds=120),
                          measure=measured(75), collect=collect)
    assert third['sample']['filesystems'][0]['system_policy']['state'] == 'MAINTENANCE'
    assert third['sample']['filesystems'][1]['level'] == 'CRITICAL'
    fourth = monitor.cycle(state, settings, now=now + timedelta(seconds=180),
                           measure=measured(70), collect=collect)
    assert fourth['sample']['filesystems'][0]['system_policy']['state'] == 'NORMAL'
    assert len(calls) == 2
    assert set(p.name for p in state.iterdir()) == {'latest.json', 'diagnostics.json'}
    assert all(p.stat().st_mode & 0o077 == 0 for p in state.iterdir())


def test_configuration_change_and_failed_diagnostics(state, settings):
    now = datetime.now(UTC)
    def good(config):
        return {'system_ssd_settings': audit.load_settings(config)}
    monitor.cycle(state, settings, now=now, measure=measured(75), collect=good)
    original = (state / 'diagnostics.json').read_bytes()
    data = json.loads(settings.read_text())
    data['system_ssd']['maintenance_trigger_pct'] = 74
    settings.write_text(json.dumps(data))
    def bad(config):
        raise ValueError('unavailable')
    result = monitor.cycle(state, settings, now=now + timedelta(seconds=1),
                           measure=measured(75), collect=bad)
    assert result['sample']['diagnostics_status'] == 'FAILED'
    assert result['sample']['filesystems'][0]['system_policy']['maintenance_requested']
    assert (state / 'diagnostics.json').read_bytes() == original


def test_symlink_state_refused(state, settings, tmp_path):
    outside = tmp_path / 'outside'
    outside.write_text('{}')
    (state / 'latest.json').symlink_to(outside)
    with pytest.raises(OSError):
        monitor.cycle(state, settings, measure=measured(70))
    assert outside.read_text() == '{}'


def test_concurrent_cycle_refused(state, settings):
    import fcntl
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            monitor.cycle(state, settings, measure=measured(70))
    finally:
        os.close(fd)

def test_unit_observes_real_host_tmp_and_uses_nonoverlapping_tick():
    from pathlib import Path
    root = Path(monitor.__file__).parent
    unit = (root / 'cripta-disk-housekeeping.service').read_text()
    timer = (root / 'cripta-disk-housekeeping.timer').read_text()
    assert 'PrivateTmp=false\n' in unit
    assert 'ProtectSystem=strict\n' in unit
    assert 'User=cripta\n' in unit
    assert 'StateDirectory=cripta/disk_housekeeping\n' in unit
    assert 'OnUnitInactiveSec=60s\n' in timer
    assert 'deployment.pending' in unit and 'deployment.pending' in timer


def test_hourly_history_records_minimum_and_gaps_without_interpolation(state, settings):
    def collect(config):
        return {'system_ssd_settings': audit.load_settings(config)}
    now = datetime(2026, 12, 10, 0, 1, tzinfo=UTC)
    first = monitor.cycle(state, settings, now=now, measure=measured(79), collect=collect)
    second = monitor.cycle(state, settings, now=now+timedelta(minutes=1),
                           measure=measured(81), collect=collect)
    history = second['sample']['hourly_history']
    assert len(history['hours']) == 1 and history['hours'][0]['samples'] == 2
    assert history['hours'][0]['min_free_bytes'] == [3_800_000_000, 800_000_000]
    assert history['hours'][0]['first_utc'] == first['sample']['utc']
    later = monitor.cycle(state, settings, now=now+timedelta(hours=3),
                          measure=measured(70), collect=collect)
    history = later['sample']['hourly_history']
    assert len(history['hours']) == 2 and history['missing_hours'] == 2
    assert history['max_gap_seconds'] == 10740
    assert history['observed_span_seconds'] == 10800
    assert history['stability_accepted'] is False
    assert json.loads((state/'latest.json').read_bytes())['hourly_history'] == history


def test_hourly_history_bounded_and_configuration_resets(settings):
    cfg = audit.load_settings(settings)
    now = datetime(2026, 12, 10, tzinfo=UTC)
    prior = None
    for n in range(monitor.HISTORY_HOURS+24):
        sample = monitor.sample(cfg, now+timedelta(hours=n), prior, measured(75))
        sample['diagnostics_status'] = 'SUCCESS'
        sample['hourly_history'] = monitor.hourly_history(sample, prior)
        prior = sample
    assert prior is not None
    history = prior['hourly_history']
    assert len(history['hours']) == monitor.HISTORY_HOURS
    assert history['missing_hours'] == 0
    assert history['observed_span_seconds'] == (monitor.HISTORY_HOURS-1)*3600
    assert history['stability_accepted'] is False
    cfg = {**cfg, 'monitoring_interval_seconds': 120}
    changed = monitor.sample(cfg, now+timedelta(hours=n+1), prior, measured(75))
    changed['diagnostics_status'] = 'FAILED'
    history = monitor.hourly_history(changed, prior)
    assert history['reset_reason'] == 'CONFIGURATION_CHANGED'
    assert len(history['hours']) == 1
    assert history['hours'][0]['diagnostics_failed_samples'] == 1


def test_hourly_history_does_not_invent_previous_observations(settings):
    cfg = audit.load_settings(settings)
    now = datetime(2026, 12, 10, tzinfo=UTC)
    old = monitor.sample(cfg, now, None, measured(75))
    sample = monitor.sample(cfg, now+timedelta(hours=2), old, measured(75))
    sample['diagnostics_status'] = 'SUCCESS'
    history = monitor.hourly_history(sample, old)
    assert history['reset_reason'] == 'HISTORY_NOT_PREVIOUSLY_RECORDED'
    assert len(history['hours']) == 1 and history['observed_span_seconds'] == 0
