"""Fixed read-only host readiness companion to Disk Housekeeping.

Root only reads protected configuration/backup metadata and invokes the
fixed diagnostic child as postgres. No production DDL, order/ARM, generic
SQL, service changes or untrusted command inputs. The only writes are a
bounded root-owned readiness snapshot in its own systemd StateDirectory.
"""
from __future__ import annotations

import argparse
import fcntl
import grp
import json
import os
import pwd
import re
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import audit  # type: ignore[no-redef]
    import reclaim_cycle  # type: ignore[no-redef]
    import monitor  # type: ignore[no-redef]
else:
    from . import audit, reclaim_cycle, monitor

CONFIG = Path('/etc/cripta/disk-housekeeping.json')
POLICY = Path('/etc/cripta/disk-reclaim-readiness.json')
MONITOR_PARENT = Path('/var/lib/cripta')
STATE = Path('/var/lib/cripta-reclaim-readiness')
BACKUPS = Path('/data/cripta/backups/system')
PAYLOAD = Path(__file__).resolve().parent
MAX_JSON = 2*1024**2
STAMP = re.compile(r'20[0-9]{6}T[0-9]{6}Z')


def protected_json(path: Path, uid: int, limit: int = 65536) -> dict[str, Any]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as handle:
        st = os.fstat(handle.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != uid or st.st_nlink != 1
                or st.st_mode & 0o022):
            raise ValueError('UNTRUSTED_JSON')
        raw = handle.read(limit+1)
    if len(raw) > limit:
        raise ValueError('JSON_TOO_LARGE')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('JSON_OBJECT_REQUIRED')
    return data


def settings() -> tuple[dict[str, Any], dict[str, Any]]:
    gid = grp.getgrnam('cripta').gr_gid
    parent = CONFIG.parent.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0
            or parent.st_gid != gid or parent.st_mode & 0o022
            or CONFIG.parent.resolve() != CONFIG.parent):
        raise ValueError('CONFIG_PARENT_UNTRUSTED')
    for path in (CONFIG, POLICY):
        st = path.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_gid != gid
                or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != 0o640):
            raise ValueError('CONFIG_METADATA_UNTRUSTED')
    cfg = audit.load_settings(CONFIG)
    policy = protected_json(POLICY, 0)
    bounds = {'schema_version': (1, 1), 'min_unused_mib': (1, 16384),
              'min_unused_pct': (1, 100), 'growth_margin_mib': (256, 16384),
              'diagnostics_interval_seconds': (900, 86400)}
    if set(policy) != set(bounds) or any(type(policy[k]) is not int
            or not lo <= policy[k] <= hi for k, (lo, hi) in bounds.items()):
        raise ValueError('RECLAIM_SETTINGS_INVALID')
    return cfg, policy


