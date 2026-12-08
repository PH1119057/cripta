"""Root-only admission for the exact #642 owner-approved canary.

The management rail holds its deployment/job interlock. This module has no
scheduler, general-purpose deletion interface or authority over trading units.
The independently reviewed consumer contract is required, not inferred from
systemd liveness. An absent or changed contract blocks before any worker.
"""
from __future__ import annotations

import hashlib
import json
import os
import pwd
import re
import select
import signal
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from . import admission_receipt, attempt_journal
from . import canary_review as review
from .archive_match import Match
from .canary_worker import APPROVED, JOB_ROOT, OWNER_DECISION
from .gate_receipt import Evidence, canonical, digest, need, read_protected, validate_signed

ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
PRIVATE = Path('/srv/cripta/components/private_runtime/releases/'
               '16752a3e525fe7c9fd72cf075c94371787707bec')
PRIVATE_MANIFEST = '60bccaa39252fab5fb1a776c6de5eacc664fe30abaa9e3da0c3ba08281e0684e'
PRIVATE_DEPENDENCIES = 'a669bcdde8ec24410e4efe98d65b0405a221203ff46215503f8051909cde31e3'
LINKS = {'lib64': 'lib', 'bin/python': 'python3', 'bin/python3': '/usr/bin/python3',
         'bin/python3.12': 'python3'}
CONSUMER_ROOT = Path('/usr/local/libexec/cripta-maintenance/storage_retention/consumer-proof-642')
LOCK_CONFLICT = 'ADMISSION_WORKER_RECONCILE_PG_LOCK_NOT_AVAILABLE'
MAX_ADMISSION_ATTEMPTS = 3
ADMISSION_BUDGET_SECONDS = 190


def source_hash(path: Path, limit: int = 32*1024**2) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        st = os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022
             and st.st_size <= limit, 'ADMISSION_SOURCE_PROTECTION')
        raw = f.read(limit+1)
        need(len(raw) == st.st_size, 'ADMISSION_SOURCE_SIZE')
        return hashlib.sha256(raw).hexdigest()


def component_directory(path: Path) -> None:
    """Attest protected CORE directories without changing their group ownership.

    The maintenance receipt/payload directories remain strictly root:root.
    Component releases use root:cripta for read/traverse access. Neither a
    group-writable ancestor nor a symlink is accepted.
    """
    base = Path('/srv/cripta/components')
    need(path.is_absolute() and path.is_relative_to(base)
         and path.resolve() == path, 'ADMISSION_COMPONENT_PATH')
    cripta_gid = pwd.getpwnam('cripta').pw_gid
    need(cripta_gid != 0, 'ADMISSION_COMPONENT_GROUP')
    for parent in (path, *path.parents):
        st = parent.lstat()
        allowed_groups = (0, cripta_gid) if parent.is_relative_to(base) else (0,)
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0
             and st.st_gid in allowed_groups and not st.st_mode & 0o022,
             'ADMISSION_COMPONENT_DIRECTORY')


def dependency_fingerprint(root: Path) -> str:
    component_directory(root)
    records = []
    links = {}
    total = 0
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in sorted(dirs+files):
            p = Path(base)/name
            rel = p.relative_to(root).as_posix()
            s = p.lstat()
            need(s.st_uid == 0, 'ADMISSION_DEPENDENCY_OWNER')
            if stat.S_ISLNK(s.st_mode):
                kind, value = 'L', os.readlink(p)
                need(LINKS.get(rel) == value, 'ADMISSION_DEPENDENCY_LINK')
                links[rel] = value
            elif stat.S_ISDIR(s.st_mode):
                need(not s.st_mode & 0o022, 'ADMISSION_DEPENDENCY_DIRECTORY')
                kind, value = 'D', ''
            else:
                kind, value = 'F', source_hash(p)
                total += s.st_size
            records.append((rel, kind, stat.S_IMODE(s.st_mode),
                            0 if kind == 'D' else s.st_size, value))
            need(len(records) <= 100000 and total <= 2*1024**3, 'ADMISSION_DEPENDENCY_BOUND')
    need(links == LINKS, 'ADMISSION_DEPENDENCY_LINK_SET')
    h = hashlib.sha256()
    for rel, kind, mode, size, value in sorted(records):
        h.update(f'{kind}\0{rel}\0{mode:o}\0{size}\0{value}\n'.encode())
    return h.hexdigest()


