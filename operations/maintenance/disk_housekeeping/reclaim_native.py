"""Fixed native PostgreSQL worker and root-held evidence/journal bridge.

This is the actuation transport for one exact admitted heap rewrite.
It has no CLI for arbitrary SQL, root commands, service shutdown or alternate
DB endpoints. The future installed coordinator must hold both host locks,
supply real independent providers and establish the reviewed external fence.
No provider, authorization or terminal recovery is manufactured here.
"""
from __future__ import annotations

import json
import os
import pwd
import re
import select
import stat
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO
from uuid import uuid4

if __name__ == '__main__' and not __package__:
    _root = Path(__file__).resolve(strict=True).parents[3]
    if (_root.parent != Path('/usr/local/libexec/cripta-maintenance/disk_reclaim/releases')
            or re.fullmatch(r'[0-9a-f]{40}', _root.name) is None
            or any(p.lstat().st_uid != 0 or p.lstat().st_mode & 0o022
                   for p in (_root, *_root.parents))):
        raise SystemExit('HEAP_NATIVE_BOOTSTRAP')
    sys.path.insert(0, str(_root))
    __package__ = 'operations.maintenance.disk_housekeeping'

from . import reclaim_binding as B  # noqa: E402
from . import reclaim_executor as E  # noqa: E402
from . import reclaim_space as S  # noqa: E402

PARENT = 'cripta-disk-reclaim.service'
ROOT = Path('/usr/local/libexec/cripta-maintenance/disk_reclaim')
RELATIVE = Path('operations/maintenance/disk_housekeeping/reclaim_native.py')
PREFIX = 'cripta-disk-reclaim-worker-'
MAX_WIRE = 256*1024
DSN = 'dbname=cripta user=postgres host=/var/run/postgresql port=5432 connect_timeout=5'
ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'}
MAX_SECONDS = 600
ACTIONS = frozenset({'authorization', 'archive', 'budget', 'fence', 'sample',
                     'signed', 'pending', 'begin', 'result'})


def send(stream: BinaryIO, value: dict) -> None:
    raw = (json.dumps(value, sort_keys=True, separators=(',', ':'),
                      allow_nan=False)+'\n').encode()
    E.need(0 < len(raw) <= MAX_WIRE, 'HEAP_NATIVE_WIRE_SIZE')
    stream.write(raw)
    stream.flush()


def receive(stream: BinaryIO, deadline: float) -> dict:
    """Bound every byte of a frame, including a peer that sends partial JSON."""
    raw = bytearray()
    fd = stream.fileno()
    while len(raw) < MAX_WIRE:
        remaining = deadline-time.monotonic()
        E.need(remaining > 0 and bool(select.select([fd], [], [], remaining)[0]),
               'HEAP_NATIVE_WIRE_TIMEOUT')
        block = os.read(fd, 1)
        E.need(bool(block), 'HEAP_NATIVE_WIRE_EOF')
        if block == b'\n':
            value = json.loads(raw)
            E.need(isinstance(value, dict), 'HEAP_NATIVE_WIRE_SCHEMA')
            return value
        raw.extend(block)
    raise E.ReclaimBlocked('HEAP_NATIVE_WIRE_SIZE')


# A denial frame cannot acknowledge a broker request or authorize a write.
# Only explicit bounded reason codes from the native gate are retained.
FAILURE_CODE = re.compile(
    r'(?:HEAP_|SCOPED_HEAP_|RECLAIM_|PHYSICAL_RECLAIM_|PG_|MONITOR_|NO_ELIGIBLE_|'
    r'COMPETING_|POST_HEAP_|AUTOCOMMIT_|BOUNDED_)[A-Z0-9_]{1,72}\Z')


def worker_failure(exc: Exception) -> dict:
    code = str(exc)
    return {'failure': code if FAILURE_CODE.fullmatch(code) else 'HEAP_NATIVE_WORKER_BLOCKED'}


def reject_failure(msg: dict) -> None:
    if 'failure' not in msg:
        return
    code = msg['failure']
    E.need(set(msg) == {'failure'} and isinstance(code, str)
           and FAILURE_CODE.fullmatch(code) is not None, 'HEAP_NATIVE_FAILURE_SCHEMA')
    raise E.ReclaimBlocked(code)


