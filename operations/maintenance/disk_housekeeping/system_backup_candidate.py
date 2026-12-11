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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path('/data/cripta/backups/system')
PG = Path('/usr/lib/postgresql/16/bin')
FILES = ('cripta.pgdump', 'globals.sql', 'project.tar.gz', 'configuration.tar.gz')
STAMP = re.compile(r'20[0-9]{6}T[0-9]{6}Z')
MIN_RESERVE = 3 * 1024**3
MAX_REHEARSAL_SECONDS = 10800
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


def directory_matches(path: Path, fd: int) -> bool:
    try:
        current = path.lstat()
        pinned = os.fstat(fd)
        return (stat.S_ISDIR(current.st_mode) and path.resolve(strict=True) == path
                and (current.st_dev, current.st_ino) == (pinned.st_dev, pinned.st_ino))
    except OSError:
        return False


@contextmanager
def pinned_directory(path: Path) -> Iterator[int]:
    before = path.lstat()
    need(stat.S_ISDIR(before.st_mode) and path.resolve(strict=True) == path,
         'BACKUP_DIRECTORY_IDENTITY')
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        actual = os.fstat(fd)
        need((actual.st_dev, actual.st_ino) == (before.st_dev, before.st_ino)
             and directory_matches(path, fd), 'BACKUP_DIRECTORY_DRIFT')
        yield fd
    finally:
        os.close(fd)


