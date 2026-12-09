"""Fixed rolling maintenance job: independent reader, root admission, postgres worker.

No caller SQL, arbitrary targets or self-issued policy. All production DELETEs
use the existing exact transaction, archive, signed and write-ahead gates.
One bounded page per tick, persistent cursor, round-robin across reviewed families and their scopes.
"""
from __future__ import annotations

import base64
import fcntl
import json
import os
import pwd
import re
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from . import (
    admission_receipt,
    attempt_journal,
    attempt_plan,
    canary_admission,
    canary_review,
    db_evidence,
    rolling_ledger,
    rolling_plan,
    rolling_policy,
    rolling_prepare,
    rolling_wire,
    run_batch,
    state_retention,
)
from .archive_evidence import ArchiveEvidence
from .archive_match import Match
from .canary_worker import PreparedCanaryVerifier
from .gate_receipt import Evidence, batch_digest, canonical, digest, need, read_protected
from .historical_fence import from_audit
from .reconciliation_executor import _page, _schema, prepare

COMPONENT = canary_review.ROOT.parent/'rolling_state_retention'
ROOT = COMPONENT/'rolling-642'
ENV = canary_admission.ENV
GLOBAL_LOCK = Path('/run/lock/cripta-install-verified-release.lock')
DEPLOY_LOCK = COMPONENT.parent/'deploy.lock'
READER_DSN = 'dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5'
WORKER_DSN = 'dbname=cripta user=postgres host=/var/run/postgresql connect_timeout=5'
MAX_WIRE = canary_review.MAX_WIRE


PARENT_UNIT = 'cripta-state-retention.service'
ACTOR_PREFIX = 'cripta-state-retention-actor-'
HARDENING = (
    'NoNewPrivileges=true', 'PrivateTmp=true', 'ProtectSystem=strict',
    'ProtectHome=true', 'ProtectKernelTunables=true', 'ProtectKernelModules=true',
    'ProtectControlGroups=true', 'RestrictSUIDSGID=true', 'LockPersonality=true',
)
ACTORS = {'reader': 'cripta', 'observer': 'cripta', 'signed': 'cripta',
          'worker': 'postgres', 'archive': 'postgres', 'scratch': 'postgres'}
PG_BIN = Path('/usr/lib/postgresql/16/bin')


def unit_state(unit: str) -> dict[str, str]:
    result = subprocess.run(
        ['/usr/bin/systemctl', 'show', unit, '-p', 'LoadState', '-p', 'ActiveState',
         '-p', 'MainPID', '-p', 'ControlPID', '-p', 'Job', '-p', 'User',
         '-p', 'Group', '-p', 'Transient'],
        env=ENV, text=True, capture_output=True, timeout=8)
    return dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)


def require_parent() -> None:
    # No external CLI or general-purpose privileged process launcher.
    need(os.geteuid() == os.getegid() == 0
         and unit_state(PARENT_UNIT).get('MainPID') == str(os.getpid()),
         'ROLLING_NATIVE_PARENT_IDENTITY')


def actor_unit(role: str) -> str:
    need(role in ACTORS, 'ROLLING_NATIVE_ROLE')
    return ACTOR_PREFIX+role+'-'+uuid4().hex+'.service'


