"""Native backup executor for a reviewed existing cripta-backup.service binding.

No service provisioning, no publication/rotation. Never call from the disk
monitor or retention worker. All SQL restore targets are private scratch.
"""
from __future__ import annotations

import fcntl
import json
import os
import pwd
import re
import selectors
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from ..host import global_interlock
from ..systemd_timer_adapter import Systemctl
from . import system_backup_candidate as B
from . import system_backup_restore as R

SCRATCH = Path('/data/cripta/system_backup_restore_scratch')
LOCK = Path('/usr/local/libexec/cripta-maintenance/deploy.lock')
PARENT = 'cripta-backup.service'
RECLAIM_PARENT = 'cripta-disk-reclaim.service'
PORT = 6543
ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
       'PGOPTIONS': '-c timezone=UTC -c datestyle=ISO,YMD -c extra_float_digits=3 '
                    '-c bytea_output=hex -c client_encoding=UTF8'}


def native_unit(scratch: Path, unit: str, argv: list[str], seconds: int,
                *, wait: bool, parent: str = PARENT) -> list[str]:
    B.need(parent in (PARENT, RECLAIM_PARENT), 'BACKUP_NATIVE_PARENT')
    B.need(scratch.parent == SCRATCH and scratch.resolve(strict=True) == scratch
           and re.fullmatch(r'b-[a-z0-9_]{8}', scratch.name) is not None
           and 1 <= seconds <= B.MAX_REHEARSAL_SECONDS, 'BACKUP_NATIVE_SCOPE')
    actor = pwd.getpwnam('postgres')
    st = scratch.lstat()
    B.need(stat.S_ISDIR(st.st_mode) and (st.st_uid, st.st_gid) == (actor.pw_uid, actor.pw_gid)
           and stat.S_IMODE(st.st_mode) == 0o700, 'BACKUP_NATIVE_SCRATCH_IDENTITY')
    binary = Path(argv[0])
    B.need(binary.parent == B.PG and binary.name in
           ('initdb', 'postgres', 'psql', 'pg_restore')
           and re.fullmatch(r'cripta-backup-restore-[0-9a-f]{32}\.service', unit) is not None,
           'BACKUP_NATIVE_BINARY')
    if binary.name in ('initdb', 'postgres'):
        B.need('-D' in argv and argv[argv.index('-D')+1] == str(scratch/'data')
               and wait == (binary.name == 'initdb'), 'BACKUP_NATIVE_PGDATA')
    else:
        B.need(wait and '--host='+str(scratch/'s') in argv and '--port=6543' in argv
               and '--username=postgres' in argv, 'BACKUP_NATIVE_TARGET')
    args = ['/usr/bin/systemd-run', '--unit='+unit, '--quiet', '--collect']
    if wait:
        args += ['--wait', '--pipe']
    props = ('User=postgres', 'Group=postgres', 'Type=exec', 'NoNewPrivileges=true',
             'PrivateNetwork=true', 'RestrictAddressFamilies=AF_UNIX', 'PrivateTmp=true',
             'ProtectSystem=strict', 'ProtectHome=true', 'ProtectKernelTunables=true',
             'ProtectKernelModules=true', 'ProtectControlGroups=true', 'UMask=0077',
             'InaccessiblePaths=-/run/postgresql -/var/lib/postgresql -/etc/postgresql '
             '-/etc/cripta -/srv/cripta -/data/cripta/backups',
             'ReadWritePaths='+str(scratch), 'WorkingDirectory='+str(scratch),
             'PartOf='+parent, 'BindsTo='+parent, 'KillMode=control-group',
             'TimeoutStopSec=30s', 'RuntimeMaxSec='+str(seconds)+'s')
    if not wait:
        props += ('KillSignal=SIGINT',)
    return [*args, *('--property='+p for p in props),
            *('--setenv='+k+'='+v for k, v in ENV.items()), '--', *argv]


class SpaceGuard:
    """Sample total Data-SSD consumption, including concurrent allocations.

    Margin is reserved for writes between samples and orderly termination.
    The observed minimum is not a guaranteed instantaneous high-water mark.
    """

    def __init__(self, path: Path, peak: int, reserve: int, margin: int):
        self.path = path
        self.initial = B.available(path)
        B.need(0 <= margin < peak and self.initial >= peak+reserve,
               'BACKUP_PEAK_HEADROOM')
        self.floor = self.initial-peak+margin
        self.minimum = self.initial
        self.started = time.monotonic()
        self.last_progress = self.started-20
        self.stage = 'admission'

    def checkpoint(self, stage: str) -> None:
        self.stage = stage
        self.last_progress = time.monotonic()-20
        self.check()

    def check(self) -> None:
        free = B.available(self.path)
        self.minimum = min(self.minimum, free)
        now = time.monotonic()
        if now-self.last_progress >= 20 or free < self.floor:
            print(json.dumps({'event': 'BACKUP_SPACE_SAMPLE', 'stage': self.stage,
                              'elapsed_seconds': round(now-self.started, 1),
                              'available_bytes': free, **self.evidence()}, sort_keys=True),
                  flush=True)
            self.last_progress = now
        B.need(free >= self.floor, 'BACKUP_GUARDED_SPACE_LIMIT')

    def evidence(self) -> dict[str, int]:
        return {'initial_available_bytes': self.initial,
                'minimum_sampled_available_bytes': self.minimum,
                'sampled_consumption_bytes': self.initial-self.minimum,
                'stop_available_bytes': self.floor}