def fd_path(fd: int) -> Path:
    return Path('/proc/self/fd')/str(fd)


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
                reserve: int, space_check: Callable[[], None] | None = None) -> None:
    """Fixed caller commands, private output, bounded disk and time."""
    need(reserve >= MIN_RESERVE, 'BACKUP_RESERVE_REQUIRED')
    if space_check is not None:
        space_check()
    with destination.open('xb') as output:
        os.fchmod(output.fileno(), 0o600)
        with subprocess.Popen(args, env=ENV, stdin=subprocess.DEVNULL, stdout=output,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                while proc.poll() is None:
                    if space_check is not None:
                        space_check()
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
    if space_check is not None:
        space_check()



# Exact project roots for the reviewed automatic backup. No whole component
# store, source history, report store, arbitrary filesystem, or wildcard.
PROJECT_SOURCE = frozenset({
    'operations', 'src', 'production', 'config', 'docs', 'scripts', 'tests',
    '.github', 'research/server', 'README.md', 'AGENTS.md', 'pyproject.toml',
    'uv.lock', '.python-version', '.gitignore', '.gitattributes',
})
PROJECT_FIXED = frozenset({
    'srv/cripta/runtime/current', 'srv/cripta/dashboard-ui/current',
    'srv/cripta/source_checkout/operations', 'srv/cripta/source_checkout/src',
    'srv/cripta/source_checkout/config', 'srv/cripta/source_checkout/pyproject.toml',
})
PROJECT_RELEASE = re.compile(
    r'srv/cripta/(?:runtime|dashboard-ui|components/[a-z0-9_]+)/releases/[0-9a-f]{40}')
PROJECT_DEPENDENCY = re.compile(r'srv/cripta/components/dependencies/[0-9a-f]{64}')
PROJECT_MARKER = re.compile(r'srv/cripta/components/[a-z0-9_]+/COMPONENT_INSTALLED_COMMIT')
MAINTENANCE_ROOT = 'usr/local/libexec/cripta-maintenance'
MAINTENANCE_COMPONENTS = frozenset({
    'disk_housekeeping', 'disk_reclaim', 'disk_reclaim_pg_diagnostics',
    'disk_reclaim_readiness', 'rolling_state_retention', 'storage_retention', 'system_backup',
})
PROJECT_MAINTENANCE = re.compile(
    MAINTENANCE_ROOT + '/(?:' + '|'.join(sorted(MAINTENANCE_COMPONENTS))
    + r')/(?:current|journal\.json|releases/[0-9a-f]{40})')
# Exact currently needed management and release rails. Older controller
# generations and unrelated root scripts are not a blanket backup scope.
PROJECT_MANAGEMENT_FILES = frozenset({
    'usr/local/libexec/cripta-real-service-broker/real_service_broker.py',
    'usr/local/libexec/cripta-release-controller/cripta-release-controller',
    'usr/local/libexec/cripta-release-controller/release_controller_gate.py',
    'usr/local/libexec/cripta-release-controller/release_controller_github.py',
})
_CONTROLLER_COMMON = frozenset('operations/maintenance/'+n for n in (
    'candidate.py', 'host.py', 'release_transaction.py', 'systemd_timer_adapter.py',
    'new_timer_adapter.py',
))
_DISK_CONTROLLER = _CONTROLLER_COMMON | frozenset(
    'operations/maintenance/disk_housekeeping/'+n for n in (
        'binding.py', 'entrypoint.py', 'pg_diagnostics_binding.py',
        'readiness_binding.py', 'reclaim_job_binding.py', 'system_backup_binding.py',
    ))
_ROLLING_CONTROLLER = _CONTROLLER_COMMON | frozenset(
    'operations/maintenance/storage_retention/'+n for n in (
        'rolling_binding.py', 'rolling_entrypoint.py',
    ))
PROJECT_MANAGEMENT_PACKAGES = {
    MAINTENANCE_ROOT+'/first-install-controller-v7': _DISK_CONTROLLER,
    MAINTENANCE_ROOT+'/first-install-controller-v8': _DISK_CONTROLLER,
    MAINTENANCE_ROOT+'/rolling-controller-v2': _ROLLING_CONTROLLER,
}
EXIT_ROOT = 'srv/cripta/components/exit'
EXIT_CONTROLLER = EXIT_ROOT+'/releases/.owner-controller-849-v3'
EXIT_SUPPORT = re.compile(
    EXIT_ROOT+r'/(?:rollback/(?:\.input-)?[0-9a-f]{40}'
    r'|releases/\.unit-binding-[0-9a-f]{40}'
    r'|releases/\.owner-controller-849-v3|journal/exit-only-[0-9a-f]{40}-v3\.jsonl)')
EXIT_MODULES = frozenset('component_release_exit_'+name+'.py' for name in (
    'legacy_prepare', 'new_install', 'owner_preflight', 'process_readback',
    'rollback_attestation', 'root_bootstrap', 'signed_preflight', 'transition',
    'unit_binding', 'unit_spec',
))
MARKET_ROOT = 'srv/cripta/components/market_source'
MARKET_CONTROLLER = MARKET_ROOT+'/.owner-controller-865-recovery-v2'
MARKET_HELPERS = MARKET_ROOT+'/.owner-controller-865-v2'
MARKET_RECOVERY_FILE = 'component_release_market_source_recovery_v2_865.py'
MARKET_HELPER_FILES = frozenset({
    'component_release_market_source_stage.py',
    'component_release_market_source_transition.py',
})
MARKET_SUPPORT = re.compile(
    MARKET_ROOT+r'/(?:\.owner-controller-865-(?:v2|recovery-v2)'
    r'|rollback/old-unit-[0-9a-f]{64}\.service'
    r'|journal/market-source-recovery-[0-9a-f]{40}\.jsonl)')
RELEASE_STATE = 'var/lib/cripta/release'
RELEASE_STATE_FILES = frozenset(RELEASE_STATE+'/'+n for n in (
    'INSTALLED_COMMIT', 'DASHBOARD_UI_COMMIT', 'DASHBOARD_UI_DEPLOY.json',
    'GATEWAY_COMPONENT_DEPLOY.json', 'MANAGEMENT_CONTROLLER_DEPLOY.json',
))
GATEWAY_ROOT = 'srv/cripta/components/gateway'
GATEWAY_MANIFEST = 'GATEWAY_COMPONENT_MANIFEST.json'
GATEWAY_RETAINED = 'GATEWAY_RETAINED_DEPLOY.json'
GATEWAY_DEPLOY = RELEASE_STATE+'/GATEWAY_COMPONENT_DEPLOY.json'
GATEWAY_UNITS = {
    'etc/systemd/system/cripta-dashboard.service': 'dashboard_unit_sha256',
    'etc/systemd/system/cripta-gateway-prearm@.service': 'prearm_unit_sha256',
}
PROJECT_REPORT = re.compile(r'srv/cripta-share/reports/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*')


def checked_project_inventory(paths: list[str]) -> tuple[str, ...]:
    need(isinstance(paths, list) and 0 < len(paths) <= 512
         and all(isinstance(n, str) for n in paths)
         and len(set(paths)) == len(paths), 'BACKUP_PROJECT_INVENTORY')
    for name in paths:
        need(name == Path(name).as_posix() and not name.startswith('/')
             and all(p not in ('..', '.') for p in Path(name).parts)
             and '\\x00' not in name
             and (name in PROJECT_FIXED or PROJECT_RELEASE.fullmatch(name) is not None
                  or PROJECT_DEPENDENCY.fullmatch(name) is not None
                  or PROJECT_MARKER.fullmatch(name) is not None
                  or PROJECT_MAINTENANCE.fullmatch(name) is not None
                  or name in PROJECT_MANAGEMENT_FILES or name in PROJECT_MANAGEMENT_PACKAGES
                  or name in RELEASE_STATE_FILES
                  or EXIT_SUPPORT.fullmatch(name) is not None
                  or MARKET_SUPPORT.fullmatch(name) is not None
                  or (name.startswith('srv/cripta/source_checkout/') and name.removeprefix(
                      'srv/cripta/source_checkout/') in PROJECT_SOURCE)
                  or PROJECT_REPORT.fullmatch(name) is not None),
             'BACKUP_PROJECT_PATH')
    need(PROJECT_FIXED <= set(paths)
         and any(PROJECT_DEPENDENCY.fullmatch(n) for n in paths)
         and any(n.startswith('srv/cripta/components/') and PROJECT_RELEASE.fullmatch(n)
                 for n in paths), 'BACKUP_PROJECT_REQUIRED_MISSING')
    need(not any(b.startswith(a+'/') for a in paths for b in paths if a != b),
         'BACKUP_PROJECT_OVERLAP')
    need(all(any(r.startswith(n.removesuffix('/COMPONENT_INSTALLED_COMMIT')+'/releases/')
                     and PROJECT_RELEASE.fullmatch(r) is not None for r in paths)
             for n in paths if PROJECT_MARKER.fullmatch(n) is not None),
         'BACKUP_PROJECT_COMPONENT_MARKER_SCOPE')
    return tuple(sorted(paths))


def project_metadata_bytes(path: Path) -> bytes:
    """Bound and bind component metadata without executing archived code."""
    with open_regular(path) as stream:
        before = os.fstat(stream.fileno())
        raw = stream.read(1024**2+1)
        need(0 < len(raw) <= 1024**2
             and identity(before) == identity(os.fstat(stream.fileno()))
             == identity(path.lstat()), 'BACKUP_PROJECT_COMPONENT_METADATA_DRIFT')
    return raw


def project_exit_legacy_metadata(root: Path, paths: list[str], selected: str, *,
                                 deadline: float) -> dict[str, str]:
    """Close the existing legacy Exit v3 rollback chain without running it.

    The loaded unit chooses the release, not a historical directory listing.
    The protected journal binds original and corrected unit bytes. No generic
    rollback-directory or historical controller allowlist is granted.
    """
    marker = root/selected/'EXIT_COMPONENT_PREPARED.json'
    if not marker.exists() and not marker.is_symlink():
        return {}
    need(re.fullmatch(EXIT_ROOT+r'/releases/[0-9a-f]{40}', selected) is not None,
         'BACKUP_EXIT_SELECTED_IDENTITY')
    names = set(checked_project_inventory(paths))
    commit = Path(selected).name
    binding = EXIT_ROOT+'/releases/.unit-binding-'+commit
    journal = EXIT_ROOT+'/journal/exit-only-'+commit+'-v3.jsonl'
    old = [n for n in names if re.fullmatch(EXIT_ROOT+r'/rollback/[0-9a-f]{40}', n)]
    need(len(old) == 1, 'BACKUP_EXIT_ROLLBACK_COVERAGE')
    previous = Path(old[0]).name
    inputs = EXIT_ROOT+'/rollback/.input-'+previous
    need({selected, binding, journal, EXIT_CONTROLLER, inputs} <= names,
         'BACKUP_EXIT_ROLLBACK_COVERAGE')
    group = (root/EXIT_ROOT/'releases').lstat().st_gid
    out: dict[str, str] = {}

    def protected(path: Path, mode: int, gid: int, *, directory: bool = False) -> None:
        st = path.lstat()
        need(path.resolve(strict=True) == path and st.st_uid == os.geteuid()
             and st.st_gid == gid and stat.S_IMODE(st.st_mode) == mode
             and (stat.S_ISDIR(st.st_mode) if directory else
                  stat.S_ISREG(st.st_mode) and st.st_nlink == 1),
             'BACKUP_EXIT_PROTECTED_METADATA')

    def read(path: Path, mode: int = 0o640, gid: int = group) -> bytes:
        protected(path, mode, gid)
        data = project_metadata_bytes(path)
        out[path.relative_to(root).as_posix()] = hashlib.sha256(data).hexdigest()
        return data

    def record(path: Path, mode: int = 0o640, gid: int = group) -> dict[str, Any]:
        value = json.loads(read(path, mode, gid))
        need(isinstance(value, dict), 'BACKUP_EXIT_RECORD')
        return value

    for name in (binding, EXIT_CONTROLLER, old[0], inputs):
        protected(root/name, 0o750, group, directory=True)
    protected((root/journal).parent, 0o700, os.getegid(), directory=True)
    need({p.name for p in (root/binding).iterdir()}
         == {'UNIT_BINDING_PREPARED.json', 'pinned_exit_corrected.service'}
         and {p.name for p in (root/inputs).iterdir()}
         == {'INPUT_SNAPSHOT.json', 'legacy_runtime.tar', 'legacy_unit.service'}
         and {p.name for p in (root/old[0]).iterdir()}
         == {'.venv', 'INSTALLED_COMMIT', 'OLD_EXIT_ROLLBACK_CANDIDATE.json',
             'legacy_exit_pinned.service', 'operations', 'src'},
         'BACKUP_EXIT_ROLLBACK_FILE_SET')
    controller = root/EXIT_CONTROLLER
    need({p.name for p in controller.iterdir()} == EXIT_MODULES | {'SOURCE_MANIFEST.json'},
         'BACKUP_EXIT_CONTROLLER_FILE_SET')
    sealed = record(controller/'SOURCE_MANIFEST.json', 0o600, os.getegid())
    files = sealed.get('files')
    need(sealed.get('schema') == 'EXIT_ONLY_ROOT_OWNER_V1'
         and sealed.get('component') == 'EXIT'
         and sealed.get('authorized_scope') == 'UNIT_CUTOVER_NO_ARM_NO_DB_WRITES'
         and re.fullmatch(r'[0-9a-f]{40}', str(sealed.get('source_commit'))) is not None
         and isinstance(files, dict) and set(files) == EXIT_MODULES,
         'BACKUP_EXIT_CONTROLLER_MANIFEST')
    for name in sorted(EXIT_MODULES):
        path = controller/name
        need(hashlib.sha256(read(path, 0o640, os.getegid())).hexdigest() == files[name],
             'BACKUP_EXIT_CONTROLLER_DIGEST')
    events = [json.loads(line) for line in read(root/journal, 0o600, os.getegid()).splitlines()]
    need(bool(events) and all(isinstance(row, dict) for row in events)
         and events[0].get('phase') == 'BASELINE'
         and events[-1].get('phase') == 'ACCEPTANCE_PENDING'
         and all(row.get('unit') == 'cripta-universal-exit-consumer.service'
                 for row in events), 'BACKUP_EXIT_JOURNAL_PHASE')
    prepared = record(marker)
    bound = record(root/binding/'UNIT_BINDING_PREPARED.json')
    candidate = record(root/old[0]/'OLD_EXIT_ROLLBACK_CANDIDATE.json')
    snapshot = record(root/inputs/'INPUT_SNAPSHOT.json')
    original = hashlib.sha256(read(root/inputs/'legacy_unit.service')).hexdigest()
    corrected = hashlib.sha256(read(root/binding/'pinned_exit_corrected.service')).hexdigest()
    pinned = hashlib.sha256(read(root/old[0]/'legacy_exit_pinned.service')).hexdigest()
    installed = root/old[0]/'INSTALLED_COMMIT'
    protected(installed, 0o640, group)
    need(read(installed).strip() == previous.encode()
         and prepared.get('source_commit') == bound.get('component_source_commit') == commit
         and re.fullmatch(r'[0-9a-f]{64}', str(prepared.get('payload_sha256'))) is not None
         and re.fullmatch(r'[0-9a-f]{64}', str(prepared.get('archive_sha256'))) is not None
         and prepared.get('payload_sha256') == bound.get('component_payload_sha256')
         and prepared.get('archive_sha256') == bound.get('component_archive_sha256')
         and candidate.get('source_commit') == snapshot.get('source_commit') == previous
         and original == events[0].get('old_sha256') == snapshot.get('systemd_unit_sha256')
         == candidate.get('source_unit_sha256') == bound.get('original_installed_unit_sha256')
         and corrected == events[0].get('new_sha256') == bound.get('corrected_unit_sha256')
         == prepared.get('unit_sha256') and pinned == candidate.get('pinned_unit_sha256'),
         'BACKUP_EXIT_ROLLBACK_DIGEST')
    archive = root/inputs/'legacy_runtime.tar'
    protected(archive, 0o640, group)
    with open_regular(archive) as stream:
        before = os.fstat(stream.fileno())
        digest = hashlib.sha256()
        while block := stream.read(1024**2):
            need(time.monotonic() < deadline, 'BACKUP_EXIT_ARCHIVE_DEADLINE')
            digest.update(block)
        need(identity(before) == identity(os.fstat(stream.fileno())) == identity(archive.lstat())
             and before.st_size == snapshot.get('archive_bytes')
             and digest.hexdigest() == snapshot.get('archive_sha256')
             == candidate.get('input_archive_sha256'), 'BACKUP_EXIT_ARCHIVE_DIGEST')
    out[archive.relative_to(root).as_posix()] = digest.hexdigest()
    return out


def project_selected_predecessor(root: Path, paths: list[str], selected: str) -> dict[str, str]:
    """Check the immediate sealed predecessor of the selected component only.

    Historical manifests do not recursively impose retention of all releases.
    The two reviewed legacy contracts use different predecessor fields.
    """
    match = re.fullmatch(
        r'(srv/cripta/components/(entry_observer|runtime_recovery_supervisor))'
        r'/releases/([0-9a-f]{40})', selected)
    if match is None:
        return {}
    prefix, component, commit = match.groups()
    relative = selected+'/COMPONENT_MANIFEST.json'
    raw = project_metadata_bytes(root/relative)
    record = json.loads(raw)
    need(isinstance(record, dict) and record.get('source_commit') == commit,
         'BACKUP_PREDECESSOR_SELECTION')
    if component == 'entry_observer':
        need(record.get('schema') == 'ENTRY_OBSERVER_COMPONENT_SEALED_RECOVERY_V1',
             'BACKUP_PREDECESSOR_CONTRACT')
        previous = record.get('previous_component_commit')
        expected = record.get('previous_manifest_sha256')
    else:
        need(record.get('schema') == 1 and record.get('rollback') == 'SEALED_PREDECESSOR',
             'BACKUP_PREDECESSOR_CONTRACT')
        previous = record.get('baseline_commit')
        expected = record.get('prior_manifest_sha256')
    need(isinstance(previous, str) and re.fullmatch(r'[0-9a-f]{40}', previous)
         is not None and previous != commit and isinstance(expected, str)
         and re.fullmatch(r'[0-9a-f]{64}', expected) is not None,
         'BACKUP_PREDECESSOR_IDENTITY')
    prior = prefix+'/releases/'+str(previous)
    need(selected in paths and prior in paths, 'BACKUP_PREDECESSOR_COVERAGE')
    prior_manifest = prior+'/COMPONENT_MANIFEST.json'
    digest = hashlib.sha256(project_metadata_bytes(root/prior_manifest)).hexdigest()
    need(digest == expected, 'BACKUP_PREDECESSOR_DIGEST')
    out = {relative: hashlib.sha256(raw).hexdigest(), prior_manifest: digest}
    if component == 'entry_observer':
        unit = prior+'/pinned_observer.service'
        digest = hashlib.sha256(project_metadata_bytes(root/unit)).hexdigest()
        need(digest == record.get('previous_pinned_unit_sha256'),
             'BACKUP_PREDECESSOR_UNIT_DIGEST')
        out[unit] = digest
    return out


def project_market_recovery_metadata(root: Path, paths: list[str], selected: str) -> dict[str, str]:
    """Bind the current Market Source recovery-v2 chain; no controller execution."""
    need(re.fullmatch(MARKET_ROOT+r'/releases/[0-9a-f]{40}', selected) is not None,
         'BACKUP_MARKET_SELECTION')
    commit = Path(selected).name
    names = set(checked_project_inventory(paths))
    group = (root/MARKET_ROOT).lstat().st_gid
    out: dict[str, str] = {}

    def protected(path: Path, mode: int, gid: int, *, directory: bool = False) -> None:
        st = path.lstat()
        need(path.resolve(strict=True) == path and st.st_uid == os.geteuid()
             and st.st_gid == gid and stat.S_IMODE(st.st_mode) == mode
             and (stat.S_ISDIR(st.st_mode) if directory else
                  stat.S_ISREG(st.st_mode) and st.st_nlink == 1),
             'BACKUP_MARKET_PROTECTED_METADATA')

    def read(name: str, mode: int = 0o440, gid: int = group) -> bytes:
        path = root/name
        protected(path, mode, gid)
        raw = project_metadata_bytes(path)
        out[name] = hashlib.sha256(raw).hexdigest()
        return raw

    def record(name: str, mode: int = 0o440, gid: int = group) -> dict[str, Any]:
        value = json.loads(read(name, mode, gid))
        need(isinstance(value, dict), 'BACKUP_MARKET_RECORD')
        return value

    for name in (MARKET_ROOT, MARKET_ROOT+'/releases', MARKET_ROOT+'/rollback',
                 MARKET_ROOT+'/journal'):
        protected(root/name, 0o750, group, directory=True)
    manifest = record(selected+'/COMPONENT_SOURCE_MANIFEST.json')
    previous = manifest.get('rollback_source_commit')
    need(manifest.get('schema') == 'MARKET_SOURCE_COMPONENT_865_RECOVERY_V2'
         and manifest.get('source_commit') == commit and isinstance(previous, str)
         and re.fullmatch(r'[0-9a-f]{40}', previous) is not None and previous != commit,
         'BACKUP_MARKET_PREDECESSOR')
    prior = MARKET_ROOT+'/releases/'+str(previous)
    journal = MARKET_ROOT+'/journal/market-source-recovery-'+commit+'.jsonl'
    need({selected, prior, MARKET_CONTROLLER, MARKET_HELPERS, journal} <= names,
         'BACKUP_MARKET_ROLLBACK_COVERAGE')
    prior_manifest = record(prior+'/COMPONENT_SOURCE_MANIFEST.json')
    old = read(prior+'/pinned-market-source.service')
    old_sha = hashlib.sha256(old).hexdigest()
    rollback = MARKET_ROOT+'/rollback/old-unit-'+old_sha+'.service'
    need(rollback in names, 'BACKUP_MARKET_ROLLBACK_COVERAGE')
    need(prior_manifest.get('source_commit') == previous
         and prior_manifest.get('candidate_unit_sha256') == old_sha
         and read(rollback, 0o440, os.getegid()) == old
         and hashlib.sha256(read(selected+'/pinned-market-source.service')).hexdigest()
         == manifest.get('candidate_unit_sha256'), 'BACKUP_MARKET_UNIT_DIGEST')
    for name, expected_files in (
        (MARKET_CONTROLLER, {MARKET_RECOVERY_FILE, 'RECOVERY_MANIFEST.json'}),
        (MARKET_HELPERS, MARKET_HELPER_FILES | {'SOURCE_MANIFEST.json'}),
    ):
        protected(root/name, 0o550, group, directory=True)
        need({p.name for p in (root/name).iterdir()} == expected_files,
             'BACKUP_MARKET_CONTROLLER_SCOPE')
    seal = record(MARKET_CONTROLLER+'/RECOVERY_MANIFEST.json', 0o400, os.getegid())
    need(seal.get('schema') == 'MARKET_SOURCE_RECOVERY_CONTROLLER_865_V2'
         and seal.get('payload_commit') == commit
         and seal.get('controller_commit') == manifest.get('controller_commit')
         and seal.get('receipt_sha256') == manifest.get('candidate_receipt_sha256')
         and hashlib.sha256(read(MARKET_CONTROLLER+'/'+MARKET_RECOVERY_FILE)).hexdigest()
         == seal.get('controller_sha256'), 'BACKUP_MARKET_CONTROLLER_DIGEST')
    helpers = record(MARKET_HELPERS+'/SOURCE_MANIFEST.json', 0o400, os.getegid())
    files = helpers.get('files')
    need(helpers.get('schema') == 'MARKET_SOURCE_ROOT_CONTROLLER_865_V2'
         and re.fullmatch(r'[0-9a-f]{40}', str(helpers.get('source_commit'))) is not None
         and isinstance(files, dict) and set(files) == MARKET_HELPER_FILES,
         'BACKUP_MARKET_CONTROLLER_SCOPE')
    for name in sorted(MARKET_HELPER_FILES):
        need(hashlib.sha256(read(MARKET_HELPERS+'/'+name)).hexdigest() == files[name],
             'BACKUP_MARKET_CONTROLLER_DIGEST')
    events = [json.loads(line) for line in read(journal, 0o600, os.getegid()).splitlines()]
    need(bool(events) and all(isinstance(row, dict) for row in events)
         and [row.get('phase') for row in events] == [
             'COMPATIBILITY_REQUESTED', 'COMPATIBILITY_VERIFIED', 'CONTAINED_BASELINE',
             'UNIT_REPLACEMENT_REQUESTED', 'NEW_START_REQUESTED', 'ACCEPTED'],
         'BACKUP_MARKET_JOURNAL_PHASE')
    return out


def project_sealed_record(raw: bytes) -> dict[str, Any]:
    row = json.loads(raw)
    need(isinstance(row, dict), 'BACKUP_PROJECT_SEAL_FORMAT')
    canonical = json.dumps({k: v for k, v in row.items() if k != 'seal_sha256'},
                           sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()
    need(row.get('seal_sha256') == hashlib.sha256(canonical).hexdigest(),
         'BACKUP_PROJECT_SEAL_DIGEST')
    return row


def project_release_state_metadata(root: Path, names: tuple[str, ...]) -> dict[str, str]:
    """Archive the exact permanent release selectors, not all release history."""
    state = root/RELEASE_STATE
    if (not state.exists() and not state.is_symlink()
            and not RELEASE_STATE_FILES.intersection(names) and root != Path('/')):
        return {}
    st = state.lstat()
    need(state.resolve(strict=True) == state and stat.S_ISDIR(st.st_mode)
         and st.st_uid == os.geteuid() and not st.st_mode & 0o022,
         'BACKUP_RELEASE_STATE_DIRECTORY')
    need(RELEASE_STATE_FILES <= set(names), 'BACKUP_RELEASE_STATE_COVERAGE')
    records = {}
    out = {}
    for name in sorted(RELEASE_STATE_FILES):
        path = root/name
        info = path.lstat()
        need(path.resolve(strict=True) == path and info.st_uid == os.geteuid()
             and info.st_gid == st.st_gid and stat.S_IMODE(info.st_mode) == 0o640,
             'BACKUP_RELEASE_STATE_METADATA')
        raw = project_metadata_bytes(path)
        records[Path(name).name] = raw
        out[name] = hashlib.sha256(raw).hexdigest()
    for prefix, marker in (('runtime', 'INSTALLED_COMMIT'),
                           ('dashboard-ui', 'DASHBOARD_UI_COMMIT')):
        base = 'srv/cripta/'+prefix
        commit = records[marker].strip()
        need(re.fullmatch(rb'[0-9a-f]{40}', commit) is not None,
             'BACKUP_RELEASE_STATE_COMMIT')
        selected = base+'/releases/'+commit.decode('ascii')
        need(selected in names and (root/base/'current').resolve(strict=True) == root/selected,
             'BACKUP_RELEASE_STATE_SELECTION')
    dashboard = json.loads(records['DASHBOARD_UI_DEPLOY.json'])
    need(isinstance(dashboard, dict) and dashboard.get('dashboard_ui_commit')
         == records['DASHBOARD_UI_COMMIT'].strip().decode('ascii'),
         'BACKUP_RELEASE_STATE_DASHBOARD')
    previous = dashboard.get('previous_dashboard_ui_commit')
    need(isinstance(previous, str) and re.fullmatch(r'[0-9a-f]{40}', previous) is not None
         and 'srv/cripta/dashboard-ui/releases/'+previous in names,
         'BACKUP_RELEASE_STATE_DASHBOARD_PREDECESSOR')
    management = project_sealed_record(records['MANAGEMENT_CONTROLLER_DEPLOY.json'])
    need(management.get('schema_version') == 2
         and re.fullmatch(r'[0-9a-f]{40}',
                          str(management.get('management_controller_commit'))) is not None,
         'BACKUP_RELEASE_STATE_MANAGEMENT')
    gateway = project_sealed_record(records['GATEWAY_COMPONENT_DEPLOY.json'])
    selected_commit = gateway.get('component_commit')
    need(isinstance(selected_commit, str)
         and re.fullmatch(r'[0-9a-f]{40}', selected_commit) is not None
         and gateway.get('loaded_path') == '/'+GATEWAY_ROOT+'/releases/'+selected_commit
         and GATEWAY_ROOT+'/releases/'+selected_commit in names,
         'BACKUP_RELEASE_STATE_GATEWAY')
    return out


def project_gateway_metadata(root: Path, paths: list[str], config: list[str],
                             selected: str) -> dict[str, str]:
    """The current shared-dependency Gateway requires its retained sealed deploy.

    Verify existing bytes, never execute a restored controller or replay an order.
    """
    need(re.fullmatch(GATEWAY_ROOT+r'/releases/[0-9a-f]{40}', selected) is not None,
         'BACKUP_GATEWAY_SELECTION')
    commit = Path(selected).name
    names = set(checked_project_inventory(paths))
    out: dict[str, str] = {}
    group = (root/GATEWAY_ROOT).lstat().st_gid

    def read(name: str, mode: int | None = 0o440) -> bytes:
        path = root/name
        info = path.lstat()
        need(path.resolve(strict=True) == path and info.st_uid == os.geteuid()
             and (mode is None or (stat.S_IMODE(info.st_mode) == mode
                                   and info.st_gid == group)),
             'BACKUP_GATEWAY_METADATA')
        raw = project_metadata_bytes(path)
        out[name] = hashlib.sha256(raw).hexdigest()
        return raw

    need({selected, GATEWAY_DEPLOY} <= names and set(GATEWAY_UNITS) <= set(config),
         'BACKUP_GATEWAY_COVERAGE')
    manifest = project_sealed_record(read(selected+'/'+GATEWAY_MANIFEST))
    deploy = project_sealed_record(read(GATEWAY_DEPLOY, 0o640))
    previous = manifest.get('prior_component_commit')
    dependency = manifest.get('dependency_digest')
    need(manifest.get('schema') == 'CRIPTA_GATEWAY_COMPONENT_V1'
         and manifest.get('source_commit') == commit
         and isinstance(previous, str) and re.fullmatch(r'[0-9a-f]{40}', previous) is not None
         and previous != commit and isinstance(dependency, str)
         and re.fullmatch(r'[0-9a-f]{64}', dependency) is not None,
         'BACKUP_GATEWAY_MANIFEST')
    prior = GATEWAY_ROOT+'/releases/'+str(previous)
    dependency_path = 'srv/cripta/components/dependencies/'+str(dependency)
    need({prior, dependency_path} <= names, 'BACKUP_GATEWAY_COVERAGE')
    need(manifest.get('dependency_origin') == '/'+dependency_path
         and manifest.get('dependency_fingerprint') == dependency
         and deploy.get('schema') == 'CRIPTA_GATEWAY_DEPENDENCY_DEPLOY_V3'
         and deploy.get('component_commit') == commit
         and deploy.get('loaded_path') == '/'+selected
         and deploy.get('manifest_sha256') == out[selected+'/'+GATEWAY_MANIFEST]
         and deploy.get('dependency_digest') == dependency
         and deploy.get('global_cohort') == manifest.get('global_cohort'),
         'BACKUP_GATEWAY_DEPLOY')
    retained = project_sealed_record(read(selected+'/'+GATEWAY_RETAINED))
    prior_manifest = project_sealed_record(read(prior+'/'+GATEWAY_MANIFEST))
    need(out[prior+'/'+GATEWAY_MANIFEST] == manifest.get('retained_manifest_sha256')
         and out[selected+'/'+GATEWAY_RETAINED] == manifest.get('retained_deploy_sha256')
         == deploy.get('retained_deploy_sha256')
         and prior_manifest.get('schema') == 'CRIPTA_GATEWAY_COMPONENT_V1'
         and prior_manifest.get('source_commit') == previous
         and retained.get('schema') == 'CRIPTA_GATEWAY_DEPLOY_V2'
         and retained.get('component_commit') == previous
         and retained.get('loaded_path') == '/'+prior
         and retained.get('manifest_sha256') == out[prior+'/'+GATEWAY_MANIFEST],
         'BACKUP_GATEWAY_RETAINED_DIGEST')
    for name, field in GATEWAY_UNITS.items():
        need(hashlib.sha256(read(name, None)).hexdigest() == deploy.get(field),
             'BACKUP_GATEWAY_UNIT_DIGEST')
    operator = selected+'/operations/infrastructure/gateway_prearm_operator.py'
    need(hashlib.sha256(read(operator)).hexdigest() == deploy.get('operator_sha256'),
         'BACKUP_GATEWAY_OPERATOR_DIGEST')
    return out


def project_parent_names(paths: list[str]) -> tuple[str, ...]:
    """Explicit ancestor entries only; never recurse into ancestor siblings."""
    names = checked_project_inventory(paths)
    parents = {p.as_posix() for n in names for p in Path(n).parents if p != Path('.')}
    return tuple(sorted(parents))


def project_tar_arguments(paths: list[str]) -> list[str]:
    names = checked_project_inventory(paths)
    return ['--hard-dereference', '--no-recursion', *project_parent_names(paths),
            '--recursion', '--', *names]


def project_component_metadata(root: Path, names: tuple[str, ...]) -> dict[str, str]:
    """Retain existing component selection markers and explicit shared dependency
    references. Other release-manifest formats retain their existing checks.
    """
    out: dict[str, str] = {}
    releases = [n for n in names if n.startswith('srv/cripta/components/')
                and PROJECT_RELEASE.fullmatch(n) is not None]
    for name in releases:
        relative = name+'/COMPONENT_MANIFEST.json'
        manifest = root/relative
        if manifest.exists() or manifest.is_symlink():
            raw = project_metadata_bytes(manifest)
            record = json.loads(raw)
            need(isinstance(record, dict), 'BACKUP_PROJECT_COMPONENT_MANIFEST')
            if 'dependency_digest' in record:
                digest = record['dependency_digest']
                need(isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest)
                     is not None and 'srv/cripta/components/dependencies/'+digest in names,
                     'BACKUP_PROJECT_COMPONENT_DEPENDENCY_COVERAGE')
            out[relative] = hashlib.sha256(raw).hexdigest()
    for prefix in sorted({n.split('/releases/', 1)[0] for n in releases}):
        relative = prefix+'/COMPONENT_INSTALLED_COMMIT'
        marker = root/relative
        if marker.exists() or marker.is_symlink():
            need(relative in names, 'BACKUP_PROJECT_COMPONENT_MARKER_COVERAGE')
            raw = project_metadata_bytes(marker)
            commit = raw.strip()
            need(re.fullmatch(rb'[0-9a-f]{40}', commit) is not None
                 and prefix+'/releases/'+commit.decode('ascii') in names,
                 'BACKUP_PROJECT_COMPONENT_MARKER_CLOSURE')
            out[relative] = hashlib.sha256(raw).hexdigest()
    return out


def project_management_metadata(root: Path, names: tuple[str, ...]) -> dict[str, str]:
    """Bind protected host management inputs, not arbitrary /usr/local content."""
    out = {}

    def protected(path: Path, *, directory: bool = False, sealed: bool = False) -> None:
        st = path.lstat()
        need(path.resolve(strict=True) == path and st.st_uid == os.geteuid()
             and st.st_gid == os.getegid() and not st.st_mode & 0o022
             and (stat.S_ISDIR(st.st_mode) if directory else
                  stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
             and (not sealed or stat.S_IMODE(st.st_mode) == 0o444),
             'BACKUP_MANAGEMENT_METADATA')

    def record(path: Path, *, sealed: bool = False) -> None:
        protected(path, sealed=sealed)
        out[path.relative_to(root).as_posix()] = hashlib.sha256(
            project_metadata_bytes(path)).hexdigest()

    for name in sorted(PROJECT_MANAGEMENT_FILES | set(PROJECT_MANAGEMENT_PACKAGES)):
        path = root/name
        if not path.exists() and not path.is_symlink():
            continue
        need(name in names, 'BACKUP_MANAGEMENT_COVERAGE')
        if name in PROJECT_MANAGEMENT_FILES:
            protected(path.parent, directory=True)
            record(path)
            continue
        protected(path, directory=True)
        expected = PROJECT_MANAGEMENT_PACKAGES[name]
        directories = {p.as_posix() for item in expected
                       for p in Path(item).parents if p != Path('.')}
        actual = set()
        for child in path.rglob('*'):
            relative = child.relative_to(path).as_posix()
            if child.is_dir() and not child.is_symlink():
                need(relative in directories, 'BACKUP_MANAGEMENT_PACKAGE_SCOPE')
                protected(child, directory=True)
                continue
            need(relative in expected, 'BACKUP_MANAGEMENT_PACKAGE_SCOPE')
            actual.add(relative)
            record(child, sealed=True)
        need(actual == expected, 'BACKUP_MANAGEMENT_PACKAGE_SCOPE')
    return out


def project_maintenance_metadata(root: Path, names: tuple[str, ...]) -> dict[str, str]:
    """Cover the selected maintenance releases and their durable rollback roots.

    Only committed installation journals and their exact referenced releases
    belong here. Never capture deployment fences, active claims or all history.
    """
    base = root/MAINTENANCE_ROOT
    if not base.exists() and not base.is_symlink():
        return {}
    need(base.resolve(strict=True) == base and base.is_dir(),
         'BACKUP_MAINTENANCE_ROOT_IDENTITY')
    entries = sorted(base.iterdir())
    need(len(entries) <= 128, 'BACKUP_MAINTENANCE_INVENTORY_LIMIT')
    out: dict[str, str] = {}
    for component in entries:
        current = component/'current'
        if not current.exists() and not current.is_symlink():
            if component.name in MAINTENANCE_COMPONENTS:
                need(not any(p.exists() or p.is_symlink() for p in (
                    component/'journal.json', component/'deployment.pending')),
                    'BACKUP_MAINTENANCE_SELECTION_MISSING')
            continue
        need(component.name in MAINTENANCE_COMPONENTS
             and component.resolve(strict=True) == component and current.is_symlink(),
             'BACKUP_MAINTENANCE_COMPONENT_SCOPE')
        prefix = component.relative_to(root).as_posix()
        relative = prefix+'/journal.json'
        need(prefix+'/current' in names and relative in names,
             'BACKUP_MAINTENANCE_SELECTION_COVERAGE')
        fence = component/'deployment.pending'
        need(not fence.exists() and not fence.is_symlink(),
             'BACKUP_MAINTENANCE_DEPLOYMENT_PENDING')
        journal = root/relative
        st = journal.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
             and st.st_gid == os.getegid() and stat.S_IMODE(st.st_mode) == 0o600,
             'BACKUP_MAINTENANCE_JOURNAL_IDENTITY')
        raw = project_metadata_bytes(journal)
        record = json.loads(raw)
        need(isinstance(record, dict) and record.get('phase') == 'COMMITTED',
             'BACKUP_MAINTENANCE_JOURNAL_PHASE')
        selected = record.get('installed')
        need(isinstance(selected, str) and re.fullmatch(r'[0-9a-f]{40}', selected) is not None
             and os.readlink(current) == 'releases/'+selected
             and isinstance(record.get('manifest'), dict)
             and record['manifest'].get('commit') == selected,
             'BACKUP_MAINTENANCE_SELECTION_DRIFT')
        refs = [selected]
        previous = record.get('previous')
        if previous is not None:
            need(isinstance(previous, str) and re.fullmatch(r'[0-9a-f]{40}', previous) is not None
                 and isinstance(record.get('previous_manifest'), dict)
                 and record['previous_manifest'].get('commit') == previous,
                 'BACKUP_MAINTENANCE_ROLLBACK_IDENTITY')
            refs.append(previous)
        initial = record.get('initial_archive')
        if initial is not None:
            need(isinstance(initial, dict) and isinstance(initial.get('commit'), str)
                 and re.fullmatch(r'[0-9a-f]{40}', initial['commit']) is not None,
                 'BACKUP_MAINTENANCE_ROLLBACK_IDENTITY')
            refs.append(initial['commit'])
        need(all(prefix+'/releases/'+commit in names for commit in refs),
             'BACKUP_MAINTENANCE_ROLLBACK_COVERAGE')
        out[relative] = hashlib.sha256(raw).hexdigest()
    return out


def project_snapshot(root: Path, paths: list[str]) -> dict[str, tuple[int, ...] | str]:
    """Check named source identities and current-link closure, without following
    a link to an unlisted archive root. Root-reviewed policy owns report scope.
    """
    names = checked_project_inventory(paths)
    out: dict[str, tuple[int, ...] | str] = {}
    for name in names:
        path = root/name
        st = path.lstat()
        need(path.parent.resolve(strict=True) == path.parent, 'BACKUP_PROJECT_PARENT_LINK')
        if (name in ('srv/cripta/runtime/current', 'srv/cripta/dashboard-ui/current')
                or (PROJECT_MAINTENANCE.fullmatch(name) is not None and name.endswith('/current'))):
            need(stat.S_ISLNK(st.st_mode), 'BACKUP_PROJECT_CURRENT_LINK')
            target = path.resolve(strict=True)
            expected = name.removesuffix('/current')+'/releases/'
            relative = target.relative_to(root).as_posix()
            need(relative.startswith(expected) and relative in names
                 and (PROJECT_RELEASE.fullmatch(relative) is not None
                      or PROJECT_MAINTENANCE.fullmatch(relative) is not None),
                 'BACKUP_PROJECT_CURRENT_CLOSURE')
            out[name] = os.readlink(path)
        else:
            need(path.resolve(strict=True) == path
                 and (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)),
                 'BACKUP_PROJECT_SOURCE_IDENTITY')
            if (PROJECT_RELEASE.fullmatch(name) or PROJECT_DEPENDENCY.fullmatch(name)
                    or (PROJECT_MAINTENANCE.fullmatch(name) and '/releases/' in name)):
                need(stat.S_ISDIR(st.st_mode), 'BACKUP_PROJECT_RELEASE_NOT_DIRECTORY')
            # A directory's mtime may legitimately change while services run.
            # Bind the directory identity; file capture and restore check bytes.
            out[name] = (st.st_dev, st.st_ino, st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))
    for name in project_parent_names(paths):
        path = root/name
        st = path.lstat()
        need(stat.S_ISDIR(st.st_mode) and path.resolve(strict=True) == path,
             'BACKUP_PROJECT_PARENT_IDENTITY')
        out[name] = (st.st_dev, st.st_ino, st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))
    out.update(project_release_state_metadata(root, names))
    out.update(project_component_metadata(root, names))
    out.update(project_maintenance_metadata(root, names))
    out.update(project_management_metadata(root, names))
    return out