def read_monitor() -> dict[str, Any]:
    """Open the untrusted actor directory by dirfd; never follow its links."""
    uid = pwd.getpwnam('cripta').pw_uid
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(MONITOR_PARENT, flags)
    try:
        child = os.open('disk_housekeeping', flags, dir_fd=parent)
        try:
            for fd in (parent, child):
                st = os.fstat(fd)
                if st.st_uid != uid or st.st_mode & 0o027:
                    raise ValueError('MONITOR_DIRECTORY_UNTRUSTED')
            fd = os.open('latest.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=child)
            with os.fdopen(fd, 'rb') as handle:
                st = os.fstat(handle.fileno())
                if (not stat.S_ISREG(st.st_mode) or st.st_uid != uid
                        or st.st_nlink != 1 or st.st_mode & 0o077):
                    raise ValueError('MONITOR_SNAPSHOT_UNTRUSTED')
                raw = handle.read(MAX_JSON+1)
            if len(raw) > MAX_JSON:
                raise ValueError('MONITOR_SNAPSHOT_TOO_LARGE')
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError('MONITOR_OBJECT_REQUIRED')
            return data
        finally:
            os.close(child)
    finally:
        os.close(parent)


def backup_metadata(root: Path, now: datetime) -> dict[str, Any]:
    """Inventory only. An existing dump/checksum is never a restore receipt."""
    result: dict[str, Any] = {'restore_status': 'NOT_VERIFIED',
                              'archive_checksum_status': 'NOT_CHECKED'}
    try:
        if root.resolve() != root or not root.is_dir():
            raise ValueError('BACKUP_ROOT_UNTRUSTED')
        for parent in (root, root.parent):
            st = parent.lstat()
            if st.st_uid != 0 or st.st_mode & 0o022:
                raise ValueError('BACKUP_ROOT_UNTRUSTED')
        candidates = sorted((x for x in root.iterdir() if STAMP.fullmatch(x.name)),
                            key=lambda x: x.name, reverse=True)
        if not candidates:
            raise ValueError('BACKUP_MISSING')
        latest = candidates[0]
        st = latest.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            raise ValueError('BACKUP_GENERATION_UNTRUSTED')
        info = protected_json(latest/'manifest.json', 0)
        if info.get('database') != 'cripta' or info.get('created_at_utc') != latest.name:
            raise ValueError('BACKUP_MANIFEST_MISMATCH')
        archive = latest/'cripta.pgdump'
        st = archive.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_nlink != 1
                or st.st_mode & 0o022 or st.st_size <= 0):
            raise ValueError('BACKUP_ARCHIVE_UNTRUSTED')
        age = (now-datetime.strptime(latest.name, '%Y%m%dT%H%M%SZ')
               .replace(tzinfo=UTC)).total_seconds()
        if age < 0:
            raise ValueError('BACKUP_CLOCK_INVALID')
        result.update(status='ARCHIVE_PRESENT', generation=latest.name,
                      archive_bytes=st.st_size, age_seconds=round(age))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result.update(status='UNVERIFIED', reason=type(exc).__name__)
    return result


def collect(group: str) -> dict[str, Any]:
    if group not in ('market', 'native_private'):
        raise ValueError('INVALID_DIAGNOSTIC_GROUP')
    run = subprocess.run(
        ['/usr/sbin/runuser', '-u', 'postgres', '--', '/usr/bin/python3',
         '-I', '-B', str(PAYLOAD/'reclaim_diagnostics.py'), group],
        capture_output=True, timeout=42, check=False,
        env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C', 'LC_ALL': 'C'},
    )
    if len(run.stdout) > MAX_JSON:
        raise ValueError('DIAGNOSTICS_TOO_LARGE')
    data = json.loads(run.stdout)
    if (not isinstance(data, dict)
            or data.get('mode') != 'READ_ONLY_PHYSICAL_DIAGNOSTICS'
            or data.get('authorized') is not False):
        raise ValueError('DIAGNOSTICS_RESULT_INVALID')
    if run.returncode:
        data['complete'] = False
    return data


