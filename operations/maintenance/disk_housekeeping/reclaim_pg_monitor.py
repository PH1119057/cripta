"""Native postgres systemd actor: bounded physical diagnostics, no DDL."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import pwd
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import audit  # type: ignore[no-redef]
    import monitor  # type: ignore[no-redef]
    import reclaim_cycle  # type: ignore[no-redef]
    import reclaim_diagnostics  # type: ignore[no-redef]
else:
    from . import audit, monitor, reclaim_cycle, reclaim_diagnostics

STATE = Path('/var/lib/cripta-reclaim-pg-diagnostics')
CREDENTIALS = Path('/run/credentials/cripta-disk-reclaim-pg-diagnostics.service')
DISK_CONFIG = Path('/etc/cripta/disk-housekeeping.json')
RECLAIM_CONFIG = Path('/etc/cripta/disk-reclaim-readiness.json')


def configs(disk: Path, reclaim: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    cfg = audit.load_settings(disk)
    with reclaim.open('rb') as handle:
        raw = handle.read(65537)
    if len(raw) > 65536:
        raise ValueError('RECLAIM_CONFIG_TOO_LARGE')
    policy = reclaim_cycle.validate_policy(json.loads(raw))
    return cfg, policy


def cycle(cfg: dict[str, Any], policy: dict[str, Any], previous: dict[str, Any] | None,
          *, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    current = audit.filesystem('/')
    old = previous or {}
    same = old.get('system_ssd_settings') == cfg and old.get('policy') == policy
    prior = old.get('root') if same else None
    current['system_policy'] = audit.system_policy(current, cfg, prior)
    requested = current['system_policy']['maintenance_requested']
    last = old.get('last_diagnostics_attempt_utc') if same else None
    elapsed = (now-datetime.fromisoformat(last)).total_seconds() if last else None
    due = (elapsed is None or elapsed < 0 or elapsed >= policy['diagnostics_interval_seconds']
           or (requested and not old.get('requested')))
    reports = old.get('reports', []) if same else []
    if due:
        last = now.isoformat()
        reports = []
        for group in ('market', 'native_private'):
            try:
                reports.append(reclaim_diagnostics.production_collect(group))
            except Exception as exc:
                # Record sanitized typed failure, never pretend diagnostics passed.
                reports.append({'group': group, 'complete': False, 'authorized': False,
                                'mode': 'READ_ONLY_PHYSICAL_DIAGNOSTICS',
                                'error': type(exc).__name__})
    return {'schema_version': 1, 'utc': datetime.now(UTC).isoformat(),
            'mode': 'READ_ONLY_PG_RECLAIM_MONITOR', 'authorized': False,
            'root': current, 'requested': requested,
            'system_ssd_settings': cfg, 'policy': policy,
            'last_diagnostics_attempt_utc': last, 'reports': reports,
            'diagnostics_complete': (len(reports) == 2
                                     and all(r.get('complete') is True for r in reports))}


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        if args.check:
            # Installer-side config preflight only; no DB calls as root.
            if os.geteuid() != 0:
                raise ValueError('INSTALLER_CHECK_ACTOR_REQUIRED')
            for path in (DISK_CONFIG, RECLAIM_CONFIG):
                st = path.lstat()
                if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
                    raise ValueError('CONFIG_METADATA_UNTRUSTED')
            configs(DISK_CONFIG, RECLAIM_CONFIG)
            print(json.dumps({'status': 'CHECK', 'authorized': False}))
            return 0
        uid = pwd.getpwnam('postgres').pw_uid
        if os.geteuid() != uid or uid == 0:
            raise ValueError('EXACT_POSTGRES_ACTOR_REQUIRED')
        if os.environ.get('CREDENTIALS_DIRECTORY') != str(CREDENTIALS):
            raise ValueError('SYSTEMD_CREDENTIAL_DIRECTORY_MISMATCH')
        cfg, policy = configs(CREDENTIALS/'disk-settings', CREDENTIALS/'reclaim-settings')
        fd = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            st = os.fstat(fd)
            if st.st_uid != uid or stat.S_IMODE(st.st_mode) != 0o750:
                raise ValueError('STATE_DIRECTORY_UNTRUSTED')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            prior = monitor.read_state(STATE, monitor.SAMPLE)
            result = cycle(cfg, policy, prior)
            monitor.atomic_state(STATE, monitor.SAMPLE, result, fd)
        finally:
            os.close(fd)
        print(json.dumps({'status': 'SAMPLED', 'authorized': False, 'utc': result['utc'],
                          'diagnostics_complete': result['diagnostics_complete']}))
        # Partial measurements are explicitly visible in snapshot and logs.
        return int(not result['diagnostics_complete'])
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        print(json.dumps({'status': 'FAILED', 'authorized': False,
                          'error': type(exc).__name__}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