def project_internal_links(root: Path, paths: list[str], *,
                           deadline: float) -> dict[str, str]:
    """No link following: require lexical project targets in the exact archive
    roots. External OS dependencies are not claimed as full server restore.
    """
    names = checked_project_inventory(paths)
    links = {}
    count = 0

    def check(path: Path) -> None:
        nonlocal count
        count += 1
        need(count <= 500000 and time.monotonic() < deadline,
             'BACKUP_PROJECT_LINK_INVENTORY_LIMIT')
        if not path.is_symlink():
            return
        name = path.relative_to(root).as_posix()
        target = os.readlink(path)
        normalized = os.path.normpath(os.path.join('/'+str(Path(name).parent), target))
        if (normalized in ('/srv/cripta', '/srv/cripta-share/reports', '/'+MAINTENANCE_ROOT)
                or normalized.startswith(('/srv/cripta/', '/srv/cripta-share/reports/',
                                          '/'+MAINTENANCE_ROOT+'/',
                                          '/usr/local/libexec/cripta-real-service-broker/',
                                          '/usr/local/libexec/cripta-release-controller/'))):
            relative = normalized.removeprefix('/')
            need(any(relative == n or relative.startswith(n+'/') for n in names),
                 'BACKUP_PROJECT_INTERNAL_LINK_COVERAGE')
            links[name] = target

    def failed(exc: OSError) -> None:
        raise exc

    for name in names:
        path = root/name
        check(path)
        if path.is_dir() and not path.is_symlink():
            for parent, dirs, files in os.walk(path, followlinks=False, onerror=failed):
                for child in (*dirs, *files):
                    check(Path(parent)/child)
    return links



