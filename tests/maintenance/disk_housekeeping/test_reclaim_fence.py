import os
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from test_reclaim_binding import admission

from operations.maintenance.disk_housekeeping import reclaim_binding as B
from operations.maintenance.disk_housekeeping import reclaim_executor as E
from operations.maintenance.disk_housekeeping import reclaim_fence as F


@pytest.mark.skipif(os.environ.get('CRIPTA_NATIVE_RESTORE_CI') != '1',
                    reason='isolated native systemd CI only')
def test_native_fence_blocks_independent_starts_and_recovers(monkeypatch):
    assert os.environ.get('GITHUB_ACTIONS') == 'true' and os.geteuid() == 0
    # A disposable unit installed in /etc tests runtime drop-in precedence
    # over a persistent fragment, rather than just a transient fixture.
    unit = 'cripta-reclaim-ci-fence.service'
    fragment = Path('/etc/systemd/system')/unit
    assert not fragment.exists()
    fragment.write_text('[Service]\nType=simple\nExecStart=/usr/bin/sleep 600\n')
    existing = fragment.with_name(unit+'.d')
    existing.mkdir()
    prior = existing/'99-cripta-component-release.conf'
    prior.write_text('[Service]\nEnvironment=REVIEWED_BASELINE=1\n')
    # pytest tmp may have a world-writable /tmp ancestor; use protected /run.
    with tempfile.TemporaryDirectory(prefix='cripta-fence-ci-', dir='/run') as directory:
        root = Path(directory)
        monkeypatch.setattr(F, 'ROOT', root)
        monkeypatch.setattr(F, 'ALLOWED', frozenset({unit}))
        monkeypatch.setattr(F, 'REQUIRED', frozenset({unit}))
        a = admission()
        review = {'relation': a.target.relation, 'release': a.release,
                  'stop_order': [unit], 'dependency_review_sha256': 'a'*64}
        a = replace(a, consumer_review_sha256=B.digest(review))
        try:
            F.command('daemon-reload')
            F.command('start', unit)
            assert F.states((unit,))[unit]['ActiveState'] == 'active'
            w = F.Window(a, review)
            w.enter()
            # Real independent systemctl start (same operation as the broker).
            F.command('start', unit)
            assert F.quiet(F.states((unit,))[unit])
            w.check()
            with pytest.raises(E.ReclaimBlocked, match='RECONCILE_REQUIRED'):
                w.enter()
            receipt = w.recover()
            assert receipt['status'] == 'ORIGINAL_UNIT_LIVENESS_RESTORED'
            assert not receipt['runtime_behavior_verified']
            assert F.states((unit,))[unit]['ActiveState'] == 'active'
            assert not w.marker.exists() and not w.dropin(unit).exists()
            assert w.recover() == receipt  # interruption after durable recovery
            assert prior.read_text() == '[Service]\nEnvironment=REVIEWED_BASELINE=1\n'
        finally:
            subprocess.run(['/usr/bin/systemctl', 'stop', unit], check=False, timeout=15)
            path = F.RUN/(unit+'.d')/F.NAME
            path.unlink(missing_ok=True)
            fragment.unlink(missing_ok=True)
            prior.unlink()
            existing.rmdir()
            F.command('daemon-reload')



@pytest.mark.skipif(os.environ.get('CRIPTA_NATIVE_RESTORE_CI') != '1',
                    reason='isolated native systemd CI only')