def attest_signed_client() -> None:
    """Check installed helper bytes and dependency identity, not service status."""
    component_directory(PRIVATE)
    raw = review.sealed_file(PRIVATE/'COMPONENT_MANIFEST.json', 1024*1024)
    need(hashlib.sha256(raw).hexdigest() == PRIVATE_MANIFEST, 'ADMISSION_PRIVATE_MANIFEST')
    m = json.loads(raw)
    expected = {k: v for k, v in m['files'].items() if k.startswith('signed-client/')}
    actual = {}
    for p in (PRIVATE/'signed-client').rglob('*'):
        if p.is_dir():
            component_directory(p)
        else:
            actual[p.relative_to(PRIVATE).as_posix()] = source_hash(p)
    need(actual == expected and len(actual) == 439
         and 'signed-client/component_release_signed_evidence.py' in actual,
         'ADMISSION_SIGNED_CLIENT_DRIFT')
    need(m['dependency_fingerprint'] == PRIVATE_DEPENDENCIES
         and dependency_fingerprint(PRIVATE/'.venv') == PRIVATE_DEPENDENCIES,
         'ADMISSION_SIGNED_DEPENDENCY_DRIFT')


def signed_read(identities: dict[str, str]) -> dict:
    client = PRIVATE/'signed-client'
    result = subprocess.run(
        ['/usr/sbin/runuser', '-u', 'cripta', '--', '/usr/bin/env',
         'PYTHONNOUSERSITE=1', 'PYTHONDONTWRITEBYTECODE=1',
         'PYTHONPATH='+str(client/'src')+':'+str(client),
         str(PRIVATE/'.venv/bin/python'), '-B',
         str(client/'component_release_signed_evidence.py')],
        env=ENV, capture_output=True, timeout=35, check=True)
    need(0 < len(result.stdout) <= 128*1024, 'ADMISSION_SIGNED_SIZE')
    value = json.loads(result.stdout)
    validate_signed(value, datetime.now(UTC), identities)
    return value


def consumer_roots() -> dict[str, str]:
    """Configured and loaded source identity only; service liveness is irrelevant."""
    units = subprocess.run(
        ['/usr/bin/systemctl', 'list-units', '--type=service', '--all',
         '--no-legend', '--plain', '--no-pager'], env=ENV, capture_output=True,
        text=True, timeout=10, check=True).stdout
    result = {}
    for line in units.splitlines():
        fields = line.split()
        if not fields or not fields[0].startswith('cripta-'):
            continue
        unit = fields[0]
        out = subprocess.run(
            ['/usr/bin/systemctl', 'show', unit, '-p', 'WorkingDirectory',
             '-p', 'MainPID', '--no-pager'], env=ENV, capture_output=True,
            text=True, timeout=5, check=True).stdout
        info = dict(line.split('=', 1) for line in out.splitlines() if '=' in line)
        wd = info.get('WorkingDirectory', '')
        if not wd.startswith('/srv/cripta/components/'):
            continue
        root = Path(wd)
        component_directory(root)
        pid = int(info['MainPID'])
        if pid:
            need(Path('/proc', str(pid), 'cwd').resolve(strict=True) == root,
                 'ADMISSION_CONSUMER_LOADED_ROOT')
        # PID zero is an ordinary configured consumer, not a deletion blocker.
        result[unit] = wd
    need(0 < len(result) <= 100, 'ADMISSION_CONSUMER_ROOT_SET')
    return result