def production_capture(candidate: Path, *, deadline: float, reserve: int,
                       space_check: Callable[[], None] | None = None,
                       project_paths: list[str] | None = None) -> None:
    """Called by an authorized native job, never by the advisory monitor."""
    actual = candidate.resolve(strict=True)
    need(os.geteuid() == os.getegid() == 0 and candidate.parent == Path('/proc/self/fd')
         and candidate.name.isdecimal() and actual.parent == ROOT
         and ROOT.resolve(strict=True) == ROOT and ROOT.stat().st_dev != Path('/').stat().st_dev,
         'BACKUP_ACTOR_OR_DATA_DEVICE')
    need(actual.name.startswith('.candidate-')
         and STAMP.fullmatch(actual.name.removeprefix('.candidate-')) is not None,
         'BACKUP_CANDIDATE_PATH')
    prefix = ['/usr/sbin/runuser', '-u', 'postgres', '--']
    target = ['--host=/var/run/postgresql', '--port=5432', '--username=postgres',
              '--no-password']
    run_capture([*prefix, str(PG/'pg_dump'), *target, '--format=custom', 'cripta'],
                candidate/'cripta.pgdump', deadline=deadline, reserve=reserve,
                space_check=space_check)
    run_capture([*prefix, str(PG/'pg_dumpall'), *target, '--globals-only'],
                candidate/'globals.sql', deadline=deadline, reserve=reserve,
                space_check=space_check)
    if project_paths is None:
        # Preserve the explicit historical rehearsal, not the scheduled path.
        args = ['--exclude=*/cripta_project_trading_3d_202608*.zip',
                '--exclude=*/аналитика_сигналов_72_часа_202609*.zip',
                'srv/cripta', 'srv/cripta-share/reports']
    else:
        before = project_snapshot(Path('/'), project_paths)
        args = project_tar_arguments(project_paths)
    run_capture(['/usr/bin/tar', '--create', '--gzip', '--file=-', '--directory=/', *args],
                candidate/'project.tar.gz', deadline=deadline, reserve=reserve,
                space_check=space_check)
    if project_paths is not None:
        need(project_snapshot(Path('/'), project_paths) == before,
             'BACKUP_PROJECT_SOURCE_DRIFT')