def test_native_fence_drains_oneshot_and_restores_timer(monkeypatch):
    assert os.environ.get('GITHUB_ACTIONS') == 'true' and os.geteuid() == 0
    service = 'cripta-reclaim-ci-drain.service'
    timer = 'cripta-reclaim-ci-drain.timer'
    fragments = [Path('/etc/systemd/system')/unit for unit in (service, timer)]
    assert not any(p.exists() for p in fragments)
    fragments[0].write_text('[Service]\nType=oneshot\nExecStart=/usr/bin/sleep 2\n')
    fragments[1].write_text('[Timer]\nOnActiveSec=60s\nUnit='+service+'\n')
    with tempfile.TemporaryDirectory(prefix='cripta-drain-ci-', dir='/run') as directory:
        monkeypatch.setattr(F, 'ROOT', Path(directory))
        monkeypatch.setattr(F, 'ALLOWED', frozenset({service, timer}))
        monkeypatch.setattr(F, 'REQUIRED', frozenset({service, timer}))
        a = admission()
        review = {'relation': a.target.relation, 'release': a.release,
                  'stop_order': [service, timer], 'dependency_review_sha256': 'a'*64}
        a = replace(a, consumer_review_sha256=B.digest(review))
        try:
            F.command('daemon-reload')
            F.command('start', timer)
            F.command('start', '--no-block', service)
            assert F.states((service,))[service]['ActiveState'] == 'activating'
            w = F.Window(a, review)
            w.enter()
            assert F.quiet(F.states((service,))[service])
            assert F.quiet(F.states((timer,))[timer])
            proof = w.recover()
            assert proof['after'][timer]['ActiveState'] == 'active'
            assert proof['after'][service]['ActiveState'] == 'inactive'
        finally:
            subprocess.run(['/usr/bin/systemctl', 'stop', timer, service],
                           check=False, timeout=15)
            for unit, fragment in zip((service, timer), fragments, strict=True):
                (F.RUN/(unit+'.d')/F.NAME).unlink(missing_ok=True)
                fragment.unlink(missing_ok=True)
            F.command('daemon-reload')


@pytest.mark.skipif(os.environ.get('CRIPTA_NATIVE_RESTORE_CI') != '1',
                    reason='isolated native systemd CI only')
def test_native_recovery_holds_wanted_timer_until_service_verification(monkeypatch):
    assert os.environ.get('GITHUB_ACTIONS') == 'true' and os.geteuid() == 0
    source = 'cripta-reclaim-ci-source.service'
    timer = 'cripta-reclaim-ci-source-work.timer'
    work = 'cripta-reclaim-ci-source-work.service'
    units = (timer, work, source)
    fragments = {u: Path('/etc/systemd/system')/u for u in units}
    assert not any(p.exists() for p in fragments.values())
    fragments[source].write_text('[Unit]\nWants='+timer+'\n[Service]\nType=simple\n'
                                 'ExecStart=/usr/bin/sleep 600\nExecStartPost=/usr/bin/sleep 1\n')
    fragments[timer].write_text('[Unit]\nPartOf='+source+'\n[Timer]\nOnActiveSec=100ms\nUnit='+work+'\n')
    fragments[work].write_text('[Service]\nType=oneshot\nExecStart=/usr/bin/sleep 2\n')
    with tempfile.TemporaryDirectory(prefix='cripta-timer-ci-', dir='/run') as directory:
        monkeypatch.setattr(F, 'ROOT', Path(directory))
        monkeypatch.setattr(F, 'ALLOWED', frozenset(units))
        monkeypatch.setattr(F, 'REQUIRED', frozenset(units))
        a = admission()
        review = {'relation': a.target.relation, 'release': a.release,
                  'stop_order': list(units), 'dependency_review_sha256': 'a'*64}
        a = replace(a, consumer_review_sha256=B.digest(review))
        try:
            F.command('daemon-reload')
            F.command('start', source)
            w = F.Window(a, review)
            w.enter()
            # Simulate interruption after the timer barrier was removed.
            w.dropin(timer).unlink()
            F.command('daemon-reload')
            proof = w.recover()
            assert proof['status'] == 'ORIGINAL_UNIT_LIVENESS_RESTORED'
            assert proof['after'][source]['ActiveState'] == 'active'
            assert proof['after'][timer]['ActiveState'] == 'active'
            assert not w.marker.exists() and not any(w.dropin(u).exists() for u in units)
            assert w.recover() == proof
        finally:
            subprocess.run(['/usr/bin/systemctl', 'stop', *units], check=False, timeout=15)
            for unit, fragment in fragments.items():
                (F.RUN/(unit+'.d')/F.NAME).unlink(missing_ok=True)
                fragment.unlink(missing_ok=True)
            F.command('daemon-reload')
