"""Fixed host binding for new components, reusing the existing maintenance Rail.

This controller is sealed separately from the existing retention controller
whose exact file set remains unchanged. No DB or trading service actuator.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import grp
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

PACKAGE = Path('/usr/local/libexec/cripta-maintenance/first-install-controller-v7')
CONTROLLER_FILES = tuple('operations/maintenance/' + n for n in (
    'candidate.py', 'host.py', 'release_transaction.py', 'systemd_timer_adapter.py',
    'new_timer_adapter.py', 'disk_housekeeping/binding.py',
    'disk_housekeeping/readiness_binding.py', 'disk_housekeeping/pg_diagnostics_binding.py',
    'disk_housekeeping/system_backup_binding.py', 'disk_housekeeping/reclaim_job_binding.py',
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

from ..candidate import API, QUALITY, RAIL, REPOSITORY, SCOPE, Component, prepare  # noqa: E402
from ..host import (  # noqa: E402
    GitHub, global_interlock, mirror_identity, protected_bytes, protected_directory, verify_controller,
)
from ..new_timer_adapter import NewTimerAdapter  # noqa: E402
from ..release_transaction import (  # noqa: E402
    Rail, ReleaseBlocked, identity, need, sync_dir, validate,
)
from ..systemd_timer_adapter import Systemctl  # noqa: E402
from . import binding as disk_binding  # noqa: E402
from . import pg_diagnostics_binding, readiness_binding, reclaim_job_binding, system_backup_binding  # noqa: E402
from .binding import ROOT  # noqa: E402

UNIT_DIR = Path('/etc/systemd/system')
BINDINGS = {'disk_housekeeping': disk_binding, 'disk_reclaim_readiness': readiness_binding,
            'disk_reclaim_pg_diagnostics': pg_diagnostics_binding,
            'system_backup': system_backup_binding, 'disk_reclaim': reclaim_job_binding}


# Keep the rolling controller's deployed seal unchanged; use the same protected
# repository-read contract in this independently sealed generation.
# Reuse the owner's existing root-only read credential; never provision,
# copy, print, or change its mode. Same repository, same GET-only purpose.
READ_CREDENTIAL = Path('/etc/cripta/release-controller-github.pat')


class RepositoryReadAuthorization(urllib.request.BaseHandler):
    """Add authorization only to the already validated fixed repository GET."""

    def https_request(self, request):
        need(request.get_method() == 'GET'
             and request.full_url.startswith('https://api.github.com'+API+'/')
             and request.host == 'api.github.com', 'DISK_GITHUB_AUTH_SCOPE')
        need(not request.has_header('Authorization'), 'DISK_GITHUB_AUTH_DUPLICATE')
        request.add_unredirected_header('Authorization', 'Bearer '+read_credential())
        return request


def credential_directory(path: Path) -> None:
    """Accept the actual protected root:cripta directory, not writable by cripta."""
    need(path == Path('/etc/cripta') and path.resolve() == path,
         'DISK_GITHUB_AUTH_DIRECTORY')
    protected_directory(path.parent)
    info = path.lstat()
    try:
        group_ok = info.st_gid == 0 or (
            pwd.getpwnam('cripta').pw_gid == info.st_gid != 0)
    except KeyError:
        group_ok = False
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and group_ok
         and stat.S_IMODE(info.st_mode) in (0o700, 0o750),
         'DISK_GITHUB_AUTH_DIRECTORY')


def read_credential() -> str:
    """Read the existing credential in memory, never from CLI/environment.

    Missing, insecure, changed or invalid credentials fail closed. HTTP errors
    are handled by the existing GitHub transport; no anonymous retry.
    """
    need(os.geteuid() == os.getegid() == 0, 'DISK_GITHUB_AUTH_ACTOR')
    credential_directory(READ_CREDENTIAL.parent)
    try:
        fd = os.open(READ_CREDENTIAL, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            need(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                 and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                 and 0 < info.st_size <= 512, 'DISK_GITHUB_AUTH_PERMISSIONS')
            raw = stream.read(513)
        current = READ_CREDENTIAL.lstat()
        need((current.st_dev, current.st_ino, current.st_uid, current.st_gid,
              current.st_mode, current.st_nlink, current.st_size) ==
             (info.st_dev, info.st_ino, info.st_uid, info.st_gid,
              info.st_mode, info.st_nlink, info.st_size), 'DISK_GITHUB_AUTH_DRIFT')
        value = raw.decode('ascii').removesuffix('\n')
    except (OSError, UnicodeError):
        raise ReleaseBlocked('DISK_GITHUB_AUTH_UNAVAILABLE') from None
    need(re.fullmatch(r'github_pat_[A-Za-z0-9_]{20,490}', value) is not None,
         'DISK_GITHUB_AUTH_FORMAT')
    return value


def authenticated_api() -> GitHub:
    # Base transport retains its endpoint allowlist, TLS, no redirect/proxy,
    # response identity, bounds and immutable cache. No new network surface.
    api = GitHub()
    api.opener.add_handler(RepositoryReadAuthorization())
    return api



def check_config(config: Path, gid: int) -> None:
    st = config.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_gid == gid
         and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o640,
         'MANAGED_CONFIG_METADATA_MISMATCH')
    need(0 < st.st_size <= 65536, 'MANAGED_CONFIG_SIZE_INVALID')


def provision_config(config: Path, initial: bytes) -> None:
    """Never overwrite operator settings; retained on component rollback."""
    gid = grp.getgrnam('cripta').gr_gid
    st = config.parent.lstat()
    need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and st.st_gid == gid
         and not st.st_mode & 0o022 and config.parent.resolve() == config.parent,
         'MANAGED_CONFIG_PARENT_MISMATCH')
    if config.exists() or config.is_symlink():
        check_config(config, gid)
        return
    need(0 < len(initial) <= 65536, 'MANAGED_CONFIG_SIZE_INVALID')
    with tempfile.NamedTemporaryFile(dir=config.parent, prefix='.disk-housekeeping-',
                                     delete=False) as output:
        temp = Path(output.name)
        try:
            os.fchown(output.fileno(), 0, gid)
            os.fchmod(output.fileno(), 0o640)
            output.write(initial)
            output.flush()
            os.fsync(output.fileno())
            # Atomic create-if-absent; no overwrite even with concurrent admin.
            os.link(temp, config)
        finally:
            temp.unlink()
            sync_dir(config.parent)
    check_config(config, gid)


def checked_main(api: GitHub, expected: str) -> None:
    need(api(f'{API}/git/ref/heads/main')['object']['sha'] == expected, 'MAIN_MOVED')
    need(mirror_identity() == (expected, True), 'SOURCE_MIRROR_NOT_CURRENT_CLEAN')


def seed_reclaim_blobs(api: GitHub, root: Path, spec: Component) -> int:
    """Reuse only content-addressed bytes of the committed sealed baseline.

    Caller holds the existing global interlock. Remote tree, current main,
    merged PR, CI and candidate verification still run unmodified. No cache
    of mutable API responses, no credential access or new persistent writes.
    """
    need(spec.name == 'disk_reclaim', 'BLOB_CACHE_COMPONENT')
    base = root/spec.name
    journal = base/'journal.json'
    current = base/'current'
    fence = base/'deployment.pending'
    need(not os.path.lexists(fence), 'RECOVERY_REQUIRED')
    if not os.path.lexists(journal):
        need(not os.path.lexists(current), 'CURRENT_JOURNAL_MISMATCH')
        return 0
    protected_directory(base)
    need(stat.S_IMODE(journal.lstat().st_mode) == 0o600, 'UNSAFE_JOURNAL')
    state = json.loads(protected_bytes(journal))
    need(state['phase'] == 'COMMITTED', 'RECOVERY_REQUIRED')
    if state['installed'] is None:
        need(not os.path.lexists(current), 'CURRENT_JOURNAL_MISMATCH')
        return 0
    commit = identity(state['installed'])
    need(current.is_symlink() and os.readlink(current) == 'releases/'+commit,
         'CURRENT_JOURNAL_MISMATCH')
    prior = base/'releases'/commit
    protected_directory(prior)
    manifest = state['manifest']
    need(manifest['commit'] == commit, 'BASELINE_MANIFEST_MISMATCH')
    validate(prior, manifest, installed=True)
    proof = json.loads(protected_bytes(prior/'SOURCE_PROOF.json', immutable=True))
    need(proof['repository'] == REPOSITORY and proof['component'] == spec.name
         and proof['commit'] == commit and isinstance(proof['source_blobs'], dict),
         'BLOB_CACHE_SOURCE_PROOF')
    cached = {}
    for source, name in spec.files:
        if source not in proof['source_blobs'] or name not in manifest['files']:
            continue  # newly introduced source/destination: fetch from GitHub
        file = prior/name
        size = file.lstat().st_size
        need(0 < size <= 1024*1024, 'GIT_PAYLOAD_SIZE_LIMIT')
        data = protected_bytes(file, immutable=True)
        sha = hashlib.sha1(f'blob {len(data)}\0'.encode()+data,
                           usedforsecurity=False).hexdigest()
        need(size == len(data) and sha == identity(proof['source_blobs'][source])
             and hashlib.sha256(data).hexdigest() == manifest['files'][name]['sha256'],
             'BLOB_CACHE_DIGEST_MISMATCH')
        cached[f'{API}/git/blobs/{sha}'] = {
            'sha': sha, 'size': size, 'encoding': 'base64',
            'content': base64.b64encode(data).decode('ascii'),
        }
    # No partially verified cache is published if any prior object fails.
    api.cache.update(cached)
    return len(cached)


def install(component: str, commit: str, pr: int, runs: dict[str, int]) -> dict:
    binding = BINDINGS[component]
    need(os.geteuid() == os.getegid() == 0, 'ROOT_INSTALL_ACTOR_REQUIRED')
    protected_directory(ROOT)
    protected_directory(UNIT_DIR)
    api = authenticated_api()
    manager = Systemctl()
    with global_interlock(manager):
        if component == 'disk_reclaim':
            seed_reclaim_blobs(api, ROOT, binding.SPEC)
        legacy = (system_backup_binding.legacy_preflight(UNIT_DIR)
                  if component == 'system_backup' else None)
        with tempfile.TemporaryDirectory(prefix='prepare-', dir=ROOT) as directory:
            stage = Path(directory) / 'payload'
            prepared = prepare(api, binding.SPEC, identity(commit), pr, runs, stage)
            proof = json.loads((stage / 'SOURCE_PROOF.json').read_text())
            verify_controller(api, proof['tree'], PACKAGE, CONTROLLER_FILES)
            checked_main(api, prepared.reviewed_main)
            if component == 'system_backup':
                assert legacy is not None
                backup_adapter = system_backup_binding.BackupTimerAdapter(
                    stage, UNIT_DIR, Path('/run/systemd/system'), manager)
                # Verify idle service and a safe calendar window before provisioning.
                backup_adapter.snapshot()
                system_backup_binding.provision_scratch()
                archive = Path(directory) / 'legacy'
                archive_manifest = system_backup_binding.stage_legacy(archive, legacy)
                return Rail(ROOT, binding.COMPONENT, backup_adapter).install(
                    stage, prepared.manifest, initial_archive=(archive, archive_manifest))
            adapter = NewTimerAdapter(binding.policy(stage), UNIT_DIR, manager)
            # Separate persistent operator config, deliberately not removed by
            # rollback of executable units. No job may start at this stage.
            if component != 'disk_reclaim':
                provision_config(binding.CONFIG, (stage / binding.SETTINGS_FILE).read_bytes())
            return Rail(ROOT, binding.COMPONENT, adapter).install(stage, prepared.manifest)


def installed_rail(component: str, commit: str) -> Rail:
    binding = BINDINGS[component]
    need(os.geteuid() == os.getegid() == 0, 'ROOT_INSTALL_ACTOR_REQUIRED')
    check_package()
    protected_directory(ROOT)
    protected_directory(UNIT_DIR)
    stage = ROOT / binding.COMPONENT / 'releases' / identity(commit)
    protected_directory(stage)
    if component == 'system_backup':
        backup_adapter = system_backup_binding.BackupTimerAdapter(
            stage, UNIT_DIR, Path('/run/systemd/system'), Systemctl())
        return Rail(ROOT, binding.COMPONENT, backup_adapter)
    adapter = NewTimerAdapter(binding.policy(stage), UNIT_DIR, Systemctl())
    rail = Rail(ROOT, binding.COMPONENT, adapter)
    # Read the journal under the lock in the caller before any actuator.
    return rail


def operate(component: str, action: str, commit: str) -> dict:
    binding = BINDINGS[component]
    rail = installed_rail(component, commit)
    adapter = rail.adapter
    need(isinstance(adapter, (NewTimerAdapter, system_backup_binding.BackupTimerAdapter)),
         'COMPONENT_ADAPTER_MISMATCH')
    assert isinstance(adapter, (NewTimerAdapter, system_backup_binding.BackupTimerAdapter))
    if component == 'system_backup':
        need(action in ('recover', 'rollback'), 'BACKUP_TIMER_AUTHORITY_UNCHANGED')
        # Recovery may restore the original unit; prove its original script still matches.
        system_backup_binding.legacy_script()
    if component == 'disk_reclaim':
        need(action in ('recover', 'rollback'), 'MANUAL_SERVICE_NO_TIMER')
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
        need(isinstance(adapter, NewTimerAdapter), 'COMPONENT_ADAPTER_MISMATCH')
        assert isinstance(adapter, NewTimerAdapter)
        with rail.locked():
            state = rail._baseline()
            need(state['installed'] == commit, 'INSTALLED_GENERATION_MISMATCH')
            dest = rail.releases / commit
            validate(dest, state['manifest'], installed=True)
            if action == 'activate':
                check_config(binding.CONFIG, grp.getgrnam('cripta').gr_gid)
                run = subprocess.run(
                    binding.preflight_command(dest), capture_output=True, timeout=20, check=True,
                    env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C'},
                )
                check = json.loads(run.stdout)
                need(check.get('status') == 'CHECK' and check.get('authorized') is False,
                     'MONITOR_PREFLIGHT_FAILED')
                adapter.activate()
            else:
                need(action == 'deactivate', 'INVALID_ACTION')
                adapter.deactivate(drain_seconds=120)
            return {'installed': commit, 'action': action, 'authorized': False,
                    'loaded_status': 'NOT_EXERCISED'}


def backup_control(action: str, commit: str, digest: str) -> dict:
    rail = installed_rail('system_backup', commit)
    adapter = rail.adapter
    assert isinstance(adapter, system_backup_binding.BackupTimerAdapter)
    with global_interlock(adapter.transport), rail.locked():
        state = rail._baseline()
        need(state['installed'] == commit, 'INSTALLED_GENERATION_MISMATCH')
        dest = rail.releases / commit
        validate(dest, state['manifest'], installed=True)
    # The sealed job independently verifies the journal and takes the same
    # interlocks. Do not hold them across this subprocess.
    result = subprocess.run(
        ['/usr/bin/python3', '-I', '-S', '-B', str(dest/system_backup_binding.JOB),
         action, digest], check=False, capture_output=True, timeout=90,
        env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'},
    )
    value = json.loads(result.stdout)
    if result.returncode != 0:
        reason = value.get('reason', 'BACKUP_CONTROL_FAILED')
        need(False, reason if isinstance(reason, str) and reason.isascii()
             and reason.replace('_', '').isalnum() else 'BACKUP_CONTROL_FAILED')
    return value


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--component', choices=tuple(BINDINGS), required=True)
    sub = parser.add_subparsers(dest='action', required=True)
    new = sub.add_parser('install', allow_abbrev=False)
    new.add_argument('commit')
    new.add_argument('pr', type=int)
    for name in ('scope', 'quality', 'transaction', 'disk'):
        new.add_argument(name, type=int)
    for action in ('recover', 'rollback', 'activate', 'deactivate'):
        cmd = sub.add_parser(action, allow_abbrev=False)
        cmd.add_argument('commit')
    for action in ('review-backup', 'authorize-backup', 'start-backup', 'cancel-backup'):
        cmd = sub.add_parser(action, allow_abbrev=False)
        cmd.add_argument('commit')
        cmd.add_argument('digest')
    args = parser.parse_args()
    try:
        need(Path(__file__).resolve() == PACKAGE / CONTROLLER_FILES[-1]
             and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,
             'SEALED_CONTROLLER_REQUIRED')
        if args.action == 'install':
            result = install(args.component, args.commit, args.pr, {
                SCOPE: args.scope, QUALITY: args.quality, RAIL: args.transaction,
                BINDINGS[args.component].SPEC.workflow: args.disk})
        elif args.action.endswith('-backup'):
            need(args.component == 'system_backup', 'BACKUP_COMPONENT_REQUIRED')
            result = backup_control(args.action.removesuffix('-backup'),
                                    identity(args.commit), args.digest)
        else:
            result = operate(args.component, args.action, identity(args.commit))
    except (ReleaseBlocked, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f'MAINTENANCE_BLOCKED={type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