def actor_arguments(unit: str, role: str, argv: list[str], env: dict,
                    seconds: int, writable: tuple[Path, ...] = (),
                    *, wait: bool = True) -> list[str]:
    """The installed scheduler selects a closed actor role; systemd sets UID.

    All child units keep the parent's hardening and lifetime binding. No shell,
    PAM UID change, privilege elevation or configurable executable is used.
    The only mutable paths are the existing exact journal or disposable cluster.
    """
    need(role in ACTORS and re.fullmatch(
        ACTOR_PREFIX+role+r'-[0-9a-f]{32}\.service', unit) is not None
         and 1 <= seconds <= 2100 and wait == (role != 'scratch'),
         'ROLLING_NATIVE_SCOPE')
    if role in ('reader', 'observer', 'worker'):
        action = {'reader': '--rolling-read', 'observer': '--rolling-observe',
                  'worker': '--rolling-worker'}[role]
        need(len(argv) == 5 and argv[:3] == ['/usr/bin/python3', '-I', '-B']
             and argv[4] == action, 'ROLLING_NATIVE_READER_COMMAND')
        path = Path(argv[3])
        need(path.name == 'canary_review.py' and path.parent.parent == COMPONENT/'releases'
             and re.fullmatch(r'[0-9a-f]{40}', path.parent.name) is not None
             and (COMPONENT/'current').resolve() == path.parent,
             'ROLLING_NATIVE_RELEASE_IDENTITY')
        need(writable == ((ROOT/'active/journal',) if role == 'worker' else ()),
             'ROLLING_NATIVE_JOURNAL_SCOPE')
    elif role == 'signed':
        client = canary_admission.PRIVATE/'signed-client'
        need(argv == [str(canary_admission.PRIVATE/'.venv/bin/python'), '-B',
                      str(client/'component_release_signed_evidence.py')]
             and not writable and env.get('PYTHONPATH') ==
             str(client/'src')+':'+str(client), 'ROLLING_NATIVE_SIGNED_COMMAND')
    else:
        from . import rolling_archive

        binary = Path(argv[0])
        need(binary.parent == PG_BIN and binary.name in (
            ('postgres',) if role == 'scratch' else
            ('psql', 'pg_dump', 'pg_restore', 'initdb', 'createdb')),
            'ROLLING_NATIVE_PG_COMMAND')
        if writable:
            need(len(writable) == 1, 'ROLLING_NATIVE_SCRATCH_SCOPE')
            scratch = writable[0]
            actor = pwd.getpwnam('postgres')
            st = scratch.lstat()
            need(scratch.parent == rolling_archive.SCRATCH_ROOT
                 and re.fullmatch(r'r-[a-z0-9_]{8}', scratch.name) is not None
                 and scratch.resolve() == scratch and stat.S_ISDIR(st.st_mode)
                 and st.st_uid == actor.pw_uid and st.st_gid == actor.pw_gid
                 and stat.S_IMODE(st.st_mode) == 0o700, 'ROLLING_NATIVE_SCRATCH_SCOPE')
            target = '--host='+str(scratch/'s')
            if binary.name in ('initdb', 'postgres'):
                need('-D' in argv and argv[argv.index('-D')+1] == str(scratch/'data'),
                     'ROLLING_NATIVE_SCRATCH_DATA')
            else:
                need(target in argv and '--port=6542' in argv
                     and '--username=postgres' in argv, 'ROLLING_NATIVE_RESTORE_TARGET')
        else:
            need(role == 'archive' and binary.name in ('psql', 'pg_dump')
                 and all(x in argv for x in rolling_archive.PRODUCTION)
                 and 'default_transaction_read_only=on' in env.get('PGOPTIONS', ''),
                 'ROLLING_NATIVE_SOURCE_READONLY')
    need(set(env) <= {'PATH', 'LANG', 'LC_ALL', 'PGOPTIONS', 'PYTHONNOUSERSITE',
                      'PYTHONDONTWRITEBYTECODE', 'PYTHONPATH'}
         and env.get('PATH') == '/usr/bin:/bin', 'ROLLING_NATIVE_ENV')
    actor = ACTORS[role]
    cmd = ['/usr/bin/systemd-run', '--unit='+unit, '--quiet', '--collect']
    if wait:
        cmd += ['--wait', '--pipe']
    props = (*HARDENING, 'User='+actor, 'Group='+actor, 'Type=exec',
             'KillMode=control-group', 'TimeoutStopSec=30s',
             'RuntimeMaxSec='+str(seconds)+'s', 'PartOf='+PARENT_UNIT,
             'BindsTo='+PARENT_UNIT)
    if role == 'scratch':
        props += ('KillSignal=SIGINT',)
    cmd += ['--property='+p for p in props]
    cmd += ['--property=ReadWritePaths='+str(p) for p in writable]
    cmd += ['--setenv='+k+'='+v for k, v in sorted(env.items())]
    return [*cmd, '--', *argv]