def consumer_source_inventory(roots: dict[str, str], *,
                              tokens: tuple[bytes, ...] = (
                                  b'account_state_generations',
                                  b'trading_capacity_snapshots',
                              )) -> dict[str, str]:
    """Detect source inventory drift; semantic classification is independently reviewed."""
    result = {}
    for root in sorted(set(roots.values())):
        release = Path(root)
        # Some installed components have a flat entrypoint at release root.
        # Do not mistake a copied operations/ file for the loaded source.
        files = list(release.glob('*.py'))
        for sub in ('operations', 'src'):
            files.extend((release/sub).rglob('*.py'))
        need(len(files) <= 20000, 'ADMISSION_CONSUMER_SCAN_BOUND')
        for p in files:
            need(not p.is_symlink() and p.is_file(), 'ADMISSION_CONSUMER_SOURCE_TYPE')
            st = p.lstat()
            need(st.st_uid == 0 and not st.st_mode & 0o022
                 and st.st_size <= 2*1024**2, 'ADMISSION_CONSUMER_SOURCE_SIZE')
            raw = p.read_bytes()
            if any(token in raw for token in tokens):
                component_directory(p.parent)
                result[str(p)] = source_hash(p)
                need(len(result) <= 2000, 'ADMISSION_CONSUMER_SOURCE_BOUND')
    return result


def consumer_contract(family: str, installed_sha: str) -> str:
    """Require independent reviewed dependency evidence for this exact plan.

    The contract is a separate root-protected artifact. Its source inventory
    is rechecked here; an active/inactive status flag cannot authorize deletion.
    An independent reviewer must establish completeness and semantic coverage
    before placing the contract. Never generate that contract from this worker.
    """
    value = read_protected(CONSUMER_ROOT/(family+'.json'))
    need(set(value) == {'owner_decision', 'family', 'installed_sha', 'plan_sha256',
                       'dependency_review_sha256', 'roots', 'sources'}
         and value['owner_decision'] == OWNER_DECISION
         and value['family'] == family and value['installed_sha'] == installed_sha
         and value['plan_sha256'] == APPROVED[family][1],
         'ADMISSION_CONSUMER_SCOPE')
    from .gate_receipt import HEX
    need(HEX.fullmatch(value['dependency_review_sha256']) is not None
         and isinstance(value['sources'], dict) and 0 < len(value['sources']) <= 2000,
         'ADMISSION_CONSUMER_EVIDENCE')
    roots = consumer_roots()
    need(value['roots'] == roots and value['sources'] == consumer_source_inventory(roots),
         'ADMISSION_CONSUMER_INVENTORY_DRIFT')
    for name, expected in sorted(value['sources'].items()):
        p = Path(name)
        need(p.is_absolute() and p.is_relative_to('/srv/cripta/components')
             and p.suffix == '.py' and HEX.fullmatch(expected) is not None,
             'ADMISSION_CONSUMER_SOURCE')
        component_directory(p.parent)
        need(source_hash(p) == expected, 'ADMISSION_CONSUMER_SOURCE_DRIFT')
    return digest(value)


def write_once(path: Path, value: dict) -> None:
    review.protected_directory(path.parent)
    raw = canonical(value)+b'\n'
    need(len(raw) <= 128*1024, 'ADMISSION_CONTEXT_SIZE')
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o444)
    with os.fdopen(fd, 'wb') as f:
        os.fchmod(f.fileno(), 0o444)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    dfd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def make_approval(report: dict, family: str, installed_sha: str,
                  manifest: str, consumer_sha: str) -> tuple[dict, Evidence]:
    """Owner decision fixes the exact plan, never merely a row count."""
    need(family in APPROVED and report['family'] == family
         and report['authorized'] is False
         and (report['batch_sha256'], report['plan_sha256']) == APPROVED[family],
         'ADMISSION_OWNER_PLAN')
    plan = attempt_journal.decode_plan(report['plan'])
    need(plan.sha256 == APPROVED[family][1], 'ADMISSION_PLAN_DRIFT')
    raw = report['archive_match']
    match = Match(raw['table'], tuple(raw['columns']), raw['count'],
                  raw['ids_sha256'], raw['rows_sha256'])
    need(match.table == plan.table and match.columns == plan.columns
         and match.count == len(plan.delete_ids)
         and digest(asdict(match)) == report['archive_match_sha256'],
         'ADMISSION_ARCHIVE_MATCH')
    db = report['db_evidence']
    proofs = {'archive_sha256': report['archive_sha256'],
              'restore_proof_sha256': report['restore_proof_sha256'],
              'consumer_proof_sha256': consumer_sha,
              'temporal_proof_sha256': db['temporal_sha256']}
    need(proofs['archive_sha256'] == review.ARCHIVE_SHA
         and proofs['restore_proof_sha256'] == review.PROOF_SHA,
         'ADMISSION_ARCHIVE_SCOPE')
    approval = {'schema_version': 1, 'operation': 'RETENTION_DELETE',
                'authorization': 'EXACT_BATCH', 'installed_sha': installed_sha,
                'installed_manifest_sha256': manifest, 'table': plan.table,
                'batch_sha256': report['batch_sha256'], 'plan_sha256': plan.sha256,
                'archive_match_sha256': report['archive_match_sha256'], **proofs}
    evidence = Evidence(match, {**proofs, 'policy_sha256': digest(approval)},
                        db['local_financial'], db['account_identities'])
    return approval, evidence


