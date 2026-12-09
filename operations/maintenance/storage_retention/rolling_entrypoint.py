"""Sealed generic maintenance controller binding for the independent rolling timer.

Installation is inert. Activation requires independently reviewed protected
policy, restored archives, actual consumer inventory and exact installed bytes.
This controller never creates a retention policy or edits trading services.
"""
from __future__ import annotations

import argparse
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

PACKAGE = Path('/usr/local/libexec/cripta-maintenance/rolling-controller-v2')
CONTROLLER_FILES = tuple('operations/maintenance/'+n for n in (
    'candidate.py', 'host.py', 'release_transaction.py', 'systemd_timer_adapter.py',
    'new_timer_adapter.py', 'storage_retention/rolling_binding.py',
    'storage_retention/rolling_entrypoint.py',
))


def check_package() -> None:
    for directory in (PACKAGE, *PACKAGE.parents):
        st = directory.lstat()
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_gid != 0
                or st.st_mode & 0o022):
            raise RuntimeError('ROLLING_CONTROLLER_DIRECTORY')
    actual = set()
    for path in PACKAGE.rglob('*'):
        st = path.lstat()
        if stat.S_ISDIR(st.st_mode):
            if st.st_uid != 0 or st.st_gid != 0 or st.st_mode & 0o022:
                raise RuntimeError('ROLLING_CONTROLLER_DIRECTORY')
        else:
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_gid != 0
                    or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != 0o444):
                raise RuntimeError('ROLLING_CONTROLLER_FILE')
            actual.add(path.relative_to(PACKAGE).as_posix())
    if actual != set(CONTROLLER_FILES):
        raise RuntimeError('ROLLING_CONTROLLER_FILE_SET')


if __name__ == '__main__' and not __package__:
    if (Path(__file__).resolve() != PACKAGE/CONTROLLER_FILES[-1]
            or not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode):
        raise SystemExit('SEALED_ROLLING_CONTROLLER_REQUIRED')
    check_package()
    sys.path.insert(0, str(PACKAGE))
    __package__ = 'operations.maintenance.storage_retention'

from ..candidate import API, QUALITY, RAIL, SCOPE, prepare  # noqa: E402
from ..host import (  # noqa: E402
    GitHub, global_interlock, mirror_identity, protected_directory, verify_controller,
)
from ..new_timer_adapter import NewTimerAdapter  # noqa: E402
from ..release_transaction import (  # noqa: E402
    Rail, ReleaseBlocked, identity, need, sync_dir, validate,
)
from ..systemd_timer_adapter import Systemctl  # noqa: E402
from .rolling_binding import COMPONENT, ROOT, SPEC, policy  # noqa: E402

UNIT_DIR = Path('/etc/systemd/system')
# Reuse the owner's existing root-only read credential; never provision,
# copy, print, or change its mode. Same repository, same GET-only purpose.
READ_CREDENTIAL = Path('/etc/cripta/release-controller-github.pat')


class RepositoryReadAuthorization(urllib.request.BaseHandler):
    """Add authorization only to the already validated fixed repository GET."""

    def https_request(self, request):
        need(request.get_method() == 'GET'
             and request.full_url.startswith('https://api.github.com'+API+'/')
             and request.host == 'api.github.com', 'ROLLING_GITHUB_AUTH_SCOPE')
        need(not request.has_header('Authorization'), 'ROLLING_GITHUB_AUTH_DUPLICATE')
        request.add_unredirected_header('Authorization', 'Bearer '+read_credential())
        return request


def credential_directory(path: Path) -> None:
    """Accept the actual protected root:cripta directory, not writable by cripta."""
    need(path == Path('/etc/cripta') and path.resolve() == path,
         'ROLLING_GITHUB_AUTH_DIRECTORY')
    protected_directory(path.parent)
    info = path.lstat()
    try:
        group_ok = info.st_gid == 0 or (
            pwd.getpwnam('cripta').pw_gid == info.st_gid != 0)
    except KeyError:
        group_ok = False
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and group_ok
         and stat.S_IMODE(info.st_mode) in (0o700, 0o750),
         'ROLLING_GITHUB_AUTH_DIRECTORY')