def file_receipt(path: Path, *, deadline: float | None = None) -> dict[str, Any]:
    with open_regular(path) as stream:
        before = os.fstat(stream.fileno())
        need(before.st_size > 0 and stat.S_IMODE(before.st_mode) == 0o600
             and before.st_uid == os.geteuid() and before.st_gid == os.getegid(),
             'BACKUP_FILE_MODE_OR_SIZE')
        digest = hashlib.sha256()
        while block := stream.read(1024**2):
            need(deadline is None or time.monotonic() < deadline, 'BACKUP_RECEIPT_DEADLINE')
            digest.update(block)
        need(identity(before) == identity(os.fstat(stream.fileno()))
             == identity(path.lstat()), 'BACKUP_FILE_CHANGED')
    return {'bytes': before.st_size, 'sha256': digest.hexdigest()}


def _verify_contents(candidate: Path, required: list[str]) -> dict[str, Any]:
    names = checked_inventory(required)
    info = candidate.stat()
    need(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
         and info.st_uid == os.geteuid() and info.st_gid == os.getegid(),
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


def verify_candidate(candidate: Path, required: list[str]) -> dict[str, Any]:
    with pinned_directory(candidate) as fd:
        receipt = _verify_contents(fd_path(fd), required)
        need(directory_matches(candidate, fd), 'BACKUP_DIRECTORY_DRIFT')
        return receipt


def _verify_recorded(candidate: Path, required: list[str], generation: str) -> dict[str, Any]:
    with open_regular(candidate/'candidate.json') as stream:
        info = os.fstat(stream.fileno())
        need(stat.S_IMODE(info.st_mode) == 0o600 and info.st_size <= 128*1024
             and info.st_uid == os.geteuid() and info.st_gid == os.getegid(),
             'BACKUP_RECEIPT_IDENTITY')
        receipt = json.load(stream)
        need(identity(info) == identity(os.fstat(stream.fileno())),
             'BACKUP_RECEIPT_CHANGED')
    actual = _verify_contents(candidate, required)
    need(isinstance(receipt, dict) and set(receipt) == set(actual) | {
            'schema_version', 'generation', 'verified_at'}
         and receipt['schema_version'] == 1
         and generation == '.candidate-'+receipt['generation']
         and all(receipt[k] == value for k, value in actual.items()),
         'BACKUP_RECEIPT_MISMATCH')
    return receipt


def verify_recorded_candidate(candidate: Path, required: list[str]) -> dict[str, Any]:
    with pinned_directory(candidate) as fd:
        result = _verify_recorded(fd_path(fd), required, candidate.name)
        need(directory_matches(candidate, fd), 'BACKUP_DIRECTORY_DRIFT')
        return result



def publication_evidence(candidate: Path, required: list[str], *,
                         database_raw: bytes, files_raw: bytes,
                         release: str, request_id: str, request_sha256: str,
                         started_at: datetime, now: datetime) -> dict[str, Any]:
    """Rehash one fresh candidate against both independent restore receipts.

    Evidence only. The sealed scheduled job must own the protected receipts,
    exact claim, host interlock, and separate durable publication transaction.
    Historical/reused captures never count as a fresh daily generation.
    """
    hex64 = re.compile(r'[0-9a-f]{64}')
    need(re.fullmatch(r'[0-9a-f]{40}', release) is not None
         and re.fullmatch(r'[0-9a-f]{32}', request_id) is not None
         and hex64.fullmatch(request_sha256) is not None
         and started_at.utcoffset() is not None and now.utcoffset() is not None
         and 0 <= (now-started_at).total_seconds() <= MAX_REHEARSAL_SECONDS,
         'BACKUP_PUBLICATION_JOB_IDENTITY')
    stamp = candidate.name.removeprefix('.candidate-')
    need(candidate.name == '.candidate-'+stamp and STAMP.fullmatch(stamp) is not None,
         'BACKUP_PUBLICATION_GENERATION')
    captured = datetime.strptime(stamp, '%Y%m%dT%H%M%SZ').replace(tzinfo=UTC)
    need(started_at.replace(microsecond=0) <= captured <= now,
         'BACKUP_PUBLICATION_STALE_CAPTURE')
    need(0 < len(database_raw) <= 1024**2 and 0 < len(files_raw) <= 128*1024,
         'BACKUP_PUBLICATION_RECEIPT_SIZE')
    try:
        database = json.loads(database_raw)
        files = json.loads(files_raw)
        with pinned_directory(candidate) as fd:
            verified = _verify_recorded(fd_path(fd), required, candidate.name)
            need(directory_matches(candidate, fd), 'BACKUP_DIRECTORY_DRIFT')
        need(database['status'] == 'DATABASE_RESTORE_VERIFIED'
             and database['candidate_origin'] == 'FRESH_CAPTURE'
             and database['generation'] == files['generation'] == candidate.name
             and database['archive'] == files['archive'] == verified['files']
             and database['restart'] == database['scratch_cleanup'] == 'PASS'
             and database['production_write'] is False
             and database['rotation_authorized'] is False
             and database['full_server_restore'] is False
             and hex64.fullmatch(database['catalog_sha256']) is not None
             and hex64.fullmatch(database['roles_sha256']) is not None,
             'BACKUP_PUBLICATION_DATABASE_PROOF')
        tables = database['tables']
        need(isinstance(tables, dict) and 0 < len(tables) <= 1024
             and all(isinstance(v, dict) and type(v['rows']) is int and v['rows'] >= 0
                     and hex64.fullmatch(v['sum256']) is not None
                     and hex64.fullmatch(v['sum_square256']) is not None
                     for v in tables.values()), 'BACKUP_PUBLICATION_TABLE_PROOF')
        db_sha = hashlib.sha256(database_raw).hexdigest()
        need(files['status'] == 'ARCHIVE_FILE_RESTORE_VERIFIED'
             and files['database_receipt_sha256'] == db_sha
             and files['release'] == release and files['request_id'] == request_id
             and files['request_sha256'] == request_sha256
             and files['scratch_cleanup'] == 'PASS'
             and files['rotation_authorized'] is False
             and files['full_server_restore'] is False
             and files['restored_code_executed'] is False,
             'BACKUP_PUBLICATION_FILE_PROOF')
        for proof in (files['project'], files['configuration']):
            need(proof['content_readback'] == proof['metadata'] == 'PASS'
                 and proof['links_followed'] is False
                 and type(proof['files']) is int and proof['files'] > 0
                 and hex64.fullmatch(proof['tree_sha256']) is not None,
                 'BACKUP_PUBLICATION_FILE_CONTENT')
        need(files['configuration']['files'] == len(checked_inventory(required))
             and files['configuration']['symlinks'] == 0,
             'BACKUP_PUBLICATION_CONFIG_COVERAGE')
        times = [captured, *(datetime.fromisoformat(x['verified_at'])
                             for x in (verified, database, files)), now]
        need(all(t.utcoffset() is not None for t in times)
             and times == sorted(times), 'BACKUP_PUBLICATION_RECEIPT_CLOCK')
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise RuntimeError('BACKUP_PUBLICATION_RECEIPT_FORMAT') from exc
    return {'status': 'PUBLICATION_EVIDENCE_VERIFIED', 'generation': stamp,
            'archive': verified['files'], 'database_receipt_sha256': db_sha,
            'files_receipt_sha256': hashlib.sha256(files_raw).hexdigest(),
            'table_count': len(tables), 'configuration_count': len(required),
            'publication_authorized': False, 'rotation_authorized': False,
            'full_server_restore': False}



LEGACY_ARCHIVES = frozenset(FILES) - {'globals.sql'}
LEGACY_GENERATION_FILES = LEGACY_ARCHIVES | {'SHA256SUMS', 'manifest.json'}
PUBLISHED_GENERATION_FILES = frozenset(FILES) | {
    'candidate.json', 'SHA256SUMS', 'manifest.json'}
PUBLICATION_PENDING = '.publication.pending.json'


def publication_json(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(',', ':'))+'\n').encode()