def worker_failure_code(output: bytes) -> str:
    """Preserve bounded structured failure evidence, never raw child output."""
    fallback = 'ADMISSION_WORKER_NOT_ACCEPTED_RECONCILE'
    if not 0 < len(output) <= 4096:
        return fallback
    try:
        value = json.loads(output)
    except (UnicodeDecodeError, ValueError):
        return fallback
    if (not isinstance(value, dict) or set(value) != {'status', 'authorized', 'reason'}
            or value['status'] != 'BLOCKED' or value['authorized'] is not False):
        return fallback
    reason = value['reason']
    if not isinstance(reason, str):
        return fallback
    reason = {'QueryCanceled': 'PG_QUERY_CANCELED',
              'LockNotAvailable': 'PG_LOCK_NOT_AVAILABLE',
              'OperationalError': 'PG_OPERATIONAL_ERROR',
              'DeadlockDetected': 'PG_DEADLOCK_DETECTED'}.get(reason, reason)
    if re.fullmatch(
        r'(?:RECEIPT|GATE|CANARY|STATE_RETENTION|BOUND|HISTORICAL|PG|CAPACITY|ATTEMPT|JOURNAL|RUN)'
        r'_[A-Z0-9_]{1,60}', reason
    ) is None:
        return fallback
    return 'ADMISSION_WORKER_RECONCILE_' + reason


def read_ready(stream: BinaryIO, timeout: float = 60) -> bytes:
    """One bounded line from the sealed worker, with a total deadline."""
    deadline = time.monotonic() + timeout
    raw = bytearray()
    while len(raw) <= 4096:
        remaining = deadline - time.monotonic()
        need(remaining > 0 and bool(select.select([stream], [], [], remaining)[0]),
             'ADMISSION_WORKER_PREPARE_TIMEOUT_RECONCILE')
        chunk = os.read(stream.fileno(), 4097-len(raw))
        need(bool(chunk), 'ADMISSION_WORKER_PREPARE_EOF_RECONCILE')
        raw.extend(chunk)
        if b'\n' in raw:
            need(len(raw) <= 4096 and raw.endswith(b'\n') and raw.count(b'\n') == 1,
                 'ADMISSION_WORKER_PREPARE_PROTOCOL_RECONCILE')
            return bytes(raw)
    raise RuntimeError('ADMISSION_WORKER_PREPARE_PROTOCOL_RECONCILE')


