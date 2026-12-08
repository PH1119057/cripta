from copy import deepcopy

import pytest

from operations.maintenance.storage_retention import canary_admission as A
from operations.maintenance.storage_retention import canary_worker as W
from operations.maintenance.storage_retention.archive_match import compare
from operations.maintenance.storage_retention.attempt_plan import prepare
from operations.maintenance.storage_retention.gate_receipt import digest


def test_approval_pins_full_plan_not_just_count(monkeypatch):
    from dataclasses import asdict

    table = 'runtime.account_state_generations'
    cols = ('generation_id',)
    rows = [b'id1\n', b'id2\n']
    plan = prepare(table, cols, rows, ('id1',))
    match = compare(table, cols, ('id1',), rows[:1],
                    [b'COPY runtime.account_state_generations (generation_id) FROM stdin;\n',
                     *rows, b'\\.\n'])
    monkeypatch.setitem(W.APPROVED, 'generation', ('a'*64, plan.sha256))
    report = dict(family='generation', authorized=False, batch_sha256='a'*64,
                  plan_sha256=plan.sha256, plan=asdict(plan), archive_match=asdict(match),
                  archive_match_sha256=digest(asdict(match)), archive_sha256=A.review.ARCHIVE_SHA,
                  restore_proof_sha256=A.review.PROOF_SHA,
                  db_evidence=dict(temporal_sha256='b'*64, local_financial={},
                                   account_identities={}))
    approval, evidence = A.make_approval(report, 'generation', 'c'*40, 'd'*64, 'e'*64)
    assert approval['plan_sha256'] == plan.sha256
    assert evidence.digests['policy_sha256'] == digest(approval)
    bad = deepcopy(report)
    bad['plan']['delete_ids'] = ('id2',)
    with pytest.raises(RuntimeError, match='ADMISSION_PLAN_DRIFT'):
        A.make_approval(bad, 'generation', 'c'*40, 'd'*64, 'e'*64)


def test_review_does_not_supply_consumer_proof(monkeypatch):
    def missing(_):
        raise FileNotFoundError

    monkeypatch.setattr(A, 'read_protected', missing)
    with pytest.raises(FileNotFoundError):
        A.consumer_contract('generation', 'c'*40)


def test_consumer_proof_wrong_plan_fails_before_read(monkeypatch):
    monkeypatch.setattr(A, 'read_protected', lambda _: {
        'owner_decision': W.OWNER_DECISION, 'family': 'generation', 'installed_sha': 'c'*40,
        'plan_sha256': '0'*64, 'dependency_review_sha256': 'e'*64, 'roots': {}, 'sources': {}})
    with pytest.raises(RuntimeError, match='ADMISSION_CONSUMER_SCOPE'):
        A.consumer_contract('generation', 'c'*40)


def test_configured_consumer_pid_zero_not_a_gate(monkeypatch):
    from types import SimpleNamespace

    responses = iter([
        'cripta-observer.service loaded failed failed\n',
        'WorkingDirectory=/srv/cripta/components/observer/releases/abc\nMainPID=0\n',
    ])
    monkeypatch.setattr(
        A.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout=next(responses)))
    monkeypatch.setattr(A, 'component_directory', lambda _: None)
    assert A.consumer_roots() == {
        'cripta-observer.service': '/srv/cripta/components/observer/releases/abc'}


def test_consumer_inventory_drift_refused(monkeypatch):
    proof = {'owner_decision': W.OWNER_DECISION, 'family': 'generation',
             'installed_sha': 'c'*40, 'plan_sha256': W.APPROVED['generation'][1],
             'dependency_review_sha256': 'e'*64,
             'roots': {'cripta-example.service': '/srv/cripta/components/example/releases/old'},
             'sources': {'/srv/cripta/components/example/releases/old/worker.py': 'a'*64}}
    monkeypatch.setattr(A, 'read_protected', lambda _: proof)
    monkeypatch.setattr(A, 'consumer_roots', lambda: {
        'cripta-example.service': '/srv/cripta/components/example/releases/new'})
    with pytest.raises(RuntimeError, match='ADMISSION_CONSUMER_INVENTORY_DRIFT'):
        A.consumer_contract('generation', 'c'*40)


