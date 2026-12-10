"""Non-publishing system backup candidate; no rotation or restore authorization.

The existing backup generations are never changed. A trusted installed job must
supply a reviewed configuration inventory and hold the maintenance interlock.
This module is not a CLI or a systemd binding.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import tarfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path('/data/cripta/backups/system')
PG = Path('/usr/lib/postgresql/16/bin')
FILES = ('cripta.pgdump', 'globals.sql', 'project.tar.gz', 'configuration.tar.gz')
STAMP = re.compile(r'20[0-9]{6}T[0-9]{6}Z')
MIN_RESERVE = 3 * 1024**3
MAX_CONFIG_BYTES = 64 * 1024**2
REQUIRED = frozenset({
    'etc/fstab',
    'etc/postgresql/16/main/postgresql.conf',
    'etc/postgresql/16/main/pg_hba.conf',
    'etc/postgresql/16/main/pg_ident.conf',
    'etc/cripta/release.env',
    'etc/cripta/credentials/bybit-mainnet.cred',
    'etc/systemd/system/cripta-backup.service',
    'etc/systemd/system/cripta-backup.timer',
    'etc/systemd/system/cripta-private-runtime.service',
    'etc/systemd/system/cripta-state-retention.service',
    'etc/systemd/system/cripta-disk-reclaim-pg-diagnostics.service',
    'etc/systemd/system/cripta-disk-reclaim-readiness.service',
    'etc/nginx/sites-available/cripta-dashboard',
    'etc/nginx/cripta-dashboard.htpasswd',
    'etc/ssl/certs/cripta-dashboard.crt',
    'etc/ssl/private/cripta-dashboard.key',
})
PREFIXES = ('etc/cripta/', 'etc/postgresql/16/main/',
            'etc/systemd/system/cripta-', 'var/lib/cripta/dispatcher_v2/')
ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
       'PGOPTIONS': '-c default_transaction_read_only=on'}


def need(condition: bool, code: str) -> None:
    if not condition:
        raise RuntimeError(code)


def checked_inventory(paths: list[str]) -> tuple[str, ...]:
    """Exact reviewed paths; no globs, traversal, or implicit legacy exclusions."""
    need(0 < len(paths) <= 512 and len(paths) == len(set(paths)),
         'BACKUP_CONFIG_INVENTORY_SIZE')
    for name in paths:
        need(isinstance(name, str) and name == Path(name).as_posix()
             and not name.startswith('/') and '..' not in Path(name).parts
             and all(x not in name for x in ('\x00', '\n', '*', '?', '['))
             and (name in REQUIRED or name.startswith(PREFIXES)),
             'BACKUP_CONFIG_PATH')
    need(REQUIRED <= set(paths), 'BACKUP_CONFIG_REQUIRED_MISSING')
    need(any(p.startswith('etc/cripta/credentials/bybit-sub-')
             and p.endswith('.cred') for p in paths), 'BACKUP_SUB_CREDENTIAL_MISSING')
    return tuple(sorted(paths))


def identity(st: os.stat_result) -> tuple[int, ...]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
            st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


def open_regular(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, 'rb')
    try:
        info = os.fstat(stream.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
             'BACKUP_FILE_NOT_REGULAR')
        return stream
    except BaseException:
        stream.close()
        raise


def capture_config(root: Path, dest: Path, names: tuple[str, ...]) -> None:
    total = 0
    with dest.open('xb') as output, tarfile.open(fileobj=output, mode='w:gz') as archive:
        os.fchmod(output.fileno(), 0o600)
        for name in names:
            path = root/name
            need(path.resolve(strict=True) == path, 'BACKUP_CONFIG_SYMLINK_REVIEW')
            with open_regular(path) as stream:
                before = os.fstat(stream.fileno())
                total += before.st_size
                need(total <= MAX_CONFIG_BYTES, 'BACKUP_CONFIG_BUDGET')
                member = tarfile.TarInfo(name)
                member.size, member.uid, member.gid = before.st_size, before.st_uid, before.st_gid
                member.mode = stat.S_IMODE(before.st_mode)
                member.mtime = before.st_mtime
                archive.addfile(member, stream)
                need(identity(before) == identity(os.fstat(stream.fileno()))
                     == identity(path.lstat()), 'BACKUP_CONFIG_CHANGED')


def fsync_file(path: Path) -> None:
    with open_regular(path) as stream:
        os.fsync(stream.fileno())


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def available(path: Path) -> int:
    s = os.statvfs(path)
    return s.f_bavail*s.f_frsize


def run_capture(args: list[str], destination: Path, *, deadline: float,
                reserve: int) -> None:
    """Fixed caller commands, private output, bounded disk and time."""
    need(reserve >= MIN_RESERVE, 'BACKUP_RESERVE_REQUIRED')
    with destination.open('xb') as output:
        os.fchmod(output.fileno(), 0o600)
        with subprocess.Popen(args, env=ENV, stdin=subprocess.DEVNULL, stdout=output,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                while proc.poll() is None:
                    need(time.monotonic() < deadline, 'BACKUP_DEADLINE')
                    need(available(destination.parent) >= reserve, 'BACKUP_FREE_RESERVE')
                    time.sleep(0.25)
                need(proc.returncode == 0, 'BACKUP_CAPTURE_FAILED')
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=10)
        output.flush()
        os.fsync(output.fileno())


def production_capture(candidate: Path, *, deadline: float, reserve: int) -> None:
    """Called by an authorized native job, never by the advisory monitor."""
    need(os.geteuid() == os.getegid() == 0 and candidate.parent == ROOT
         and ROOT.resolve(strict=True) == ROOT and ROOT.stat().st_dev != Path('/').stat().st_dev,
         'BACKUP_ACTOR_OR_DATA_DEVICE')
    need(candidate.name.startswith('.candidate-')
         and STAMP.fullmatch(candidate.name.removeprefix('.candidate-')) is not None,
         'BACKUP_CANDIDATE_PATH')
    prefix = ['/usr/sbin/runuser', '-u', 'postgres', '--']
    target = ['--host=/var/run/postgresql', '--port=5432', '--username=postgres',
              '--no-password']
    run_capture([*prefix, str(PG/'pg_dump'), *target, '--format=custom', 'cripta'],
                candidate/'cripta.pgdump', deadline=deadline, reserve=reserve)
    run_capture([*prefix, str(PG/'pg_dumpall'), *target, '--globals-only'],
                candidate/'globals.sql', deadline=deadline, reserve=reserve)
    run_capture(['/usr/bin/tar', '--create', '--gzip', '--file=-', '--directory=/',
                 '--exclude=*/cripta_project_trading_3d_202608*.zip',
                 '--exclude=*/аналитика_сигналов_72_часа_202609*.zip',
                 'srv/cripta', 'srv/cripta-share/reports'],
                candidate/'project.tar.gz', deadline=deadline, reserve=reserve)


def file_receipt(path: Path) -> dict[str, Any]:
    with open_regular(path) as stream:
        before = os.fstat(stream.fileno())
        need(before.st_size > 0 and stat.S_IMODE(before.st_mode) == 0o600,
             'BACKUP_FILE_MODE_OR_SIZE')
        sha = hashlib.file_digest(stream, 'sha256').hexdigest()
        need(identity(before) == identity(os.fstat(stream.fileno()))
             == identity(path.lstat()), 'BACKUP_FILE_CHANGED')
    return {'bytes': before.st_size, 'sha256': sha}


def verify_candidate(candidate: Path, required: list[str]) -> dict[str, Any]:
    names = checked_inventory(required)
    need(candidate.resolve(strict=True) == candidate
         and stat.S_IMODE(candidate.stat().st_mode) == 0o700,
         'BACKUP_CANDIDATE_MODE')
    need({p.name for p in candidate.iterdir()} <= set(FILES) | {'candidate.json'},
         'BACKUP_UNEXPECTED_FILE')
    receipts = {name: file_receipt(candidate/name) for name in FILES}
    with tarfile.open(candidate/'configuration.tar.gz', 'r:gz') as archive:
        members = archive.getmembers()
        need(tuple(x.name for x in members) == names and all(x.isfile() for x in members),
             'BACKUP_CONFIG_COVERAGE')
        for member in members:
            stream = archive.extractfile(member)
            need(stream is not None, 'BACKUP_CONFIG_READ')
            assert stream is not None
            with stream:
                count = sum(len(block) for block in iter(lambda: stream.read(65536), b''))
            need(count == member.size, 'BACKUP_CONFIG_SHORT_READ')
    return {'files': receipts, 'configuration_paths': list(names),
            'status': 'CANDIDATE_BYTES_VERIFIED', 'restore_status': 'NOT_VERIFIED',
            'rotation_authorized': False}


def verify_recorded_candidate(candidate: Path, required: list[str]) -> dict[str, Any]:
    """Reconcile a persisted result without trusting a lost tool response."""
    with open_regular(candidate/'candidate.json') as stream:
        info = os.fstat(stream.fileno())
        need(stat.S_IMODE(info.st_mode) == 0o600 and info.st_size <= 128*1024,
             'BACKUP_RECEIPT_IDENTITY')
        receipt = json.load(stream)
        need(identity(info) == identity(os.fstat(stream.fileno())),
             'BACKUP_RECEIPT_CHANGED')
    actual = verify_candidate(candidate, required)
    need(isinstance(receipt, dict) and set(receipt) == set(actual) | {
            'schema_version', 'generation', 'verified_at'}
         and receipt['schema_version'] == 1
         and candidate.name == '.candidate-'+receipt['generation']
         and all(receipt[k] == value for k, value in actual.items()),
         'BACKUP_RECEIPT_MISMATCH')
    return receipt


def globals_for_fresh_restore(raw: bytes, *, source_bootstrap: tuple[int, str, bool],
                              target_bootstrap: tuple[int, str, bool],
                              target_user_role_count: int) -> bytes:
    """Reconcile only the existing bootstrap role in a fresh isolated cluster.

    The restore actor must obtain both identities from actual PG16 catalogs
    and independently prove the destination is disposable, not production.
    This pure transformation does not connect, execute SQL, or authorize a job.
    The original dump and its receipt remain unchanged.
    """
    oid, name, superuser = source_bootstrap
    need(oid == 10 and superuser is True
         and re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', name) is not None
         and target_bootstrap == source_bootstrap
         and type(target_user_role_count) is int and target_user_role_count == 0,
         'BACKUP_RESTORE_BOOTSTRAP_DRIFT')
    need(0 < len(raw) <= MAX_CONFIG_BYTES and b'\x00' not in raw,
         'BACKUP_RESTORE_GLOBALS_SIZE')
    lines = raw.splitlines(keepends=True)
    duplicate = f'CREATE ROLE {name};\n'.encode('ascii')
    need(lines.count(duplicate) == 1, 'BACKUP_RESTORE_BOOTSTRAP_CREATE_DRIFT')
    return b''.join(line for line in lines if line != duplicate)


def prepare_candidate(root: Path, config_root: Path, required: list[str],
                      capture: Callable[[Path], None], *, stamp: str) -> Path:
    """Exclusive stage, full readback, durable receipt, no automatic retirement.

    The trusted job must establish a reviewed live inventory, source identity,
    host lock, free space and actual actor before calling. An incomplete stage
    is intentionally preserved for reconciliation rather than erased blindly.
    """
    names = checked_inventory(required)
    need(STAMP.fullmatch(stamp) is not None and root.resolve(strict=True) == root,
         'BACKUP_CANDIDATE_IDENTITY')
    candidate = root/('.candidate-'+stamp)
    candidate.mkdir(mode=0o700)
    sync_dir(root)
    capture(candidate)
    capture_config(config_root, candidate/'configuration.tar.gz', names)
    for name in FILES:
        fsync_file(candidate/name)
    receipt = verify_candidate(candidate, required)
    receipt.update(schema_version=1, generation=stamp,
                   verified_at=datetime.now(UTC).isoformat())
    with (candidate/'candidate.json').open('xb') as out:
        os.fchmod(out.fileno(), 0o600)
        out.write(json.dumps(receipt, sort_keys=True, separators=(',', ':')).encode()+b'\n')
        out.flush()
        os.fsync(out.fileno())
    sync_dir(candidate)
    sync_dir(root)
    need(verify_recorded_candidate(candidate, required) == receipt,
         'BACKUP_RECEIPT_READBACK')
    return candidate