def evaluate(cfg: dict[str, Any], policy: dict[str, Any], previous: dict[str, Any] | None,
             *, check_only: bool = False) -> dict[str, Any]:
    now = datetime.now(UTC)
    root, data = audit.filesystem('/'), audit.filesystem('/data/cripta')
    try:
        sample = read_monitor()
    except (OSError, ValueError):
        sample = {}
    signal = reclaim_cycle.request(sample, cfg, root, now)
    backup = backup_metadata(BACKUPS, now)
    result: dict[str, Any] = {
        'schema_version': 1, 'utc': now.isoformat(), 'mode': 'READ_ONLY_RECLAIM_READINESS',
        'status': 'CHECK' if check_only else 'SAMPLED', 'authorized': False,
        'signal': signal, 'filesystems': [root, data], 'backup': backup,
        'gates': {'BACKUP_RESTORE_PROOF': 'NOT_VERIFIED',
                  'PROTECTED_CONSUMER_PROOF': 'PROVIDER_NOT_BOUND',
                  'SIGNED_ACCOUNT_SAFETY': 'PROVIDER_NOT_BOUND',
                  'EXACT_JOB_AUTHORIZATION': 'NOT_AUTHORIZED',
                  'PEAK_WAL_AND_SORT_BUDGET': 'NOT_VERIFIED'},
        'last_diagnostics_attempt_utc': None, 'diagnostic_summary': [],
    }
    if check_only:
        return result
    old = previous or {}
    last = old.get('last_diagnostics_attempt_utc')
    elapsed = (now-datetime.fromisoformat(last)).total_seconds() if last else None
    due = (elapsed is None or elapsed < 0 or elapsed >= policy['diagnostics_interval_seconds']
           or (signal['requested'] and not old.get('signal', {}).get('requested')))
    if due:
        result['last_diagnostics_attempt_utc'] = now.isoformat()
        reports = []
        for group in ('market', 'native_private'):
            try:
                reports.append(collect(group))
            except (OSError, ValueError, subprocess.SubprocessError):
                reports.append({'group': group, 'complete': False,
                                'mode': 'READ_ONLY_PHYSICAL_DIAGNOSTICS'})
        result['diagnostic_summary'] = [
            {k: report.get(k) for k in ('group', 'complete', 'utc', 'wal_bytes',
                                       'database_bytes', 'active_index_jobs',
                                       'active_vacuum_jobs', 'local_financial')}
            for report in reports]
        result['table_summary'] = [
            {'relation': table['relation'], 'complete': table['complete'],
             'heap_internal_free_bytes': sum(h['approx_free_bytes'] for h in table['heaps']),
             'index_internal_unused_bytes': sum(i.get('internal_unused_page_bytes', 0)
                                                for i in table['indexes']),
             'physical_reclaim_bytes': None}
            for report in reports for table in report.get('tables', [])
        ]
        selection = reclaim_cycle.select(reports, cfg, policy, signal, now=datetime.now(UTC))
        result['selection'] = selection
        db_sizes = [r.get('database_bytes') for r in reports]
        if all(type(x) is int and x > 0 for x in db_sizes):
            db = max(db_sizes)
            result['restore_capacity_screen'] = {
                'database_bytes': db, 'data_available_bytes': data['available_bytes'],
                'status': 'INSUFFICIENT_FOR_FULL_SIZE_PLUS_RESERVE'
                if data['available_bytes'] < db+cfg['emergency_reserve_mib']*1024**2
                else 'ADDITIONAL_RESTORE_PROOF_REQUIRED',
                'actual_restore_footprint': None,
            }
    else:
        result['last_diagnostics_attempt_utc'] = last
        result['diagnostic_summary'] = old.get('diagnostic_summary', [])
        result['table_summary'] = old.get('table_summary', [])
        result['selection'] = {'status': 'WAITING_FOR_FRESH_DIAGNOSTICS',
                               'authorized': False, 'candidate': None}
        result['restore_capacity_screen'] = old.get('restore_capacity_screen')
    return result


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0 or os.getegid() != 0:
        parser.error('root read-only orchestration actor required')
    try:
        cfg, policy = settings()
        if args.check:
            result = evaluate(cfg, policy, None, check_only=True)
        else:
            fd = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                st = os.fstat(fd)
                if st.st_uid != 0 or st.st_gid != 0 or stat.S_IMODE(st.st_mode) != 0o700:
                    raise ValueError('STATE_DIRECTORY_UNTRUSTED')
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                previous = monitor.read_state(STATE, monitor.SAMPLE)
                result = evaluate(cfg, policy, previous)
                monitor.atomic_state(STATE, monitor.SAMPLE, result, fd)
            finally:
                os.close(fd)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        print(json.dumps({'status': 'FAILED', 'authorized': False,
                          'error': type(exc).__name__}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
