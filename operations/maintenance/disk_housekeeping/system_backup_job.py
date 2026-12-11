"""Sealed dispatcher for the existing backup.service; no arbitrary command input.

A root-reviewed request and explicit start marker authorize one non-publishing
rehearsal. The legacy script is retained for provenance, not executed: its
checksum-only rotation is not restore-verified. Scheduled publication requires
an exact protected daily policy and both independent restore proofs.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

COMPONENT = Path('/usr/local/libexec/cripta-maintenance/system_backup')
JOB = Path('operations/maintenance/disk_housekeeping/system_backup_job.py')
LEGACY = 'legacy_backup.sh'
FILE_START = 'file-rehearsal.start.json'
FILE_CLAIM = 'file-rehearsal.claim.json'
FILE_JOB_SECONDS = 3600
HEAP_CONFIG = Path('/etc/cripta/physical-reclaim-proof.json')
HEAP_START = 'heap-proof.start.json'
HEAP_CLAIM = 'heap-proof.claim.json'
DAILY_POLICY = Path('/etc/cripta/system-backup-daily.json')
DAILY_CLAIM = 'daily.claim.json'


def bootstrap() -> Path:
    if not (os.geteuid() == os.getegid() == 0 and sys.flags.isolated
            and sys.flags.no_site and sys.dont_write_bytecode):
        raise RuntimeError('BACKUP_SEALED_ACTOR_REQUIRED')
    current = COMPONENT / 'current'
    for path in (COMPONENT, *COMPONENT.parents, COMPONENT/'releases', COMPONENT/'history'):
        st = path.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_gid != 0 or st.st_mode & 0o022:
            raise RuntimeError('BACKUP_MANAGEMENT_ROOT')
    link = current.lstat()
    target = os.readlink(current)
    if (link.st_uid != 0 or link.st_gid != 0 or not stat.S_ISLNK(link.st_mode)
            or re.fullmatch(r'releases/[0-9a-f]{40}', target) is None):
        raise RuntimeError('BACKUP_CURRENT_IDENTITY')
    dest = COMPONENT / target
    if dest.resolve() != dest or Path(__file__).resolve() != dest / JOB:
        raise RuntimeError('BACKUP_LOADED_PATH')
    for path in (dest, *dest.rglob('*')):
        st = path.lstat()
        mode = stat.S_IMODE(st.st_mode)
        if (st.st_uid != 0 or st.st_gid != 0
                or not ((stat.S_ISDIR(st.st_mode) and mode == 0o555)
                        or (stat.S_ISREG(st.st_mode) and mode == 0o444 and st.st_nlink == 1))):
            raise RuntimeError('BACKUP_PAYLOAD_NOT_SEALED')
    return dest


if __name__ == '__main__' and not __package__:
    sys.path.insert(0, str(bootstrap()))
    __package__ = 'operations.maintenance.disk_housekeeping'

from ..release_transaction import sync_dir, validate  # noqa: E402
from ..systemd_timer_adapter import Systemctl  # noqa: E402
from . import system_backup_candidate as B  # noqa: E402
from . import system_backup_native as N  # noqa: E402
from . import system_backup_request as Q  # noqa: E402


def installed(dest: Path) -> str:
    B.need(not Q.present(COMPONENT/'deployment.pending'), 'BACKUP_DEPLOYMENT_PENDING')
    state = json.loads(Q.read_private(COMPONENT/'journal.json'))
    B.need(state['phase'] == 'COMMITTED' and state['installed'] == dest.name
           and state['manifest']['commit'] == dest.name
           and os.readlink(COMPONENT/'current') == 'releases/'+dest.name,
           'BACKUP_RELEASE_IDENTITY')
    validate(dest, state['manifest'], installed=True)
    return dest.name


def idle(manager: Systemctl) -> None:
    state = manager.show(N.PARENT, ('ActiveState', 'MainPID', 'ControlPID', 'Job'))
    B.need(state == {'ActiveState': 'inactive', 'MainPID': '0', 'ControlPID': '0',
                     'Job': ''}, 'BACKUP_SERVICE_NOT_IDLE')


def timer_window(manager: Systemctl, plan: dict) -> None:
    state = manager.show('cripta-backup.timer', ('ActiveState', 'Job', 'NextElapseUSecRealtime'))
    B.need(not state['Job'] and state['ActiveState'] in ('active', 'inactive'),
           'BACKUP_TIMER_NOT_STABLE')
    if state['ActiveState'] == 'active':
        due = datetime.strptime(state['NextElapseUSecRealtime'],
                                '%a %Y-%m-%d %H:%M:%S UTC').replace(tzinfo=UTC)
        expiry = datetime.fromisoformat(plan['not_after_utc'])
        # Preserve the ordinary scheduled backup: the complete rehearsal must
        # be able to terminate before the next due time, not just start.
        B.need(due > expiry + timedelta(seconds=plan['max_seconds']+60),
               'BACKUP_TIMER_WINDOW')


def old_generations(deadline: float) -> dict:
    """Rehash exactly two canonical legacy or newly published generations."""
    root = B.ROOT
    B.publication_directory(root)
    dirs = sorted(p for p in root.iterdir() if B.STAMP.fullmatch(p.name))
    B.need(len(dirs) == 2, 'BACKUP_TWO_GENERATIONS_REQUIRED')
    return {path.name: B.generation_receipt(path, deadline=deadline) for path in dirs}


def previous_archive_bytes() -> int:
    """Read protected legacy archive metadata only; full checksums run in the job."""
    sizes = []
    with B.pinned_directory(B.ROOT) as root_fd:
        dirs = sorted(p.name for p in B.fd_path(root_fd).iterdir() if B.STAMP.fullmatch(p.name))
        B.need(len(dirs) == 2, 'BACKUP_TWO_GENERATIONS_REQUIRED')
        for name in dirs:
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            try:
                st = os.fstat(fd)
                B.need(st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o700,
                       'BACKUP_OLD_GENERATION_IDENTITY')
                names = {p.name for p in B.fd_path(fd).iterdir()}
                B.need(names in (B.LEGACY_GENERATION_FILES, B.PUBLISHED_GENERATION_FILES),
                       'BACKUP_OLD_GENERATION_FILES')
                archives = (B.LEGACY_ARCHIVES if names == B.LEGACY_GENERATION_FILES
                            else frozenset(B.FILES))
                total = 0
                for archive in archives:
                    with B.open_regular(B.fd_path(fd)/archive) as stream:
                        info = os.fstat(stream.fileno())
                        B.need(info.st_uid == info.st_gid == 0 and info.st_size > 0
                               and stat.S_IMODE(info.st_mode) == 0o600,
                               'BACKUP_OLD_GENERATION_FILES')
                        total += info.st_size
                sizes.append(total)
            finally:
                os.close(fd)
        B.need(B.directory_matches(B.ROOT, root_fd), 'BACKUP_DIRECTORY_DRIFT')
    return max(sizes)


def candidate_for_plan(plan: dict) -> Path | None:
    reuse = plan.get('reuse_candidate')
    if reuse is None:
        return None
    history = COMPONENT/'history'/('rehearsal-'+reuse['previous_request_id']+'.json')
    previous = json.loads(Q.read_private(history))
    B.need(previous.get('request_id') == reuse['previous_request_id']
           and previous.get('request_sha256') == reuse['previous_request_sha256']
           and previous.get('status') == 'FAILED_RECONCILED'
           and previous.get('restore_status') == 'NOT_VERIFIED'
           and previous.get('rotation_authorized') is False
           and previous.get('scratch_cleanup') == 'VERIFIED_EMPTY'
           and previous.get('candidate_generation') == reuse['generation']
           and previous.get('candidate_receipt_sha256') == reuse['receipt_sha256'],
           'BACKUP_REUSE_TERMINAL_PROOF')
    candidate = B.ROOT/reuse['generation']
    B.need(candidate.resolve(strict=True) == candidate and candidate.parent == B.ROOT,
           'BACKUP_REUSE_CANDIDATE_SCOPE')
    B.need(B.file_receipt(candidate/'candidate.json')['sha256'] == reuse['receipt_sha256'],
           'BACKUP_REUSE_RECEIPT_DRIFT')
    return candidate


def review(plan: dict) -> dict:
    reused = candidate_for_plan(plan)
    config_bytes = N.preflight_inventory(Path('/'), plan['configuration_paths'])
    actual = int(N.source_query('SELECT pg_database_size(current_database())'))
    previous = previous_archive_bytes()
    method = Q.check_budget(plan, Q.read_private(Q.BUDGET_EVIDENCE),
                            database_bytes=actual, previous_archive_bytes=previous)
    peak = Q.peak(plan)
    N._filesystem_preflight(peak, plan['reserve_bytes'])
    return {'status': 'ADMISSION_CHECK', 'authorized': False, 'config_bytes': config_bytes,
            'configuration_count': len(plan['configuration_paths']), 'database_bytes': actual,
            'largest_previous_archive_bytes': previous,
            'available_bytes': B.available(B.ROOT), 'reviewed_peak_bytes': peak,
            'reserve_bytes': plan['reserve_bytes'], 'budget_method': method,
            'candidate_origin': 'REUSE' if reused is not None else 'FRESH_CAPTURE',
            'conservative_floor_checked': method == Q.PHYSICAL_METHOD,
            'peak_measured': False}


def load_request(path: Path, digest: str, commit: str) -> tuple[bytes, dict]:
    raw = Q.read_private(path)
    B.need(Q.sha(raw) == digest, 'BACKUP_REVIEW_DIGEST_MISMATCH')
    return raw, Q.parse(raw, commit)


def controls(dest: Path, action: str, digest: str) -> dict:
    manager = Systemctl()
    with N.backup_interlock():
        commit = installed(dest)
        B.need(not daily_active(), 'BACKUP_DAILY_RECONCILIATION_REQUIRED')
        idle(manager)
        B.need(not any(Q.present(COMPONENT/n) for n in (FILE_START, FILE_CLAIM, HEAP_START, HEAP_CLAIM)),
               'BACKUP_FILE_REHEARSAL_PENDING')
        pending, started, claimed = (COMPONENT/Q.PENDING, COMPONENT/Q.START, COMPONENT/Q.CLAIM)
        B.need(not Q.present(claimed), 'BACKUP_CLAIM_RECONCILIATION_REQUIRED')
        if action in ('review', 'authorize'):
            raw, plan = load_request(Q.CONFIG, digest, commit)
            evidence = review(plan)
            timer_window(manager, plan)
            if action == 'review':
                return evidence
            B.need(not Q.present(pending) and not Q.present(started)
                   and not Q.present(Q.result_path(COMPONENT, plan)),
                   'BACKUP_REQUEST_ALREADY_EXISTS')
            Q.exclusive(pending, raw)
            return {'status': 'AUTHORIZED_NOT_STARTED', 'request_sha256': digest}
        if action == 'cancel':
            raw = Q.read_private(pending)
            B.need(Q.sha(raw) == digest, 'BACKUP_REVIEW_DIGEST_MISMATCH')
            plan = Q.parse(raw, commit, live=False)
            B.need(not Q.present(started), 'BACKUP_START_OUTCOME_RECONCILIATION_REQUIRED')
            Q.result(COMPONENT, plan, raw, 'CANCELED_UNEXECUTED')
            pending.unlink()
            sync_dir(COMPONENT)
            return {'status': 'CANCELED_UNEXECUTED'}
        B.need(action == 'start', 'BACKUP_CONTROL_ACTION')
        raw, plan = load_request(pending, digest, commit)
        B.need(not Q.present(started) and not Q.present(Q.result_path(COMPONENT, plan)),
               'BACKUP_START_ALREADY_ISSUED')
        review(plan)
        timer_window(manager, plan)
        Q.exclusive(started, Q.start_marker(raw, plan))
    # The actual service must independently acquire the same locks. Persist the
    # start intent first; transport loss requires reconciliation, not retry.
    manager.run('start', '--no-block', N.PARENT)
    return {'status': 'START_REQUESTED', 'request_sha256': digest,
            'restore_status': 'NOT_VERIFIED'}



def daily_policy(raw: bytes, commit: str) -> dict:
    value = json.loads(raw)
    fields = {'schema_version', 'release', 'configuration_paths', 'project_paths',
              'source_database_max_bytes', 'previous_archive_max_bytes',
              'peak_bytes', 'reserve_bytes', 'margin_bytes', 'max_seconds',
              'legacy_rollback'}
    B.need(isinstance(value, dict) and set(value) == fields
           and type(value['schema_version']) is int and value['schema_version'] == 1
           and value['release'] == commit, 'BACKUP_DAILY_POLICY_IDENTITY')
    B.need(isinstance(value['configuration_paths'], list)
           and all(isinstance(n, str) for n in value['configuration_paths']),
           'BACKUP_DAILY_CONFIG_INVENTORY')
    B.checked_inventory(value['configuration_paths'])
    B.checked_project_inventory(value['project_paths'])
    keys = ('source_database_max_bytes', 'previous_archive_max_bytes',
            'peak_bytes', 'reserve_bytes', 'margin_bytes', 'max_seconds')
    B.need(all(type(value[k]) is int and value[k] > 0 for k in keys)
           and 60 <= value['max_seconds'] <= B.MAX_REHEARSAL_SECONDS
           and value['reserve_bytes'] >= B.MIN_RESERVE
           and value['margin_bytes'] >= Q.MIN_GUARD_MARGIN
           and value['peak_bytes'] > value['previous_archive_max_bytes']
           + 2*B.MAX_CONFIG_BYTES + value['margin_bytes'], 'BACKUP_DAILY_BUDGET')
    rollback = value['legacy_rollback']
    B.need(rollback is None or (
        isinstance(rollback, dict)
        and set(rollback) == {'generation', 'database_receipt_sha256', 'files_receipt_sha256'}
        and isinstance(rollback['generation'], str)
        and rollback['generation'].startswith('.candidate-')
        and B.STAMP.fullmatch(rollback['generation'].removeprefix('.candidate-')) is not None
        and all(isinstance(rollback[k], str) and re.fullmatch(r'[0-9a-f]{64}', rollback[k])
                is not None for k in ('database_receipt_sha256', 'files_receipt_sha256'))),
        'BACKUP_DAILY_ROLLBACK_IDENTITY')
    return value


def daily_source_snapshot(plan: dict, *, deadline: float) -> dict:
    """Coverage of loaded project working directories and exact unit configs.
    No secret values or command lines are queried or emitted.
    """
    paths = set(plan['project_paths'])
    config = set(plan['configuration_paths'])
    projects = B.project_snapshot(Path('/'), plan['project_paths'])
    links = B.project_internal_links(Path('/'), plan['project_paths'], deadline=deadline)
    N.preflight_inventory(Path('/'), plan['configuration_paths'])
    manager = Systemctl()
    listing = manager.run('list-units', '--all', '--type=service', '--no-legend',
                          '--plain', 'cripta-*.service')
    units = sorted({line.split()[0] for line in listing.splitlines() if line.strip()})
    B.need(0 < len(units) <= 128 and all(
        re.fullmatch(r'cripta-[A-Za-z0-9_.@-]+\.service', unit) for unit in units),
        'BACKUP_DAILY_UNIT_INVENTORY')
    loaded = {}
    for unit in units:
        state = manager.show(unit, ('LoadState', 'WorkingDirectory', 'FragmentPath', 'DropInPaths'))
        if state['LoadState'] == 'not-found':
            continue
        B.need(state['LoadState'] == 'loaded', 'BACKUP_DAILY_UNIT_LOAD_STATE')
        cwd = state['WorkingDirectory']
        if cwd.startswith('/srv/cripta/'):
            actual = Path(cwd).resolve(strict=True).as_posix().removeprefix('/')
            B.need(any(actual == n or actual.startswith(n+'/') for n in paths),
                   'BACKUP_DAILY_COMPONENT_COVERAGE')
            if unit == 'cripta-universal-exit-consumer.service':
                projects.update(B.project_exit_legacy_metadata(
                    Path('/'), plan['project_paths'], actual, deadline=deadline))
            if unit == 'cripta-native-public-trade-source.service' and actual.startswith(
                    B.MARKET_ROOT+'/releases/'):
                projects.update(B.project_market_recovery_metadata(
                    Path('/'), plan['project_paths'], actual))
            projects.update(B.project_selected_predecessor(
                Path('/'), plan['project_paths'], actual))
            if unit == 'cripta-dashboard.service' and actual.startswith(
                    B.GATEWAY_ROOT+'/releases/'):
                projects.update(B.project_gateway_metadata(
                    Path('/'), plan['project_paths'], plan['configuration_paths'], actual))
        files = [state['FragmentPath'], *state['DropInPaths'].split()]
        B.need(all(n.startswith('/') and n.removeprefix('/') in config for n in files),
               'BACKUP_DAILY_UNIT_CONFIG_COVERAGE')
        loaded[unit] = state
    return {'projects': projects, 'links': links, 'units': loaded}


def daily_rollback(proof: dict | None, *, deadline: float) -> None:
    """Initial legacy transition requires an independently restored fallback.
    Never treat legacy SHA256SUMS alone as restoration evidence.
    The fallback is retained outside the two canonical generation names.
    """
    if proof is None:
        return
    generation = proof['generation']
    stamp = generation.removeprefix('.candidate-')
    B.need(generation == '.candidate-'+stamp and B.STAMP.fullmatch(stamp) is not None,
           'BACKUP_DAILY_ROLLBACK_IDENTITY')
    root = B.ROOT
    db_raw = B.publication_read(root/('restore-'+stamp+'.json'))
    files_raw = B.publication_read(root/('files-'+stamp+'.json'), limit=128*1024)
    db, files = json.loads(db_raw), json.loads(files_raw)
    B.need(Q.sha(db_raw) == proof['database_receipt_sha256']
           and Q.sha(files_raw) == proof['files_receipt_sha256']
           and db['status'] == 'DATABASE_RESTORE_VERIFIED'
           and db['generation'] == files['generation'] == generation
           and db['restart'] == db['scratch_cleanup'] == 'PASS'
           and db['production_write'] is db['rotation_authorized'] is False
           and db['full_server_restore'] is False
           and 0 < len(db['tables']) <= 1024
           and files['status'] == 'ARCHIVE_FILE_RESTORE_VERIFIED'
           and files['database_receipt_sha256'] == Q.sha(db_raw)
           and files['archive'] == db['archive']
           and files['scratch_cleanup'] == 'PASS'
           and files['rotation_authorized'] is files['full_server_restore'] is False
           and files['restored_code_executed'] is False,
           'BACKUP_DAILY_ROLLBACK_PROOF')
    for record in (files['project'], files['configuration']):
        B.need(record['metadata'] == record['content_readback'] == 'PASS'
               and record['links_followed'] is False, 'BACKUP_DAILY_ROLLBACK_PROOF')
    candidate = root/generation
    B.publication_directory(candidate)
    record = json.loads(B.publication_read(candidate/'candidate.json', limit=128*1024))
    verified = B.verify_recorded_candidate(candidate, record['configuration_paths'])
    B.need(verified['files'] == db['archive'] and time.monotonic() < deadline,
           'BACKUP_DAILY_ROLLBACK_DRIFT')


def daily_active() -> bool:
    return any(Q.present(p) for p in (
        COMPONENT/DAILY_CLAIM, COMPONENT/(DAILY_CLAIM+'.tmp'),
        B.ROOT/B.PUBLICATION_PENDING, B.ROOT/(B.PUBLICATION_PENDING+'.tmp')))


def daily_recover(dest: Path, *, deadline: float) -> dict:
    """Only reconcile an already bound publication; never repeat capture."""
    claim_path = COMPONENT/DAILY_CLAIM
    raw = Q.read_private(claim_path)
    claim = json.loads(raw)
    stamp = claim['generation']
    commit = installed(dest)
    B.need(claim['release'] == commit and B.STAMP.fullmatch(stamp) is not None
           and re.fullmatch(r'[0-9a-f]{32}', claim['request_id']) is not None
           and not any(N.SCRATCH.iterdir()), 'BACKUP_DAILY_CLAIM_DRIFT')
    terminal = B.ROOT/('.publication-'+stamp+'.json')
    pending = B.ROOT/B.PUBLICATION_PENDING
    B.need(not (Q.present(pending) and Q.present(terminal)),
           'BACKUP_DAILY_PUBLICATION_AMBIGUOUS')
    if not Q.present(pending) and not Q.present(terminal):
        B.need(not Q.present(B.ROOT/(B.PUBLICATION_PENDING+'.tmp'))
               and not Q.present(B.ROOT/('.publication-retire-'+stamp+'.json'))
               and old_generations(deadline) == claim['previous'],
               'BACKUP_DAILY_CAPTURE_RECONCILIATION_REQUIRED')
        daily_rollback(claim['legacy_rollback'], deadline=deadline)
        result = {'status': 'DAILY_CAPTURE_INTERRUPTED_RECONCILED',
                  'generation': stamp, 'request_id': claim['request_id'],
                  'request_sha256': Q.sha(raw), 'release': commit,
                  'candidate_preserved': Q.present(B.ROOT/('.candidate-'+stamp)),
                  'protected_generations': 'UNCHANGED', 'full_server_restore': False}
        # Separate immutable day marker prevents a duplicate capture on this day.
        B.publication_write(COMPONENT/'history'/('daily-interrupted-'+stamp[:8]+'.json'),
                            B.publication_json(result))
        claim_path.unlink()
        sync_dir(COMPONENT)
        raise RuntimeError('BACKUP_DAILY_CAPTURE_INTERRUPTED_RECONCILED')
    path = pending if Q.present(pending) else terminal
    plan_raw = B.publication_read(path)
    plan = json.loads(plan_raw)
    B.need(plan['release'] == commit and plan['generation'] == stamp
           and plan['request_id'] == claim['request_id']
           and plan['request_sha256'] == Q.sha(raw)
           and plan['previous'] == claim['previous'], 'BACKUP_DAILY_PUBLICATION_IDENTITY')
    daily_rollback(claim['legacy_rollback'], deadline=deadline)
    if path == pending:
        B.publication_reconcile(B.ROOT, deadline=deadline)
    B.need(not Q.present(pending) and B.publication_read(terminal) == plan_raw,
           'BACKUP_DAILY_PUBLICATION_TERMINAL')
    previous = sorted(plan['previous'])
    expected = {previous[-1]: plan['previous'][previous[-1]],
                stamp: B.publication_expected(plan)}
    B.need(old_generations(deadline) == expected and installed(dest) == commit
           and Q.read_private(claim_path) == raw, 'BACKUP_DAILY_TERMINAL_DRIFT')
    result = {'status': 'PUBLICATION_COMMITTED', 'generation': stamp,
              'retained': sorted(expected), 'retired': previous[0],
              'request_id': claim['request_id'], 'request_sha256': Q.sha(raw),
              'release': commit, 'publication_sha256': Q.sha(plan_raw),
              'full_server_restore': False}
    B.publication_write(COMPONENT/'history'/('daily-'+claim['request_id']+'.json'),
                        B.publication_json(result))
    claim_path.unlink()
    sync_dir(COMPONENT)
    return result


def daily_storage_idle(manager: Systemctl) -> None:
    """The rolling archive rehearsal releases host locks during scratch work.

    Called with both backup interlocks held: a new rolling refresh cannot
    pass its initial host-lock admission, and an existing one must be idle.
    Never stop or reset that service from the backup job.
    """
    state = manager.show('cripta-state-retention.service',
                         ('LoadState', 'ActiveState', 'MainPID', 'ControlPID', 'Job'))
    B.need(state['LoadState'] == 'loaded'
           and state['ActiveState'] in ('inactive', 'failed')
           and state['MainPID'] == state['ControlPID'] == '0'
           and not state['Job'], 'BACKUP_DAILY_ROLLING_RESTORE_ACTIVE')


def dispatch_daily(dest: Path) -> dict:
    """Existing parent service, exact root policy, both locks, one claim.
    A missing policy remains fail closed. An interrupted capture before durable
    publication requires outcome reconciliation; no automatic duplicate capture.
    """
    with N.backup_interlock():
        commit = installed(dest)
        B.need(not any(Q.present(COMPONENT/n) for n in (
            Q.PENDING, Q.START, Q.CLAIM, FILE_START, FILE_CLAIM, HEAP_START, HEAP_CLAIM)),
            'BACKUP_DAILY_COMPETING_REQUEST')
        if daily_active():
            return daily_recover(dest, deadline=time.monotonic()+B.MAX_REHEARSAL_SECONDS)
        daily_storage_idle(Systemctl())
        B.need(Q.present(DAILY_POLICY), 'BACKUP_AUTOMATIC_PUBLICATION_NOT_READY')
        parent = DAILY_POLICY.parent
        st = parent.lstat()
        B.need(parent.resolve(strict=True) == parent and stat.S_ISDIR(st.st_mode)
               and st.st_uid == 0 and not st.st_mode & 0o022,
               'BACKUP_DAILY_POLICY_PARENT')
        raw_policy = Q.read_private(DAILY_POLICY)
        plan = daily_policy(raw_policy, commit)
        started = datetime.now(UTC)
        deadline = time.monotonic()+plan['max_seconds']
        B.need(not Q.present(COMPONENT/'history'/(
            'daily-interrupted-'+started.strftime('%Y%m%d')+'.json')),
            'BACKUP_DAILY_ATTEMPT_CONSUMED')
        old = old_generations(deadline)
        latest = max(old)
        if latest[:8] == started.strftime('%Y%m%d') and 'candidate.json' in old[latest]:
            return {'status': 'DAILY_ALREADY_COMMITTED', 'generation': latest,
                    'full_server_restore': False}
        rollback = plan['legacy_rollback'] if 'candidate.json' not in old[latest] else None
        B.need('candidate.json' in old[latest] or rollback is not None,
               'BACKUP_DAILY_LEGACY_ROLLBACK_REQUIRED')
        allowed_candidate = (plan['legacy_rollback'] or {}).get('generation')
        B.need(all(p.name == allowed_candidate for p in B.ROOT.glob('.candidate-*')),
               'BACKUP_DAILY_UNRESOLVED_CANDIDATE')
        daily_rollback(rollback, deadline=deadline)
        source = daily_source_snapshot(plan, deadline=deadline)
        actual = int(N.source_query('SELECT pg_database_size(current_database())'))
        B.need(0 < actual <= plan['source_database_max_bytes']
               and 0 < previous_archive_bytes() <= plan['previous_archive_max_bytes'],
               'BACKUP_DAILY_BUDGET_DRIFT')
        peak, reserve, margin = (plan[k] for k in ('peak_bytes', 'reserve_bytes', 'margin_bytes'))
        N.require_job_scope(peak_bytes=peak, reserve=reserve, max_seconds=plan['max_seconds'])
        N._filesystem_preflight(peak, reserve)
        guard = N.SpaceGuard(B.ROOT, peak, reserve, margin)
        stamp = started.strftime('%Y%m%dT%H%M%SZ')
        claim = {'release': commit, 'request_id': uuid4().hex, 'generation': stamp,
                 'started_at': started.isoformat(), 'policy_sha256': Q.sha(raw_policy),
                 'legacy_rollback': rollback, 'previous': old}
        raw = B.publication_json(claim)
        claim_path = COMPONENT/DAILY_CLAIM
        B.publication_write(claim_path, raw)
        receipt_path = N._execute_rehearsal(
            plan['configuration_paths'], deadline=deadline, reserve=reserve,
            config_root=Path('/'), stamp=stamp, space_guard=guard,
            capture=lambda path: B.production_capture(
                path, deadline=deadline, reserve=reserve, space_check=guard.check,
                project_paths=plan['project_paths']))
        B.need(receipt_path == B.ROOT/('restore-'+stamp+'.json'),
               'BACKUP_DAILY_DATABASE_RECEIPT_IDENTITY')
        receipt_raw = B.publication_read(receipt_path)
        candidate = B.ROOT/('.candidate-'+stamp)
        identity = {**plan, 'request_id': claim['request_id']}
        restore_files(dest, Q.sha(raw), identity, candidate, receipt_path, receipt_raw,
                      json.loads(receipt_raw), deadline=deadline, guard=guard,
                      project_paths=plan['project_paths'],
                      project_links=source['links'])
        guard.check()
        B.need(daily_source_snapshot(plan, deadline=deadline) == source and installed(dest) == commit
               and Q.read_private(DAILY_POLICY) == raw_policy
               and Q.read_private(claim_path) == raw and not any(N.SCRATCH.iterdir()),
               'BACKUP_DAILY_SOURCE_DRIFT')
        daily_rollback(rollback, deadline=deadline)
        B.publication_plan(
            B.ROOT, candidate, plan['configuration_paths'], database_raw=receipt_raw,
            files_raw=B.publication_read(B.ROOT/('files-'+stamp+'.json'), limit=128*1024),
            release=commit, request_id=claim['request_id'], request_sha256=Q.sha(raw),
            started_at=started, now=datetime.now(UTC), deadline=deadline,
            expected_previous=old)
        return daily_recover(dest, deadline=deadline)


def dispatch(dest: Path) -> dict:
    N.require_job_scope(peak_bytes=1, reserve=B.MIN_RESERVE, max_seconds=60)
    pending, started, claimed = (COMPONENT/Q.PENDING, COMPONENT/Q.START, COMPONENT/Q.CLAIM)
    installed(dest)
    if daily_active():
        return dispatch_daily(dest)
    B.need(not Q.present(COMPONENT/HEAP_CLAIM), 'SCOPED_HEAP_RECONCILIATION_REQUIRED')
    if Q.present(COMPONENT/HEAP_START):
        return dispatch_heap_proof(dest)
    B.need(not Q.present(COMPONENT/FILE_CLAIM), 'BACKUP_FILE_CLAIM_RECONCILIATION_REQUIRED')
    if Q.present(COMPONENT/FILE_START):
        return dispatch_files(dest)
    B.need(not Q.present(claimed), 'BACKUP_CLAIM_RECONCILIATION_REQUIRED')
    if Q.present(pending) or Q.present(started):
        with N.backup_interlock():
            commit = installed(dest)
            raw = Q.read_private(pending)
            plan = Q.parse(raw, commit, live=False)
            expiry = datetime.fromisoformat(plan['not_after_utc'])
            if not Q.present(started) and expiry <= datetime.now(UTC):
                Q.result(COMPONENT, plan, raw, 'EXPIRED_UNEXECUTED')
                pending.unlink()
                sync_dir(COMPONENT)
            else:
                plan = Q.parse(raw, commit)
                Q.claim(COMPONENT, raw, plan)
                # No fall-through on error; retain claim for reconciliation.
                deadline = time.monotonic()+plan['max_seconds']
                review(plan)
                old = old_generations(deadline)
                remaining = int(deadline-time.monotonic())
                B.need(remaining >= 60, 'BACKUP_REHEARSAL_DEADLINE')
                try:
                    receipt = N._run_locked(
                        plan['configuration_paths'], peak_bytes=Q.peak(plan),
                        reserve=plan['reserve_bytes'], max_seconds=remaining,
                        guard_margin_bytes=plan['budget']['margin_bytes'],
                        reuse_candidate=candidate_for_plan(plan))
                except RuntimeError as exc:
                    if str(exc) != 'BACKUP_GUARDED_SPACE_LIMIT':
                        raise
                    # A known guarded abort is terminal, not an unknown outcome.
                    # Never clear its markers if scratch cleanup or old archives
                    # cannot be independently verified. No retry or rotation.
                    B.need(N.SCRATCH.resolve(strict=True) == N.SCRATCH
                           and not any(N.SCRATCH.iterdir()), 'BACKUP_RESTORE_STOP_UNKNOWN')
                    B.need(old_generations(time.monotonic()+120) == old,
                           'BACKUP_PROTECTED_GENERATIONS_CHANGED')
                    Q.bounded_failure(COMPONENT, raw, plan)
                    raise
                B.need(old_generations(deadline) == old, 'BACKUP_PROTECTED_GENERATIONS_CHANGED')
                Q.complete(COMPONENT, raw, plan, receipt=receipt.name)
                return {'status': 'DATABASE_RESTORE_VERIFIED', 'receipt': receipt.name,
                        'rotation_authorized': False, 'full_server_restore': False}
    return dispatch_daily(dest)


def file_inputs(digest: str) -> tuple[dict, Path, Path, bytes, dict]:
    """Read only an exact previously accepted database rehearsal."""
    raw = Q.read_private(Q.CONFIG)
    B.need(Q.sha(raw) == digest, 'BACKUP_REVIEW_DIGEST_MISMATCH')
    plan = Q.parse(raw, json.loads(raw)['release'], live=False)
    terminal = json.loads(Q.read_private(Q.result_path(COMPONENT, plan)))
    B.need(terminal['status'] == 'DATABASE_RESTORE_VERIFIED'
           and terminal['request_id'] == plan['request_id']
           and terminal['request_sha256'] == digest
           and terminal['release'] == plan['release']
           and terminal['rotation_authorized'] is False,
           'BACKUP_FILE_RESTORE_TERMINAL')
    name = terminal['restore_receipt']
    B.need(isinstance(name, str) and name.startswith('restore-') and name.endswith('.json')
           and B.STAMP.fullmatch(name[8:-5]) is not None,
           'BACKUP_FILE_RESTORE_RECEIPT_PATH')
    stamp = name[8:-5]
    receipt_raw = Q.read_private(B.ROOT/name)
    receipt = json.loads(receipt_raw)
    candidate = B.ROOT/('.candidate-'+stamp)
    B.need(receipt['status'] == 'DATABASE_RESTORE_VERIFIED'
           and receipt['generation'] == candidate.name
           and receipt['restart'] == receipt['scratch_cleanup'] == 'PASS'
           and receipt['rotation_authorized'] is False
           and receipt['production_write'] is False
           and receipt['full_server_restore'] is False,
           'BACKUP_FILE_RESTORE_DATABASE_PROOF')
    return plan, candidate, B.ROOT/name, receipt_raw, receipt


def file_state(commit: str, digest: str) -> tuple[dict, Path]:
    plan, candidate, _, receipt_raw, _ = file_inputs(digest)
    B.need(not Q.present(B.ROOT/('files-'+candidate.name.removeprefix('.candidate-')+'.json')),
           'BACKUP_FILE_RESTORE_ALREADY_RECORDED')
    return {'release': commit, 'database_request_id': plan['request_id'],
            'database_request_sha256': digest, 'candidate': candidate.name,
            'database_receipt_sha256': Q.sha(receipt_raw),
            'candidate_receipt_sha256': B.file_receipt(candidate/'candidate.json')['sha256']}, (
                COMPONENT/'history'/('file-rehearsal-'+plan['request_id']+'.json'))


def start_files(dest: Path, digest: str) -> dict:
    """Explicit one-shot start intent. Only systemd performs expensive work."""
    manager = Systemctl()
    with N.backup_interlock():
        commit = installed(dest)
        B.need(not daily_active(), 'BACKUP_DAILY_RECONCILIATION_REQUIRED')
        idle(manager)
        B.need(not any(Q.present(COMPONENT/n) for n in
                       (Q.PENDING, Q.START, Q.CLAIM, FILE_START, FILE_CLAIM, HEAP_START, HEAP_CLAIM)),
               'BACKUP_FILE_REHEARSAL_PENDING')
        identity, terminal = file_state(commit, digest)
        B.need(not Q.present(terminal), 'BACKUP_FILE_REQUEST_ALREADY_CONSUMED')
        now = datetime.now(UTC)
        expiry = now+timedelta(minutes=10)
        timer_window(manager, {'not_after_utc': expiry.isoformat(),
                               'max_seconds': FILE_JOB_SECONDS})
        N._filesystem_preflight(4*1024**3, B.MIN_RESERVE)
        intent = {**identity, 'not_after_utc': expiry.isoformat()}
        Q.exclusive(COMPONENT/FILE_START,
                    (json.dumps(intent, sort_keys=True)+'\n').encode())
    manager.run('start', '--no-block', N.PARENT)
    return {'status': 'FILE_RESTORE_START_REQUESTED', 'request_sha256': digest,
            'restore_status': 'NOT_VERIFIED'}


def dispatch_files(dest: Path) -> dict:
    """Claim before mutation. A lost process must be reconciled, never retried."""
    N.require_job_scope(peak_bytes=4*1024**3, reserve=B.MIN_RESERVE,
                        max_seconds=FILE_JOB_SECONDS)
    with N.backup_interlock():
        commit = installed(dest)
        B.need(not any(Q.present(COMPONENT/n) for n in
                       (Q.PENDING, Q.START, Q.CLAIM, FILE_CLAIM, HEAP_START, HEAP_CLAIM)),
               'BACKUP_FILE_REHEARSAL_PENDING')
        raw = Q.read_private(COMPONENT/FILE_START)
        intent = json.loads(raw)
        digest = intent['database_request_sha256']
        B.need(isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest) is not None,
               'BACKUP_FILE_REQUEST_DIGEST')
        identity, terminal = file_state(commit, digest)
        B.need(intent == {**identity, 'not_after_utc': intent['not_after_utc']}
               and not Q.present(terminal), 'BACKUP_FILE_REQUEST_IDENTITY')
        now = datetime.now(UTC)
        expiry = datetime.fromisoformat(intent['not_after_utc'])
        B.need(expiry.utcoffset() == timedelta(0) and now < expiry <= now+timedelta(minutes=10),
               'BACKUP_FILE_REQUEST_EXPIRED')
        N._filesystem_preflight(4*1024**3, B.MIN_RESERVE)
        os.rename(COMPONENT/FILE_START, COMPONENT/FILE_CLAIM)
        sync_dir(COMPONENT)
        deadline = time.monotonic()+FILE_JOB_SECONDS
        old = old_generations(deadline)
        result = file_rehearsal(dest, digest, deadline=deadline)
        B.need(old_generations(deadline) == old, 'BACKUP_PROTECTED_GENERATIONS_CHANGED')
        B.need(Q.read_private(COMPONENT/FILE_CLAIM) == raw
               and result['status'] == 'ARCHIVE_FILE_RESTORE_VERIFIED'
               and result['rotation_authorized'] is False
               and result['full_server_restore'] is False,
               'BACKUP_FILE_CLAIM_DRIFT')
        record = {**identity, 'status': result['status'],
                  'receipt': result['receipt'], 'receipt_sha256': result['receipt_sha256'],
                  'rotation_authorized': False, 'full_server_restore': False,
                  'utc': datetime.now(UTC).isoformat()}
        Q.exclusive(terminal, (json.dumps(record, sort_keys=True)+'\n').encode())
        (COMPONENT/FILE_CLAIM).unlink()
        sync_dir(COMPONENT)
        return result


def file_rehearsal(dest: Path, digest: str, *, deadline: float) -> dict:
    """Private worker under the existing parent service and both locks."""
    N.require_job_scope(peak_bytes=4*1024**3, reserve=B.MIN_RESERVE,
                        max_seconds=FILE_JOB_SECONDS)
    B.need(Q.present(COMPONENT/FILE_CLAIM) and not Q.present(COMPONENT/FILE_START),
           'BACKUP_FILE_CLAIM_REQUIRED')
    plan, candidate, receipt_path, receipt_raw, receipt = file_inputs(digest)
    peak, reserve, margin = 4*1024**3, B.MIN_RESERVE, 1024**3
    N._filesystem_preflight(peak, reserve)
    guard = N.SpaceGuard(B.ROOT, peak, reserve, margin)
    return restore_files(dest, digest, plan, candidate, receipt_path, receipt_raw, receipt,
                         deadline=min(deadline, time.monotonic()+1800), guard=guard)


def restore_files(dest: Path, digest: str, plan: dict, candidate: Path,
                  receipt_path: Path, receipt_raw: bytes, receipt: dict, *,
                  deadline: float, guard: N.SpaceGuard,
                  project_paths: list[str] | None = None,
                  project_links: dict | None = None) -> dict:
    commit = installed(dest)
    stamp = candidate.name.removeprefix('.candidate-')
    name = receipt_path.name
    verified = B.verify_recorded_candidate(candidate, plan['configuration_paths'])
    B.need(verified['files'] == receipt['archive'], 'BACKUP_FILE_RESTORE_ARCHIVE_DRIFT')
    output = B.ROOT/('files-'+stamp+'.json')
    B.need(not Q.present(output), 'BACKUP_FILE_RESTORE_ALREADY_RECORDED')
    def check() -> None:
        B.need(time.monotonic() < deadline, 'BACKUP_FILE_RESTORE_DEADLINE')
        guard.check()
    guard.checkpoint('file_restore')
    with tempfile.TemporaryDirectory(prefix='files-', dir=N.SCRATCH) as folder:
        target = Path(folder)
        with B.pinned_directory(target) as fd:
            project = target/'project'
            config = target/'configuration'
            project.mkdir(mode=0o700)
            config.mkdir(mode=0o700)
            project_proof = B.restore_file_tree(
                candidate/'project.tar.gz', project,
                roots=(tuple(project_paths) if project_paths is not None else
                       ('srv/cripta', 'srv/cripta-share/reports')),
                required=(tuple(project_paths) if project_paths is not None else
                          ('srv/cripta/runtime/current', 'srv/cripta/components',
                           'srv/cripta/source_checkout', 'srv/cripta-share/reports')),
                check=check, parents=(B.project_parent_names(project_paths)
                                      if project_paths is not None else ()))
            if project_links is not None:
                for path, target_link in project_links.items():
                    link = project/path
                    B.need(link.is_symlink() and os.readlink(link) == target_link,
                           'BACKUP_DAILY_RESTORED_LINK_DRIFT')
            config_proof = B.restore_file_tree(
                candidate/'configuration.tar.gz', config,
                roots=('etc', 'var/lib/cripta/dispatcher_v2'),
                required=tuple(plan['configuration_paths']), check=check)
            B.need(config_proof['files'] == len(plan['configuration_paths'])
                   and config_proof['symlinks'] == 0,
                   'BACKUP_FILE_RESTORE_CONFIG_COVERAGE')
            B.need(B.directory_matches(target, fd), 'BACKUP_FILE_RESTORE_TARGET_DRIFT')
    B.need(not any(N.SCRATCH.iterdir()), 'BACKUP_FILE_RESTORE_CLEANUP')
    B.need(B.verify_recorded_candidate(candidate, plan['configuration_paths']) == verified
           and B.publication_read(B.ROOT/name) == receipt_raw
           and installed(dest) == commit, 'BACKUP_FILE_RESTORE_ARCHIVE_DRIFT')
    proof = {'status': 'ARCHIVE_FILE_RESTORE_VERIFIED',
             'release': commit, 'request_id': plan['request_id'],
             'request_sha256': digest, 'generation': candidate.name,
             'database_receipt_sha256': Q.sha(receipt_raw),
             'archive': verified['files'], 'project': project_proof,
             'configuration': config_proof, 'scratch_cleanup': 'PASS',
             'data_ssd_samples': guard.evidence(), 'rotation_authorized': False,
             'full_server_restore': False, 'restored_code_executed': False,
             'verified_at': datetime.now(UTC).isoformat()}
    check()
    Q.exclusive(output, (json.dumps(proof, sort_keys=True)+'\n').encode())
    return {'status': proof['status'], 'receipt': output.name,
            'receipt_sha256': Q.sha(Q.read_private(output)),
            'project': project_proof, 'configuration': config_proof,
            'scratch_cleanup': 'PASS', 'rotation_authorized': False,
            'full_server_restore': False}


def heap_request(raw: bytes, commit: str, *, now: datetime | None = None) -> dict:
    value = json.loads(raw)
    B.need(isinstance(value, dict) and set(value) == {
        'schema_version', 'release', 'request_id', 'relation', 'not_after_utc'}
        and type(value['schema_version']) is int and value['schema_version'] == 1
        and value['release'] == commit and value['relation'] == N.HEAP_RELATION
        and isinstance(value['request_id'], str)
        and re.fullmatch(r'[0-9a-f]{32}', value['request_id']) is not None,
        'SCOPED_HEAP_REQUEST_SCHEMA')
    expiry = datetime.fromisoformat(value['not_after_utc'])
    now = now or datetime.now(UTC)
    B.need(expiry.utcoffset() == timedelta(0) and now < expiry <= now+timedelta(minutes=10),
           'SCOPED_HEAP_REQUEST_EXPIRED')
    return value


def heap_paths(plan: dict) -> tuple[Path, Path]:
    rid = plan['request_id']
    return COMPONENT/'history'/('heap-proof-'+rid+'.json'), B.ROOT/('.heap-proof-'+rid)


def start_heap_proof(dest: Path, digest: str) -> dict:
    manager = Systemctl()
    with N.backup_interlock():
        commit = installed(dest)
        B.need(not daily_active(), 'BACKUP_DAILY_RECONCILIATION_REQUIRED')
        idle(manager)
        B.need(not any(Q.present(COMPONENT/name) for name in
                       (Q.PENDING, Q.START, Q.CLAIM, FILE_START, FILE_CLAIM,
                        HEAP_START, HEAP_CLAIM)), 'SCOPED_HEAP_PENDING')
        raw = Q.read_private(HEAP_CONFIG)
        B.need(Q.sha(raw) == digest, 'SCOPED_HEAP_REQUEST_DIGEST')
        plan = heap_request(raw, commit)
        B.need(not any(Q.present(path) for path in heap_paths(plan)), 'SCOPED_HEAP_CONSUMED')
        timer_window(manager, {**plan, 'max_seconds': N.HEAP_SECONDS})
        N._filesystem_preflight(N.HEAP_PEAK, B.MIN_RESERVE)
        Q.exclusive(COMPONENT/HEAP_START, raw)
    manager.run('start', '--no-block', N.PARENT)
    return {'status': 'SCOPED_HEAP_START_REQUESTED', 'request_sha256': digest,
            'physical_reclaim_authorized': False}


def dispatch_heap_proof(dest: Path) -> dict:
    N.require_job_scope(peak_bytes=N.HEAP_PEAK, reserve=B.MIN_RESERVE,
                        max_seconds=N.HEAP_SECONDS)
    with N.backup_interlock():
        commit = installed(dest)
        B.need(not any(Q.present(COMPONENT/name) for name in
                       (Q.PENDING, Q.START, Q.CLAIM, FILE_START, FILE_CLAIM, HEAP_CLAIM)),
               'SCOPED_HEAP_PENDING')
        raw = Q.read_private(COMPONENT/HEAP_START)
        B.need(raw == Q.read_private(HEAP_CONFIG), 'SCOPED_HEAP_REQUEST_DRIFT')
        plan = heap_request(raw, commit)
        terminal, archive = heap_paths(plan)
        B.need(not Q.present(terminal) and not Q.present(archive), 'SCOPED_HEAP_CONSUMED')
        os.rename(COMPONENT/HEAP_START, COMPONENT/HEAP_CLAIM)
        sync_dir(COMPONENT)
        deadline = time.monotonic()+N.HEAP_SECONDS
        old = old_generations(deadline)
        proof = N.scoped_heap_proof(plan['request_id'], deadline=deadline)
        B.need(old_generations(deadline) == old and installed(dest) == commit
               and Q.read_private(COMPONENT/HEAP_CLAIM) == raw
               and proof['status'] == 'SCOPED_HEAP_RESTORE_VERIFIED'
               and proof['physical_reclaim_authorized'] is False
               and proof['rotation_authorized'] is False
               and proof['full_database_restore'] is False
               and proof['full_server_restore'] is False, 'SCOPED_HEAP_TERMINAL_DRIFT')
        receipt = {**proof, 'release': commit, 'request_id': plan['request_id'],
                   'request_sha256': Q.sha(raw)}
        Q.exclusive(terminal, (json.dumps(receipt, sort_keys=True)+'\n').encode())
        (COMPONENT/HEAP_CLAIM).unlink()
        sync_dir(COMPONENT)
        return {'status': proof['status'], 'receipt': terminal.name,
                'receipt_sha256': Q.sha(Q.read_private(terminal)),
                'physical_reclaim_authorized': False, 'rotation_authorized': False}


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('action', choices=('review', 'authorize', 'start', 'cancel', 'start-files', 'start-heap-proof'), nargs='?')
    parser.add_argument('request_sha256', nargs='?')
    args = parser.parse_args()
    try:
        dest = bootstrap()
        if args.action is None:
            B.need(args.request_sha256 is None, 'BACKUP_JOB_ARGUMENTS')
            value = dispatch(dest)
        else:
            B.need(isinstance(args.request_sha256, str)
                   and re.fullmatch(r'[0-9a-f]{64}', args.request_sha256) is not None,
                   'BACKUP_REQUEST_DIGEST')
            value = (start_files(dest, args.request_sha256)
                     if args.action == 'start-files'
                     else start_heap_proof(dest, args.request_sha256)
                     if args.action == 'start-heap-proof'
                     else controls(dest, args.action, args.request_sha256))
        print(json.dumps(value, sort_keys=True))
        return 0
    except (RuntimeError, OSError, ValueError, TypeError, KeyError) as exc:
        # Only symbolic internal codes; never exception paths or SQL/stderr.
        reason = str(exc)
        if not isinstance(exc, RuntimeError) or not re.fullmatch(r'[A-Z][A-Z0-9_]{1,80}', reason):
            reason = type(exc).__name__
        print(json.dumps({'status': 'BACKUP_BLOCKED', 'authorized': False, 'reason': reason,
                          'reconciliation_required': Q.present(COMPONENT/Q.CLAIM)
                          or Q.present(COMPONENT/Q.START)
                          or Q.present(COMPONENT/FILE_START)
                          or Q.present(COMPONENT/FILE_CLAIM)
                          or Q.present(COMPONENT/HEAP_START)
                          or Q.present(COMPONENT/HEAP_CLAIM)
                          or daily_active()}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