class Peer:
    def __init__(self, reader: BinaryIO, writer: BinaryIO, deadline: float):
        self.reader, self.writer, self.deadline = reader, writer, deadline
        self.seq = 0

    def call(self, action: str, value: dict | None = None) -> Any:
        E.need(action in ACTIONS, 'HEAP_NATIVE_ACTION')
        self.seq += 1
        send(self.writer, {'seq': self.seq, 'action': action, 'value': value})
        limit = 1.0 if action == 'sample' else 45.0
        reply = receive(self.reader, min(self.deadline, time.monotonic()+limit))
        E.need(set(reply) == {'seq', 'ok', 'value'} and reply['seq'] == self.seq
               and reply['ok'] is True, 'HEAP_NATIVE_ROOT_GATE')
        return reply['value']


class RemoteProviders:
    """Only the root process can answer protected evidence requests."""

    def __init__(self, peer: Peer, admission: B.Admission):
        self.peer, self.admission = peer, admission

    def _call(self, action: str, admission: B.Admission) -> Any:
        E.need(admission == self.admission, 'HEAP_NATIVE_ADMISSION')
        return self.peer.call(action)

    def verify_authorization(self, admission):
        self._call('authorization', admission)

    def verify_archive(self, admission):
        return self._call('archive', admission)

    def verify_budget(self, admission, screen):
        return B.PeakReview(**self._call('budget', admission))

    def verify_fence(self, admission):
        self._call('fence', admission)

    def sample_fence(self, admission):
        self._call('sample', admission)

    def signed_read(self, admission):
        return self._call('signed', admission)


class RemoteJournal:
    """Durable intent is written and fsynced by the root journal owner."""

    def __init__(self, peer: Peer):
        self.peer = peer

    def pending(self):
        return tuple(self.peer.call('pending'))

    def begin(self, rid, release, authorization_sha256, baseline):
        self.peer.call('begin', {'request_id': rid, 'release': release,
                                'authorization_sha256': authorization_sha256,
                                'baseline': baseline})


class RootBroker:
    """One finite message protocol; no arbitrary action or path dispatch."""

    def __init__(self, admission: B.Admission, screen: S.Screen, providers, journal):
        self.admission, self.screen = admission, screen
        self.providers, self.journal = providers, journal
        self.seq = 0
        self.attempted = False
        self.proof: dict | None = None
        self.budget: B.PeakReview | None = None
        self.signed: dict | None = None
        self.result: dict | None = None

    def handle(self, msg: dict) -> dict:
        E.need(set(msg) == {'seq', 'action', 'value'} and type(msg['seq']) is int
               and msg['seq'] == self.seq+1 and msg['action'] in ACTIONS
               and self.result is None, 'HEAP_NATIVE_PROTOCOL')
        self.seq += 1
        action, value = msg['action'], msg['value']
        a = self.admission
        p = self.providers
        result: Any = None
        if action == 'authorization' and value is None:
            a.validate(now=datetime.now(UTC))
            p.verify_authorization(a)
        elif action == 'archive' and value is None and not self.attempted:
            result = p.verify_archive(a)
            E.need(B.digest(result) == a.archive_proof_sha256, 'HEAP_NATIVE_ARCHIVE')
            self.proof = result
        elif action == 'budget' and value is None and not self.attempted:
            E.need(self.proof is not None, 'HEAP_NATIVE_ARCHIVE_FIRST')
            self.budget = p.verify_budget(a, self.screen)
            self.budget.check(self.screen, self.proof['scratch_rewrite'], a)
            result = asdict(self.budget)
        elif action == 'fence' and value is None:
            p.verify_fence(a)
        elif action == 'sample' and value is None:
            p.sample_fence(a)
        elif action == 'signed' and value is None:
            result = p.signed_read(a)
            B.validate_account_safety(a, result, datetime.now(UTC))
            self.signed = result
        elif action == 'pending' and value is None:
            result = list(self.journal.pending())
        elif action == 'begin' and not self.attempted:
            E.need(isinstance(value, dict) and set(value) == {
                'request_id', 'release', 'authorization_sha256', 'baseline'}
                and (value['request_id'], value['release'], value['authorization_sha256']) ==
                (a.request_id, a.release, a.sha256), 'HEAP_NATIVE_INTENT_IDENTITY')
            original = value['baseline']
            E.need((original['relation'], original['table_oid'], original['relfilenode'],
                    original['relation_bytes']) == (a.target.relation, a.target.table_oid,
                    a.target.relfilenode, a.target.current_bytes), 'HEAP_NATIVE_INTENT_TARGET')
            E.need(self.proof is not None and self.budget is not None and self.signed is not None,
                   'HEAP_NATIVE_REQUIRED_PROOFS')
            B.validate_account_safety(a, self.signed, datetime.now(UTC))
            a.validate(now=datetime.now(UTC))
            p.verify_authorization(a)
            p.verify_fence(a)
            self.journal.begin(a.request_id, a.release, a.sha256, original)
            self.attempted = True
        elif action == 'result' and self.attempted:
            E.need(isinstance(value, dict) and set(value) == {'ddl', 'gate'}
                   and value['gate']['status'] == 'DDL_PRESERVED_RECOVERY_PENDING'
                   and value['gate']['production_recovery_verified'] is False
                   and value['gate']['authorization_sha256'] == a.sha256
                   and value['gate']['ddl'] == value['ddl']
                   and value['ddl']['relation'] == a.target.relation
                   and value['ddl']['table_oid'] == a.target.table_oid
                   and value['ddl']['old_relfilenode'] == a.target.relfilenode
                   and self.journal.pending() == (a.request_id,), 'HEAP_NATIVE_RESULT')
            self.result = value
        else:
            raise E.ReclaimBlocked('HEAP_NATIVE_ACTION_PHASE')
        return {'seq': self.seq, 'ok': True, 'value': result}


