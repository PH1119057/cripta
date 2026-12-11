"""Root-owned exact service start exclusion for physical maintenance.

Actor/path contract: root:root, existing protected maintenance fence directory
0700 and /run/systemd/system; only an exclusive owned marker, receipt and one
named temporary drop-in per independently reviewed unit. No unit replacement,
mask of an arbitrary name, chmod/chown, DB write or financial control action.
Caller holds the host/deployment locks and verifies signed FLAT, source review
and scope before entry. This module does not authorize an operation.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import reclaim_binding as B
from . import reclaim_executor as E

ROOT = Path('/usr/local/libexec/cripta-maintenance/disk_reclaim/fence')
RUN = Path('/run/systemd/system')
NAME = 'zz-cripta-physical-reclaim.conf'
SUB = 'ta-853ac5fcd58185697396d33cd57459fa'
# Closed candidate set, not an independently reviewed consumer classification.
# Private Runtime may be paused only after verified pre-pause protection.
ALLOWED = frozenset({
    'cripta-private-runtime.service', f'cripta-private-runtime@{SUB}.service',
    'cripta-dashboard.service', 'cripta-gateway-prearm@evidence.service',
    'cripta-real-service-broker.service',
    'cripta-runtime-recovery-supervisor.service', 'cripta-health-monitor.service',
    'cripta-job-intake.service', 'cripta-job-runner.service',
    'cripta-native-public-trade-source.service', 'cripta-universal-entry-observer.service',
    'cripta-universal-entry-consumer.service',
    f'cripta-universal-entry-consumer@{SUB}.service',
    'cripta-universal-exit-consumer.service', 'cripta-universal-exit-shadow.service',
    'cripta-shadow-command-worker.service', 'cripta-position-supervisor.service',
    f'cripta-account-position@{SUB}.service', 'cripta-lifecycle-supervisor.service',
    f'cripta-lifecycle-account@{SUB}.service', 'cripta-opportunity-tracker.service',
    'cripta-dispatcher-v2.service', 'cripta-dispatcher-v2-context-correlator.service',
    'cripta-m3-trade-analyst.service', 'cripta-safety-observer.service',
    'cripta-market-hot-retention.timer', 'cripta-market-hot-retention.service',
    'cripta-state-retention.timer', 'cripta-state-retention.service',
    'cripta-backup.timer', 'cripta-backup.service',
    'cripta-disk-reclaim-pg-diagnostics.timer', 'cripta-disk-reclaim-pg-diagnostics.service',
    'cripta-disk-reclaim-readiness.timer', 'cripta-disk-reclaim-readiness.service',
    'cripta-mayak-v2-report.timer', 'cripta-mayak-v2-weekly-report.timer',
    'cripta-mayak-v2-report.service', 'cripta-mayak-v2-weekly-report.service',
})
REQUIRED = frozenset({
    'cripta-dashboard.service', 'cripta-gateway-prearm@evidence.service',
    'cripta-real-service-broker.service',
    'cripta-runtime-recovery-supervisor.service',
    'cripta-native-public-trade-source.service', 'cripta-universal-entry-observer.service',
    'cripta-universal-entry-consumer.service',
    f'cripta-universal-entry-consumer@{SUB}.service',
    'cripta-universal-exit-consumer.service', 'cripta-universal-exit-shadow.service',
    'cripta-position-supervisor.service', 'cripta-opportunity-tracker.service',
    'cripta-market-hot-retention.timer', 'cripta-market-hot-retention.service',
    'cripta-state-retention.timer', 'cripta-state-retention.service',
    'cripta-backup.timer', 'cripta-backup.service',
    'cripta-disk-reclaim-pg-diagnostics.timer', 'cripta-disk-reclaim-pg-diagnostics.service',
})
PROPERTIES = ('Id', 'LoadState', 'ActiveState', 'SubState', 'MainPID', 'ControlPID',
              'Job', 'FragmentPath', 'DropInPaths', 'NeedDaemonReload', 'Type')
ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C', 'LC_ALL': 'C'}


def command(*args: str, timeout: float = 8) -> str:
    return subprocess.run(['/usr/bin/systemctl', *args], env=ENV,
                          capture_output=True, text=True, check=True, timeout=timeout).stdout


def states(units: tuple[str, ...], *, timeout: float = 8) -> dict[str, dict]:
    raw = command('show', *units, *('-p'+p for p in PROPERTIES), timeout=timeout)
    result = {}
    for block in raw.strip().split('\n\n'):
        row = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        if row.get('Id', '').endswith('.timer'):
            # Timers have no service PID or Type properties on systemd 255.
            row.setdefault('MainPID', '0')
            row.setdefault('ControlPID', '0')
            row.setdefault('Type', 'timer')
        E.need(set(row) == set(PROPERTIES) and row['Id'] not in result,
               'HEAP_FENCE_STATE_SCHEMA')
        result[row['Id']] = row
    E.need(set(result) == set(units), 'HEAP_FENCE_STATE_SCOPE')
    return result


def protected_dir(path: Path, mode: int | None = None) -> None:
    E.need(path.resolve(strict=True) == path, 'HEAP_FENCE_DIRECTORY_PATH')
    for p in (path, *path.parents):
        s = p.lstat()
        E.need(stat.S_ISDIR(s.st_mode) and s.st_uid == s.st_gid == 0
               and not s.st_mode & 0o022, 'HEAP_FENCE_DIRECTORY_OWNER')
    E.need(mode is None or stat.S_IMODE(path.stat().st_mode) == mode,
           'HEAP_FENCE_DIRECTORY_MODE')


def sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_once(path: Path, raw: bytes, mode: int = 0o600) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    sync(path.parent)
    E.need(read_exact(path, mode) == raw, 'HEAP_FENCE_WRITE_READBACK')


def read_exact(path: Path, mode: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        s = os.fstat(stream.fileno())
        E.need(stat.S_ISREG(s.st_mode) and s.st_uid == s.st_gid == 0
               and s.st_nlink == 1 and stat.S_IMODE(s.st_mode) == mode
               and 0 < s.st_size <= 128*1024, 'HEAP_FENCE_FILE_IDENTITY')
        raw = stream.read(128*1024+1)
        E.need(len(raw) == s.st_size, 'HEAP_FENCE_FILE_SIZE')
        return raw


def quiet(row: dict) -> bool:
    return (row['ActiveState'] in ('inactive', 'failed')
            and row['MainPID'] == row['ControlPID'] == '0' and not row['Job'])


@dataclass(frozen=True)
class WindowKey:
    """Stable authorization for the outage; fresh archive is captured inside it."""
    request_id: str
    release: str
    target: E.HeapTarget
    consumer_review_sha256: str
    sha256: str
    not_after_utc: str

    def validate(self, *, now: datetime) -> None:
        expiry = datetime.fromisoformat(self.not_after_utc)
        E.need(B.HEX32.fullmatch(self.request_id) is not None
               and B.HEX40.fullmatch(self.release) is not None
               and B.HEX64.fullmatch(self.consumer_review_sha256) is not None
               and B.HEX64.fullmatch(self.sha256) is not None
               and B.S.relation_limit(self.target.relation) >= self.target.current_bytes > 0
               and 0 < (expiry-now).total_seconds() <= 600, 'HEAP_WINDOW_KEY')


class Window:
    """One exact window. Caller must reconcile outcome before recovery.

    Persistent original state is recorded before any host mutation. A failure
    is not a signal to run the DDL again. Recovery is a separate operation
    after the exact worker has exited and the journal outcome is reconciled.
    """

    def __init__(self, admission: B.Admission | WindowKey, review: dict):
        self.a = admission
        E.need(os.geteuid() == os.getegid() == 0, 'HEAP_FENCE_ROOT_ACTOR')
        E.need(B.digest(review) == admission.consumer_review_sha256
               and set(review) == {'relation', 'release', 'stop_order', 'dependency_review_sha256'}
               and review['relation'] == admission.target.relation
               and review['release'] == admission.release
               and B.HEX64.fullmatch(review['dependency_review_sha256']) is not None,
               'HEAP_FENCE_REVIEW_IDENTITY')
        order = review['stop_order']
        E.need(isinstance(order, list) and all(isinstance(x, str) for x in order)
               and len(order) == len(set(order)) and REQUIRED <= set(order) <= ALLOWED,
               'HEAP_FENCE_UNIT_SCOPE')
        self.units = tuple(order)
        self.marker = ROOT/'active'
        self.record = ROOT/('window-'+admission.request_id+'.json')
        self.terminal = ROOT/('recovered-'+admission.request_id+'.json')
        self.payload = ('[Unit]\nConditionPathExists=!'+str(self.marker)+'\n').encode()
        self.original: dict[str, dict] = {}
        protected_dir(ROOT, 0o700)
        protected_dir(RUN)

    def dropin(self, unit: str) -> Path:
        E.need(unit in self.units, 'HEAP_FENCE_UNIT_SCOPE')
        return RUN/(unit+'.d')/NAME

    def enter(self, before_service_stop: Callable[[], None] | None = None) -> None:
        E.need(not os.path.lexists(self.marker) and not os.path.lexists(self.record)
               and not os.path.lexists(self.terminal), 'HEAP_FENCE_RECONCILE_REQUIRED')
        self.a.validate(now=datetime.now(UTC))
        before = states(self.units)
        for unit, row in before.items():
            E.need(row['LoadState'] == 'loaded' and row['NeedDaemonReload'] == 'no'
                   and (row['ActiveState'] in ('active', 'inactive', 'failed')
                        and not row['Job'] or row['Type'] == 'oneshot'
                        and row['ActiveState'] == 'activating')
                   and not os.path.lexists(self.dropin(unit)),
                   'HEAP_FENCE_UNIT_NOT_READY')
            if row['Type'] == 'oneshot':
                E.need(quiet(row) or row['ActiveState'] == 'activating',
                       'HEAP_FENCE_ONESHOT_BUSY')
            if self.dropin(unit).parent.exists():
                protected_dir(self.dropin(unit).parent)
        self.original = before
        raw = json.dumps({'authorization_sha256': self.a.sha256, 'before': before},
                         sort_keys=True).encode()
        write_once(self.record, raw)
        write_once(self.marker, self.a.sha256.encode())
        for unit in self.units:
            path = self.dropin(unit)
            path.parent.mkdir(mode=0o755, exist_ok=True)
            protected_dir(path.parent)
            write_once(path, self.payload, 0o644)
        command('daemon-reload', timeout=30)
        # Install all start barriers before stopping any unit. A broker or
        # timer that attempts a new start after this point hits the condition.
        self._loaded(states(self.units))
        # Timers are stopped first regardless of reviewed service order.
        # In-flight transactional oneshots must finish naturally, never be killed.
        deadline = time.monotonic()+120
        notified = False
        for unit in sorted(self.units, key=lambda u: 0 if u.endswith('.timer')
                           else 1 if before[u]['Type'] == 'oneshot' else 2):
            row = states((unit,))[unit]
            if not notified and not unit.endswith('.timer') and row['Type'] != 'oneshot':
                if before_service_stop is not None:
                    before_service_stop()
                notified = True
            if row['Type'] == 'oneshot':
                while not quiet(row):
                    E.need(row['ActiveState'] == 'activating' and time.monotonic() < deadline,
                           'HEAP_FENCE_ONESHOT_DRAIN_TIMEOUT')
                    time.sleep(0.2)
                    row = states((unit,))[unit]
            elif not quiet(row):
                command('stop', unit, timeout=30)
        if not notified and before_service_stop is not None:
            before_service_stop()
        self.check()

    def _loaded(self, current: dict[str, dict]) -> None:
        E.need(read_exact(self.marker, 0o600) == self.a.sha256.encode(),
               'HEAP_FENCE_MARKER_DRIFT')
        for unit, row in current.items():
            path = self.dropin(unit)
            E.need(read_exact(path, 0o644) == self.payload
                   and str(path) in row['DropInPaths'].split()
                   and all(Path(p).name < NAME or p == str(path)
                           for p in row['DropInPaths'].split())
                   and row['NeedDaemonReload'] == 'no'
                   and row['LoadState'] == 'loaded'
                   and row['FragmentPath'] == self.original[unit]['FragmentPath'],
                   'HEAP_FENCE_START_BARRIER_DRIFT')

    def check(self, *, timeout: float = 8) -> None:
        current = states(self.units, timeout=timeout)
        self._loaded(current)
        E.need(all(quiet(row) for row in current.values()), 'HEAP_FENCE_UNIT_RUNNING')

    def sample(self) -> None:
        # Native worker bounds the root response to one second.
        self.check(timeout=0.6)

    def recover(self) -> dict:
        """Only after independent worker/DDL outcome and recovery admission.

        Restore exactly original active units, in reverse reviewed stop order.
        Leave unrelated/preexisting failed or inactive units untouched.
        This proves OS liveness only, not application behavior or DDL success.
        """
        value = json.loads(read_exact(self.record, 0o600))
        E.need(value['authorization_sha256'] == self.a.sha256
               and set(value['before']) == set(self.units)
               and (not os.path.lexists(self.marker) or
                    read_exact(self.marker, 0o600) == self.a.sha256.encode()),
               'HEAP_FENCE_RECOVERY_IDENTITY')
        self.original = value['before']
        if os.path.lexists(self.terminal):
            receipt = json.loads(read_exact(self.terminal, 0o600))
            E.need(receipt['authorization_sha256'] == self.a.sha256
                   and receipt['status'] == 'ORIGINAL_UNIT_LIVENESS_RESTORED'
                   and set(receipt['after']) == set(self.units)
                   and not any(os.path.lexists(self.dropin(u)) for u in self.units),
                   'HEAP_FENCE_TERMINAL_DRIFT')
            if os.path.lexists(self.marker):
                self.marker.unlink()
                sync(ROOT)
            return receipt
        E.need(os.path.lexists(self.marker), 'HEAP_FENCE_MARKER_REQUIRED')
        # Preflight all still-present files before removing any. A partial
        # acquisition/recovery is allowed, but not a foreign replacement.
        for unit in self.units:
            path = self.dropin(unit)
            if os.path.lexists(path):
                E.need(read_exact(path, 0o644) == self.payload, 'HEAP_FENCE_FOREIGN_DROPIN')
        # Keep scheduled work excluded while restoring long-lived services.
        # MarketSource Wants= its retention timer; removing every barrier
        # first races the service verification with a newly triggered job.
        timers = tuple(u for u in self.units if u.endswith('.timer'))
        # Resume safely even if an earlier recovery removed timer barriers.
        for unit in timers:
            path = self.dropin(unit)
            path.parent.mkdir(mode=0o755, exist_ok=True)
            protected_dir(path.parent)
            if not os.path.lexists(path):
                write_once(path, self.payload, 0o644)
        command('daemon-reload', timeout=30)
        after = states(self.units)
        E.need(all(row['NeedDaemonReload'] == 'no'
                   and row['FragmentPath'] == self.original[unit]['FragmentPath']
                   and (unit not in timers or (
                       str(self.dropin(unit)) in row['DropInPaths'].split()
                       and all(Path(p).name < NAME or p == str(self.dropin(unit))
                               for p in row['DropInPaths'].split())))
                   for unit, row in after.items()), 'HEAP_FENCE_RECOVERY_TIMER_BARRIER')
        for unit in timers:
            if not quiet(states((unit,))[unit]):
                command('stop', unit, timeout=30)
        deadline = time.monotonic()+120
        for unit in self.units:
            if self.original[unit]['Type'] != 'oneshot':
                continue
            row = states((unit,))[unit]
            while not quiet(row):
                E.need(row['ActiveState'] == 'activating' and time.monotonic() < deadline,
                       'HEAP_FENCE_ONESHOT_DRAIN_TIMEOUT')
                time.sleep(0.2)
                row = states((unit,))[unit]
        for unit in self.units:
            if unit in timers:
                continue
            path = self.dropin(unit)
            if os.path.lexists(path):
                E.need(read_exact(path, 0o644) == self.payload, 'HEAP_FENCE_FOREIGN_DROPIN')
                path.unlink()
                sync(path.parent)
        command('daemon-reload', timeout=30)
        after = states(self.units)
        E.need(all((str(self.dropin(unit)) in row['DropInPaths'].split()) == (unit in timers)
                   and row['NeedDaemonReload'] == 'no'
                   and row['FragmentPath'] == self.original[unit]['FragmentPath']
                   for unit, row in after.items()), 'HEAP_FENCE_RECOVERY_RELOAD')
        for unit in reversed(self.units):
            if unit not in timers and self.original[unit]['ActiveState'] == 'active':
                if states((unit,))[unit]['ActiveState'] != 'active':
                    command('start', unit, timeout=30)
        # A timer dependency must not launch an oneshot during this check.
        after = states(self.units)
        E.need(all((quiet(row) if unit in timers else
                    row['ActiveState'] == 'active' if self.original[unit]['ActiveState']
                    == 'active' else quiet(row)) and not row['Job']
                   for unit, row in after.items()), 'HEAP_FENCE_RECOVERY_SERVICES')
        for unit in timers:
            path = self.dropin(unit)
            E.need(read_exact(path, 0o644) == self.payload, 'HEAP_FENCE_FOREIGN_DROPIN')
            path.unlink()
            sync(path.parent)
        command('daemon-reload', timeout=30)
        after = states(self.units)
        E.need(all(str(self.dropin(unit)) not in row['DropInPaths'].split()
                   and row['NeedDaemonReload'] == 'no'
                   and row['FragmentPath'] == self.original[unit]['FragmentPath']
                   for unit, row in after.items()), 'HEAP_FENCE_RECOVERY_RELOAD')
        for unit in reversed(self.units):
            if unit.endswith('.timer') and self.original[unit]['ActiveState'] == 'active':
                if states((unit,))[unit]['ActiveState'] != 'active':
                    command('start', unit, timeout=30)
        after = states(self.units)
        E.need(all((row['ActiveState'] == 'active' if self.original[unit]['ActiveState']
                    == 'active' else quiet(row)) and not row['Job']
                   for unit, row in after.items() if row['Type'] != 'oneshot'),
               'HEAP_FENCE_RECOVERY_LIVENESS')
        receipt = {'status': 'ORIGINAL_UNIT_LIVENESS_RESTORED',
                   'authorization_sha256': self.a.sha256, 'after': after,
                   'runtime_behavior_verified': False, 'physical_reclaim_verified': False}
        write_once(self.terminal, json.dumps(receipt, sort_keys=True).encode())
        self.marker.unlink()
        sync(ROOT)
        return receipt