class NativeTarget:
    def __init__(self, scratch: Path, deadline: float, reserve: int,
                 *, anchor: tuple[int, int] | None = None,
                 space_guard: SpaceGuard | None = None, parent: str = PARENT):
        B.need(parent in (PARENT, RECLAIM_PARENT), 'BACKUP_NATIVE_PARENT')
        self.parent = parent
        self.scratch, self.deadline, self.reserve = scratch, deadline, reserve
        self.anchor = anchor
        self.space_guard = space_guard
        self.server: str | None = None

    def check(self) -> int:
        if self.space_guard is not None:
            self.space_guard.check()
        if self.anchor is not None:
            parent_fd, child_fd = self.anchor
            B.need(B.directory_matches(self.scratch.parent, parent_fd)
                   and B.directory_matches(self.scratch, child_fd), 'BACKUP_SCRATCH_DRIFT')
        remaining = int(self.deadline-time.monotonic())
        B.need(remaining > 0, 'BACKUP_RESTORE_DEADLINE')
        B.need(B.available(self.scratch) >= self.reserve, 'BACKUP_RESTORE_FREE_RESERVE')
        return remaining

    def args(self, tool: str, *args: str) -> list[str]:
        return [str(B.PG/tool), '--host='+str(self.scratch/'s'), '--port=6543',
                '--username=postgres', '--no-password', *args]

    @contextmanager
    def process(self, argv: list[str], *, native: bool, stdin=None):
        seconds = self.check()
        unit = 'cripta-backup-restore-'+uuid4().hex+'.service'
        cmd = native_unit(self.scratch, unit, argv, seconds, wait=True, parent=self.parent) if native else [
            '/usr/bin/timeout', '--kill-after=10s', str(seconds), *argv]
        with subprocess.Popen(cmd, env=ENV, stdin=stdin or subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                yield proc
                code = proc.wait(timeout=15)
                if code != 0:
                    self.check()
                    raise RuntimeError('BACKUP_RESTORE_CHILD_FAILED')
            finally:
                if proc.poll() is None:
                    if native:
                        subprocess.run(['/usr/bin/systemctl', 'stop', unit], check=True,
                                       timeout=45, capture_output=True)
                    proc.terminate()
                    proc.wait(timeout=15)

    def run(self, argv: list[str], *, native=True, stdin=None,
            sample: Callable[[], None] | None = None) -> bytes:
        with self.process(argv, native=native, stdin=stdin) as proc:
            while True:
                self.check()
                if sample is not None:
                    sample()
                try:
                    out, _ = proc.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    continue
            B.need(len(out) <= 16*1024**2, 'BACKUP_RESTORE_OUTPUT_SIZE')
            return out

    def stream(self, argv: list[str], *, native: bool, stdin=None):
        with self.process(argv, native=native, stdin=stdin) as proc:
            assert proc.stdout is not None
            pending = bytearray()
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    self.check()
                    if not selector.select(timeout=0.25):
                        continue
                    block = os.read(proc.stdout.fileno(), 65536)
                    if not block:
                        B.need(not pending, 'BACKUP_RESTORE_ROW_INCOMPLETE')
                        break
                    pending.extend(block)
                    while (end := pending.find(b'\n')) >= 0:
                        B.need(end+1 <= R.MAX_ROW, 'BACKUP_RESTORE_ROW_SIZE')
                        yield bytes(pending[:end+1])
                        del pending[:end+1]
                    B.need(len(pending) <= R.MAX_ROW, 'BACKUP_RESTORE_ROW_SIZE')

    def start(self):
        B.need(self.server is None, 'BACKUP_RESTORE_ALREADY_STARTED')
        unit = 'cripta-backup-restore-'+uuid4().hex+'.service'
        argv = [str(B.PG/'postgres'), '-D', str(self.scratch/'data'), '-p', str(PORT),
                '-k', str(self.scratch/'s'), '-c', 'listen_addresses=',
                '-c', 'unix_socket_permissions=0700', '-c', 'shared_buffers=64MB']
        self.server = unit
        subprocess.run(native_unit(self.scratch, unit, argv, self.check(), wait=False, parent=self.parent),
                       check=True, timeout=15, capture_output=True)
        until = min(self.deadline, time.monotonic()+30)
        while time.monotonic() < until:
            try:
                self.identity()
                return
            except RuntimeError as exc:
                if str(exc) != 'BACKUP_RESTORE_CHILD_FAILED':
                    raise
                time.sleep(0.25)
        raise RuntimeError('BACKUP_RESTORE_READY_TIMEOUT')

    def stop(self):
        if self.server is not None:
            stopped = subprocess.run(['/usr/bin/systemctl', 'stop', self.server],
                                     check=False, timeout=45, capture_output=True)
            if stopped.returncode != 0:
                # --collect may unload a failed-to-start transient service.
                # Accept absence only after the manager proves it and no PID file remains.
                state = subprocess.run(
                    ['/usr/bin/systemctl', 'show', self.server, '-p', 'LoadState',
                     '-p', 'ActiveState', '-p', 'MainPID'],
                    check=False, timeout=15, capture_output=True,
                )
                fields = dict(line.split('=', 1) for line in
                              state.stdout.decode().splitlines() if '=' in line)
                B.need(stopped.returncode == 5 and fields == {
                    'LoadState': 'not-found', 'ActiveState': 'inactive', 'MainPID': '0',
                }, 'BACKUP_RESTORE_STOP_UNKNOWN')
        B.need(not (self.scratch/'data/postmaster.pid').exists(), 'BACKUP_RESTORE_STOP_UNKNOWN')
        self.server = None

    def init(self):
        self.run([str(B.PG/'initdb'), '-D', str(self.scratch/'data'), '--username=postgres',
                  '--auth-local=peer', '--auth-host=reject', '--encoding=UTF8',
                  '--locale=C.UTF-8'])
        data = self.scratch/'data'
        version = data/'PG_VERSION'
        B.need(data.is_dir() and not data.is_symlink() and version.is_file()
               and not version.is_symlink() and version.read_bytes() == b'16\n'
               and not (data/'postmaster.pid').exists(), 'BACKUP_RESTORE_INITDB_UNVERIFIED')
        self.start()

    def psql(self, db: str, sql: str) -> list[str]:
        return self.args('psql', '--dbname='+db, '-X', '-qAt', '--set=ON_ERROR_STOP=1',
                         '--command='+sql)

    def identity(self) -> tuple[int, str, bool]:
        data = json.loads(self.run(self.psql('postgres',
            "SELECT json_build_array(oid::bigint,rolname,rolsuper,current_setting('data_directory'),"
            "current_setting('port')::int,current_setting('server_version_num')::int,"
            "inet_server_addr() IS NULL) FROM pg_roles WHERE oid=10")))
        B.need(data[3] == str(self.scratch/'data') and data[4] == PORT
               and 160000 <= data[5] < 170000 and data[6] is True,
               'BACKUP_RESTORE_TARGET_IDENTITY')
        return data[0], data[1], data[2]

    def fresh_role_count(self) -> int:
        sql = 'SELECT count(*) FROM pg_roles WHERE oid>=16384'
        return int(self.run(self.psql('postgres', sql)))

    def globals(self, payload: bytes) -> None:
        with tempfile.TemporaryFile(dir=self.scratch) as stream:
            stream.write(payload)
            stream.seek(0)
            self.run(self.args('psql', '--dbname=postgres', '-X', '-q',
                               '--set=ON_ERROR_STOP=1', '--single-transaction'), stdin=stream)

    def restore(self, dump: Path) -> None:
        if self.space_guard is not None:
            self.space_guard.checkpoint('pg_restore')
        with B.open_regular(dump) as stream:
            self.run(self.args('pg_restore', '--dbname=postgres', '--create',
                               '--exit-on-error'), stdin=stream)
        if self.space_guard is not None:
            self.space_guard.checkpoint('catalog_validation')

    def query(self, sql: str) -> bytes:
        return self.run(self.psql('cripta', sql))

    def dump_list(self, dump: Path) -> bytes:
        with B.open_regular(dump) as stream:
            return self.run([str(B.PG/'pg_restore'), '--list'], native=False, stdin=stream)

    def dump_rows(self, dump: Path, table: tuple[str, str]):
        if self.space_guard is not None and self.space_guard.stage != 'table_validation':
            self.space_guard.checkpoint('table_validation')
        schema, name = R.names(*table)
        with B.open_regular(dump) as stream:
            yield from self.stream([str(B.PG/'pg_restore'), '--data-only', '--schema='+schema,
                                    '--table='+name, '--file=-'], native=False, stdin=stream)

    def rows(self, sql: str):
        return self.stream(self.psql('cripta', sql), native=True)

    def restart(self) -> None:
        if self.space_guard is not None:
            self.space_guard.checkpoint('restart_validation')
        self.stop()
        self.start()


@contextmanager
def production_actor(argv: list[str], *, parent: str, deadline: float):
    """Fixed read-only source commands; root never connects to PostgreSQL.

    Preserve the existing backup actor path. The new hardened reclaim parent
    uses a distinct native postgres child rather than depending on PAM/setuid.
    """
    B.need(parent in (PARENT, RECLAIM_PARENT), 'BACKUP_NATIVE_PARENT')
    binary = Path(argv[0])
    scratch_probe = argv == ['/usr/bin/test', '-x', str(SCRATCH)]
    B.need(scratch_probe or (
        binary.parent == B.PG and binary.name in ('psql', 'pg_dump', 'pg_dumpall')
        and all(x in argv for x in ('--host=/var/run/postgresql', '--port=5432',
                                   '--username=postgres', '--no-password'))),
        'BACKUP_SOURCE_COMMAND')
    if parent == PARENT:
        yield ['/usr/sbin/runuser', '-u', 'postgres', '--', *argv]
        return
    unit = 'cripta-disk-reclaim-capture-'+uuid4().hex+'.service'
    seconds = max(1, min(HEAP_SECONDS, int(deadline-time.monotonic())))
    manager = Systemctl()

    def state():
        return manager.show(unit, ('LoadState', 'ActiveState', 'MainPID', 'ControlPID',
                                   'Job', 'Transient', 'User', 'Group'))

    B.need(state()['LoadState'] == 'not-found', 'BACKUP_SOURCE_UNIT_EXISTS')
    props = ('User=postgres', 'Group=postgres', 'Type=exec', 'NoNewPrivileges=true',
             'PrivateTmp=true', 'ProtectSystem=strict', 'ProtectHome=true',
             'ProtectKernelTunables=true', 'ProtectKernelModules=true',
             'ProtectControlGroups=true', 'RestrictAddressFamilies=AF_UNIX',
             'KillMode=control-group', 'TimeoutStopSec=15s',
             'RuntimeMaxSec='+str(seconds)+'s', 'BindsTo='+parent, 'PartOf='+parent)
    env = {**ENV, 'PGOPTIONS': ENV['PGOPTIONS']+' -c default_transaction_read_only=on '
           '-c statement_timeout=0 -c lock_timeout=1000'}
    try:
        yield ['/usr/bin/systemd-run', '--unit='+unit, '--quiet', '--collect', '--wait',
               '--pipe', *('--property='+p for p in props),
               *('--setenv='+k+'='+v for k, v in env.items()), '--', *argv]
    finally:
        actual = state()
        if actual['LoadState'] != 'not-found':
            B.need(actual['Transient'] == 'yes' and actual['User'] == actual['Group'] == 'postgres',
                   'BACKUP_SOURCE_UNIT_IDENTITY')
            if actual['ActiveState'] not in ('inactive', 'failed') or actual['Job']:
                manager.run('stop', unit)
        actual = state()
        B.need(actual['LoadState'] == 'not-found' or (
            actual['ActiveState'] in ('inactive', 'failed')
            and actual['MainPID'] == actual['ControlPID'] == '0' and not actual['Job']),
            'BACKUP_SOURCE_STOP_UNKNOWN')


def source_query(sql: str, *, parent: str = PARENT) -> bytes:
    argv = [str(B.PG/'psql'), '--host=/var/run/postgresql', '--port=5432',
            '--username=postgres', '--no-password', '--dbname=cripta', '-X', '-qAt',
            '--set=ON_ERROR_STOP=1', '--command='+sql]
    with production_actor(argv, parent=parent, deadline=time.monotonic()+30) as cmd:
        return subprocess.run(
            cmd, check=True, capture_output=True, timeout=30,
            env={**ENV, 'PGOPTIONS': ENV['PGOPTIONS']+' -c default_transaction_read_only=on '
                 '-c statement_timeout=20000 -c lock_timeout=1000'}).stdout


def source_identity(*, parent: str = PARENT) -> tuple[tuple[int, str, bool], str, str]:
    def read(sql: str) -> bytes:
        return source_query(sql, parent=parent)

    data = json.loads(read(
        "SELECT json_build_array(current_user,current_database(),"
        "current_setting('transaction_read_only'),pg_is_in_recovery(),"
        "current_setting('server_version_num')::int,"
        "(SELECT jsonb_agg(spcname ORDER BY spcname) FROM pg_tablespace),"
        "(SELECT json_build_array(oid::bigint,rolname,rolsuper) FROM pg_roles WHERE oid=10))"))
    B.need(data[:4] == ['postgres', 'cripta', 'on', False]
           and 160000 <= data[4] < 170000 and data[5] == ['pg_default', 'pg_global']
           and data[6] == [10, 'postgres', True], 'BACKUP_SOURCE_IDENTITY')
    return ((10, 'postgres', True), R.json_sha(read(R.CATALOG_SQL)),
            R.json_sha(read(R.ROLE_SQL)))

@contextmanager
def backup_interlock():
    with global_interlock(Systemctl()):
        fd = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW)
        try:
            st = os.fstat(fd)
            B.need(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0
                   and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o600,
                   'BACKUP_LOCK_IDENTITY')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)