def unit_command(dest: Path, unit: str, *, read_only: bool = False) -> list[str]:
    E.need(dest.parent == ROOT/'releases' and B.HEX40.fullmatch(dest.name) is not None
           and re.fullmatch(PREFIX+r'[0-9a-f]{32}\.service', unit) is not None,
           'HEAP_NATIVE_UNIT_SCOPE')
    return ['/usr/bin/systemd-run', '--unit='+unit, '--quiet', '--collect', '--wait', '--pipe',
            '--property=User=postgres', '--property=Group=postgres', '--property=Type=exec',
            '--property=NoNewPrivileges=true', '--property=PrivateTmp=true',
            '--property=ProtectSystem=strict', '--property=ProtectHome=true',
            '--property=ProtectKernelTunables=true', '--property=ProtectKernelModules=true',
            '--property=ProtectControlGroups=true', '--property=RestrictSUIDSGID=true',
            '--property=RestrictAddressFamilies=AF_UNIX',
            '--property=KillMode=control-group', '--property=TimeoutStopSec=10s',
            '--property=RuntimeMaxSec='+str(MAX_SECONDS)+'s',
            '--property=PartOf='+PARENT, '--property=BindsTo='+PARENT,
            '--', '/usr/bin/python3', '-I', '-B', str(dest/RELATIVE),
            '--read-only' if read_only else '--worker']


def show(unit: str) -> dict[str, str]:
    raw = subprocess.run(['/usr/bin/systemctl', 'show', unit, '-p', 'MainPID',
                          '-p', 'ControlPID', '-p', 'ActiveState', '-p', 'Job',
                          '-p', 'LoadState', '-p', 'Transient', '-p', 'User', '-p', 'Group'],
                         env=ENV, capture_output=True, text=True, timeout=5, check=True).stdout
    return dict(x.split('=', 1) for x in raw.splitlines() if '=' in x)