def test_component_directory_accepts_readonly_cripta_group(monkeypatch):
    import stat
    from pathlib import Path
    from types import SimpleNamespace

    path = Path('/srv/cripta/components/example/releases/abc')
    base = Path('/srv/cripta/components')
    monkeypatch.setattr(A.pwd, 'getpwnam', lambda _: SimpleNamespace(pw_gid=109))
    monkeypatch.setattr(Path, 'resolve', lambda self, **kw: self)

    def metadata(self):
        group = 109 if self.is_relative_to(base) else 0
        return SimpleNamespace(st_uid=0, st_gid=group, st_mode=stat.S_IFDIR | 0o750)

    monkeypatch.setattr(Path, 'lstat', metadata)
    A.component_directory(path)

    def group_write(self):
        data = metadata(self)
        if self == base:
            data.st_mode |= 0o020
        return data

    monkeypatch.setattr(Path, 'lstat', group_write)
    with pytest.raises(RuntimeError, match='ADMISSION_COMPONENT_DIRECTORY'):
        A.component_directory(path)
    with pytest.raises(RuntimeError, match='ADMISSION_COMPONENT_PATH'):
        A.component_directory(Path('/usr/local/libexec/cripta-maintenance'))


def test_consumer_inventory_includes_flat_entrypoint(tmp_path, monkeypatch):
    import hashlib
    from pathlib import Path
    from types import SimpleNamespace

    flat = tmp_path / 'dispatcher.py'
    flat.write_bytes(b'account_state_generations')
    # Exercise discovery independently of the production root/actor.
    original_lstat = Path.lstat

    def metadata(self):
        st = original_lstat(self)
        if self == flat:
            return SimpleNamespace(st_uid=0, st_mode=st.st_mode, st_size=st.st_size)
        return st

    monkeypatch.setattr(Path, 'lstat', metadata)
    monkeypatch.setattr(A, 'component_directory', lambda _: None)
    monkeypatch.setattr(A, 'source_hash', lambda p: hashlib.sha256(p.read_bytes()).hexdigest())
    assert A.consumer_source_inventory({'unit': str(tmp_path)}) == {
        str(flat): hashlib.sha256(flat.read_bytes()).hexdigest()}


def test_complete_consumer_contract_accepts_protected_component_group(monkeypatch):
    import stat
    from pathlib import Path
    from types import SimpleNamespace

    root = '/srv/cripta/components/example/releases/abc'
    source = root + '/worker.py'
    base = Path('/srv/cripta/components')
    roots = {'cripta-example.service': root}
    sources = {source: 'a'*64}
    proof = {'owner_decision': W.OWNER_DECISION, 'family': 'generation',
             'installed_sha': 'c'*40, 'plan_sha256': W.APPROVED['generation'][1],
             'dependency_review_sha256': 'e'*64, 'roots': roots, 'sources': sources}
    monkeypatch.setattr(A, 'read_protected', lambda _: proof)
    monkeypatch.setattr(A, 'consumer_roots', lambda: roots)
    monkeypatch.setattr(A, 'consumer_source_inventory', lambda _: sources)
    monkeypatch.setattr(A, 'source_hash', lambda _: 'a'*64)
    monkeypatch.setattr(A.pwd, 'getpwnam', lambda _: SimpleNamespace(pw_gid=109))
    monkeypatch.setattr(Path, 'resolve', lambda self, **kw: self)

    def metadata(self):
        group = 109 if self.is_relative_to(base) else 0
        return SimpleNamespace(st_uid=0, st_gid=group, st_mode=stat.S_IFDIR | 0o750)

    monkeypatch.setattr(Path, 'lstat', metadata)
    assert A.consumer_contract('generation', 'c'*40) == digest(proof)

    def group_write(self):
        data = metadata(self)
        if self == base:
            data.st_mode |= 0o020
        return data

    monkeypatch.setattr(Path, 'lstat', group_write)
    with pytest.raises(RuntimeError, match='ADMISSION_COMPONENT_DIRECTORY'):
        A.consumer_contract('generation', 'c'*40)
    monkeypatch.setattr(Path, 'lstat', metadata)
    monkeypatch.setattr(A, 'source_hash', lambda _: 'b'*64)
    with pytest.raises(RuntimeError, match='ADMISSION_CONSUMER_SOURCE_DRIFT'):
        A.consumer_contract('generation', 'c'*40)


@pytest.mark.parametrize('reason,expected', [
    ('RECEIPT_SIGNED_INVENTORY', 'RECEIPT_SIGNED_INVENTORY'),
    ('LockNotAvailable', 'PG_LOCK_NOT_AVAILABLE'),
    ('QueryCanceled', 'PG_QUERY_CANCELED'),
    ('STATE_RETENTION_BATCH_CHANGED', 'STATE_RETENTION_BATCH_CHANGED'),
])
def test_structured_worker_error(reason, expected):
    import json

    raw = json.dumps({'status': 'BLOCKED', 'authorized': False, 'reason': reason}).encode()
    assert A.worker_failure_code(raw) == 'ADMISSION_WORKER_RECONCILE_' + expected