def preflight_inventory(config_root: Path, required: list[str]) -> int:
    """Validate exact readable regular files before the first backup write.

    No configuration bytes or path names are emitted. Capture independently
    revalidates identity and contents; this is admission, not a restore proof.
    """
    names = B.checked_inventory(required)
    total = 0
    for name in names:
        path = config_root / name
        B.need(path.resolve(strict=True) == path, 'BACKUP_CONFIG_SYMLINK_REVIEW')
        with B.open_regular(path) as stream:
            total += os.fstat(stream.fileno()).st_size
            B.need(total <= B.MAX_CONFIG_BYTES, 'BACKUP_CONFIG_BUDGET')
    return total


def _scratch_actor_traverse(*, parent: str = PARENT) -> None:
    # Reclaim runs with a hardened root parent lacking effective CAP_SETUID.
    # Reuse the exact native postgres child rail; never relax that sandbox.
    with production_actor(['/usr/bin/test', '-x', str(SCRATCH)], parent=parent,
                          deadline=time.monotonic()+15) as cmd:
        actor = subprocess.run(cmd, check=False, capture_output=True, timeout=15, env=ENV)
    B.need(actor.returncode == 0, 'BACKUP_SCRATCH_ACTOR_TRAVERSE')


def _filesystem_preflight(peak_bytes: int, reserve: int, *, parent: str = PARENT) -> None:
    root = B.ROOT.lstat()
    scratch = SCRATCH.lstat()
    B.need(B.ROOT.resolve(strict=True) == B.ROOT and stat.S_ISDIR(root.st_mode)
           and root.st_uid == root.st_gid == 0 and stat.S_IMODE(root.st_mode) == 0o700,
           'BACKUP_ROOT_IDENTITY')
    B.need(SCRATCH.resolve(strict=True) == SCRATCH and stat.S_ISDIR(scratch.st_mode)
           and scratch.st_uid == scratch.st_gid == 0 and stat.S_IMODE(scratch.st_mode) == 0o711
           and scratch.st_dev == root.st_dev != Path('/').stat().st_dev
           and not any(SCRATCH.iterdir()), 'BACKUP_SCRATCH_SCOPE')
    # Read-only test as the real scratch database actor, not root's access.
    _scratch_actor_traverse(parent=parent)
    B.need(B.available(B.ROOT) >= peak_bytes+reserve, 'BACKUP_PEAK_HEADROOM')