def publication_read(path: Path, *, limit: int = 1024**2) -> bytes:
    with open_regular(path) as stream:
        st = os.fstat(stream.fileno())
        raw = stream.read(limit+1)
        need(st.st_uid == os.geteuid() and st.st_gid == os.getegid()
             and stat.S_IMODE(st.st_mode) == 0o600 and 0 < len(raw) <= limit
             and identity(st) == identity(os.fstat(stream.fileno()))
             == identity(path.lstat()), 'BACKUP_PUBLICATION_PRIVATE_FILE')
        return raw


def publication_exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def publication_write(path: Path, raw: bytes) -> None:
    """Durable create, no replacement of an existing different record.

    Caller holds the backup interlocks; all paths are inside private directories.
    A complete interrupted temporary file is reusable, a partial one blocks.
    """
    if publication_exists(path):
        need(publication_read(path) == raw, 'BACKUP_PUBLICATION_RECORD_DRIFT')
        return
    tmp = path.with_name(path.name+'.tmp')
    if not publication_exists(tmp):
        with tmp.open('xb') as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
    need(publication_read(tmp) == raw and not publication_exists(path),
         'BACKUP_PUBLICATION_TEMP_DRIFT')
    fsync_file(tmp)
    os.rename(tmp, path)
    sync_dir(path.parent)
    need(publication_read(path) == raw, 'BACKUP_PUBLICATION_RECORD_DRIFT')