def read_credential() -> str:
    """Read the existing credential in memory, never from CLI/environment.

    Missing, insecure, changed or invalid credentials fail closed. HTTP errors
    are handled by the existing GitHub transport; no anonymous retry.
    """
    need(os.geteuid() == os.getegid() == 0, 'ROLLING_GITHUB_AUTH_ACTOR')
    credential_directory(READ_CREDENTIAL.parent)
    try:
        fd = os.open(READ_CREDENTIAL, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            need(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                 and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                 and 0 < info.st_size <= 512, 'ROLLING_GITHUB_AUTH_PERMISSIONS')
            raw = stream.read(513)
        current = READ_CREDENTIAL.lstat()
        need((current.st_dev, current.st_ino, current.st_uid, current.st_gid,
              current.st_mode, current.st_nlink, current.st_size) ==
             (info.st_dev, info.st_ino, info.st_uid, info.st_gid,
              info.st_mode, info.st_nlink, info.st_size), 'ROLLING_GITHUB_AUTH_DRIFT')
        value = raw.decode('ascii').removesuffix('\n')
    except (OSError, UnicodeError):
        raise ReleaseBlocked('ROLLING_GITHUB_AUTH_UNAVAILABLE') from None
    need(re.fullmatch(r'github_pat_[A-Za-z0-9_]{20,490}', value) is not None,
         'ROLLING_GITHUB_AUTH_FORMAT')
    return value


def authenticated_api() -> GitHub:
    # Base transport retains its endpoint allowlist, TLS, no redirect/proxy,
    # response identity, bounds and immutable cache. No new network surface.
    api = GitHub()
    api.opener.add_handler(RepositoryReadAuthorization())
    return api


LEDGER = ROOT/COMPONENT/'rolling-642'
SCRATCH_ROOT = Path('/data/cripta/rolling_retention_scratch')


def provision_ledger() -> None:
    """Empty protected state only, never a policy/consumer proof."""
    protected_directory(LEDGER.parent)
    LEDGER.mkdir(mode=0o755, exist_ok=True)
    protected_directory(LEDGER)
    fd = os.open(LEDGER/'lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        need(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0
             and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o600,
             'ROLLING_LEDGER_LOCK')
        os.fsync(fd)
    finally:
        os.close(fd)
    sync_dir(LEDGER)
    sync_dir(LEDGER.parent)
    SCRATCH_ROOT.mkdir(mode=0o711, exist_ok=True)
    st = SCRATCH_ROOT.lstat()
    need(SCRATCH_ROOT.resolve() == SCRATCH_ROOT and stat.S_ISDIR(st.st_mode)
         and st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o711,
         'ROLLING_SCRATCH_ROOT_IDENTITY')
    sync_dir(SCRATCH_ROOT.parent)


def install(commit: str, pr: int, runs: dict[str, int]) -> dict:
    need(os.geteuid() == os.getegid() == 0, 'ROOT_INSTALL_ACTOR_REQUIRED')
    check_package()
    protected_directory(ROOT)
    protected_directory(UNIT_DIR)
    api = authenticated_api()
    manager = Systemctl()
    with global_interlock(manager):
        with tempfile.TemporaryDirectory(prefix='prepare-', dir=ROOT) as directory:
            stage = Path(directory)/'payload'
            prepared = prepare(api, SPEC, identity(commit), pr, runs, stage)
            proof = json.loads((stage/'SOURCE_PROOF.json').read_text())
            verify_controller(api, proof['tree'], PACKAGE, CONTROLLER_FILES)
            adapter = NewTimerAdapter(policy(stage), UNIT_DIR, manager)
            need(api(f'{API}/git/ref/heads/main')['object']['sha'] == prepared.reviewed_main
                 and mirror_identity() == (prepared.reviewed_main, True), 'MAIN_OR_MIRROR_MOVED')
            result = Rail(ROOT, COMPONENT, adapter).install(stage, prepared.manifest)
            provision_ledger()
            return result


def operate(action: str, commit: str) -> dict:
    need(os.geteuid() == os.getegid() == 0, 'ROOT_INSTALL_ACTOR_REQUIRED')
    check_package()
    protected_directory(ROOT)
    protected_directory(UNIT_DIR)
    dest = ROOT/COMPONENT/'releases'/identity(commit)
    protected_directory(dest)
    adapter = NewTimerAdapter(policy(dest), UNIT_DIR, Systemctl())
    rail = Rail(ROOT, COMPONENT, adapter)
    with global_interlock(adapter.transport):
        if action == 'recover':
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
                need(rail._baseline()['installed'] == commit, 'INSTALLED_GENERATION_MISMATCH')
            return rail.rollback()
        with rail.locked():
            state = rail._baseline()
            need(state['installed'] == commit, 'INSTALLED_GENERATION_MISMATCH')
            validate(dest, state['manifest'], installed=True)
            if action == 'activate':
                provision_ledger()
                preflight = subprocess.run(
                    ['/usr/bin/python3', '-I', '-B', str(dest/'canary_review.py'),
                     '--rolling-check'], capture_output=True, timeout=120, check=True,
                    env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
                check = json.loads(preflight.stdout)
                need(check['status'] == 'CHECK' and check['authorized'] is False
                     and check['installed_sha'] == commit, 'ROLLING_PREFLIGHT_FAILED')
                adapter.activate()
            else:
                need(action == 'deactivate', 'INVALID_ACTION')
                adapter.deactivate(drain_seconds=2160)
            return {'installed': commit, 'action': action, 'loaded_status': 'NOT_EXERCISED'}


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    sub = parser.add_subparsers(dest='action', required=True)
    new = sub.add_parser('install', allow_abbrev=False)
    new.add_argument('commit')
    new.add_argument('pr', type=int)
    for name in ('scope', 'quality', 'transaction', 'retention'):
        new.add_argument(name, type=int)
    for action in ('recover', 'rollback', 'activate', 'deactivate'):
        cmd = sub.add_parser(action, allow_abbrev=False)
        cmd.add_argument('commit')
    args = parser.parse_args()
    try:
        need(Path(__file__).resolve() == PACKAGE/CONTROLLER_FILES[-1]
             and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,
             'SEALED_ROLLING_CONTROLLER_REQUIRED')
        if args.action == 'install':
            result = install(args.commit, args.pr, {SCOPE: args.scope, QUALITY: args.quality,
                RAIL: args.transaction, SPEC.workflow: args.retention})
        else:
            result = operate(args.action, identity(args.commit))
    except (ReleaseBlocked, RuntimeError, OSError, ValueError, KeyError,
            subprocess.SubprocessError) as exc:
        print('ROLLING_MAINTENANCE_BLOCKED='+type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