@contextmanager
def isolated_target(*, deadline: float, reserve: int,
                    space_guard: SpaceGuard | None = None, parent: str = PARENT):
    """Existing native scratch isolation and cleanup, shared by both proofs."""
    scratch = SCRATCH/('b-'+uuid4().hex[:8])
    actor = pwd.getpwnam('postgres')
    with B.pinned_directory(SCRATCH) as parent_fd:
        st = os.fstat(parent_fd)
        B.need(st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o711,
               'BACKUP_SCRATCH_SCOPE')
        os.mkdir(scratch.name, mode=0o700, dir_fd=parent_fd)
        child_fd = os.open(scratch.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                           dir_fd=parent_fd)
        try:
            os.fchown(child_fd, actor.pw_uid, actor.pw_gid)
            os.fchmod(child_fd, 0o700)
            os.mkdir('s', mode=0o700, dir_fd=child_fd)
            socket_fd = os.open('s', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=child_fd)
            try:
                os.fchown(socket_fd, actor.pw_uid, actor.pw_gid)
                os.fchmod(socket_fd, 0o700)
            finally:
                os.close(socket_fd)
            target = NativeTarget(scratch, deadline, reserve, anchor=(parent_fd, child_fd),
                                  space_guard=space_guard, parent=parent)
            try:
                if space_guard is not None:
                    space_guard.checkpoint('scratch_restore')
                target.init()
                yield target
                if space_guard is not None:
                    space_guard.check()
            finally:
                target.stop()
                B.need(B.directory_matches(SCRATCH, parent_fd)
                       and B.directory_matches(scratch, child_fd)
                       and not (B.fd_path(child_fd)/'data/postmaster.pid').exists()
                       and shutil.rmtree.avoids_symlink_attacks, 'BACKUP_RESTORE_STOP_UNKNOWN')
                shutil.rmtree(scratch.name, dir_fd=parent_fd)
                os.fsync(parent_fd)
        finally:
            os.close(child_fd)


def _execute_rehearsal(required: list[str], *, deadline: float, reserve: int,
                       config_root: Path, capture: Callable[[Path], None],
                       space_guard: SpaceGuard | None = None,
                       reuse_candidate: Path | None = None,
                       stamp: str | None = None) -> Path:
    """Private coordinator; production caller must establish the host gates first."""
    preflight_inventory(config_root, required)
    bootstrap, catalog, roles = source_identity()
    if reuse_candidate is None:
        if space_guard is not None:
            space_guard.checkpoint('candidate_capture')
        candidate = B.prepare_candidate(
            B.ROOT, config_root, required, capture,
            stamp=stamp or datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ'),
        )
    else:
        candidate = reuse_candidate
        B.need(candidate.parent == B.ROOT and candidate.resolve(strict=True) == candidate
               and candidate.name.startswith('.candidate-')
               and B.STAMP.fullmatch(candidate.name.removeprefix('.candidate-')) is not None,
               'BACKUP_REUSE_CANDIDATE_SCOPE')
        if space_guard is not None:
            space_guard.checkpoint('candidate_reuse')
        # restore_verified rehashes the complete pinned candidate and inventory.
        # The source catalog/roles still have to match the restored candidate.
        # No new capture or claim of a current source-data snapshot.
    if space_guard is not None:
        space_guard.checkpoint('candidate_verified')
    B.need(source_identity() == (bootstrap, catalog, roles), 'BACKUP_SOURCE_CATALOG_DRIFT')
    with isolated_target(deadline=deadline, reserve=reserve, space_guard=space_guard) as target:
        proof = R.restore_verified(candidate, required, target, bootstrap=bootstrap,
                                   source_catalog_sha256=catalog, source_roles_sha256=roles)
    # Publish terminal rehearsal evidence only after independently stopped and
    # removed scratch. This is NOT publication of the backup generation.
    if reuse_candidate is not None:
        B.need(source_identity() == (bootstrap, catalog, roles),
               'BACKUP_SOURCE_CATALOG_DRIFT')
    proof['generation'] = candidate.name
    proof['candidate_origin'] = 'REUSED_VERIFIED_BYTES' if reuse_candidate else 'FRESH_CAPTURE'
    proof['verified_at'] = datetime.now(UTC).isoformat()
    proof['scratch_cleanup'] = 'PASS'
    if space_guard is not None:
        proof['data_ssd_samples'] = space_guard.evidence()
    receipt = B.ROOT/('restore-'+candidate.name.removeprefix('.candidate-')+'.json')
    with B.pinned_directory(B.ROOT) as fd:
        st = os.fstat(fd)
        B.need(st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o700,
               'BACKUP_ROOT_IDENTITY')
        with (B.fd_path(fd)/receipt.name).open('xb') as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(json.dumps(proof, sort_keys=True, separators=(',', ':')).encode()+b'\n')
            out.flush()
            os.fsync(out.fileno())
        os.fsync(fd)
        B.need(B.directory_matches(B.ROOT, fd), 'BACKUP_DIRECTORY_DRIFT')
    return receipt