def stop_actor(unit: str, role: str) -> None:
    state = unit_state(unit)
    if state.get('LoadState') == 'not-found':
        return
    need(state.get('Transient') == 'yes' and state.get('User') == ACTORS[role]
         and state.get('Group') == ACTORS[role], 'ROLLING_NATIVE_UNIT_IDENTITY')
    if state.get('ActiveState') not in ('inactive', 'failed') or state.get('Job'):
        subprocess.run(['/usr/bin/systemctl', 'stop', unit], env=ENV,
                       capture_output=True, timeout=40, check=True)
    state = unit_state(unit)
    need(state.get('LoadState') == 'not-found' or (
        state.get('ActiveState') in ('inactive', 'failed')
        and state.get('MainPID') == state.get('ControlPID') == '0'
        and not state.get('Job')), 'ROLLING_NATIVE_UNIT_NOT_STOPPED')


@contextmanager
def actor_process(role: str, argv: list[str], *, env: dict, seconds: int,
                  writable: tuple[Path, ...] = (), **pipes):
    require_parent()
    unit = actor_unit(role)
    need(unit_state(unit).get('LoadState') == 'not-found', 'ROLLING_NATIVE_UNIT_EXISTS')
    command = actor_arguments(unit, role, argv, env, seconds, writable)
    with subprocess.Popen(command, env=ENV, start_new_session=True, **pipes) as proc:
        try:
            yield proc
        finally:
            # CLI death is not service death. Stop and verify the exact unit
            # before any caller can reconcile a worker or reclaim scratch.
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
            stop_actor(unit, role)


def actor_run(role: str, argv: list[str], *, env: dict, seconds: int,
              writable: tuple[Path, ...] = (), data: bytes = b'') -> bytes:
    with actor_process(role, argv, env=env, seconds=seconds, writable=writable,
                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL) as proc:
        output, _ = proc.communicate(input=data, timeout=seconds+8)
        need(proc.returncode == 0, 'ROLLING_NATIVE_'+role.upper()+'_FAILED')
        return output


def scratch_start(scratch: Path, argv: list[str], env: dict, seconds: int) -> str:
    require_parent()
    unit = actor_unit('scratch')
    need(unit_state(unit).get('LoadState') == 'not-found', 'ROLLING_NATIVE_UNIT_EXISTS')
    command = actor_arguments(unit, 'scratch', argv, env, seconds, (scratch,), wait=False)
    try:
        subprocess.run(command, env=ENV, capture_output=True, timeout=30, check=True)
        state = unit_state(unit)
        need(state.get('Transient') == 'yes' and state.get('User') == 'postgres'
             and state.get('Group') == 'postgres' and state.get('ActiveState') == 'active'
             and int(state.get('MainPID', '0')) > 0, 'ROLLING_NATIVE_SCRATCH_START')
        return unit
    except BaseException:
        stop_actor(unit, 'scratch')
        raise


def native_signed_read(identities: dict[str, str]) -> dict:
    client = canary_admission.PRIVATE/'signed-client'
    raw = actor_run('signed', [str(canary_admission.PRIVATE/'.venv/bin/python'), '-B',
                                str(client/'component_release_signed_evidence.py')],
                    env={**ENV, 'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1',
                         'PYTHONPATH': str(client/'src')+':'+str(client)}, seconds=35)
    need(0 < len(raw) <= 128*1024, 'ADMISSION_SIGNED_SIZE')
    value = json.loads(raw)
    canary_admission.validate_signed(value, datetime.now(UTC), identities)
    return value


@contextmanager
def host_lock():
    """Same actual host/deployment interlocks as the existing maintenance rail."""
    descriptors = []
    try:
        for path in (GLOBAL_LOCK, DEPLOY_LOCK):
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
            descriptors.append(fd)
            st = os.fstat(fd)
            need(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0
                 and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o600,
                 'ROLLING_HOST_LOCK_IDENTITY')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = subprocess.run(
            ['/usr/bin/systemctl', 'show', 'cripta-release-controller.service',
             '-p', 'ActiveState', '-p', 'MainPID', '-p', 'ControlPID', '-p', 'Job'],
            env=ENV, capture_output=True, text=True, check=True, timeout=5).stdout
        values = dict(x.split('=', 1) for x in state.splitlines())
        need(values['ActiveState'] in ('inactive', 'failed')
             and values['MainPID'] == values['ControlPID'] == '0'
             and not values['Job'], 'ROLLING_RELEASE_CONTROLLER_ACTIVE')
        need(not os.path.lexists(COMPONENT/'deployment.pending'),
             'ROLLING_DEPLOYMENT_PENDING')
        no_workers()
        yield
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def no_workers() -> None:
    # Do not overlap a manually launched exact canary worker or a
    # surviving child of an interrupted rolling job.
    units = subprocess.run(
        ['/usr/bin/systemctl', 'list-units', ACTOR_PREFIX+'*.service',
         '--type=service', '--all', '--no-legend', '--plain', '--no-pager'],
        env=ENV, capture_output=True, text=True, timeout=8, check=True).stdout
    for line in units.splitlines():
        fields = line.split()
        if fields and fields[0].startswith(ACTOR_PREFIX):
            need(unit_state(fields[0]).get('ActiveState') in ('inactive', 'failed'),
                 'ROLLING_EXISTING_NATIVE_ACTOR')
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            args = (proc/'cmdline').read_bytes().split(b'\0')
        except FileNotFoundError:
            continue
        need(not any(x in args for x in
                     (b'--rolling-worker', b'--approved-worker', b'--approved-admission')),
             'ROLLING_EXISTING_WORKER')


