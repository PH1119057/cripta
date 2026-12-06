"""Fixed host binding for new components, reusing the existing maintenance Rail.

This controller is sealed separately from the existing retention controller
whose exact file set remains unchanged. No DB or trading service actuator.
"""
from __future__ import annotations

import argparse
import grp
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

PACKAGE = Path('/usr/local/libexec/cripta-maintenance/first-install-controller')
CONTROLLER_FILES = tuple('operations/maintenance/' + n for n in (
    'candidate.py', 'host.py', 'release_transaction.py', 'systemd_timer_adapter.py',
    'new_timer_adapter.py', 'disk_housekeeping/binding.py',
    'disk_housekeeping/entrypoint.py',
))


def check_package() -> None:
    for directory in (PACKAGE, *PACKAGE.parents):
        st = directory.lstat()
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_gid != 0
                or st.st_mode & 0o022):
            raise RuntimeError('CONTROLLER_DIRECTORY_NOT_PROTECTED')
    actual = set()
    for path in PACKAGE.rglob('*'):
        st = path.lstat()
        if stat.S_ISDIR(st.st_mode):
            if st.st_uid != 0 or st.st_gid != 0 or st.st_mode & 0o022:
                raise RuntimeError('CONTROLLER_DIRECTORY_NOT_PROTECTED')
        else:
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_gid != 0
                    or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != 0o444):
                raise RuntimeError('CONTROLLER_FILE_NOT_SEALED')
            actual.add(path.relative_to(PACKAGE).as_posix())
    if actual != set(CONTROLLER_FILES):
        raise RuntimeError('CONTROLLER_FILE_SET_MISMATCH')


if __name__ == '__main__' and not __package__:
    if (Path(__file__).resolve() != PACKAGE / CONTROLLER_FILES[-1]
            or not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode):
        raise SystemExit('SEALED_CONTROLLER_REQUIRED')
    check_package()
    sys.path.insert(0, str(PACKAGE))
    __package__ = 'operations.maintenance.disk_housekeeping'

from ..candidate import API, QUALITY, RAIL, SCOPE, prepare  # noqa: E402
from ..host import (  # noqa: E402
    GitHub, global_interlock, mirror_identity, protected_directory, verify_controller,
)
from ..new_timer_adapter import NewTimerAdapter  # noqa: E402
from ..release_transaction import (  # noqa: E402
    Rail, ReleaseBlocked, identity, need, sync_dir, validate,
)
from ..systemd_timer_adapter import Systemctl  # noqa: E402
from .binding import COMPONENT, ROOT, SPEC, policy  # noqa: E402

UNIT_DIR = Path('/etc/systemd/system')
CONFIG = Path('/etc/cripta/disk-housekeeping.json')


def check_config(gid: int) -> None:
    st = CONFIG.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_gid == gid
         and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o640,
         'MANAGED_CONFIG_METADATA_MISMATCH')
    need(0 < st.st_size <= 65536, 'MANAGED_CONFIG_SIZE_INVALID')


def provision_config(initial: bytes) -> None:
    """Never overwrite operator settings; retained on component rollback."""
    gid = grp.getgrnam('cripta').gr_gid
    st = CONFIG.parent.lstat()
    need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and st.st_gid == gid
         and not st.st_mode & 0o022 and CONFIG.parent.resolve() == CONFIG.parent,
         'MANAGED_CONFIG_PARENT_MISMATCH')
    if CONFIG.exists() or CONFIG.is_symlink():
        check_config(gid)
        return
    need(0 < len(initial) <= 65536, 'MANAGED_CONFIG_SIZE_INVALID')
    with tempfile.NamedTemporaryFile(dir=CONFIG.parent, prefix='.disk-housekeeping-',
                                     delete=False) as output:
        temp = Path(output.name)
        try:
            os.fchown(output.fileno(), 0, gid)
            os.fchmod(output.fileno(), 0o640)
            output.write(initial)
            output.flush()
            os.fsync(output.fileno())
            # Atomic create-if-absent; no overwrite even with concurrent admin.
            os.link(temp, CONFIG)
        finally:
            temp.unlink()
            sync_dir(CONFIG.parent)
    check_config(gid)


def checked_main(api: GitHub, expected: str) -> None:
    need(api(f'{API}/git/ref/heads/main')['object']['sha'] == expected, 'MAIN_MOVED')
    need(mirror_identity() == (expected, True), 'SOURCE_MIRROR_NOT_CURRENT_CLEAN')


