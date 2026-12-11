"""Fixed read-only host readiness companion to Disk Housekeeping.

Root only reads protected configuration/backup metadata and the fixed
native postgres service snapshot. No child actor switching. No production DDL, order/ARM, generic
SQL, service changes or untrusted command inputs. The only writes are a
bounded root-owned readiness snapshot in its own systemd StateDirectory.
"""
from __future__ import annotations

import argparse
import fcntl
import grp
import hashlib
import json
import os
import pwd
import re
import stat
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
PG_STATE = Path('/var/lib/cripta-reclaim-pg-diagnostics')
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
    return cfg, reclaim_cycle.validate_policy(policy)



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


def prior_restore_evidence(root: Path, now: datetime) -> dict[str, Any]:
    """Reuse historical terminal receipts without launching another restore.

    This inexpensive metadata read runs on the monitor, not the DDL gate.
    Exact archive bytes still need rehash under the execution interlock.
    Neither historical success nor metadata alone grants physical rewrite.
    """
    result: dict[str, Any] = {'status': 'NO_MATCHED_RESTORE_RECEIPTS',
                              'archive_hashes_rechecked': False,
                              'current_scope_equal': False,
                              'full_server_restore': False, 'authorized': False}
    try:
        for parent in (root.parent, root):
            st = parent.lstat()
            if (parent.resolve(strict=True) != parent or not stat.S_ISDIR(st.st_mode)
                    or st.st_uid != 0 or st.st_mode & 0o022):
                raise ValueError('RESTORE_RECEIPT_ROOT')
        # Historical retired receipts remain audit evidence, not current
        # restore candidates. Only still-present generation roots can qualify.
        stamps = sorted({p.name.removeprefix('.candidate-') for p in root.iterdir()
                         if STAMP.fullmatch(p.name.removeprefix('.candidate-'))
                         and (p.name.startswith('.candidate-') or STAMP.fullmatch(p.name))
                         and (root/('restore-'+p.name.removeprefix('.candidate-')+'.json'))
                         .is_file()
                         and (root/('files-'+p.name.removeprefix('.candidate-')+'.json'))
                         .is_file()}, reverse=True)
        if len(stamps) > 64:
            raise ValueError('RESTORE_RECEIPT_INVENTORY')
        if not stamps:
            return result
        stamp = stamps[0]
        path = root/('restore-'+stamp+'.json')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as handle:
            st = os.fstat(handle.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_gid != 0
                    or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != 0o600):
                raise ValueError('RESTORE_RECEIPT_METADATA')
            raw = handle.read(MAX_JSON+1)
            after = os.fstat(handle.fileno())
            if len(raw) > MAX_JSON or (st.st_ino, st.st_size, st.st_mtime_ns) != (
                    after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError('RESTORE_RECEIPT_DRIFT')
        db = json.loads(raw)
        files = protected_json(root/('files-'+stamp+'.json'), 0, MAX_JSON)
        generation = '.candidate-'+stamp
        archive = db['archive']
        names = {'cripta.pgdump', 'globals.sql', 'project.tar.gz', 'configuration.tar.gz'}
        if (db['status'] != 'DATABASE_RESTORE_VERIFIED'
                or db['restart'] != 'PASS' or db['scratch_cleanup'] != 'PASS'
                or db['production_write'] is not False or db['rotation_authorized'] is not False
                or db['full_server_restore'] is not False
                or files['status'] != 'ARCHIVE_FILE_RESTORE_VERIFIED'
                or files['scratch_cleanup'] != 'PASS' or files['rotation_authorized'] is not False
                or files['full_server_restore'] is not False
                or files['restored_code_executed'] is not False
                or db['generation'] != generation or files['generation'] != generation
                or files['database_receipt_sha256'] != hashlib.sha256(raw).hexdigest()
                or files['archive'] != archive or set(archive) != names
                or not 0 < len(db['tables']) <= 1024):
            raise ValueError('RESTORE_RECEIPT_CONTRACT')
        db_at = datetime.fromisoformat(db['verified_at'])
        files_at = datetime.fromisoformat(files['verified_at'])
        if not db_at <= files_at <= now:
            raise ValueError('RESTORE_RECEIPT_CLOCK')
        candidate = root/generation
        published = root/stamp
        if published.exists() or published.is_symlink():
            if candidate.exists() or candidate.is_symlink():
                raise ValueError('RESTORE_GENERATION_AMBIGUOUS')
            st = published.lstat()
            if (published.resolve(strict=True) != published or not stat.S_ISDIR(st.st_mode)
                    or st.st_uid != 0 or st.st_gid != 0 or stat.S_IMODE(st.st_mode) != 0o700):
                raise ValueError('RESTORE_CANDIDATE_IDENTITY')
            manifest = protected_json(published/'manifest.json', 0, MAX_JSON)
            evidence = manifest['restore_evidence']
            if (manifest['schema_version'] != 2 or manifest['database'] != 'cripta'
                    or manifest['created_at_utc'] != stamp
                    or evidence['status'] != 'PUBLICATION_EVIDENCE_VERIFIED'
                    or evidence['generation'] != stamp or evidence['archive'] != archive
                    or evidence['database_receipt_sha256'] != hashlib.sha256(raw).hexdigest()
                    or evidence['publication_authorized'] is not False
                    or evidence['rotation_authorized'] is not False):
                raise ValueError('RESTORE_PUBLISHED_MANIFEST')
            candidate = published
            generation = stamp
        st = candidate.lstat()
        if (candidate.resolve(strict=True) != candidate or not stat.S_ISDIR(st.st_mode)
                or st.st_uid != 0 or st.st_gid != 0 or stat.S_IMODE(st.st_mode) != 0o700):
            raise ValueError('RESTORE_CANDIDATE_IDENTITY')
        for name, receipt in archive.items():
            st = (candidate/name).lstat()
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_gid != 0
                    or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != 0o600
                    or type(receipt['bytes']) is not int or not 0 < receipt['bytes'] == st.st_size
                    or re.fullmatch(r'[0-9a-f]{64}', receipt['sha256']) is None):
                raise ValueError('RESTORE_ARCHIVE_METADATA_DRIFT')
        result.update(status='PRIOR_DB_AND_FILES_RESTORE_RECORDED',
                      generation=generation, table_count=len(db['tables']),
                      database_verified_at=db['verified_at'], files_verified_at=files['verified_at'],
                      database_receipt_sha256=hashlib.sha256(raw).hexdigest())
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        result.update(status='PRIOR_RESTORE_EVIDENCE_UNAVAILABLE', reason=type(exc).__name__)
    return result