def reader_actor() -> None:
    actor = pwd.getpwnam('cripta')
    need(os.geteuid() == actor.pw_uid and os.getegid() == actor.pw_gid
         and actor.pw_uid != 0, 'ROLLING_READER_ACTOR')


def child_read(value: dict) -> dict:
    import psycopg

    reader_actor()
    need(set(value) == {'cursor', 'audit'}, 'ROLLING_READER_WIRE')
    cursor = rolling_wire.cursor(value['cursor'])
    audit = base64.b64decode(value['audit'], validate=True)
    with psycopg.connect(READER_DSN, autocommit=True,
                         options='-c default_transaction_read_only=on') as conn:
        result = rolling_prepare.read_page(
            conn, cursor, audit=audit, audit_sha=canary_review.AUDIT_SHA,
            legacy_id=canary_review.LEGACY_ID, legacy_sha=canary_review.LEGACY_SHA)
        return rolling_wire.encode(result)


def child_observe() -> dict:
    import psycopg

    reader_actor()
    page = rolling_ledger.Ledger(ROOT).active_page()
    need(page.plan is not None, 'ROLLING_OBSERVATION_PLAN')
    with psycopg.connect(READER_DSN, autocommit=True,
                         options='-c default_transaction_read_only=on') as conn:
        with rolling_plan_snapshot(conn, page.cursor):
            disposition = attempt_plan.observe(conn, page.plan)
    return {'disposition': disposition, 'plan_sha256': page.plan.sha256, 'authorized': False}


def rolling_plan_snapshot(conn, cursor):
    from .rolling_plan import reader_snapshot

    return reader_snapshot(conn, cursor)


def reader(path: Path, action: str, data: dict | None = None) -> dict:
    need(action in ('--rolling-read', '--rolling-observe'), 'ROLLING_READER_ACTION')
    raw = actor_run('reader' if action == '--rolling-read' else 'observer',
                    ['/usr/bin/python3', '-I', '-B', str(path/'canary_review.py'), action],
                    data=canonical(data) if data is not None else b'', env=ENV, seconds=60)
    need(0 < len(raw) <= MAX_WIRE, 'ROLLING_READER_WIRE_LIMIT')
    report = json.loads(raw)
    need(isinstance(report, dict), 'ROLLING_READER_WIRE')
    return report


def read_scope_page(path: Path, scope: rolling_policy.Scope,
                    cursor: rolling_plan.Cursor, now: datetime,
                    audit: bytes) -> rolling_prepare.ReadPage:
    """Refine an explicitly pinned generation or mode page before an attempt.

    Always restart each read at the same exact keyset/cutoff. The chosen
    page alone may enter the ledger; the executor rechecks that exact page
    and its full temporal/KEEP evidence. No timeout or unknown result is
    a reason to narrow or advance. Other families retain their exact limit.
    """
    need(scope.covers(cursor, now), 'ROLLING_CURSOR_POLICY_DRIFT')
    limits = scope.page_limits()
    for limit in limits:
        requested = replace(cursor, limit=limit)
        need(scope.covers(requested, now), 'ROLLING_CURSOR_POLICY_DRIFT')
        value = reader(path, '--rolling-read', {
            'cursor': rolling_plan.cursor_wire(requested),
            'audit': base64.b64encode(audit).decode()})
        read = rolling_wire.decode(value, requested)
        if read.disposition != 'PINNED_KEEP' or limit == limits[-1]:
            return read
    raise RuntimeError('ROLLING_REFINEMENT_SCOPE')