def require_job_scope(*, peak_bytes: int, reserve: int, max_seconds: int,
                      parent: str = PARENT) -> None:
    B.need(parent in (PARENT, RECLAIM_PARENT), 'BACKUP_NATIVE_PARENT')
    cgroup = Path('/proc/self/cgroup').read_text().splitlines()
    B.need(os.geteuid() == os.getegid() == 0
           and any(line.endswith(':/system.slice/'+parent) for line in cgroup)
           and type(max_seconds) is int and 60 <= max_seconds <= B.MAX_REHEARSAL_SECONDS
           and type(peak_bytes) is int and peak_bytes > 0
           and type(reserve) is int and reserve >= B.MIN_RESERVE, 'BACKUP_JOB_SCOPE')


def _run_locked(required: list[str], *, peak_bytes: int, reserve: int,
                max_seconds: int, guard_margin_bytes: int = 0,
                reuse_candidate: Path | None = None) -> Path:
    """Private entry under the two existing interlocks and exact parent cgroup."""
    require_job_scope(peak_bytes=peak_bytes, reserve=reserve, max_seconds=max_seconds)
    _filesystem_preflight(peak_bytes, reserve)
    guard = SpaceGuard(B.ROOT, peak_bytes, reserve, guard_margin_bytes)
    deadline = time.monotonic()+max_seconds
    return _execute_rehearsal(
        required, deadline=deadline, reserve=reserve, config_root=Path('/'),
        capture=lambda path: B.production_capture(path, deadline=deadline, reserve=reserve,
                                                  space_check=guard.check),
        space_guard=guard, reuse_candidate=reuse_candidate,
    )


def run_backup(required: list[str], *, peak_bytes: int, reserve: int,
               max_seconds: int = 3600) -> Path:
    """Sealed existing-service binding must supply reviewed inventory/peak bound."""
    require_job_scope(peak_bytes=peak_bytes, reserve=reserve, max_seconds=max_seconds)
    with backup_interlock():
        return _run_locked(required, peak_bytes=peak_bytes, reserve=reserve,
                           max_seconds=max_seconds)



# Exact physical-reclaim profiles. Whole direct FK children and the
# transitive outbound FK parent closure, observed and reviewed on #642.
HEAP_RELATION = 'analytics.market_publications'
HEAP_SCOPE = tuple(sorted(tuple(x.split('.')) for x in (
    HEAP_RELATION, 'analytics.native_public_trade_source_sessions',
    'identity.market_sources', 'identity.venues', 'mayak_v2.r11_consumer_commit',
    'strategy_entry.p90_r06_checkpoint_release_bridges',
    'strategy_entry.p90_r06_financial_promotion_checkpoints',
    'strategy_entry.p90_r06_fresh_epoch_transitions',
    'strategy_entry.p90_r06_publication_observations',
    'strategy_entry.p90_scoped_native_consumer_checkpoints',
)))
SECOND_HEAP_RELATION = 'analytics.public_market_source_seconds'
SECOND_HEAP_SCOPE = tuple(sorted(tuple(x.split('.')) for x in (
    SECOND_HEAP_RELATION, 'analytics.native_public_trade_source_sessions',
    'identity.instruments', 'identity.market_sources', 'identity.venues',
)))
THIRD_HEAP_RELATION = 'analytics.native_public_trade_source_events'
THIRD_HEAP_SCOPE = tuple(sorted(tuple(x.split('.')) for x in (
    THIRD_HEAP_RELATION, 'analytics.native_public_trade_events',
    'analytics.native_public_trade_source_sessions',
)))
HEAP_PEAK = 2*1024**3
HEAP_SECONDS = 1800
THIRD_SCOPE_MAX_BYTES = 3584*1024**2
THIRD_HEAP_PEAK = 6*1024**3
THIRD_HEAP_SECONDS = 900
THIRD_FINGERPRINT_BYTES = 2*1024**3


HEAP_SCOPE_SQL = """WITH RECURSIVE seed(oid) AS (
        SELECT 'analytics.market_publications'::regclass::oid
        UNION SELECT conrelid FROM pg_constraint
        WHERE contype='f' AND confrelid='analytics.market_publications'::regclass
    ), closure(oid) AS (
        SELECT oid FROM seed UNION
        SELECT f.confrelid FROM closure c JOIN pg_constraint f
        ON f.conrelid=c.oid AND f.contype='f'
    ) SELECT jsonb_build_object('tables', jsonb_agg(jsonb_build_array(n.nspname,t.relname)
        ORDER BY n.nspname,t.relname),
        'physical_bytes', sum(pg_total_relation_size(t.oid)),
        'ordinary', bool_and(t.relkind='r' AND t.relpersistence='p'
        AND t.reltablespace=0 AND NOT EXISTS(
            SELECT 1 FROM pg_inherits h WHERE h.inhrelid=t.oid OR h.inhparent=t.oid)))
        FROM closure c JOIN pg_class t ON t.oid=c.oid
        JOIN pg_namespace n ON n.oid=t.relnamespace"""


def heap_scope(relation: str) -> tuple[tuple[str, str], ...]:
    if relation == HEAP_RELATION:
        return HEAP_SCOPE
    if relation == SECOND_HEAP_RELATION:
        return SECOND_HEAP_SCOPE
    B.need(relation == THIRD_HEAP_RELATION, 'SCOPED_HEAP_RELATION')
    return THIRD_HEAP_SCOPE


def heap_scope_limit(relation: str) -> int:
    heap_scope(relation)
    if relation == HEAP_RELATION:
        return 1024**3
    # Only the reclaim component contains this module. The existing backup
    # component retains its first-profile-only sealed import closure.
    from . import reclaim_space as S

    if relation == S.SECOND_RELATION:
        return S.SECOND_MAX_BYTES
    B.need(relation == S.THIRD_RELATION, 'SCOPED_HEAP_RELATION')
    return THIRD_SCOPE_MAX_BYTES