def publication_directory(path: Path) -> None:
    st = path.lstat()
    need(stat.S_ISDIR(st.st_mode) and path.resolve(strict=True) == path
         and st.st_uid == os.geteuid() and st.st_gid == os.getegid()
         and stat.S_IMODE(st.st_mode) == 0o700,
         'BACKUP_PUBLICATION_DIRECTORY')


def publication_restore_receipts(root: Path, proof: dict) -> None:
    stamp = proof['generation']
    need(STAMP.fullmatch(stamp) is not None, 'BACKUP_PUBLICATION_GENERATION')
    database_raw = publication_read(root/('restore-'+stamp+'.json'))
    files_raw = publication_read(root/('files-'+stamp+'.json'), limit=128*1024)
    database, files = json.loads(database_raw), json.loads(files_raw)
    need(hashlib.sha256(database_raw).hexdigest() == proof['database_receipt_sha256']
         and hashlib.sha256(files_raw).hexdigest() == proof['files_receipt_sha256']
         and database['generation'] == files['generation'] == '.candidate-'+stamp
         and database['archive'] == files['archive'] == proof['archive']
         and database['status'] == 'DATABASE_RESTORE_VERIFIED'
         and files['status'] == 'ARCHIVE_FILE_RESTORE_VERIFIED',
         'BACKUP_PUBLICATION_RESTORE_RECEIPT_DRIFT')


def generation_receipt(path: Path, *, deadline: float) -> dict[str, Any]:
    """Rehash a canonical legacy or restore-verified published generation."""
    need(STAMP.fullmatch(path.name) is not None, 'BACKUP_PUBLICATION_GENERATION')
    publication_directory(path)
    with pinned_directory(path) as fd:
        anchor = fd_path(fd)
        names = {p.name for p in anchor.iterdir()}
        need(names in (LEGACY_GENERATION_FILES, PUBLISHED_GENERATION_FILES),
             'BACKUP_PUBLICATION_GENERATION_FILES')
        receipts = {name: file_receipt(anchor/name, deadline=deadline) for name in names}
        manifest = json.loads(publication_read(anchor/'manifest.json'))
        need(manifest['database'] == 'cripta' and manifest['created_at_utc'] == path.name,
             'BACKUP_PUBLICATION_MANIFEST')
        archives = LEGACY_ARCHIVES if names == LEGACY_GENERATION_FILES else frozenset(FILES)
        hashes = {}
        for line in publication_read(anchor/'SHA256SUMS').decode('ascii').splitlines():
            match = re.fullmatch(r'([0-9a-f]{64}) [ *]([a-zA-Z0-9_.-]+)', line)
            need(match is not None, 'BACKUP_PUBLICATION_CHECKSUM_FORMAT')
            assert match is not None
            digest, name = match.groups()
            need(name in archives and name not in hashes, 'BACKUP_PUBLICATION_CHECKSUM_SCOPE')
            hashes[name] = digest
        need(hashes == {n: receipts[n]['sha256'] for n in archives},
             'BACKUP_PUBLICATION_CHECKSUM_DRIFT')
        if names == PUBLISHED_GENERATION_FILES:
            candidate = json.loads(publication_read(anchor/'candidate.json'))
            proof = manifest['restore_evidence']
            need(manifest['schema_version'] == 2
                 and candidate['generation'] == proof['generation'] == path.name
                 and candidate['files'] == proof['archive'] == {
                     n: receipts[n] for n in archives}
                 and proof['status'] == 'PUBLICATION_EVIDENCE_VERIFIED'
                 and proof['publication_authorized'] is False
                 and proof['rotation_authorized'] is False
                 and proof['full_server_restore'] is False,
                 'BACKUP_PUBLICATION_MANIFEST_PROOF')
            publication_restore_receipts(path.parent, proof)
        need(directory_matches(path, fd), 'BACKUP_DIRECTORY_DRIFT')
    return receipts


def publication_records(plan: dict) -> dict[str, bytes]:
    evidence = plan['evidence']
    return {
        'manifest.json': publication_json({
            'schema_version': 2, 'database': 'cripta',
            'created_at_utc': plan['generation'], 'restore_evidence': evidence}),
        'SHA256SUMS': ''.join(f"{evidence['archive'][name]['sha256']}  {name}\n"
                              for name in sorted(FILES)).encode(),
    }


