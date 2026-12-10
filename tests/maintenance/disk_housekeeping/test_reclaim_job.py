"""Coordinator crash integration: fixtures never authorize production."""
import json
from dataclasses import asdict
from pathlib import Path

import pytest
from test_reclaim_binding import admission, baseline

from operations.maintenance.disk_housekeeping import reclaim_job as J
from operations.maintenance.disk_housekeeping import reclaim_space as S
from operations.maintenance.disk_housekeeping.reclaim_journal import Journal


def test_frozen_observation_survives_recovery_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(J, 'ROOT', tmp_path)
    monkeypatch.setattr(J, 'no_native_workers', lambda: None)
    (tmp_path/'history').mkdir()
    root = tmp_path/'attempts'
    root.mkdir(mode=0o700)
    a = admission()
    request = {'request_id': a.request_id, 'target': asdict(a.target)}
    start = (S.Volume(1, 4*S.GIB), S.Volume(2, 10*S.GIB))
    monkeypatch.setattr(S, 'read_volumes', lambda: start)
    monkeypatch.setattr(J, 'record', lambda p, v: p.write_text(json.dumps(v)))
    monkeypatch.setattr(J, 'protected_json', lambda p: json.loads(p.read_text()))
    calls = []

    class Window:
        marker = tmp_path/'marker'
        record = tmp_path/'window'
        terminal = tmp_path/'terminal'
        original: dict = {}

        def check(self):
            assert self.marker.exists()

        def recover(self):
            assert (tmp_path/'history'/('observation-'+a.request_id+'.json')).exists()
            if not self.terminal.exists():
                self.terminal.touch()
                self.marker.unlink()
                calls.append('crash')
                raise RuntimeError('simulated interruption')
            return {'status': 'ORIGINAL_UNIT_LIVENESS_RESTORED'}

    w = Window()
    w.marker.touch()
    w.record.write_text(json.dumps({'before': {}}))
    observed = {'status': 'REWRITE_IDENTITY_OBSERVED',
                'actual': {**baseline(), 'relfilenode': a.target.relfilenode+1},
                'retry_authorized': False, 'physical_reclaim_verified': False}

    def observe(*args):
        calls.append('observe')
        return observed

    monkeypatch.setattr(J.N, 'run_read_only', observe)
    with Journal(root).locked() as journal:
        journal.begin(a.request_id, a.release, a.sha256, baseline())
        with pytest.raises(RuntimeError, match='simulated interruption'):
            J.finish_window(Path('/fixture'), request, w, journal, start, None)
        assert journal.pending() == (a.request_id,)
        result = J.finish_window(Path('/fixture'), request, w, journal, start, None)
        assert result['status'] == 'REWRITE_IDENTITY_OBSERVED'
        assert not journal.pending()
        assert calls == ['observe', 'crash']



def test_installed_payload_import_closure(tmp_path):
    import shutil
    import subprocess
    import sys

    from operations.maintenance.disk_housekeeping import reclaim_job_binding as binding

    source = Path(binding.__file__).resolve().parents[3]
    payload = tmp_path/'payload'
    for src, dst in binding.SPEC.files:
        target = payload/dst
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source/src, target)
    result = subprocess.run(
        [sys.executable, '-I', '-B', '-c',
         'import sys; sys.path.insert(0,sys.argv[1]); '
         'from operations.maintenance.disk_housekeeping import reclaim_job, reclaim_native; '
         'print(reclaim_job.__file__); print(reclaim_native.__file__)', str(payload)],
        cwd=tmp_path, capture_output=True, text=True, timeout=20, check=True)
    assert all(str(payload) in row for row in result.stdout.splitlines())
    assert len(result.stdout.splitlines()) == 2