def run_native(dest: Path, admission: B.Admission, screen: S.Screen, cfg: dict, policy: dict,
               monitor: dict, providers, journal) -> dict:
    """Root coordinator retains host locks/fence and a locked root journal.

    Do not call from the read-only readiness service. Result is deliberately
    pending independent service recovery and filesystem acceptance.
    """
    E.need(os.geteuid() == os.getegid() == 0 and dest.name == admission.release
           and show(PARENT).get('MainPID') == str(os.getpid()), 'HEAP_NATIVE_PARENT')
    providers.verify_authorization(admission)
    providers.verify_fence(admission)
    E.need(not journal.pending(), 'HEAP_NATIVE_PENDING')
    deadline = time.monotonic()+MAX_SECONDS
    unit = PREFIX+uuid4().hex+'.service'
    E.need(show(unit).get('LoadState') == 'not-found', 'HEAP_NATIVE_UNIT_EXISTS')
    broker = RootBroker(admission, screen, providers, journal)
    with subprocess.Popen(unit_command(dest, unit), env=ENV, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0) as proc:
        try:
            E.need(proc.stdin is not None and proc.stdout is not None, 'HEAP_NATIVE_PIPE')
            send(proc.stdin, {'admission': asdict(admission), 'screen': asdict(screen),
                              'config': cfg, 'policy': policy, 'monitor': monitor})
            while broker.result is None:
                msg = receive(proc.stdout, deadline)
                reject_failure(msg)
                send(proc.stdin, broker.handle(msg))
            E.need(proc.wait(timeout=10) == 0, 'HEAP_NATIVE_WORKER_FAILED')
        except Exception as exc:
            if journal.pending():
                raise E.OutcomeUnknown('HEAP_NATIVE_RECONCILIATION_REQUIRED') from exc
            raise
        finally:
            # systemd-run client exit does not prove transient unit exit.
            # Keep the parent fence until the exact child is stopped.
            state = show(unit)
            if state.get('LoadState') != 'not-found':
                E.need(state.get('Transient') == 'yes' and state.get('User') == 'postgres'
                       and state.get('Group') == 'postgres', 'HEAP_NATIVE_UNIT_IDENTITY')
                if state.get('ActiveState') not in ('inactive', 'failed') or state.get('Job'):
                    subprocess.run(['/usr/bin/systemctl', 'stop', unit], env=ENV,
                                   capture_output=True, timeout=20, check=True)
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
            actual = show(unit)
            E.need(actual.get('LoadState') == 'not-found' or (
                actual.get('ActiveState') in ('inactive', 'failed')
                and actual.get('MainPID') == actual.get('ControlPID') == '0'
                and not actual.get('Job')), 'HEAP_NATIVE_WORKER_STOP_UNVERIFIED')
    E.need(broker.result is not None, 'HEAP_NATIVE_RESULT_MISSING')
    return broker.result


def worker_identity() -> Path:
    """The native actor owns only local PostgreSQL connections, no root files."""
    uid = pwd.getpwnam('postgres')
    E.need(os.geteuid() == uid.pw_uid != 0 and os.getegid() == uid.pw_gid
           and sys.flags.isolated and sys.dont_write_bytecode, 'HEAP_NATIVE_POSTGRES_ACTOR')
    path = Path(__file__).resolve(strict=True)
    dest = path.parents[3]
    E.need(path == dest/RELATIVE and dest.parent == ROOT/'releases'
           and B.HEX40.fullmatch(dest.name) is not None, 'HEAP_NATIVE_LOADED_PATH')
    for parent in (dest, *dest.parents):
        st = parent.lstat()
        E.need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
               'HEAP_NATIVE_PAYLOAD')
    st = path.lstat()
    E.need(st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o444,
           'HEAP_NATIVE_LOADED_FILE')
    cgroups = Path('/proc/self/cgroup').read_text().splitlines()
    E.need(any(re.search('/'+PREFIX+r'[0-9a-f]{32}\.service$', s)
               for s in cgroups), 'HEAP_NATIVE_UNIT_ACTOR')
    return dest


def worker() -> int:
    import psycopg

    dest = worker_identity()
    deadline = time.monotonic()+MAX_SECONDS
    reader, writer = sys.stdin.buffer, sys.stdout.buffer
    job = receive(reader, deadline)
    E.need(set(job) == {'admission', 'screen', 'config', 'policy', 'monitor'},
           'HEAP_NATIVE_JOB_SCHEMA')
    a = job['admission']
    a['target'] = E.HeapTarget(**a['target'])
    admission = B.Admission(**a)
    E.need(admission.release == dest.name, 'HEAP_NATIVE_RELEASE')
    screen = S.Screen(**job['screen'])
    peer = Peer(reader, writer, deadline)
    options = '-c statement_timeout=5000 -c lock_timeout=1000'
    with (psycopg.connect(DSN, autocommit=True, options=options) as conn,
          psycopg.connect(DSN, autocommit=True,
                          options=options+' -c default_transaction_read_only=on') as read_conn):
        gate = B.BoundGate(admission, RemoteProviders(peer, admission), conn,
                           RemoteJournal(peer), screen)
        ddl = B.execute_exact_heap(gate, read_conn, job['monitor'], job['config'], job['policy'])
        peer.call('result', {'ddl': ddl, 'gate': gate.post_evidence})
    return 0