def read_pg_reports() -> dict[str, Any]:
    uid = pwd.getpwnam('postgres').pw_uid
    fd = os.open(PG_STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if st.st_uid != uid or stat.S_IMODE(st.st_mode) != 0o750:
            raise ValueError('PG_STATE_DIRECTORY_UNTRUSTED')
        filefd = os.open('latest.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=fd)
        with os.fdopen(filefd, 'rb') as handle:
            st = os.fstat(handle.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != uid or st.st_nlink != 1
                    or stat.S_IMODE(st.st_mode) != 0o600):
                raise ValueError('PG_STATE_FILE_UNTRUSTED')
            raw = handle.read(MAX_JSON+1)
        if len(raw) > MAX_JSON:
            raise ValueError('PG_STATE_TOO_LARGE')
        report = json.loads(raw)
        if (not isinstance(report, dict) or report.get('schema_version') != 1
                or report.get('mode') != 'READ_ONLY_PG_RECLAIM_MONITOR'
                or report.get('authorized') is not False):
            raise ValueError('PG_STATE_CONTRACT_MISMATCH')
        return report
    finally:
        os.close(fd)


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
    prior_restore = prior_restore_evidence(BACKUPS, now)
    result: dict[str, Any] = {
        'schema_version': 1, 'utc': now.isoformat(), 'mode': 'READ_ONLY_RECLAIM_READINESS',
        'status': 'CHECK' if check_only else 'SAMPLED', 'authorized': False,
        'signal': signal, 'filesystems': [root, data], 'backup': backup,
        'prior_restore_evidence': prior_restore,
        'gates': {'BACKUP_RESTORE_PROOF': 'NOT_VERIFIED',
                  'PROTECTED_CONSUMER_PROOF': 'PROVIDER_NOT_BOUND',
                  'SIGNED_ACCOUNT_SAFETY': 'PROVIDER_NOT_BOUND',
                  'EXACT_JOB_AUTHORIZATION': 'NOT_AUTHORIZED',
                  'PEAK_WAL_AND_SORT_BUDGET': 'NOT_VERIFIED'},
        'last_diagnostics_attempt_utc': None, 'diagnostic_summary': [],
    }
    if prior_restore['status'] == 'PRIOR_DB_AND_FILES_RESTORE_RECORDED':
        result['gates']['BACKUP_RESTORE_PROOF'] = 'PRIOR_RESTORE_RECORDED_CURRENT_SCOPE_REQUIRED'
    if check_only:
        return result
    try:
        pg = read_pg_reports()
        age = (now-datetime.fromisoformat(pg['utc'])).total_seconds()
        if (not 0 <= age <= 2*cfg['monitoring_interval_seconds']+120
                or pg['system_ssd_settings'] != cfg or pg['policy'] != policy):
            raise ValueError('PG_STATE_STALE_OR_CONFIG_CHANGED')
        reports = pg['reports']
        if not isinstance(reports, list) or len(reports) != 2:
            raise ValueError('PG_REPORT_GROUP_SET')
        result['pg_monitor_status'] = 'FRESH'
        result['last_diagnostics_attempt_utc'] = pg['last_diagnostics_attempt_utc']
        result['diagnostic_summary'] = [
            {k: report.get(k) for k in ('group', 'complete', 'utc', 'wal_bytes',
                                       'database_bytes', 'active_index_jobs',
                                       'active_vacuum_jobs', 'local_financial', 'error')}
            for report in reports]
        result['table_summary'] = [
            {'relation': table['relation'], 'complete': table['complete'],
             'heap_internal_free_bytes': sum(h['approx_free_bytes'] for h in table['heaps']),
             'index_internal_unused_bytes': sum(i.get('internal_unused_page_bytes', 0)
                                                for i in table['indexes']),
             'physical_reclaim_bytes': None}
            for report in reports for table in report.get('tables', [])
        ]
        result['selection'] = reclaim_cycle.select(reports, cfg, policy, signal, now=now)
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
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result['pg_monitor_status'] = 'UNVERIFIED:' + type(exc).__name__
        result['selection'] = {'status': 'DIAGNOSTICS_UNAVAILABLE',
                               'authorized': False, 'candidate': None}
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