def heap_scope_sql(relation: str) -> str:
    heap_scope(relation)
    if relation == HEAP_RELATION:
        return HEAP_SCOPE_SQL
    # Only the exact sealed profile names above may enter this fixed SQL.
    return HEAP_SCOPE_SQL.replace('analytics.market_publications', relation)


def heap_peak(relation: str) -> int:
    heap_scope(relation)
    return THIRD_HEAP_PEAK if relation == THIRD_HEAP_RELATION else HEAP_PEAK


def heap_seconds(relation: str) -> int:
    heap_scope(relation)
    return THIRD_HEAP_SECONDS if relation == THIRD_HEAP_RELATION else HEAP_SECONDS


def heap_compare_seconds(relation: str) -> int:
    heap_scope(relation)
    return 90 if relation == THIRD_HEAP_RELATION else 30


def heap_source_scope(*, parent: str = PARENT,
                      relation: str = HEAP_RELATION) -> tuple[tuple[str, str], ...]:
    """Fixed scope; a changed FK closure or excessive size blocks the trial."""
    scope = heap_scope(relation)
    proof = json.loads(source_query(heap_scope_sql(relation), parent=parent))
    B.need(tuple(tuple(x) for x in proof['tables']) == scope
           and proof['ordinary'] is True
           and type(proof['physical_bytes']) is int
           and 0 < proof['physical_bytes'] <= heap_scope_limit(relation), 'SCOPED_HEAP_SOURCE_DRIFT')
    inventory = tuple(R.names(*x) for x in json.loads(source_query(R.TABLE_SQL, parent=parent)))
    B.need(inventory == tuple(sorted(set(inventory))) and set(scope) <= set(inventory)
           and len(inventory) <= 1024, 'SCOPED_HEAP_INVENTORY')
    return inventory


def scoped_dump_args(inventory: tuple[tuple[str, str], ...],
                     scope: tuple[tuple[str, str], ...]) -> list[str]:
    B.need(inventory == tuple(sorted(set(inventory))) and scope == tuple(sorted(set(scope)))
           and bool(scope) and set(scope) <= set(inventory), 'SCOPED_HEAP_INVENTORY')
    # One pg_dump transaction: retain schema and roles dependencies, exclude
    # TABLE DATA outside scope, never dump a whole native/financial history.
    return ['--exclude-table-data='+'.'.join(R.names(*x))
            for x in sorted(set(inventory)-set(scope))]


def scratch_rewrite_measurement(target: NativeTarget, dump: Path, proof: dict, *,
                                relation: tuple[str, str],
                                scope: tuple[tuple[str, str], ...]) -> dict:
    """Run one physical rewrite in the existing disposable cluster only.

    A logical restore has already compacted the physical input. These measured
    bytes are a workload sample, NOT a bound for the production bloated heap.
    The caller must still prove a separately conservative production budget.
    """
    B.need(type(target) is NativeTarget and target.server is not None
           and target.scratch.parent == SCRATCH and target.scratch.resolve() == target.scratch
           and target.identity() == (10, 'postgres', True), 'HEAP_TRIAL_SCRATCH_IDENTITY')
    B.need(proof['status'] == 'SCOPED_HEAP_RESTORE_VERIFIED'
           and proof['physical_reclaim_authorized'] is False
           and relation in scope and set(proof['tables']) == {'.'.join(x) for x in scope},
           'HEAP_TRIAL_SCOPE')
    schema, table = R.names(*relation)
    qualified = f'"{schema}"."{table}"'
    name = '.'.join(relation)
    def snapshot():
        return json.loads(target.query(
            "SELECT jsonb_build_object('oid',c.oid::bigint,'node',c.relfilenode::bigint,"
            "'relation_bytes',pg_total_relation_size(c.oid),'lsn',pg_current_wal_insert_lsn()::text,"
            "'temp_bytes',s.temp_bytes,'temp_files',s.temp_files,"
            "'database_bytes',pg_database_size(current_database()),"
            "'version',current_setting('server_version_num')::int,"
            "'data_directory',current_setting('data_directory'),"
            "'port',current_setting('port')::int,'local',inet_server_addr() IS NULL,"
            "'recovery',pg_is_in_recovery(),'role',current_user)"
            " FROM pg_class c CROSS JOIN pg_stat_database s"
            f" WHERE c.oid='{qualified}'::regclass AND c.relkind='r'"
            " AND c.relpersistence='p' AND c.reltablespace=0 AND s.datname=current_database()"))
    def validate_identity(value):
        B.need(value['data_directory'] == str(target.scratch/'data')
               and value['port'] == PORT and value['local'] is True
               and value['recovery'] is False and value['role'] == 'postgres'
               and 160000 <= value['version'] < 170000, 'HEAP_TRIAL_SCRATCH_IDENTITY')

    # Capture only allocation metadata, never data or temporary file contents.
    data = target.scratch/'data'
    wal = data/'pg_wal'
    tmp = data/'base'/'pgsql_tmp'
    def physical_bytes(path: Path) -> int:
        if not path.exists():
            return 0
        total = 0
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    total += st.st_blocks*512
                else:
                    B.need(stat.S_ISDIR(st.st_mode), 'HEAP_TRIAL_ALLOCATION_TYPE')
        return total

    before = snapshot()
    validate_identity(before)
    minimum = B.available(target.scratch)
    initial = minimum
    wal_before = physical_bytes(wal)
    wal_peak = wal_before
    temp_peak = physical_bytes(tmp)
    samples = 0
    def sample():
        nonlocal minimum, wal_peak, temp_peak, samples
        target.check()
        minimum = min(minimum, B.available(target.scratch))
        wal_peak = max(wal_peak, physical_bytes(wal))
        temp_peak = max(temp_peak, physical_bytes(tmp))
        samples += 1

    # Separate -c arguments: VACUUM cannot run inside a transaction block.
    # The same fixed limits and serial maintenance are required for later
    # production comparison; this command never targets the production socket.
    started = time.monotonic()
    target.run(target.args('psql', '--dbname=cripta', '-X', '-qAt', '--set=ON_ERROR_STOP=1',
                           '-c', "SET lock_timeout='1s'; SET statement_timeout='120s'; "
                                 "SET maintenance_work_mem='64MB'; SET temp_file_limit='128MB'; "
                                 "SET max_parallel_maintenance_workers=0",
                           '-c', f'VACUUM (FULL, ANALYZE) {qualified}',
                           '-c', 'SELECT pg_stat_force_next_flush()'), sample=sample)
    elapsed = round(time.monotonic()-started, 3)
    sample()
    after = snapshot()
    validate_identity(after)
    B.need(before['oid'] == after['oid'] and before['node'] != after['node']
           and after['temp_bytes'] >= before['temp_bytes']
           and after['temp_files'] >= before['temp_files'], 'HEAP_TRIAL_RESULT')
    # LSN arithmetic is exact even when PostgreSQL recycles WAL files.
    def lsn(value: str) -> int:
        hi, lo = value.split('/')
        return (int(hi, 16) << 32) + int(lo, 16)
    generated = lsn(after['lsn'])-lsn(before['lsn'])
    B.need(generated > 0 and samples >= 2, 'HEAP_TRIAL_WAL_MEASUREMENT')

    # Recheck every restored table against the archive, then restart and
    # repeat. This includes same-count changes, not merely the target heap.
    def preserved():
        B.need(R.json_sha(target.query(R.CATALOG_SQL)) == proof['catalog_sha256']
               and R.json_sha(target.query(R.ROLE_SQL)) == proof['roles_sha256'],
               'HEAP_TRIAL_CATALOG_DRIFT')
        for item in scope:
            columns, fingerprint = R.copy_rows(item, target.dump_rows(dump, item))
            B.need(fingerprint == proof['tables']['.'.join(item)], 'HEAP_TRIAL_ARCHIVE_DRIFT')
            s, t = R.names(*item)
            cols = ','.join(f'"{c}"' for c in columns)
            query = f'COPY (SELECT {cols} FROM "{s}"."{t}") TO STDOUT'
            B.need(R.fingerprint(target.rows(query)) == fingerprint, 'HEAP_TRIAL_ROW_DRIFT')

    preserved()
    target.restart()
    preserved()
    return {'status': 'SCRATCH_HEAP_REWRITE_MEASURED', 'relation': name,
            'input': 'LOGICALLY_RESTORED_COMPACT_HEAP', 'before_relation_bytes': before['relation_bytes'],
            'after_relation_bytes': after['relation_bytes'], 'wal_generated_bytes': generated,
            'wal_initial_allocated_bytes': wal_before, 'wal_peak_sampled_allocated_bytes': wal_peak,
            'sort_temp_written_bytes': after['temp_bytes']-before['temp_bytes'],
            'sort_temp_files': after['temp_files']-before['temp_files'],
            'sort_temp_peak_sampled_allocated_bytes': temp_peak,
            'sampled_data_consumption_bytes': initial-minimum, 'sample_count': samples,
            'elapsed_seconds': elapsed, 'limits': {'lock_ms': 1000, 'statement_ms': 120000,
                'temp_kib': 131072, 'work_mem_kib': 65536, 'parallel_workers': 0},
            'catalog_and_rows_preserved': True, 'restart': 'PASS',
            'production_peak_bound_verified': False, 'physical_reclaim_authorized': False}