def install(commit: str, pr: int, runs: dict[str, int]) -> dict:
    need(os.geteuid() == os.getegid() == 0, 'ROOT_INSTALL_ACTOR_REQUIRED')
    protected_directory(ROOT)
    protected_directory(UNIT_DIR)
    api = GitHub()
    manager = Systemctl()
    with global_interlock(manager):
        with tempfile.TemporaryDirectory(prefix='prepare-', dir=ROOT) as directory:
            stage = Path(directory) / 'payload'
            prepared = prepare(api, SPEC, identity(commit), pr, runs, stage)
            proof = json.loads((stage / 'SOURCE_PROOF.json').read_text())
            verify_controller(api, proof['tree'], PACKAGE, CONTROLLER_FILES)
            adapter = NewTimerAdapter(policy(stage), UNIT_DIR, manager)
            checked_main(api, prepared.reviewed_main)
            # Separate persistent operator config, deliberately not removed by
            # rollback of executable units. No job may start at this stage.
            provision_config((stage / 'settings.json').read_bytes())
            return Rail(ROOT, COMPONENT, adapter).install(stage, prepared.manifest)


def installed_rail(commit: str) -> Rail:
    need(os.geteuid() == os.getegid() == 0, 'ROOT_INSTALL_ACTOR_REQUIRED')
    check_package()
    protected_directory(ROOT)
    protected_directory(UNIT_DIR)
    stage = ROOT / COMPONENT / 'releases' / identity(commit)
    protected_directory(stage)
    rail = Rail(ROOT, COMPONENT, NewTimerAdapter(policy(stage), UNIT_DIR, Systemctl()))
    # Read the journal under the lock in the caller before any actuator.
    return rail


def operate(action: str, commit: str) -> dict:
    rail = installed_rail(commit)
    adapter = rail.adapter
    need(isinstance(adapter, NewTimerAdapter), 'COMPONENT_ADAPTER_MISMATCH')
    assert isinstance(adapter, NewTimerAdapter)
    with global_interlock(adapter.transport):
        if action == 'recover':
            # A pending transaction can refer to the target or its baseline.
            with rail.locked():
                state = rail._state()
                selected = (state.get('target') or state['baseline']['installed']
                            if state['phase'] != 'COMMITTED' else
                            state['installed'] or state.get('recovery_commit')
                            or state.get('previous'))
                need(selected == commit, 'RECOVERY_GENERATION_MISMATCH')
            return rail.recover()
        if action == 'rollback':
            with rail.locked():
                state = rail._baseline()
                need(state['installed'] == commit, 'INSTALLED_GENERATION_MISMATCH')
            return rail.rollback()
        with rail.locked():
            state = rail._baseline()
            need(state['installed'] == commit, 'INSTALLED_GENERATION_MISMATCH')
            dest = rail.releases / commit
            validate(dest, state['manifest'], installed=True)
            if action == 'activate':
                check_config(grp.getgrnam('cripta').gr_gid)
                run = subprocess.run(
                    ['/usr/sbin/runuser', '-u', 'cripta', '--', '/usr/bin/python3',
                     '-B', str(dest / 'monitor.py'), '--check', '--config', str(CONFIG)],
                    capture_output=True, timeout=20, check=True,
                    env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C'},
                )
                check = json.loads(run.stdout)
                need(check.get('status') == 'CHECK' and check.get('authorized') is False,
                     'MONITOR_PREFLIGHT_FAILED')
                adapter.activate()
            else:
                need(action == 'deactivate', 'INVALID_ACTION')
                adapter.deactivate()
            return {'installed': commit, 'action': action, 'authorized': False,
                    'loaded_status': 'NOT_EXERCISED'}


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    sub = parser.add_subparsers(dest='action', required=True)
    new = sub.add_parser('install', allow_abbrev=False)
    new.add_argument('commit')
    new.add_argument('pr', type=int)
    for name in ('scope', 'quality', 'transaction', 'disk'):
        new.add_argument(name, type=int)
    for action in ('recover', 'rollback', 'activate', 'deactivate'):
        cmd = sub.add_parser(action, allow_abbrev=False)
        cmd.add_argument('commit')
    args = parser.parse_args()
    try:
        need(Path(__file__).resolve() == PACKAGE / CONTROLLER_FILES[-1]
             and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,
             'SEALED_CONTROLLER_REQUIRED')
        if args.action == 'install':
            result = install(args.commit, args.pr, {SCOPE: args.scope, QUALITY: args.quality,
                RAIL: args.transaction, SPEC.workflow: args.disk})
        else:
            result = operate(args.action, identity(args.commit))
    except (ReleaseBlocked, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f'MAINTENANCE_BLOCKED={type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