def make_approval(prepared: rolling_prepare.Prepared, policy: rolling_policy.Policy,
                  scope: rolling_policy.Scope, manifest: str) -> tuple[dict, Evidence]:
    page, evidence = prepared.read.page, prepared.read.evidence
    need(scope in policy.scopes and scope.covers(page.cursor, datetime.now(UTC))
         and page.plan is not None and evidence is not None
         and prepared.archive.archive_sha256 == scope.archive.archive_sha256
         and prepared.archive.restore_proof_sha256 == scope.archive.restore_proof_sha256,
         'ROLLING_APPROVAL_POLICY_SCOPE')
    proofs = {'archive_sha256': prepared.archive.archive_sha256,
              'restore_proof_sha256': prepared.archive.restore_proof_sha256,
              'consumer_proof_sha256': policy.consumer_sha256,
              'temporal_proof_sha256': evidence.temporal_sha256}
    approval = {'schema_version': 1, 'operation': 'RETENTION_DELETE',
                'authorization': 'EXACT_BATCH', 'installed_sha': policy.installed_sha,
                'installed_manifest_sha256': manifest, 'table': page.table,
                'batch_sha256': batch_digest(page.table, page.batch),
                'plan_sha256': page.plan.sha256,
                'archive_match_sha256': digest(asdict(prepared.archive.match)), **proofs}
    exact = Evidence(prepared.archive.match, {**proofs, 'policy_sha256': digest(approval)},
                     evidence.local_financial, evidence.account_identities)
    return approval, exact


def worker(path: Path, audit: bytes) -> dict:
    """Actual postgres executor. Reconstruct all selected/KEEP rows, not wire SQL."""
    import psycopg

    actor = pwd.getpwnam('postgres')
    need(os.geteuid() == actor.pw_uid and os.getegid() == actor.pw_gid
         and actor.pw_uid != 0, 'ROLLING_WORKER_ACTOR')
    job = ROOT/'active'
    policy = rolling_policy.load(ROOT, path.name, verify_inventory=False)
    context = read_protected(job/'context.json')
    approval = read_protected(job/'approval.json')
    page = rolling_ledger.Ledger(ROOT).active_page()
    need(page.plan is not None and context['rolling_policy_sha256'] == policy.sha256
         and context['policy_sha256'] == digest(approval)
         and context['installed_sha'] == path.name
         and approval['installed_sha'] == path.name
         and approval['plan_sha256'] == page.plan.sha256
         and approval['batch_sha256'] == batch_digest(page.table, page.batch)
         and approval['consumer_proof_sha256'] == policy.consumer_sha256,
         'ROLLING_WORKER_CONTEXT')
    scopes = [s for s in policy.scopes if s.covers(page.cursor, datetime.now(UTC))]
    need(len(scopes) == 1 and approval['archive_sha256'] == scopes[0].archive.archive_sha256
         and approval['restore_proof_sha256'] == scopes[0].archive.restore_proof_sha256,
         'ROLLING_WORKER_POLICY')
    m = context['match']
    match = Match(m['table'], tuple(m['columns']), m['count'], m['ids_sha256'], m['rows_sha256'])
    need(digest(m) == approval['archive_match_sha256'], 'ROLLING_WORKER_MATCH')
    archive = ArchiveEvidence(match, approval['archive_sha256'], approval['restore_proof_sha256'])
    receipt_path = job/'receipt.json'
    need(not os.path.lexists(receipt_path), 'ROLLING_EXISTING_RECEIPT_RECONCILE')
    with (
        psycopg.connect(WORKER_DSN, autocommit=True,
                        options='-c statement_timeout=10000 -c lock_timeout=500 -c jit=off') as c,
        psycopg.connect(WORKER_DSN, autocommit=True,
                        options='-c default_transaction_read_only=on') as observer,
    ):
        batch = page.batch
        if isinstance(batch, state_retention.Batch):
            state_retention.schema_guard(c, batch.family)
            actual, rows = state_retention.make_batch(
                c, batch.family, cutoff=batch.cutoff, before=batch.before,
                limit=batch.limit, instrument=batch.instrument, before_id=batch.before_id)
        else:
            _schema(c)
            rows = _page(c, batch)
            actual = prepare(rows, before_id=batch.before_id,
                             page_limit=batch.page_limit, cutoff_ms=batch.cutoff_ms)
        need(actual == batch, 'ROLLING_WORKER_PAGE_DRIFT')
        fence = from_audit(audit, canary_review.AUDIT_SHA,
                           db_evidence.routes(c, datetime.now(UTC)))
        bound = PreparedCanaryVerifier(
            c, table=page.table, batch=batch, page=rows, archive=archive, fence=fence,
            legacy_id=canary_review.LEGACY_ID, legacy_sha=canary_review.LEGACY_SHA,
            consumer_sha=policy.consumer_sha256, policy_sha=digest(approval), plan=page.plan)
        bound.prepare_before()
        print(json.dumps({'status': 'ROLLING_WORKER_PREPARED',
                          'plan_sha256': page.plan.sha256}), flush=True)
        deadline = time.monotonic()+40
        while not os.path.lexists(receipt_path):
            need(time.monotonic() < deadline, 'ROLLING_RECEIPT_WAIT')
            time.sleep(0.05)
        receipt = read_protected(receipt_path)
        need(all(receipt.get(k) == v for k, v in approval.items())
             and receipt['policy_sha256'] == digest(approval), 'ROLLING_WORKER_RECEIPT_DRIFT')
        return run_batch.run(c, observer, bound, receipt_path=receipt_path,
                             journal=job/'journal', installed_sha=path.name,
                             installed_manifest_sha=approval['installed_manifest_sha256'])