def publication_expected(plan: dict) -> dict:
    return {**plan['candidate'], **{
        name: {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
        for name, raw in publication_records(plan).items()}}


def publication_plan(root: Path, candidate: Path, required: list[str], *,
                     database_raw: bytes, files_raw: bytes,
                     release: str, request_id: str, request_sha256: str,
                     started_at: datetime, now: datetime, deadline: float,
                     expected_previous: dict | None = None) -> dict:
    """Prepare durable intent before any visible publication or retirement.

    Only the existing sealed backup job may call this under both locks.
    The caller must independently authorize the reviewed capture and rollback.
    """
    publication_directory(root)
    need(candidate.parent == root and not publication_exists(root/PUBLICATION_PENDING)
         and not publication_exists(root/(PUBLICATION_PENDING+'.tmp')),
         'BACKUP_PUBLICATION_PENDING')
    proof = publication_evidence(
        candidate, required, database_raw=database_raw, files_raw=files_raw,
        release=release, request_id=request_id, request_sha256=request_sha256,
        started_at=started_at, now=now)
    stamp = proof['generation']
    publication_restore_receipts(root, proof)
    old = sorted(p.name for p in root.iterdir() if STAMP.fullmatch(p.name))
    need(len(old) == 2 and old[-1] < stamp
         and not publication_exists(root/('.publication-'+stamp+'.json')),
         'BACKUP_PUBLICATION_GENERATION_ORDER')
    previous = {name: generation_receipt(root/name, deadline=deadline) for name in old}
    need(expected_previous is None or previous == expected_previous,
         'BACKUP_PUBLICATION_PREDECESSOR_DRIFT')
    core = {name: file_receipt(candidate/name, deadline=deadline)
            for name in (*FILES, 'candidate.json')}
    need({name: core[name] for name in FILES} == proof['archive'],
         'BACKUP_PUBLICATION_CANDIDATE_DRIFT')
    plan = {'schema_version': 1, 'generation': stamp, 'previous': previous,
            'candidate': core, 'evidence': proof, 'release': release,
            'request_id': request_id, 'request_sha256': request_sha256}
    publication_write(root/PUBLICATION_PENDING, publication_json(plan))
    return plan


def publication_reconcile(root: Path, *, deadline: float) -> dict:
    """Complete one recorded publication; never capture or restore again.

    First prove the new generation and the retained predecessor independently.
    Only then unlink exact recorded files of the oldest canonical generation.
    A crash during retirement leaves a strict subset, which can be reconciled
    after both survivors are rehashed again. Unexpected files block retirement.
    """
    publication_directory(root)
    pending = root/PUBLICATION_PENDING
    raw = publication_read(pending)
    plan = json.loads(raw)
    stamp = plan['generation']
    old = sorted(plan['previous'])
    need(plan['schema_version'] == 1 and len(old) == 2
         and all(STAMP.fullmatch(name) is not None for name in (*old, stamp))
         and old[-1] < stamp
         and plan['evidence']['generation'] == stamp
         and set(plan['candidate']) == set(FILES) | {'candidate.json'}
         and all(set(v) in (LEGACY_GENERATION_FILES, PUBLISHED_GENERATION_FILES)
                 for v in plan['previous'].values()),
         'BACKUP_PUBLICATION_PLAN_SCOPE')
    stage, final = root/('.candidate-'+stamp), root/stamp
    terminal = root/('.publication-'+stamp+'.json')
    need(not publication_exists(terminal), 'BACKUP_PUBLICATION_TERMINAL_EXISTS')
    publication_restore_receipts(root, plan['evidence'])
    expected = publication_expected(plan)
    with pinned_directory(root) as root_fd:
        actual = {p.name for p in root.iterdir() if STAMP.fullmatch(p.name)}
        need(actual <= set(old) | {stamp} and old[-1] in actual,
             'BACKUP_PUBLICATION_GENERATION_DRIFT')
        if not publication_exists(final):
            need(actual == set(old), 'BACKUP_PUBLICATION_PREDECESSOR_MISSING')
            for name in old:
                need(generation_receipt(root/name, deadline=deadline) == plan['previous'][name],
                     'BACKUP_PUBLICATION_PREDECESSOR_DRIFT')
            publication_directory(stage)
            with pinned_directory(stage) as fd:
                anchor = fd_path(fd)
                need({p.name for p in anchor.iterdir()} <= set(expected) | {
                    n+'.tmp' for n in publication_records(plan)},
                    'BACKUP_PUBLICATION_STAGE_SCOPE')
                for name, receipt in plan['candidate'].items():
                    need(file_receipt(anchor/name, deadline=deadline) == receipt,
                         'BACKUP_PUBLICATION_CANDIDATE_DRIFT')
                for name, value in publication_records(plan).items():
                    publication_write(stage/name, value)
                need({p.name for p in anchor.iterdir()} == set(expected)
                     and {n: file_receipt(anchor/n, deadline=deadline) for n in expected}
                     == expected and directory_matches(stage, fd)
                     and directory_matches(root, root_fd),
                     'BACKUP_PUBLICATION_STAGE_DRIFT')
                os.fsync(fd)
                os.rename(stage.name, final.name, src_dir_fd=root_fd, dst_dir_fd=root_fd)
                os.fsync(root_fd)
        need(not publication_exists(stage)
             and generation_receipt(final, deadline=deadline) == expected
             and generation_receipt(root/old[-1], deadline=deadline) == plan['previous'][old[-1]],
             'BACKUP_PUBLICATION_SURVIVOR_DRIFT')
        # No destructive action before both survivor checks above.
        retiring = root/old[0]
        retire_marker = root/('.publication-retire-'+stamp+'.json')
        retire_raw = publication_json({
            'status': 'RETIRE_INTENT', 'plan_sha256': hashlib.sha256(raw).hexdigest(),
            'retiring': old[0], 'retained': [old[-1], stamp]})
        if not publication_exists(retire_marker):
            # A missing or partial predecessor before durable retirement intent
            # is unexplained loss, not an interrupted deletion to resume.
            need(publication_exists(retiring)
                 and generation_receipt(retiring, deadline=deadline)
                 == plan['previous'][old[0]], 'BACKUP_PUBLICATION_RETIREMENT_DRIFT')
        publication_write(retire_marker, retire_raw)
        if publication_exists(retiring):
            publication_directory(retiring)
            with pinned_directory(retiring) as fd:
                anchor = fd_path(fd)
                names = {p.name for p in anchor.iterdir()}
                recorded = plan['previous'][old[0]]
                need(names <= set(recorded)
                     and all(file_receipt(anchor/n, deadline=deadline) == recorded[n]
                             for n in names)
                     and directory_matches(retiring, fd)
                     and directory_matches(root, root_fd),
                     'BACKUP_PUBLICATION_RETIREMENT_DRIFT')
                for name in sorted(names):
                    need(time.monotonic() < deadline, 'BACKUP_RECEIPT_DEADLINE')
                    os.unlink(name, dir_fd=fd)
                os.fsync(fd)
                need(not any(anchor.iterdir()) and directory_matches(retiring, fd),
                     'BACKUP_PUBLICATION_RETIREMENT_DRIFT')
                os.rmdir(retiring.name, dir_fd=root_fd)
                os.fsync(root_fd)
        need({p.name for p in root.iterdir() if STAMP.fullmatch(p.name)}
             == {old[-1], stamp} and directory_matches(root, root_fd),
             'BACKUP_PUBLICATION_FINAL_INVENTORY')
        # The immutable intent itself becomes the terminal record. Atomic rename
        # leaves either a recoverable pending transaction or a completed record.
        need(publication_read(pending) == raw, 'BACKUP_PUBLICATION_RECORD_DRIFT')
        os.rename(pending.name, terminal.name, src_dir_fd=root_fd, dst_dir_fd=root_fd)
        os.fsync(root_fd)
    return {'status': 'PUBLICATION_COMMITTED', 'generation': stamp,
            'retained': [old[-1], stamp], 'retired': old[0],
            'full_server_restore': False}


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
    with pinned_directory(root) as root_fd:
        info = os.fstat(root_fd)
        need(info.st_uid == os.geteuid() and info.st_gid == os.getegid()
             and (root != ROOT or stat.S_IMODE(info.st_mode) == 0o700),
             'BACKUP_ROOT_IDENTITY')
        os.mkdir(candidate.name, mode=0o700, dir_fd=root_fd)
        os.fsync(root_fd)
        fd = os.open(candidate.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                     dir_fd=root_fd)
        try:
            os.fchmod(fd, 0o700)
            need(directory_matches(root, root_fd) and directory_matches(candidate, fd),
                 'BACKUP_DIRECTORY_DRIFT')
            anchored = fd_path(fd)
            capture(anchored)
            capture_config(config_root, anchored/'configuration.tar.gz', names)
            for name in FILES:
                fsync_file(anchored/name)
            receipt = _verify_contents(anchored, required)
            receipt.update(schema_version=1, generation=stamp,
                           verified_at=datetime.now(UTC).isoformat())
            with (anchored/'candidate.json').open('xb') as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(json.dumps(receipt, sort_keys=True, separators=(',', ':')).encode()+b'\n')
                out.flush()
                os.fsync(out.fileno())
            os.fsync(fd)
            os.fsync(root_fd)
            need(directory_matches(root, root_fd) and directory_matches(candidate, fd)
                 and _verify_recorded(anchored, required, candidate.name) == receipt,
                 'BACKUP_RECEIPT_READBACK')
        finally:
            os.close(fd)
    return candidate



def restore_file_tree(archive_path: Path, target: Path, *, roots: tuple[str, ...],
                      required: tuple[str, ...], check: Callable[[], None],
                      parents: tuple[str, ...] = ()) -> dict:
    """Reconstruct and read back an archive in an empty private disposable tree.

    Never execute restored code or follow archive links. Link creation is deferred
    until all regular files are restored. Only these three tar member types are
    admitted. This proves archive bytes and Unix metadata, not server boot.
    """
    need(target.resolve(strict=True) == target and not any(target.iterdir())
         and stat.S_IMODE(target.stat().st_mode) == 0o700
         and target.stat().st_uid == os.geteuid(), 'BACKUP_FILE_RESTORE_TARGET')
    kinds: dict[str, str] = {}
    directories = []
    links = []
    tree = hashlib.sha256()
    counts = {'files': 0, 'directories': 0, 'symlinks': 0, 'bytes': 0}

    def metadata(path: Path, member: tarfile.TarInfo, *, link: bool = False) -> None:
        os.chown(path, member.uid, member.gid, follow_symlinks=False)
        if not link:
            os.chmod(path, member.mode & 0o7777)
        os.utime(path, (member.mtime, member.mtime), follow_symlinks=False)
        st = path.lstat()
        need(st.st_uid == member.uid and st.st_gid == member.gid
             and (link or stat.S_IMODE(st.st_mode) == member.mode & 0o7777)
             and abs(st.st_mtime-member.mtime) <= 0.000002,
             'BACKUP_FILE_RESTORE_METADATA')

    def account(member: tarfile.TarInfo, kind: str, digest: str = '') -> None:
        tree.update(json.dumps([member.name, kind, member.uid, member.gid,
                                member.mode & 0o7777, member.mtime,
                                member.size, digest], ensure_ascii=True,
                               separators=(',', ':')).encode()+b'\n')

    with tarfile.open(archive_path, 'r|gz') as archive:
        for member in archive:
            check()
            name = member.name
            relative = Path(name)
            need(name and name == relative.as_posix() and not relative.is_absolute()
                 and '..' not in relative.parts and '\x00' not in name
                 and ((name in parents and member.isdir())
                      or any(name == prefix or name.startswith(prefix+'/') for prefix in roots))
                 and name not in kinds and len(kinds) < 500000,
                 'BACKUP_FILE_RESTORE_MEMBER_PATH')
            need(all(kinds.get(parent.as_posix(), 'directory') == 'directory'
                     for parent in relative.parents if parent != Path('.')),
                 'BACKUP_FILE_RESTORE_NON_DIRECTORY_PARENT')
            path = target/relative
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if member.isdir():
                need(not path.is_symlink() and (not path.exists() or path.is_dir()),
                     'BACKUP_FILE_RESTORE_DIRECTORY_COLLISION')
                path.mkdir(exist_ok=True, mode=0o700)
                kinds[name] = 'directory'
                directories.append((path, member))
                counts['directories'] += 1
            elif member.isfile():
                need(not path.exists() and not path.is_symlink(),
                     'BACKUP_FILE_RESTORE_FILE_COLLISION')
                stream = archive.extractfile(member)
                need(stream is not None, 'BACKUP_FILE_RESTORE_READ')
                assert stream is not None
                source = hashlib.sha256()
                size = 0
                with stream, path.open('xb') as out:
                    os.fchmod(out.fileno(), 0o600)
                    while block := stream.read(1024**2):
                        check()
                        source.update(block)
                        size += len(block)
                        out.write(block)
                need(size == member.size, 'BACKUP_FILE_RESTORE_SIZE')
                metadata(path, member)
                restored = hashlib.sha256()
                with open_regular(path) as inp:
                    while block := inp.read(1024**2):
                        check()
                        restored.update(block)
                need(restored.digest() == source.digest()
                     and path.stat().st_size == size, 'BACKUP_FILE_RESTORE_HASH')
                kinds[name] = 'file'
                counts['files'] += 1
                counts['bytes'] += size
                account(member, 'file', restored.hexdigest())
            elif member.issym():
                need(not path.exists() and not path.is_symlink()
                     and member.linkname and '\x00' not in member.linkname,
                     'BACKUP_FILE_RESTORE_LINK_COLLISION')
                kinds[name] = 'symlink'
                links.append((path, member))
                counts['symlinks'] += 1
            else:
                raise RuntimeError('BACKUP_FILE_RESTORE_UNSUPPORTED_TYPE')

    need(set(required) <= set(kinds) and all(kinds.get(p) == 'directory' for p in parents)
         and counts['files'] > 0,
         'BACKUP_FILE_RESTORE_COVERAGE')
    # Check all link paths again; an implicit directory may have appeared
    # before its explicit member. No link is followed, including absolute links.
    for path, member in links:
        check()
        need(not path.exists() and not path.is_symlink()
             and all(kinds.get(p.relative_to(target).as_posix(), 'directory') == 'directory'
                     for p in path.parents if p != target and p.is_relative_to(target)),
             'BACKUP_FILE_RESTORE_LINK_PARENT')
        os.symlink(member.linkname, path)
        metadata(path, member, link=True)
        need(path.is_symlink() and os.readlink(path) == member.linkname,
             'BACKUP_FILE_RESTORE_LINK_READBACK')
        account(member, 'symlink', hashlib.sha256(os.fsencode(member.linkname)).hexdigest())
    for path, member in sorted(directories, key=lambda pair: len(pair[0].parts), reverse=True):
        check()
        need(path.is_dir() and not path.is_symlink(), 'BACKUP_FILE_RESTORE_DIRECTORY')
        metadata(path, member)
        account(member, 'directory')
    return {**counts, 'tree_sha256': tree.hexdigest(), 'metadata': 'PASS',
            'content_readback': 'PASS', 'links_followed': False}