def read_only_worker() -> int:
    """Independent fixed diagnostic/reconciliation actor; cannot execute DDL."""
    import psycopg

    dest = worker_identity()
    job = receive(sys.stdin.buffer, time.monotonic()+45)
    E.need(job.get('release') == dest.name, 'HEAP_NATIVE_RELEASE')
    with psycopg.connect(DSN, autocommit=True, options=(
            '-c default_transaction_read_only=on -c statement_timeout=20000 '
            '-c lock_timeout=1000')) as conn:
        if set(job) == {'release', 'action'} and job['action'] == 'inspect':
            value = B.reclaim_diagnostics.collect(conn, 'market')
        elif (set(job) == {'release', 'action', 'relation'} and job['action'] == 'inspect'
              and job['relation'] == S.THIRD_RELATION):
            value = B.reclaim_diagnostics.collect(conn, 'native_source')
        elif set(job) == {'release', 'action', 'target', 'config', 'policy', 'monitor'} and job['action'] == 'selection':
            target = E.HeapTarget(**job['target'])
            value = B.native_heap_selection(conn, target, job['monitor'],
                                            job['config'], job['policy'])
        elif set(job) == {'release', 'action', 'proof'} and job['action'] == 'compare':
            value = B.N.compare_current_heap(
                conn, job['proof'], deadline=time.monotonic()+B.N.heap_compare_seconds(
                    job['proof']['relation']))
        elif set(job) == {'release', 'action', 'target', 'baseline'} and job['action'] == 'observe':
            target = E.HeapTarget(**job['target'])
            value = E.observe_heap_attempt(conn, target, job['baseline'])
        else:
            raise E.ReclaimBlocked('HEAP_NATIVE_READ_ACTION')
    send(sys.stdout.buffer, value)
    return 0


def run_read_only(dest: Path, job: dict) -> dict:
    """Independent postgres worker, not a root database connection."""
    E.need(os.geteuid() == os.getegid() == 0
           and show(PARENT).get('MainPID') == str(os.getpid())
           and job.get('release') == dest.name, 'HEAP_NATIVE_PARENT')
    unit = PREFIX+uuid4().hex+'.service'
    E.need(show(unit).get('LoadState') == 'not-found', 'HEAP_NATIVE_UNIT_EXISTS')
    raw = (json.dumps(job, sort_keys=True, separators=(',', ':'), allow_nan=False)+'\n').encode()
    E.need(0 < len(raw) <= MAX_WIRE, 'HEAP_NATIVE_WIRE_SIZE')
    third = (job['action'] == 'compare' and job['proof']['relation'] == S.THIRD_RELATION
             or job['action'] == 'observe' and job['target']['relation'] == S.THIRD_RELATION)
    try:
        result = subprocess.run(unit_command(dest, unit, read_only=True), env=ENV,
                                input=raw, capture_output=True, timeout=150 if third else 50,
                                check=True)
        E.need(0 < len(result.stdout) <= MAX_WIRE, 'HEAP_NATIVE_READ_SIZE')
        value = json.loads(result.stdout)
        E.need(isinstance(value, dict), 'HEAP_NATIVE_READ_SCHEMA')
        return value
    finally:
        state = show(unit)
        if state.get('LoadState') != 'not-found':
            E.need(state.get('Transient') == 'yes' and state.get('User') == 'postgres'
                   and state.get('Group') == 'postgres', 'HEAP_NATIVE_UNIT_IDENTITY')
            if state.get('ActiveState') not in ('inactive', 'failed') or state.get('Job'):
                subprocess.run(['/usr/bin/systemctl', 'stop', unit], env=ENV,
                               capture_output=True, timeout=20, check=True)
        actual = show(unit)
        E.need(actual.get('LoadState') == 'not-found' or (
            actual.get('ActiveState') in ('inactive', 'failed')
            and actual.get('MainPID') == actual.get('ControlPID') == '0'
            and not actual.get('Job')), 'HEAP_NATIVE_READ_STOP_UNVERIFIED')


if __name__ == '__main__':
    if sys.argv not in ([sys.argv[0], '--worker'], [sys.argv[0], '--read-only']):
        raise SystemExit('HEAP_NATIVE_FIXED_WORKER_ONLY')
    try:
        raise SystemExit(worker() if sys.argv[1] == '--worker' else read_only_worker())
    except Exception as exc:
        # Do not send stderr, traceback, SQL values or arbitrary exception text.
        # A pending root journal still requires reconciliation, never a retry.
        if sys.argv[1] == '--worker':
            try:
                send(sys.stdout.buffer, worker_failure(exc))
            except (OSError, ValueError):
                pass
        raise SystemExit('HEAP_NATIVE_WORKER_BLOCKED') from None