def execute(path: Path, ledger: rolling_ledger.Ledger, prepared, policy, scope,
            manifest: str, audit: bytes) -> dict:
    """Start one real worker, publish a fresh signed receipt only after READY."""
    page = prepared.read.page
    approval, evidence = make_approval(prepared, policy, scope, manifest)
    job = ledger.active
    actor = pwd.getpwnam('postgres')
    journal = job/'journal'
    journal.mkdir(mode=0o700)
    os.chown(journal, actor.pw_uid, actor.pw_gid)
    os.chmod(journal, 0o700)
    canary_admission.write_once(job/'approval.json', approval)
    canary_admission.write_once(job/'context.json', {
        'rolling_policy_sha256': policy.sha256, 'policy_sha256': digest(approval),
        'installed_sha': path.name, 'match': asdict(evidence.match)})
    canary_admission.attest_signed_client()
    with tempfile.TemporaryFile(mode='w+b') as source:
        source.write(audit)
        source.seek(0)
        with actor_process(
            'worker', ['/usr/bin/python3', '-I', '-B',
                       str(path/'canary_review.py'), '--rolling-worker'],
            stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=ENV, seconds=180, writable=(journal,), bufsize=0,
        ) as proc:
            need(proc.stdout is not None, 'ROLLING_WORKER_PIPE')
            ready = json.loads(canary_admission.read_ready(proc.stdout))
            need(ready == {'status': 'ROLLING_WORKER_PREPARED',
                           'plan_sha256': page.plan.sha256}
                 and proc.poll() is None, 'ROLLING_WORKER_PREPARE')
            # Recheck installation before the signed read. The same host lock
            # excludes source/unit switches; no locks are held in PostgreSQL.
            need(canary_review.check_installed(path, root=COMPONENT) == manifest,
                 'ROLLING_INSTALL_DRIFT')
            signed = native_signed_read(evidence.account_identities)
            receipt_sha = admission_receipt.publish(
                job/'approval.json', job/'receipt.json',
                expected_approval_sha=digest(approval), table=page.table,
                batch=page.batch, plan=page.plan, evidence=evidence, signed=signed,
                installed_sha=path.name, installed_manifest_sha=manifest)
            output, _ = proc.communicate(timeout=60)
            need(proc.returncode == 0, canary_admission.worker_failure_code(output))
            need(0 < len(output) <= 128*1024, 'ROLLING_WORKER_RESULT_LIMIT')
            result = json.loads(output)
            need(result['phase'] == 'BATCH_COMMIT_OBSERVED'
                 and result['receipt_sha256'] == receipt_sha
                 and result['plan_sha256'] == page.plan.sha256,
                 'ROLLING_WORKER_OUTCOME_RECONCILE')
            return result