@pytest.mark.parametrize('raw', [
    b'', b'\xff', b'x'*4097, b'[]',
    b'{"status":"BLOCKED","authorized":true,"reason":"RECEIPT_SIGNED_STALE"}',
    b'{"status":"BLOCKED","authorized":false,"reason":"db password=secret"}',
    b'{"status":"BLOCKED","authorized":false,"reason":"PG_BAD","detail":"unexpected"}',
    b'{"status":"BLOCKED","authorized":false,"reason":null}',
])
def test_invalid_worker_output(raw):
    assert A.worker_failure_code(raw) == 'ADMISSION_WORKER_NOT_ACCEPTED_RECONCILE'


def test_ready_protocol_has_bounded_line():
    import os

    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, 'rb', buffering=0) as stream:
        try:
            os.write(write_fd, b'{"status":"CANARY_WORKER_PREPARED"}\n')
            assert A.read_ready(stream, timeout=1).endswith(b'\n')
            with pytest.raises(RuntimeError, match='PREPARE_TIMEOUT'):
                A.read_ready(stream, timeout=0.01)
            os.write(write_fd, b'{}\n{}\n')
            with pytest.raises(RuntimeError, match='PREPARE_PROTOCOL'):
                A.read_ready(stream, timeout=1)
        finally:
            os.close(write_fd)


def test_prepare_precedes_receipt_and_result(monkeypatch, tmp_path):
    import io
    import json

    events = []
    ready = dict(status='CANARY_WORKER_PREPARED', family='generation', plan_sha256='a'*64)

    class Worker:
        returncode = None
        stdout = io.BytesIO()

        def communicate(self, *, timeout):
            events.append('result')
            self.returncode = 0
            return b'{"phase":"BATCH_COMMIT_OBSERVED"}', None

        def poll(self):
            return self.returncode

    def start(*args, **kwargs):
        events.append('start')
        assert kwargs['stdin'].read() == b'audit'
        return Worker()

    def read(*args):
        events.append('prepare')
        return json.dumps(ready).encode()

    def publish():
        events.append('signed_and_publish')
        return 'b'*64

    monkeypatch.setattr(A.subprocess, 'Popen', start)
    monkeypatch.setattr(A, 'read_ready', read)
    result, sha = A.prepared_worker(tmp_path, 'generation', b'audit', 'a'*64, publish)
    assert result['phase'] == 'BATCH_COMMIT_OBSERVED'
    assert sha == 'b'*64
    assert events == ['start', 'prepare', 'signed_and_publish', 'result']


def test_retire_lock_attempt_requires_exact_readback_and_empty_journal(tmp_path, monkeypatch):
    import json
    import os
    from types import SimpleNamespace

    job = tmp_path / 'generation'
    job.mkdir()
    journal = job / 'journal'
    journal.mkdir(mode=0o700)
    approval = {'plan_sha256': 'a'*64, 'batch_sha256': 'b'*64}
    context = {'plan_sha256': 'a'*64}
    receipt = {**approval, 'policy_sha256': digest(approval)}
    for name, value in (('approval', approval), ('context', context), ('receipt', receipt)):
        (job/(name+'.json')).write_text(json.dumps(value))
    report = dict(family='generation', table='t', page_sha256='c'*64,
                  batch_sha256='b'*64, plan={'rows': [1, 2]}, plan_sha256='a'*64,
                  db_evidence={'financial': 0}, authorized=False)
    monkeypatch.setattr(A.review, 'protected_directory', lambda _: None)
    monkeypatch.setattr(A.pwd, 'getpwnam',
                        lambda _: SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid()))
    monkeypatch.setattr(A, 'read_protected', lambda p: json.loads(p.read_text()))
    (journal/'pending.json').write_text('pending')
    with pytest.raises(RuntimeError, match='RETRY_JOURNAL'):
        A.retire_lock_attempt(job, approval, context, report, report)
    (journal/'pending.json').unlink()
    with pytest.raises(RuntimeError, match='RETRY_PAGE_DRIFT'):
        A.retire_lock_attempt(job, approval, context, report, dict(report, plan={}))
    assert job.exists()
    sha = A.retire_lock_attempt(job, approval, context, report, report)
    archived = tmp_path / ('generation-reconciled-'+sha)
    assert not job.exists() and archived.is_dir()
    assert json.loads((archived/'receipt.json').read_text()) == receipt
    assert json.loads((archived/'reconciled.json').read_text())['journal_pending'] is False


def test_budget_never_extends_deadline(monkeypatch):
    monkeypatch.setattr(A.time, 'monotonic', lambda: 10.0)
    assert A.remaining(12.0, 60) == 2.0
    assert A.remaining(None, 60) == 60
    with pytest.raises(RuntimeError, match='BUDGET_EXHAUSTED'):
        A.remaining(10.0, 60)