def prepared_worker(path: Path, family: str, audit: bytes, plan_sha: str,
                    publish: Callable[[], str], *, deadline: float | None = None
                    ) -> tuple[dict, str]:
    """Prepare postgres before requesting signed evidence, without DB locks.

    The inherited anonymous file carries only the exact pinned audit bytes.
    Every failure preserves the attempt; never issue a second mutation.
    """
    with tempfile.TemporaryFile(mode='w+b') as source:
        source.write(audit)
        source.seek(0)
        worker = subprocess.Popen(
            ['/usr/sbin/runuser', '-u', 'postgres', '--', '/usr/bin/python3', '-I', '-B',
             str(path/'canary_review.py'), '--approved-worker', family],
            stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=ENV, start_new_session=True, bufsize=0)
        try:
            assert worker.stdout is not None
            ready = read_ready(worker.stdout, remaining(deadline, 60))
            try:
                message = json.loads(ready)
            except (ValueError, UnicodeDecodeError):
                message = None
            need(message == {'status': 'CANARY_WORKER_PREPARED', 'family': family,
                             'plan_sha256': plan_sha}, worker_failure_code(ready))
            need(worker.poll() is None, 'ADMISSION_WORKER_EXITED_RECONCILE')
            receipt_sha = publish()
            output, _ = worker.communicate(timeout=remaining(deadline, 60))
            need(worker.returncode == 0, worker_failure_code(output))
            need(0 < len(output) <= 128*1024, 'ADMISSION_WORKER_RESULT_SIZE_RECONCILE')
            result = json.loads(output)
            need(isinstance(result, dict), 'ADMISSION_WORKER_RESULT_RECONCILE')
            return result, receipt_sha
        finally:
            if worker.poll() is None:
                try:
                    os.killpg(worker.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                worker.wait(timeout=5)
            if worker.stdout is not None:
                worker.stdout.close()


def remaining(deadline: float | None, limit: float) -> float:
    available = limit if deadline is None else min(limit, deadline-time.monotonic())
    need(available > 0, 'ADMISSION_BUDGET_EXHAUSTED')
    return available


def read_db_report(path: Path, family: str, audit: bytes, deadline: float) -> dict:
    proc = subprocess.run(
        ['/usr/sbin/runuser', '-u', 'cripta', '--', '/usr/bin/python3', '-I', '-B',
         str(path/'canary_review.py'), '--db-review', family],
        input=audit, env=ENV, capture_output=True, timeout=remaining(deadline, 60), check=True)
    need(0 < len(proc.stdout) <= review.MAX_WIRE, 'ADMISSION_REVIEW_WIRE')
    return json.loads(proc.stdout)


def retire_lock_attempt(job: Path, approval: dict, context: dict,
                        original: dict, fresh: dict) -> str:
    """Retire only a terminal pre-journal lock refusal with exact readback.

    The caller has joined the worker and holds the existing host/job locks.
    Unknown outcomes, pending journals and changed rows are never retried.
    Preserve all original receipt bytes and a separate reconciliation record.
    """
    review.protected_directory(job)
    need({p.name for p in job.iterdir()} ==
         {'approval.json', 'context.json', 'receipt.json', 'journal'},
         'ADMISSION_RETRY_ARTIFACTS')
    actor = pwd.getpwnam('postgres')
    st = (job/'journal').lstat()
    need(stat.S_ISDIR(st.st_mode) and st.st_uid == actor.pw_uid
         and st.st_gid == actor.pw_gid and stat.S_IMODE(st.st_mode) == 0o700
         and not any((job/'journal').iterdir()), 'ADMISSION_RETRY_JOURNAL')
    need(canonical(read_protected(job/'approval.json')) == canonical(approval)
         and canonical(read_protected(job/'context.json')) == canonical(context),
         'ADMISSION_RETRY_CONTEXT')
    receipt = read_protected(job/'receipt.json')
    need(all(receipt.get(k) == v for k, v in approval.items())
         and receipt.get('policy_sha256') == digest(approval), 'ADMISSION_RETRY_RECEIPT')
    # The independent cripta read-only child reconstructed all 10 row hashes,
    # the exact classification/page and temporal/financial/account evidence.
    need(all(fresh.get(k) == original[k] for k in (
        'family', 'table', 'page_sha256', 'batch_sha256', 'plan',
        'plan_sha256', 'db_evidence', 'authorized'))
         and fresh['authorized'] is False, 'ADMISSION_RETRY_PAGE_DRIFT')
    receipt_sha = digest(receipt)
    archive = job.with_name(job.name+'-reconciled-'+receipt_sha)
    need(not os.path.lexists(archive), 'ADMISSION_RETRY_ARCHIVE_EXISTS')
    write_once(job/'reconciled.json', {
        'reason': LOCK_CONFLICT, 'disposition': 'ORIGINAL_PAGE_PRESENT',
        'receipt_sha256': receipt_sha, 'plan_sha256': approval['plan_sha256'],
        'journal_pending': False, 'observed_at': datetime.now(UTC).isoformat(),
    })
    os.rename(job, archive)
    fd = os.open(job.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return receipt_sha


def run(path: Path, family: str) -> dict[str, Any]:
    """Bounded admission retries only after independently proven no mutation."""
    need(os.geteuid() == os.getegid() == 0 and family in APPROVED,
         'ADMISSION_ROOT_SCOPE')
    deadline = time.monotonic() + ADMISSION_BUDGET_SECONDS
    review.protected_directory(JOB_ROOT)
    job = JOB_ROOT/family
    need(not os.path.lexists(job), 'ADMISSION_EXISTING_ATTEMPT_RECONCILE')
    manifest = review.check_installed(path)
    consumer = consumer_contract(family, path.name)
    attest_signed_client()
    audit = review.read_audit()
    modules = tuple(__import__(review.PACKAGE+'.'+name, fromlist=['__name__']) for name in (
        'state_retention', 'db_evidence', 'historical_fence', 'attempt_plan',
        'archive_evidence', 'gate_receipt'))
    report = review.archive_check(
        modules, read_db_report(path, family, audit, deadline), family)
    approval, evidence = make_approval(report, family, path.name, manifest, consumer)
    plan = attempt_journal.decode_plan(report['plan'])
    from . import state_retention
    batch = state_retention.Batch(family, review.CUTOFF, review.CUTOFF, 10, None,
                                  report['page_sha256'], plan.delete_ids)
    from .canary_worker import approved
    approved(family, batch, plan)
    context = {'owner_decision': OWNER_DECISION, 'family': family,
               'installed_sha': path.name, 'installed_manifest_sha256': manifest,
               'batch_sha256': approval['batch_sha256'], 'plan': asdict(plan),
               'plan_sha256': plan.sha256, 'match': asdict(evidence.match),
               **{k: v for k, v in evidence.digests.items() if k != 'temporal_proof_sha256'}}
    retries = []
    for attempt in range(MAX_ADMISSION_ATTEMPTS):
        need(remaining(deadline, 190) >= 45, 'ADMISSION_BUDGET_EXHAUSTED')
        need(review.check_installed(path) == manifest
             and consumer_contract(family, path.name) == consumer,
             'ADMISSION_PREPARED_DRIFT')
        job.mkdir(mode=0o755)
        os.chmod(job, 0o755)
        actor = pwd.getpwnam('postgres')
        journal = job/'journal'
        journal.mkdir(mode=0o700)
        os.chown(journal, actor.pw_uid, actor.pw_gid)
        os.chmod(journal, 0o700)
        write_once(job/'approval.json', approval)
        write_once(job/'context.json', context)

        def publish() -> str:
            need(remaining(deadline, 190) >= 40, 'ADMISSION_BUDGET_EXHAUSTED')
            signed = signed_read(evidence.account_identities)
            need(remaining(deadline, 190) >= 5, 'ADMISSION_BUDGET_EXHAUSTED')
            return admission_receipt.publish(
                job/'approval.json', job/'receipt.json',
                expected_approval_sha=digest(approval), table=plan.table, batch=batch, plan=plan,
                evidence=evidence, signed=signed, installed_sha=path.name,
                installed_manifest_sha=manifest)

        try:
            result, receipt_sha = prepared_worker(
                path, family, audit, plan.sha256, publish, deadline=deadline)
        except RuntimeError as exc:
            if (str(exc) != LOCK_CONFLICT or attempt+1 == MAX_ADMISSION_ATTEMPTS
                    or remaining(deadline, 190) < 55):
                raise
            # Only a joined worker's explicit NOWAIT refusal is eligible.
            # No DELETE pending record, no unexplained error, no stale receipt reuse.
            need(not any(journal.iterdir()), 'ADMISSION_RETRY_JOURNAL')
            fresh = read_db_report(path, family, audit, deadline)
            retries.append(retire_lock_attempt(job, approval, context, report, fresh))
            time.sleep(0.3)
            continue
        need(result['phase'] == 'BATCH_COMMIT_OBSERVED'
             and result['receipt_sha256'] == receipt_sha
             and result['plan_sha256'] == plan.sha256
             and result['deleted'] == len(plan.delete_ids), 'ADMISSION_OUTCOME_UNKNOWN')
        need(review.check_installed(path) == manifest
             and consumer_contract(family, path.name) == consumer,
             'ADMISSION_POST_COMMIT_IDENTITY_DRIFT')
        result['reconciled_lock_attempts'] = retries
        write_once(job/'terminal.json', result)
        return result
    raise RuntimeError('ADMISSION_BUDGET_EXHAUSTED')
