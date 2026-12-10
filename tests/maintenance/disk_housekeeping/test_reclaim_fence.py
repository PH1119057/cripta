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
        finally:
            subprocess.run(['/usr/bin/systemctl', 'stop', unit], check=False, timeout=15)
            path = F.RUN/(unit+'.d')/F.NAME
            path.unlink(missing_ok=True)
            fragment.unlink(missing_ok=True)
            F.command('daemon-reload')