def reconcile(path: Path, ledger: rolling_ledger.Ledger, *, preferred: str | None = None) -> dict:
    """Only after the child is joined and while host and ledger locks are held."""
    no_workers()
    page = ledger.active_page()
    if page.plan is None:
        observation = {'disposition': 'KEEP_PAGE', 'plan_sha256': None, 'authorized': False}
        disposition = 'KEEP_PAGE'
    else:
        observation = reader(path, '--rolling-observe')
        need(observation['plan_sha256'] == page.plan.sha256
             and observation['authorized'] is False, 'ROLLING_OBSERVATION_SCOPE')
        journal = ledger.active/'journal'
        pending = journal/'pending.json'
        has_pending = os.path.lexists(pending)
        if has_pending:
            record, plan = attempt_journal.load(journal)
            receipt = read_protected(ledger.active/'receipt.json')
            need(plan == page.plan and record['receipt_sha256'] == digest(receipt)
                 and record['batch_sha256'] == batch_digest(page.table, page.batch),
                 'ROLLING_RECONCILE_JOURNAL')
            observation['pending_sha256'] = digest(record)
        if observation['disposition'] == 'EXACT_DELETE_AND_KEEP_PRESENT':
            need(has_pending, 'ROLLING_UNEXPLAINED_DELETE')
            disposition = 'BATCH_COMMIT_OBSERVED'
        elif observation['disposition'] == 'ORIGINAL_PAGE_PRESENT':
            disposition = ('ROLLED_BACK_RECONCILED' if has_pending else
                           'PINNED_KEEP' if preferred == 'PINNED_KEEP' else
                           'DEFERRED_PRE_DELETE')
        else:
            raise RuntimeError('ROLLING_OUTCOME_UNKNOWN')
    terminal = ledger.active/'terminal.json'
    if os.path.lexists(terminal):
        old = rolling_ledger.read_record(terminal)
        # A previously pinned page remains pinned if original bytes match.
        need(old['observation'] == observation and
             (old['disposition'] == disposition or (
                 old['disposition'] == 'PINNED_KEEP' and disposition == 'DEFERRED_PRE_DELETE')),
             'ROLLING_TERMINAL_OBSERVATION_DRIFT')
    else:
        ledger.terminal(page, disposition=disposition,
                        observed_plan_sha=page.plan.sha256 if page.plan else None,
                        independent=observation)
    return ledger.retire()


def budget(ledger: rolling_ledger.Ledger, maximum: int) -> None:
    total = count = 0
    # Reserve space for the complete next plan, receipt and terminal evidence.
    maximum -= 2*1024*1024
    for root, dirs, files in os.walk(ledger.root, followlinks=False):
        for name in dirs+files:
            st = (Path(root)/name).lstat()
            need(not stat.S_ISLNK(st.st_mode), 'ROLLING_LEDGER_LINK')
            total += st.st_blocks*512
            count += 1
            need(total < maximum and count <= 100000, 'ROLLING_LEDGER_BUDGET_REACHED')


def next_scope(policy: rolling_policy.Policy, last: dict) -> tuple[rolling_policy.Scope, dict]:
    """One turn per family, then rotate that family's existing approved scopes.

    The prior two-field checkpoint is a valid starting point. Scheduling state
    never changes exact page progress or grants authority to delete.
    """
    groups: dict[str, list[rolling_policy.Scope]] = {}
    by_key = {scope.key: scope for scope in policy.scopes}
    for scope in policy.scopes:
        groups.setdefault(scope.family, []).append(scope)
    families = list(groups)
    previous = None
    turns: dict[str, str] = {}
    if last.get('policy_sha256') == policy.sha256:
        previous = last.get('scope')
        need(previous in by_key, 'ROLLING_SCHEDULE_SCOPE_DRIFT')
        saved = last.get('family_scopes', {by_key[previous].family: previous})
        need(isinstance(saved, dict) and all(
            family in groups and key in by_key and by_key[key].family == family
            for family, key in saved.items()), 'ROLLING_SCHEDULE_FAMILY_DRIFT')
        turns = dict(saved)
        need(turns.get(by_key[previous].family) == previous, 'ROLLING_SCHEDULE_LAST_DRIFT')
    family = (families[(families.index(by_key[previous].family)+1) % len(families)]
              if previous is not None else families[0])
    scopes = groups[family]
    keys = [scope.key for scope in scopes]
    selected = scopes[(keys.index(turns[family])+1) % len(keys) if family in turns else 0]
    turns[family] = selected.key
    return selected, {'policy_sha256': policy.sha256, 'scope': selected.key,
                      'family_scopes': turns}


