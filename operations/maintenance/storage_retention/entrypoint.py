"""Storage-retention binding for the trusted, separately installed host rail.

Run only from the sealed controller package; no direct service invocation or SQL.
The legacy unit and helper pins are the exact observed 8bd45e9 baseline.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

# Isolated script invocation avoids importing from the mutable source checkout.
PACKAGE = Path('/usr/local/libexec/cripta-maintenance/controller-v4')
CONTROLLER_FILES = tuple('operations/maintenance/' + n for n in (
    'candidate.py', 'host.py', 'release_transaction.py', 'systemd_timer_adapter.py',
    'storage_retention/binding.py', 'storage_retention/entrypoint.py',
))


def check_sealed_package(package: Path) -> None:
    # Local trust boundary also applies to offline recovery, before imports.
    # Only the approved host-management actor may place these files.
    def directory(path: Path) -> None:
        st = path.lstat()
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_gid != 0
                or st.st_mode & 0o022):
            raise RuntimeError('CONTROLLER_DIRECTORY_NOT_PROTECTED')
    for parent in (package, *package.parents):
        directory(parent)
    actual = set()
    for path in package.rglob('*'):
        st = path.lstat()
        if stat.S_ISDIR(st.st_mode):
            directory(path)
        else:
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_gid != 0
                    or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != 0o444):
                raise RuntimeError('CONTROLLER_FILE_NOT_SEALED')
            actual.add(path.relative_to(package).as_posix())
    if actual != set(CONTROLLER_FILES):
        raise RuntimeError('CONTROLLER_FILE_SET_MISMATCH')


if __name__ == '__main__' and not __package__:
    if (Path(__file__).resolve() != PACKAGE / CONTROLLER_FILES[-1]
            or not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode):
        raise SystemExit('SEALED_CONTROLLER_REQUIRED')
    check_sealed_package(PACKAGE)
    sys.path.insert(0, str(PACKAGE))
    __package__ = 'operations.maintenance.storage_retention'

from ..candidate import API, QUALITY, RAIL, SCOPE, prepare  # noqa: E402
from ..host import (  # noqa: E402
    GitHub,
    global_interlock,
    mirror_identity,
    protected_bytes,
    protected_directory,
    verify_controller,
)
from ..release_transaction import Rail, ReleaseBlocked, identity, need  # noqa: E402
from ..systemd_timer_adapter import Systemctl, SystemdTimerAdapter  # noqa: E402
from .binding import (  # noqa: E402
    COMPONENT,
    LEGACY_FILES,
    ROOT,
    SERVICE,
    SPEC,
    TIMER,
    policy,
)

UNIT_DIR = Path('/etc/systemd/system')
RUN_UNIT_DIR = Path('/run/systemd/system')
LIBEXEC = Path('/usr/local/libexec')
LEGACY_SERVICE = b'''[Unit]
Description=CRIPTA bounded recomputable market telemetry retention (non-trading)
After=postgresql@16-main.service
Requires=postgresql@16-main.service

[Service]
Type=oneshot
User=postgres
Group=postgres
ExecStart=/usr/bin/python3 -B /usr/local/libexec/cripta-market-source-hot-retention.py --apply --batch-limit 15000
ExecStart=/usr/bin/python3 -B /usr/local/libexec/cripta-native-public-trade-hot-retention.py --apply --batch-limit 15000
ExecStart=/usr/bin/python3 -B /usr/local/libexec/cripta-market-hot-retention.py --apply --batch-limit 5000
TimeoutStartSec=240
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
LockPersonality=true

[Install]
WantedBy=multi-user.target
'''
LEGACY_TIMER = b'''[Unit]
Description=CRIPTA short HOT market retention while Native Source is running
PartOf=cripta-native-public-trade-source.service

[Timer]
OnActiveSec=30s
OnUnitActiveSec=30s
AccuracySec=5s
Unit=cripta-market-hot-retention.service

[Install]
WantedBy=timers.target
'''
LEGACY_COMMIT = '8bd45e9874d6ce811d7261ee152fc2c43729e1b9'
LEGACY_HASHES = (
    '9c86480e221c9c692a941d8d17be2abb7dcf45ae1691d5cbdabe42a48153ff30',
    'd8e71e8fc4cf76651f432c2fefe9b84b153394cfcc235a4942dd52e87b450078',
    '30d7b06cba9e1eb4c5691bb2fdc28dbb074e46442f362b48db64a6849b885f94',
)


def legacy_preflight(libexec: Path = LIBEXEC) -> dict[str, bytes]:
    protected_directory(libexec)
    files = {SERVICE: LEGACY_SERVICE, TIMER: LEGACY_TIMER}
    for name, expected in zip(LEGACY_FILES, LEGACY_HASHES, strict=True):
        data = protected_bytes(libexec / name)
        need(hashlib.sha256(data).hexdigest() == expected, 'LEGACY_HELPER_DRIFT')
        files[name] = data
    return files


def stage_legacy(stage: Path, files: dict[str, bytes]) -> dict:
    need(set(files) == {SERVICE, TIMER, *LEGACY_FILES}, 'LEGACY_ARCHIVE_FILE_SET')
    stage.mkdir(mode=0o700)
    manifest = {'commit': LEGACY_COMMIT, 'files': {}}
    for name, data in files.items():
        with (stage / name).open('xb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        manifest['files'][name] = {'sha256': hashlib.sha256(data).hexdigest(),
                                  'mode': 0o444, 'uid': 0, 'gid': 0}
    return manifest


def checked_main(api: GitHub, expected: str) -> None:
    need(api(f'{API}/git/ref/heads/main')['object']['sha'] == expected, 'MAIN_MOVED')
    need(mirror_identity() == (expected, True), 'SOURCE_MIRROR_NOT_CURRENT_CLEAN')


def install(commit: str, pr: int, runs: dict[str, int]) -> dict:
    need(os.geteuid() == os.getegid() == 0, 'ROOT_INSTALL_ACTOR_REQUIRED')
    protected_directory(ROOT)
    protected_directory(UNIT_DIR)
    protected_directory(RUN_UNIT_DIR)
    api = GitHub()
    manager = Systemctl()
    # No controller, component or source-mirror mutation outside this rail.
    with global_interlock(manager):
        legacy = legacy_preflight()
        # The stage is private, and never used as a Python import path.
        with tempfile.TemporaryDirectory(prefix='prepare-', dir=ROOT) as directory:
            stage = Path(directory) / 'payload'
            prepared = prepare(api, SPEC, identity(commit), pr, runs, stage)
            proof = json.loads((stage / 'SOURCE_PROOF.json').read_text())
            verify_controller(api, proof['tree'], PACKAGE, CONTROLLER_FILES)
            binding = policy(LEGACY_SERVICE, LEGACY_TIMER, stage)
            adapter = SystemdTimerAdapter(binding, UNIT_DIR, RUN_UNIT_DIR, manager)
            checked_main(api, prepared.reviewed_main)
            # Source proof is sealed in the immutable payload by Rail.
            archive = Path(directory) / 'legacy'
            archive_manifest = stage_legacy(archive, legacy)
            return Rail(ROOT, COMPONENT, adapter).install(
                stage, prepared.manifest, initial_archive=(archive, archive_manifest))


def existing_rail(commit: str) -> Rail:
    """Local recovery must work even when GitHub is temporarily unavailable."""
    need(os.geteuid() == os.getegid() == 0, 'ROOT_INSTALL_ACTOR_REQUIRED')
    protected_directory(ROOT)
    check_sealed_package(PACKAGE)
    protected_directory(UNIT_DIR)
    protected_directory(RUN_UNIT_DIR)
    legacy_preflight()
    # The caller selects only an immutable release already in the rail journal.
    stage = ROOT / COMPONENT / 'releases' / identity(commit)
    protected_directory(stage)
    adapter = SystemdTimerAdapter(policy(LEGACY_SERVICE, LEGACY_TIMER, stage),
                                  UNIT_DIR, RUN_UNIT_DIR, Systemctl())
    return Rail(ROOT, COMPONENT, adapter)


def recover_or_rollback(action: str, commit: str) -> dict:
    rail = existing_rail(commit)
    with global_interlock(rail.adapter.transport):
        # Bind the supplied generation to the durable transaction, not arbitrary path input.
        state = rail._state()
        if state['phase'] != 'COMMITTED':
            selected = state.get('target') or state['baseline']['installed']
        else:
            selected = state['installed'] or state.get('previous') or state.get('recovery_commit')
        need(selected == commit, 'RECOVERY_GENERATION_MISMATCH')
        return rail.recover() if action == 'recover' else rail.rollback()


def review_installed(commit: str) -> dict:
    """Read-only review from the verified installed payload, under the existing interlock."""
    rail = existing_rail(commit)
    with global_interlock(rail.adapter.transport), rail.locked():
        state = rail._baseline()
        need(state['installed'] == commit, 'CANARY_GENERATION_MISMATCH')
        from ..release_transaction import validate

        dest = rail.releases / commit
        validate(dest, state['manifest'], installed=True)
        result = subprocess.run(
            ['/usr/bin/python3', '-I', '-B', str(dest / 'canary_review.py'), '--review'],
            check=True, capture_output=True, timeout=240,
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
        )
        report = json.loads(result.stdout)
        need(report.get('status') == 'CANARY_ARCHIVE_DB_REVIEW_PASS'
             and report.get('authorized') is False, 'CANARY_REVIEW_FAILED')
        return report


def apply_canary(commit: str, family: str) -> dict:
    need(family in ('generation', 'capacity'), 'CANARY_FAMILY')
    rail = existing_rail(commit)
    with global_interlock(rail.adapter.transport), rail.locked():
        state = rail._baseline()
        need(state['installed'] == commit, 'CANARY_GENERATION_MISMATCH')
        from ..release_transaction import validate

        dest = rail.releases / commit
        validate(dest, state['manifest'], installed=True)
        result = subprocess.run(
            ['/usr/bin/python3', '-I', '-B', str(dest / 'canary_review.py'),
             '--approved-admission', family],
            capture_output=True, timeout=240,
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
        )
        report = json.loads(result.stdout)
        if result.returncode != 0:
            reason = report.get('reason', 'CANARY_ADMISSION_FAILED')
            need(False, reason if isinstance(reason, str) and reason.isascii()
                 and reason.replace('_', '').isalnum() else 'CANARY_ADMISSION_FAILED')
        need(report.get('phase') == 'BATCH_COMMIT_OBSERVED', 'CANARY_OUTCOME_UNKNOWN')
        return report


def cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    sub = parser.add_subparsers(dest='action', required=True)
    new = sub.add_parser('install', allow_abbrev=False)
    new.add_argument('commit')
    new.add_argument('pr', type=int)
    for name in ('scope', 'quality', 'transaction', 'retention'):
        new.add_argument(name, type=int)
    for name in ('recover', 'rollback', 'review'):
        cmd = sub.add_parser(name, allow_abbrev=False)
        cmd.add_argument('commit')
    canary = sub.add_parser('apply-canary', allow_abbrev=False)
    canary.add_argument('commit')
    canary.add_argument('family', choices=('generation', 'capacity'))
    return parser


def main() -> int:
    args = cli_parser().parse_args()
    try:
        need(Path(__file__).resolve() == PACKAGE / CONTROLLER_FILES[-1]
             and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,
             'SEALED_CONTROLLER_REQUIRED')
        if args.action == 'install':
            result = install(args.commit, args.pr, {SCOPE: args.scope, QUALITY: args.quality,
                RAIL: args.transaction, SPEC.workflow: args.retention})
        elif args.action == 'apply-canary':
            result = apply_canary(identity(args.commit), args.family)
        elif args.action == 'review':
            result = review_installed(identity(args.commit))
        else:
            result = recover_or_rollback(args.action, args.commit)
    except (ReleaseBlocked, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f'MAINTENANCE_BLOCKED={type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