def heap_preflight(*, parent: str, relation: str = HEAP_RELATION) -> None:
    """Prove actual scratch actor and headroom without creating a scratch archive."""
    B.need(parent == RECLAIM_PARENT or relation == HEAP_RELATION, 'SCOPED_HEAP_PARENT_SCOPE')
    peak = heap_peak(relation)
    require_job_scope(peak_bytes=peak, reserve=B.MIN_RESERVE,
                      max_seconds=heap_seconds(relation), parent=parent)
    _filesystem_preflight(peak, B.MIN_RESERVE, parent=parent)


def scoped_heap_proof(request_id: str, *, deadline: float, parent: str = PARENT,
                      relation: str = HEAP_RELATION) -> dict:
    """Read-only production capture; all restore SQL stays on isolated Data SSD."""
    B.need(re.fullmatch(r'[0-9a-f]{32}', request_id) is not None, 'SCOPED_HEAP_REQUEST_ID')
    scope = heap_scope(relation)
    B.need(parent == RECLAIM_PARENT or relation == HEAP_RELATION, 'SCOPED_HEAP_PARENT_SCOPE')
    heap_preflight(parent=parent, relation=relation)
    guard = SpaceGuard(B.ROOT, heap_peak(relation), B.MIN_RESERVE, 512*1024**2)
    bootstrap, catalog, roles = source_identity(parent=parent)
    inventory = heap_source_scope(parent=parent, relation=relation)
    archive = B.ROOT/('.heap-proof-'+request_id)
    with B.pinned_directory(B.ROOT) as root_fd:
        os.mkdir(archive.name, mode=0o700, dir_fd=root_fd)
        os.fsync(root_fd)
        with B.pinned_directory(archive) as fd:
            B.need(B.directory_matches(B.ROOT, root_fd)
                   and B.directory_matches(archive, fd), 'SCOPED_HEAP_ARCHIVE_DRIFT')
            private = B.fd_path(fd)
            dump = private/'cripta.pgdump'
            globals_path = private/'globals.sql'
            args = ['--host=/var/run/postgresql', '--port=5432', '--username=postgres',
                    '--no-password']
            guard.checkpoint('scoped_capture')
            for argv, output in (([str(B.PG/'pg_dump'), *args, '--format=custom',
                                    *scoped_dump_args(inventory, scope), 'cripta'], dump),
                                 ([str(B.PG/'pg_dumpall'), *args, '--globals-only'], globals_path)):
                with production_actor(argv, parent=parent, deadline=deadline) as cmd:
                    B.run_capture(cmd, output, deadline=deadline, reserve=B.MIN_RESERVE,
                                  space_check=guard.check)
            files = {x.name: B.file_receipt(x, deadline=deadline) for x in (dump, globals_path)}
            os.fsync(fd)
            B.need(source_identity(parent=parent) == (bootstrap, catalog, roles)
                   and heap_source_scope(parent=parent, relation=relation) == inventory,
                   'SCOPED_HEAP_SOURCE_DRIFT')
            with isolated_target(deadline=deadline, reserve=B.MIN_RESERVE,
                                 space_guard=guard, parent=parent) as target:
                proof = R.restore_scoped(dump, globals_path, target, scope=scope,
                                         inventory=inventory, bootstrap=bootstrap,
                                         source_catalog_sha256=catalog, source_roles_sha256=roles)
                guard.checkpoint('scratch_heap_rewrite')
                proof['scratch_rewrite'] = scratch_rewrite_measurement(
                    target, dump, proof, relation=tuple(relation.split('.')), scope=scope)
            B.need(not any(SCRATCH.iterdir()) and source_identity(parent=parent) == (bootstrap, catalog, roles)
                   and heap_source_scope(parent=parent, relation=relation) == inventory
                   and files == {x.name: B.file_receipt(x, deadline=deadline)
                                 for x in (dump, globals_path)}
                   and B.directory_matches(B.ROOT, root_fd)
                   and B.directory_matches(archive, fd), 'SCOPED_HEAP_ARCHIVE_DRIFT')
    return {**proof, 'relation': relation, 'archive_directory': archive.name,
            'archive': files, 'scratch_cleanup': 'PASS',
            'data_ssd_samples': guard.evidence(), 'verified_at': datetime.now(UTC).isoformat()}