def tick(path: Path) -> dict:
    """One autonomous bounded tick; unknown outcomes block, pre-delete failures defer."""
    require_parent()
    from . import rolling_refresh

    refreshed = rolling_refresh.run(path, ROOT, COMPONENT, host_lock)
    if refreshed is not None and refreshed['status'] == 'ARCHIVE_REFRESHED':
        return refreshed
    with host_lock(), rolling_ledger.locked(ROOT) as ledger:
        manifest = canary_review.check_installed(path, root=COMPONENT)
        if os.path.lexists(ledger.active):
            return {'status': 'RECONCILED', 'result': reconcile(path, ledger)}
        policy = rolling_policy.load(ROOT, path.name)
        packed = ledger.compact_noop()
        budget(ledger, policy.max_ledger_bytes)
        rr = ROOT/'round-robin.json'
        last = rolling_ledger.read_record(rr) if os.path.lexists(rr) else {}
        scope, checkpoint = next_scope(policy, last)
        # Advance scheduling even when a scope is temporarily unavailable.
        # Exact page progress still changes only on terminal evidence.
        ledger.checkpoint_round_robin(checkpoint)
        now = datetime.now(UTC)
        cursor = ledger.progress(scope.key, policy.sha256) or scope.first(now)
        need(scope.covers(cursor, now), 'ROLLING_CURSOR_POLICY_DRIFT')
        audit = canary_review.read_audit()
        read = read_scope_page(path, scope, cursor, now, audit)
        ledger.begin(read.page, policy.sha256)
        if read.disposition != 'REVIEW_CANDIDATE':
            result = reconcile(path, ledger, preferred=read.disposition)
        else:
            # A failed archive match or signed read has no deletion authority.
            # Preserve its exact plan and independently reconcile before advancing.
            error = None
            try:
                prepared = rolling_prepare.match_archive(read, scope.archive)
                execute(path, ledger, prepared, policy, scope, manifest, audit)
            except Exception as exc:
                reason = str(exc)
                error = (reason if re.fullmatch(r'[A-Z][A-Z0-9_]{1,100}', reason)
                         else type(exc).__name__)
                no_workers()
                rolling_ledger.write_once(ledger.active/'attempt-error.json', {
                    'reason': error, 'observed_at': datetime.now(UTC).isoformat()})
            result = reconcile(path, ledger)
            if error:
                result = {**result, 'attempt_error': error}
        return {'status': 'ROLLING_TICK_TERMINAL', 'scope': scope.key,
                'result': result, 'installed_sha': path.name, 'packed_noop_terminals': packed}


def check(path: Path) -> dict:
    """Read-only activation preflight; caller holds the existing host locks."""
    need(os.geteuid() == os.getegid() == 0, 'ROLLING_ROOT_ACTOR')
    manifest = canary_review.check_installed(path, root=COMPONENT)
    policy = rolling_policy.load(ROOT, path.name)
    need(policy.refresh is not None, 'ROLLING_REFRESH_POLICY_REQUIRED')
    need(not os.path.lexists(ROOT/'active'), 'ROLLING_EXISTING_ATTEMPT_RECONCILE')
    budget(rolling_ledger.Ledger(ROOT), policy.max_ledger_bytes)
    canary_admission.attest_signed_client()
    from .archive_evidence import attest

    seen = set()
    for scope in policy.scopes:
        table = (rolling_plan.RECONCILIATION_TABLE if scope.family == 'reconciliation'
                 else state_retention.SPECS[scope.family].table)
        pin = scope.archive
        key = (pin.directory, pin.archive_sha256, pin.restore_proof_sha256,
               table == rolling_plan.RECONCILIATION_TABLE)
        if key not in seen:
            attest(pin.directory, table=table, expected_archive_sha=pin.archive_sha256,
                   expected_proof_sha=pin.restore_proof_sha256)
            seen.add(key)
    return {'status': 'CHECK', 'authorized': False, 'installed_sha': path.name,
            'manifest_sha256': manifest, 'scopes': [s.key for s in policy.scopes]}
