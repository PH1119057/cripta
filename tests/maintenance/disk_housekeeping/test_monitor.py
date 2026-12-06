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
