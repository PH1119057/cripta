"""Bounded periodic read-only storage monitor; no cleanup or DB mutations."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

if __package__:
    from . import audit
else:
    import audit  # type: ignore[no-redef]

STATE_DIR = Path('/var/lib/cripta/disk_housekeeping')
CONFIG = Path('/etc/cripta/disk-housekeeping.json')
LIMIT = 2 * 1024 * 1024
SAMPLE = 'latest.json'
DETAIL = 'diagnostics.json'
FILES = (SAMPLE, DETAIL)


def read_state(directory: Path, name: str) -> dict[str, Any] | None:
    if name not in FILES:
        raise ValueError('INVALID_STATE_NAME')
    try:
        fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as source:
        st = os.fstat(source.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or st.st_nlink != 1 or st.st_mode & 0o077):
            raise ValueError('UNSAFE_STATE_FILE')
        raw = source.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('STATE_TOO_LARGE')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('INVALID_STATE')
    return data


def atomic_state(directory: Path, name: str, payload: dict[str, Any], dirfd: int) -> None:
    if name not in FILES:
        raise ValueError('INVALID_STATE_NAME')
    raw = (json.dumps(payload, sort_keys=True, allow_nan=False) + '\n').encode()
    if len(raw) > LIMIT:
        raise ValueError('STATE_TOO_LARGE')
    # A previous interrupted invocation may have left only this exact temp file.
    tmp = directory / (name + '.new')
    try:
        st = tmp.lstat()
    except FileNotFoundError:
        pass
    else:
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or st.st_nlink != 1 or st.st_mode & 0o077):
            raise ValueError('UNSAFE_STATE_TEMP')
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as output:
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())
    os.replace(tmp, directory / name)
    os.fsync(dirfd)


def age(now: datetime, value: str) -> float:
    then = datetime.fromisoformat(value)
    if then.utcoffset() is None:
        raise ValueError('STATE_TIME_NOT_UTC_AWARE')
    seconds = (now - then).total_seconds()
    if seconds < 0:
        raise ValueError('STATE_TIME_REVERSED')
    return seconds


def sample(cfg: dict[str, Any], now: datetime, prior: dict[str, Any] | None,
           measure: Callable[[str], dict[str, Any]] = audit.filesystem) -> dict[str, Any]:
    result: dict[str, Any] = {'schema_version': 1, 'utc': now.isoformat(),
                              'mode': 'READ_ONLY_MONITOR', 'system_ssd_settings': cfg,
                              'filesystems': [measure('/'), measure('/data/cripta')]}
    old = None
    growth = None
    if prior is not None:
        if prior['schema_version'] != 1 or prior['mode'] != 'READ_ONLY_MONITOR':
            raise ValueError('INVALID_PREVIOUS_SAMPLE')
        elapsed = age(now, prior['utc'])
        old = next((x for x in prior['filesystems'] if x['path'] == '/'), None)
        if 60 <= elapsed <= 31 * 86400:
            result['trend'] = audit.trend(prior, result)
            growth = next((x['consumption_bytes_per_day'] for x in result['trend']
                           if x['path'] == '/'), None)
    root = result['filesystems'][0]
    root['system_policy'] = audit.system_policy(root, cfg, old, growth)
    state = root['system_policy']['state']
    root['level'] = ('CRITICAL' if state in ('CRITICAL', 'EMERGENCY') else
                     'WARNING' if state == 'MAINTENANCE' else root['level'])
    return result


def diagnostics(config: Path) -> dict[str, Any]:
    # Exact sibling executable, no shell or user-controlled commands. Audit uses
    # the existing read-only PG actor, bounded queries and bounded path scans.
    run = subprocess.run(
        [sys.executable, '-B', str(Path(__file__).with_name('audit.py')),
         '--config', str(config)], capture_output=True, timeout=45, check=False,
    )
    if len(run.stdout) > LIMIT or run.returncode != 0:
        raise ValueError('DIAGNOSTICS_FAILED')
    report = json.loads(run.stdout)
    if (not isinstance(report, dict) or report.get('mode') != 'READ_ONLY'
            or report.get('errors')):
        raise ValueError('DIAGNOSTICS_INVALID')
    return report


def cycle(directory: Path, config: Path, *, now: datetime | None = None,
          measure: Callable[[str], dict[str, Any]] = audit.filesystem,
          collect: Callable[[Path], dict[str, Any]] = diagnostics) -> dict[str, Any]:
    cfg = audit.load_settings(config)
    now = now or datetime.now(UTC)
    dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(dirfd)
        if st.st_uid != os.geteuid() or st.st_mode & 0o027:
            raise ValueError('UNSAFE_STATE_DIRECTORY')
        fcntl.flock(dirfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prior = read_state(directory, SAMPLE)
        if prior and prior.get('system_ssd_settings') == cfg and (
                age(now, prior['utc']) < cfg['monitoring_interval_seconds']):
            return {'status': 'NOT_DUE', 'authorized': False}
        result = sample(cfg, now, prior, measure)
        previous_diagnostic = prior.get('last_diagnostics_attempt_utc') if prior else None
        prior_requested = (prior['filesystems'][0].get('system_policy', {}).get(
            'maintenance_requested', False) if prior else False)
        requested = result['filesystems'][0]['system_policy']['maintenance_requested']
        due = (previous_diagnostic is None
               or age(now, previous_diagnostic) >= cfg['diagnostics_interval_seconds']
               or (requested and not prior_requested))
        result['last_diagnostics_attempt_utc'] = previous_diagnostic
        result['diagnostics_status'] = prior.get('diagnostics_status', 'NOT_RUN') if prior else 'NOT_RUN'
        # Never overwrite the last successful detailed snapshot with a failure.
        if due:
            result['last_diagnostics_attempt_utc'] = now.isoformat()
            try:
                report = collect(config)
                if report.get('system_ssd_settings') != cfg:
                    raise ValueError('CONFIG_CHANGED_DURING_SAMPLE')
                read_state(directory, DETAIL)  # validate existing destination
                atomic_state(directory, DETAIL, report, dirfd)
                result['diagnostics_status'] = 'SUCCESS'
            except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
                result['diagnostics_status'] = 'FAILED'
        atomic_state(directory, SAMPLE, result, dirfd)
        return {'status': 'SAMPLED', 'sample': result, 'authorized': False}
    finally:
        os.close(dirfd)


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument('--config', type=Path, default=CONFIG)
    parser.add_argument('--check', action='store_true', help='read-only sample; no state or DB writes')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('run as unprivileged cripta actor')
    try:
        if args.check:
            result = {'status': 'CHECK', 'authorized': False,
                      'sample': sample(audit.load_settings(args.config), datetime.now(UTC), None)}
        else:
            result = cycle(STATE_DIR, args.config)
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        print(json.dumps({'status': 'FAILED', 'error': type(exc).__name__,
                          'authorized': False}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return int(result.get('sample', {}).get('diagnostics_status') == 'FAILED')


if __name__ == '__main__':
    raise SystemExit(main())