def verify_heap_archive(request_id: str, release: str, request_sha256: str, *,
                        deadline: float, owner: str = 'system_backup',
                        relation: str = HEAP_RELATION) -> dict:
    """Rehash protected terminal evidence. Does not approve a physical rewrite."""
    from . import system_backup_request as Q

    B.need(os.geteuid() == os.getegid() == 0, 'SCOPED_HEAP_ARCHIVE_ACTOR')
    B.need(re.fullmatch(r'[0-9a-f]{32}', request_id) is not None
           and re.fullmatch(r'[0-9a-f]{40}', release) is not None
           and re.fullmatch(r'[0-9a-f]{64}', request_sha256) is not None,
           'SCOPED_HEAP_PROOF_IDENTITY')
    B.need(owner in ('system_backup', 'disk_reclaim'), 'SCOPED_HEAP_PROOF_OWNER')
    scope = heap_scope(relation)
    B.need(owner == 'disk_reclaim' or relation == HEAP_RELATION, 'SCOPED_HEAP_PARENT_SCOPE')
    history = LOCK.parent/owner/'history'
    terminal = history/('heap-proof-'+request_id+'.json')
    raw = Q.read_private(terminal)
    proof = json.loads(raw)
    B.need(proof['request_id'] == request_id and proof['release'] == release
           and proof['request_sha256'] == request_sha256
           and proof['relation'] == relation
           and proof['status'] == 'SCOPED_HEAP_RESTORE_VERIFIED'
           and proof['restart'] == proof['scratch_cleanup'] == 'PASS'
           and all(proof[key] is False for key in (
               'production_write', 'rotation_authorized', 'full_database_restore',
               'full_server_restore', 'physical_reclaim_authorized'))
           and set(proof['tables']) == {'.'.join(x) for x in scope},
           'SCOPED_HEAP_PROOF_IDENTITY')
    archive = B.ROOT/('.heap-proof-'+request_id)
    B.need(proof['archive_directory'] == archive.name
           and set(proof['archive']) == {'cripta.pgdump', 'globals.sql'},
           'SCOPED_HEAP_ARCHIVE_SCOPE')
    with B.pinned_directory(B.ROOT) as root_fd, B.pinned_directory(archive) as fd:
        st = os.fstat(fd)
        B.need(st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o700
               and st.st_dev == os.fstat(root_fd).st_dev != Path('/').stat().st_dev,
               'SCOPED_HEAP_ARCHIVE_IDENTITY')
        private = B.fd_path(fd)
        B.need({x.name for x in private.iterdir()} == set(proof['archive'])
               and {name: B.file_receipt(private/name, deadline=deadline)
                    for name in proof['archive']} == proof['archive']
               and B.directory_matches(archive, fd)
               and B.directory_matches(B.ROOT, root_fd)
               and Q.read_private(terminal) == raw, 'SCOPED_HEAP_ARCHIVE_DRIFT')
    return proof


def compare_current_heap(conn, proof: dict, *, deadline: float,
                         expected_role: str = 'postgres') -> dict:
    """Single fresh repeatable-read snapshot of the entire fixed FK closure.

    This is evidence only: the caller still needs an independently held
    quiescence fence, signed account proof, budget, rollback and durable intent.
    """
    B.need(conn.autocommit and conn.info.transaction_status == 0,
           'SCOPED_HEAP_LIVE_CONNECTION')
    relation = proof['relation']
    scope = heap_scope(relation)
    B.need(set(proof['tables']) == {'.'.join(x) for x in scope}
           and proof['status'] == 'SCOPED_HEAP_RESTORE_VERIFIED'
           and proof['physical_reclaim_authorized'] is False,
           'SCOPED_HEAP_PROOF_IDENTITY')
    with conn.transaction():
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        for key, val in (('timezone', 'UTC'), ('datestyle', 'ISO,YMD'),
                         ('intervalstyle', 'postgres'), ('extra_float_digits', '3'),
                         ('bytea_output', 'hex'), ('client_encoding', 'UTF8'),
                         ('statement_timeout', '60s' if relation == THIRD_HEAP_RELATION else '20s'),
                         ('lock_timeout', '1s'),
                         ('idle_in_transaction_session_timeout', '30s'), ('row_security', 'off')):
            conn.execute('SELECT set_config(%s,%s,true)', (key, val))
        identity = conn.execute(
            "SELECT current_user,session_user,current_database(),"
            "current_setting('server_version_num')::int,pg_is_in_recovery()"
        ).fetchone()
        B.need(identity[:3] == (expected_role, expected_role, 'cripta')
               and 160000 <= identity[3] < 170000 and identity[4] is False,
               'SCOPED_HEAP_LIVE_ACTOR')
        closure = conn.execute(heap_scope_sql(relation)).fetchone()[0]
        B.need(tuple(tuple(x) for x in closure['tables']) == scope
               and closure['ordinary'] is True
               and 0 < closure['physical_bytes'] <= heap_scope_limit(relation),
               'SCOPED_HEAP_SOURCE_DRIFT')
        inventory = tuple(tuple(x) for x in conn.execute(R.TABLE_SQL).fetchone()[0])
        B.need(inventory == tuple(sorted(set(inventory)))
               and set(scope) <= set(inventory)
               and len(inventory) == proof['schema_table_count'],
               'SCOPED_HEAP_INVENTORY_DRIFT')
        for key, query in (('catalog_sha256', R.CATALOG_SQL), ('roles_sha256', R.ROLE_SQL)):
            value = conn.execute(query).fetchone()[0]
            B.need(R.json_sha(json.dumps(value).encode()) == proof[key],
                   'SCOPED_HEAP_CATALOG_DRIFT')
        actual = R.live_scope_fingerprints(conn, scope, deadline=deadline,
                                           max_bytes=(THIRD_FINGERPRINT_BYTES if
                                                      relation == THIRD_HEAP_RELATION else 1024**3))
        B.need(time.monotonic() < deadline, 'SCOPED_LIVE_DEADLINE')
        return R.scope_comparison(proof['tables'], actual)

