"""Root-held one-time #642 repair, using the existing native backup/DDL rails.

Only a protected exact request can select a sealed reviewed relation.
This module never executes Exchange mutations, starts an automatic FULL
timer, creates a generic SQL endpoint, or restores the whole production DB.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

ROOT = Path('/usr/local/libexec/cripta-maintenance/disk_reclaim')
RELATIVE = Path('operations/maintenance/disk_housekeeping/reclaim_job.py')
REQUEST = Path('/etc/cripta/physical-reclaim-job.json')

if __name__ == '__main__' and not __package__:
    dest = Path(__file__).resolve(strict=True).parents[3]
    if (dest.parent != ROOT/'releases' or Path(__file__).resolve() != dest/RELATIVE
            or os.geteuid() != 0 or os.getegid() != 0 or not sys.flags.isolated
            or not sys.dont_write_bytecode
            or any(p.lstat().st_uid != 0 or p.lstat().st_mode & 0o022
                   for p in (dest, *dest.parents))):
        raise SystemExit('HEAP_JOB_BOOTSTRAP')
    sys.path.insert(0, str(dest))
    __package__ = 'operations.maintenance.disk_housekeeping'

from ..host import protected_bytes, protected_directory  # noqa: E402
from ..release_transaction import validate  # noqa: E402
from ..storage_retention import canary_admission as C  # noqa: E402
from ..systemd_timer_adapter import loaded_commands  # noqa: E402
from . import reclaim_binding as B  # noqa: E402
from . import reclaim_executor as E  # noqa: E402
from . import reclaim_fence as F  # noqa: E402
from . import reclaim_native as N  # noqa: E402
from . import reclaim_readiness as R  # noqa: E402
from . import reclaim_space as S  # noqa: E402
from . import system_backup_native as A  # noqa: E402
from .reclaim_journal import Journal  # noqa: E402

PRIVATE_UNITS = ('cripta-private-runtime.service', f'cripta-private-runtime@{F.SUB}.service')
OWNER = '642:2026-12-11:ONE_TIME_R12'
SIGNED_SOURCE = (
    'import json; from component_release_exit_signed_preflight import '
    'collect_current_signed_exit_preflight_once as collect; '
    'print(json.dumps(collect(),sort_keys=True))'
)


def protected_json(path: Path) -> dict:
    return json.loads(F.read_exact(path, 0o600))


def installed(path: Path) -> None:
    protected_directory(ROOT)
    E.need(B.HEX40.fullmatch(path.name) is not None and path.parent == ROOT/'releases'
           and not os.path.lexists(ROOT/'deployment.pending')
           and os.readlink(ROOT/'current') == 'releases/'+path.name
           and N.show(N.PARENT).get('MainPID') == str(os.getpid()), 'HEAP_JOB_INSTALLED')
    state = protected_json(ROOT/'journal.json')
    E.need(state['phase'] == 'COMMITTED' and state['installed'] == path.name
           and state['manifest']['commit'] == path.name, 'HEAP_JOB_RELEASE')
    validate(path, state['manifest'], installed=True)


def load_request(path: Path) -> dict:
    R.settings()  # actual root:cripta config parent
    return validate_request(path, protected_json(REQUEST), fresh=True)


def validate_request(path: Path, value: dict, *, fresh: bool) -> dict:
    E.need(set(value) == {'owner', 'request_id', 'release', 'target', 'not_after_utc',
                          'review', 'dependencies', 'peak_review'}
           and value['owner'] == OWNER and value['release'] == path.name
           and B.HEX32.fullmatch(value['request_id']) is not None,
           'HEAP_JOB_REQUEST')
    E.need(B.digest(value['dependencies']) == value['review']['dependency_review_sha256'],
           'HEAP_JOB_DEPENDENCY_REVIEW')
    target = E.HeapTarget(**value['target'])
    key = F.WindowKey(value['request_id'], path.name, target, B.digest(value['review']),
                      B.digest(value), value['not_after_utc'])
    if fresh:
        key.validate(now=datetime.now(UTC))
    E.need(S.relation_limit(target.relation) >= target.current_bytes > 0
           and value['dependencies']['relation'] == target.relation
           and all(type(x) is int and x > 0 for x in (
               target.table_oid, target.relfilenode, target.current_bytes)),
           'HEAP_JOB_TARGET')
    E.need(set(value['peak_review']) == {'relation_copy_bytes', 'additional_wal_bytes',
                                         'sort_bytes', 'unobserved_growth_bytes'},
           'HEAP_JOB_PEAK_REVIEW')
    return value


class MissingObject(RuntimeError):
    """Fail closed with bounded, non-secret diagnostic context."""

    def __init__(self, stage: str, unit: str = '', object_name: str = ''):
        super().__init__('HEAP_JOB_MISSING_OBJECT')
        self.details = {'stage': stage}
        for key, value in (('unit', unit), ('object', object_name)):
            if value:
                self.details[key] = (value if re.fullmatch(r'[A-Za-z0-9_.@-]{1,255}', value)
                                     else 'REDACTED')


@contextmanager
def missing_context(stage: str, unit: str = '', object_name: str = '') -> Iterator[None]:
    try:
        yield
    except FileNotFoundError as exc:
        # Do not publish the exception's raw path or arbitrary message.
        raise MissingObject(stage, unit, object_name) from exc


def component_manifest_name(root: Path) -> str:
    """Use the existing provider's sealed marker, never a file-existence fallback."""
    component = root.relative_to('/srv/cripta/components').parts[0]
    return {
        'gateway': 'GATEWAY_COMPONENT_MANIFEST.json',
        'exit': 'EXIT_COMPONENT_PREPARED.json',
        'market_source': 'COMPONENT_SOURCE_MANIFEST.json',
    }.get(component, 'COMPONENT_MANIFEST.json')


def unit_identity(unit: str) -> dict:
    raw = F.command('show', unit, '-pFragmentPath', '-pDropInPaths',
                    '-pWorkingDirectory', '-pExecStart', '-pMainPID')
    row = dict(x.split('=', 1) for x in raw.splitlines() if '=' in x)
    # systemd 255 emits one ExecStart= line per command in multi-command units.
    exec_start = '\n'.join(line.removeprefix('ExecStart=') for line in raw.splitlines()
                           if line.startswith('ExecStart='))
    if unit.endswith('.timer'):
        row.setdefault('WorkingDirectory', '')
        row.setdefault('ExecStart', '')
    E.need(set(row) >= {'FragmentPath', 'DropInPaths', 'WorkingDirectory'},
           'HEAP_JOB_UNIT_IDENTITY')
    paths = [row['FragmentPath'], *row['DropInPaths'].split()]
    E.need(bool(paths[0]), 'HEAP_JOB_UNIT_FRAGMENT')
    files = {}
    for index, name in enumerate(paths):
        stage = 'UNIT_FRAGMENT' if index == 0 else 'UNIT_DROPIN'
        with missing_context(stage, unit, Path(name).name):
            files[name] = hashlib.sha256(protected_bytes(Path(name))).hexdigest()
    cwd = row['WorkingDirectory']
    manifest = None
    if cwd.startswith('/srv/cripta/components/'):
        root = Path(cwd)
        with missing_context('COMPONENT_DIRECTORY', unit, root.name):
            C.component_directory(root)
        name = component_manifest_name(root)
        with missing_context('COMPONENT_MANIFEST', unit, name):
            manifest = C.source_hash(root/name)
        if int(row.get('MainPID', '0')):
            with missing_context('LOADED_PROCESS_CWD', unit, row['MainPID']):
                E.need(os.readlink('/proc/'+row['MainPID']+'/cwd') == cwd,
                       'HEAP_JOB_LOADED_COMPONENT')
    commands = list(loaded_commands(exec_start))
    scripts = {}
    for command in commands:
        for token in command.split():
            if token.startswith('/usr/local/libexec/cripta-') and token.endswith(('.py', '.sh')):
                with missing_context('ROOT_SCRIPT', unit, Path(token).name):
                    scripts[token] = hashlib.sha256(protected_bytes(Path(token))).hexdigest()
    return {'files': files, 'working_directory': cwd, 'manifest_sha256': manifest,
            'exec_start': commands, 'root_scripts': scripts}


def verify_review(value: dict) -> None:
    """Compare independently reviewed loaded identities; never infer no writers."""
    dep = value['dependencies']
    E.need(set(dep) == {'units', 'relation', 'external_writer_review_sha256'}
           and dep['relation'] == value['target']['relation']
           and S.relation_limit(dep['relation']) > 0
           and B.HEX64.fullmatch(dep['external_writer_review_sha256']) is not None,
           'HEAP_JOB_REVIEW_SCOPE')
    reviewed = dep['units']
    stop = value['review']['stop_order']
    E.need(set(stop) <= set(reviewed) and set(PRIVATE_UNITS) <= set(stop)
           and all(reviewed[u]['disposition'] == ('PAUSE' if u in stop else 'KEEP')
                   for u in reviewed), 'HEAP_JOB_REVIEW_DISPOSITION')
    listing = F.command('list-units', 'cripta-*', '--type=service,timer', '--all',
                        '--no-legend', '--plain', '--no-pager')
    active = {line.split()[0] for line in listing.splitlines()
              if len(line.split()) >= 4 and line.split()[2] not in ('inactive', 'failed')}
    # Only the current coordinator itself is outside the independent inventory.
    E.need(active-{N.PARENT} <= set(reviewed), 'HEAP_JOB_UNREVIEWED_ACTIVE_UNIT')
    for unit, entry in reviewed.items():
        E.need(set(entry) == {'disposition', 'identity', 'reason'}
               and isinstance(entry['reason'], str) and bool(entry['reason'])
               and unit_identity(unit) == entry['identity'], 'HEAP_JOB_CONSUMER_DRIFT')


def signed_protection() -> dict:
    """Real credential-local canonical Exit reader under the existing cripta UID."""
    C.attest_signed_client()
    client = C.PRIVATE/'signed-client'
    unit = 'cripta-disk-reclaim-signed-'+uuid4().hex+'.service'
    E.need(N.show(unit).get('LoadState') == 'not-found', 'HEAP_JOB_SIGNED_UNIT')
    args = ['/usr/bin/systemd-run', '--unit='+unit, '--quiet', '--collect', '--wait', '--pipe',
            '--property=User=cripta', '--property=Group=cripta', '--property=Type=exec',
            '--property=NoNewPrivileges=true', '--property=PrivateTmp=true',
            '--property=ProtectSystem=strict', '--property=ProtectHome=true',
            '--property=RestrictAddressFamilies=AF_UNIX',
            '--property=KillMode=control-group', '--property=RuntimeMaxSec=45',
            '--property=PartOf='+N.PARENT, '--property=BindsTo='+N.PARENT,
            '--setenv=PYTHONNOUSERSITE=1', '--setenv=PYTHONDONTWRITEBYTECODE=1',
            '--setenv=PYTHONPATH='+str(client/'src')+':'+str(client),
            '--', str(C.PRIVATE/'.venv/bin/python'), '-B', '-c', SIGNED_SOURCE]
    try:
        raw = subprocess.run(args, env=N.ENV, capture_output=True, check=True, timeout=50).stdout
        E.need(0 < len(raw) <= 128*1024, 'HEAP_JOB_SIGNED_SIZE')
        result = json.loads(raw)
        E.need(result['state'] == 'SIGNED_MAIN_SUB_GET_CONSISTENCY_PASS'
               and result['position_exit_plan_alignment'] ==
               'SIGNED_POSITION_EXIT_PLAN_DB_ALIGNMENT_PASS'
               and result['account_open_orders'] == {'MAIN': 0, 'SUB': 0},
               'HEAP_JOB_SIGNED_PROTECTION')
        return result
    finally:
        state = N.show(unit)
        if state.get('LoadState') != 'not-found':
            E.need(state.get('Transient') == 'yes' and state.get('User') == 'cripta'
                   and state.get('Group') == 'cripta', 'HEAP_JOB_SIGNED_UNIT_IDENTITY')
            if not F.quiet(state):
                F.command('stop', unit, timeout=20)
        state = N.show(unit)
        E.need(state.get('LoadState') == 'not-found' or F.quiet(state),
               'HEAP_JOB_SIGNED_STOP_UNKNOWN')


def signed_preview() -> dict:
    """Exercise the installed read-only client before any trading pause."""
    signed = signed_protection()
    return {'state': signed['state'],
            'position_exit_plan_alignment': signed['position_exit_plan_alignment'],
            'account_open_orders': signed['account_open_orders'],
            'account_position_counts': signed['existing_position_recovery_snapshot'][
                'account_position_counts']}


def inspect(path: Path, relation: str = S.RELATION) -> dict:
    E.need(S.relation_limit(relation) > 0, 'HEAP_JOB_TARGET')
    job = {'release': path.name, 'action': 'inspect'}
    if relation == S.THIRD_RELATION:
        job['relation'] = relation
    value = N.run_read_only(path, job)
    group = B.reclaim_cycle.reclaim_plan.heap_diagnostic_group(relation)
    E.need(value['complete'] is True and value['group'] == group
           and value['local_financial']['status'] == 'LOCAL_GATES_ZERO',
           'HEAP_JOB_DIAGNOSTICS')
    return value


def screen_for(report: dict, target: E.HeapTarget, cfg: dict, policy: dict) -> S.Screen:
    rows = [x for x in report['tables'] if x['relation'] == target.relation]
    E.need(len(rows) == 1 and rows[0]['complete']
           and (rows[0]['oid'], rows[0]['relfilenode'], rows[0]['total_bytes'])
           == (target.table_oid, target.relfilenode, target.current_bytes),
           'HEAP_JOB_TARGET_DRIFT')
    root, data = S.read_volumes()
    screen = S.Screen(target.relation, target.table_oid, target.relfilenode, target.current_bytes,
                      report['wal_bytes'], root.device, data.device,
                      max(S.GIB, cfg['emergency_reserve_mib']*S.MIB),
                      policy['growth_margin_mib']*S.MIB, 64*S.MIB)
    S.RootSpaceGuard(screen)
    return screen


class Providers:
    """Real immutable request, archive, reviewed peak, actual held systemd fence."""
    def __init__(self, path, request, window, pause, proof, admission, budget):
        self.path, self.request, self.window, self.pause = path, request, window, pause
        self.proof, self.admission, self.budget = proof, admission, budget

    def verify_authorization(self, admission):
        E.need(admission == self.admission and protected_json(REQUEST) == self.request
               and B.digest(self.request) == self.window.a.sha256
               and admission.request_id == self.window.a.request_id
               and admission.consumer_review_sha256 == self.window.a.consumer_review_sha256,
               'HEAP_JOB_AUTHORIZATION_DRIFT')
        installed(self.path)

    def verify_archive(self, admission):
        proof = A.verify_heap_archive(admission.backup_request_id, admission.backup_release,
                                      admission.backup_request_sha256,
                                      deadline=time.monotonic()+30, owner='disk_reclaim',
                                      relation=admission.target.relation)
        E.need(proof == self.proof, 'HEAP_JOB_ARCHIVE_DRIFT')
        return proof

    def verify_budget(self, admission, screen):
        E.need(B.digest(self.request['peak_review']) == admission.budget_review_sha256,
               'HEAP_JOB_BUDGET_DRIFT')
        self.budget.check(screen, self.proof['scratch_rewrite'], admission)
        return self.budget

    def verify_fence(self, admission):
        E.need(admission == self.admission and self.pause['window_sha256'] == self.window.a.sha256,
               'HEAP_JOB_FENCE_IDENTITY')
        self.window.check()

    def sample_fence(self, admission):
        E.need(admission == self.admission, 'HEAP_JOB_FENCE_IDENTITY')
        self.window.sample()

    def signed_read(self, admission):
        E.need(admission == self.admission, 'HEAP_JOB_PAUSE_IDENTITY')
        self.window.check()
        B.validate_account_safety(admission, self.pause, datetime.now(UTC))
        return self.pause


def record(path: Path, value: dict) -> None:
    F.write_once(path, json.dumps(value, sort_keys=True).encode())


def no_native_workers() -> None:
    listing = F.command('list-units', 'cripta-disk-reclaim-worker-*',
                        'cripta-disk-reclaim-capture-*', 'cripta-disk-reclaim-signed-*',
                        'cripta-backup-restore-*', '--type=service', '--all',
                        '--no-legend', '--plain', '--no-pager')
    for line in listing.splitlines():
        E.need(F.quiet(N.show(line.split()[0])), 'HEAP_JOB_NATIVE_WORKER_PRESENT')


def require_third_scope(comparison: dict) -> None:
    E.need(comparison['status'] == 'SCOPED_LIVE_EQUAL' and not comparison['drifted']
           and set(comparison['matched']) == {'.'.join(x) for x in A.heap_scope(S.THIRD_RELATION)},
           'HEAP_JOB_PRESERVATION_UNKNOWN')


def finish_window(path: Path, request: dict, window: F.Window, journal: Journal,
                  start: tuple[S.Volume, S.Volume], result: dict | None) -> dict:
    """Persist independent DB outcome before restoring any consumer."""
    rid = request['request_id']
    history = ROOT/'history'
    pending = journal.pending()
    E.need(pending in ((), (rid,)), 'HEAP_JOB_OTHER_PENDING')
    no_native_workers()
    outcome_path = history/('outcome-'+rid+'.json')
    observation_path = history/('observation-'+rid+'.json')
    if os.path.lexists(outcome_path):
        evidence = protected_json(outcome_path)
        E.need(evidence['request_sha256'] == B.digest(request)
               and evidence['request_id'] == rid, 'HEAP_JOB_OUTCOME_DRIFT')
        if request['target']['relation'] == S.THIRD_RELATION and evidence['observation']:
            require_third_scope(evidence['scope_comparison'])
        if pending:
            journal.seal_reconciled(rid, evidence['observation'], B.digest(evidence))
        return evidence
    observation = None
    scope_comparison = None
    if pending:
        intent = journal.intent(rid)
        if os.path.lexists(observation_path):
            saved = protected_json(observation_path)
            E.need(saved['intent_sha256'] == B.digest(intent)
                   and saved['request_sha256'] == B.digest(request),
                   'HEAP_JOB_OBSERVATION_DRIFT')
        else:
            E.need(os.path.lexists(window.marker) and not os.path.lexists(window.terminal),
                   'HEAP_JOB_FROZEN_OUTCOME_REQUIRED')
            window.original = protected_json(window.record)['before']
            window.check()
            observed = N.run_read_only(path, {
                'release': path.name, 'action': 'observe', 'target': request['target'],
                'baseline': intent['baseline']})
            E.need(observed['status'] in ('ORIGINAL_IDENTITY_OBSERVED',
                   'REWRITE_IDENTITY_OBSERVED'), 'HEAP_JOB_PRESERVATION_UNKNOWN')
            saved = {'intent_sha256': B.digest(intent), 'request_sha256': B.digest(request),
                     'observation': observed, 'volumes': [asdict(v) for v in S.read_volumes()],
                     'worker_result': result}
            if request['target']['relation'] == S.THIRD_RELATION:
                proof = A.verify_heap_archive(rid, path.name, B.digest(request),
                                              deadline=time.monotonic()+30, owner='disk_reclaim',
                                              relation=S.THIRD_RELATION)
                comparison = N.run_read_only(path, {'release': path.name, 'action': 'compare',
                                                    'proof': proof})
                require_third_scope(comparison)
                saved['scope_comparison'] = comparison
            record(observation_path, saved)
        if request['target']['relation'] == S.THIRD_RELATION:
            scope_comparison = saved['scope_comparison']
            require_third_scope(scope_comparison)
        observation = saved['observation']
        after = [S.Volume(**v) for v in saved['volumes']]
        result = saved['worker_result']
    else:
        after = list(S.read_volumes())
    recovery = (window.recover() if os.path.lexists(window.marker)
                or os.path.lexists(window.terminal) else None)
    E.need(not pending or recovery is not None, 'HEAP_JOB_RECOVERY_MISSING')
    evidence = {
        'status': observation['status'] if observation else 'NO_DDL_ATTEMPT',
        'request_id': rid, 'request_sha256': B.digest(request),
        'observation': observation, 'worker_result': result, 'service_recovery': recovery,
        'root_before_bytes': start[0].available_bytes,
        'root_after_bytes': after[0].available_bytes,
        'root_delta_bytes': after[0].available_bytes-start[0].available_bytes,
        'trading_recovery_verified': False, 'runtime_behavior_verified': False,
    }
    if scope_comparison is not None:
        evidence['scope_comparison'] = scope_comparison
    record(outcome_path, evidence)
    if pending:
        journal.seal_reconciled(rid, observation, B.digest(evidence))
    return evidence


def recovery_needed() -> bool:
    if os.path.lexists(F.ROOT/'active'):
        return True
    attempts = ROOT/'attempts'
    if not attempts.exists():
        return False
    with Journal(attempts).locked() as journal:
        return bool(journal.pending())


def recover_existing(path: Path) -> dict:
    """Resume only the recorded recovery, never DDL, even after expiry."""
    with A.backup_interlock(), Journal(ROOT/'attempts').locked() as journal:
        installed(path)
        pending = journal.pending()
        history = ROOT/'history'
        if pending:
            E.need(len(pending) == 1, 'HEAP_JOB_OTHER_PENDING')
            candidates = [history/('request-'+pending[0]+'.json')]
        else:
            marker = F.read_exact(F.ROOT/'active', 0o600).decode('ascii')
            candidates = [file for file in history.glob('request-*.json')
                          if B.digest(protected_json(file)['request']) == marker]
            E.need(len(candidates) == 1, 'HEAP_JOB_RECOVERY_REQUEST')
        saved = protected_json(candidates[0])
        request = validate_request(path, saved['request'], fresh=False)
        key = F.WindowKey(request['request_id'], path.name, E.HeapTarget(**request['target']),
                          B.digest(request['review']), B.digest(request), request['not_after_utc'])
        window = F.Window(key, request['review'])
        start = [S.Volume(**row) for row in saved['volumes']]
        E.need(len(start) == 2, 'HEAP_JOB_RECOVERY_VOLUME')
        evidence = finish_window(path, request, window, journal, (start[0], start[1]), None)
        return {'status': 'RECOVERY_RECONCILED_NO_DDL_RETRY', 'outcome': evidence['status'],
                'request_id': request['request_id'], 'trading_recovery_verified': False}


def preview(path: Path) -> dict:
    """No request: read-only first invocation of the installed manual service."""
    with missing_context('PREVIEW_INTERLOCK'), A.backup_interlock():
        with missing_context('PREVIEW_INSTALLED'):
            installed(path)
        with missing_context('PREVIEW_LIST_UNITS'):
            listing = F.command('list-units', 'cripta-*', '--type=service,timer', '--all',
                                '--no-legend', '--plain', '--no-pager')
        names = {line.split()[0] for line in listing.splitlines()
                 if len(line.split()) >= 4 and line.split()[1] == 'loaded'}
        names.update(F.REQUIRED)
        names.update(PRIVATE_UNITS)
        names.discard(N.PARENT)
        with missing_context('PREVIEW_INVENTORY'):
            units = {}
            for unit in sorted(names):
                with missing_context('UNIT_IDENTITY', unit):
                    units[unit] = unit_identity(unit)
        with missing_context('PREVIEW_INSPECT'):
            diagnostics = inspect(path)
        with missing_context('PREVIEW_SCRATCH_PREFLIGHT'):
            A.heap_preflight(parent=N.PARENT)
        signed = signed_preview()
        cfg, policy = R.settings()
        selections = {}
        third_diagnostics = inspect(path, S.THIRD_RELATION)
        for relation in (A.HEAP_RELATION, S.SECOND_RELATION, S.THIRD_RELATION):
            report = third_diagnostics if relation == S.THIRD_RELATION else diagnostics
            row = next(x for x in report['tables'] if x['relation'] == relation)
            target = E.HeapTarget(row['relation'], row['oid'], row['relfilenode'], row['total_bytes'])
            with missing_context('PREVIEW_NATIVE_SELECTION'):
                if target.current_bytes > S.relation_limit(relation):
                    selections[relation] = {'selection': {'status': 'EXACT_HEAP_SIZE_LIMIT',
                                                          'authorized': False}}
                else:
                    selections[relation] = N.run_read_only(path, {
                        'release': path.name, 'action': 'selection', 'target': asdict(target),
                        'config': cfg, 'policy': policy, 'monitor': R.read_monitor()})
        return {'status': 'READ_ONLY_JOB_PREVIEW', 'release': path.name, 'authorized': False,
                'units': units, 'diagnostics': diagnostics, 'scratch_preflight': 'PASS',
                'third_diagnostics': third_diagnostics,
                'signed_protection': signed, 'native_selection': selections[A.HEAP_RELATION],
                'native_selections': selections}


def execute(path: Path, request: dict) -> dict:
    target = E.HeapTarget(**request['target'])
    rid = request['request_id']
    request_sha = B.digest(request)
    history = ROOT/'history'
    journal_root = ROOT/'attempts'
    for directory in (history, journal_root, F.ROOT):
        directory.mkdir(mode=0o700, exist_ok=True)
        F.protected_dir(directory, 0o700)
    key = F.WindowKey(rid, path.name, target, B.digest(request['review']),
                      request_sha, request['not_after_utc'])
    window = F.Window(key, request['review'])
    cfg, policy = R.settings()
    result = None
    evidence: dict = {}
    pause: dict = {}
    with A.backup_interlock(), Journal(journal_root).locked() as journal:
        installed(path)
        key.validate(now=datetime.now(UTC))
        E.need(not journal.pending() and not os.path.lexists(window.marker)
               and not os.path.lexists(history/('heap-proof-'+rid+'.json'))
               and not os.path.lexists(history/('outcome-'+rid+'.json')),
               'HEAP_JOB_RECONCILE_REQUIRED')
        verify_review(request)
        screen_for(inspect(path, target.relation), target, cfg, policy)
        A.heap_preflight(parent=N.PARENT, relation=target.relation)
        start = S.read_volumes()
        record(history/('request-'+rid+'.json'), {
            'request': request, 'volumes': [asdict(v) for v in start]})

        def pre_pause():
            # Existing system disarmed; no new financial gate writer.
            local = inspect(path)['local_financial']['counts']
            signed = signed_protection()
            now = datetime.now(UTC)
            snapshot = signed['existing_position_recovery_snapshot']
            E.need(0 <= (now-datetime.fromisoformat(snapshot['observed_at'])).total_seconds()
                   <= 15, 'HEAP_JOB_PAUSE_STALE')
            pause.update(status='ONE_TIME_PROTECTED_PAUSE', window_sha256=request_sha,
                         captured_at=now.isoformat(), snapshot=snapshot,
                         local_financial=local, account_open_orders=signed['account_open_orders'])
            F.write_once(history/('pause-'+rid+'.json'), json.dumps(pause, sort_keys=True).encode())

        phase = 'FENCE_ENTER'
        try:
            window.enter(pre_pause)
            window.check()
            # Fresh small scoped archive only: the old scoped archive drifted.
            # The independently verified whole DB/files restore is retained.
            phase = 'SCOPED_ARCHIVE'
            proof = A.scoped_heap_proof(rid, deadline=time.monotonic()+A.heap_seconds(target.relation),
                                        parent=N.PARENT, relation=target.relation)
            proof.update(request_id=rid, release=path.name, request_sha256=request_sha)
            F.write_once(history/('heap-proof-'+rid+'.json'), json.dumps(proof, sort_keys=True).encode())
            # All evidence now binds the exact frozen current relation.
            phase = 'FROZEN_DIAGNOSTICS'
            screen = screen_for(inspect(path, target.relation), target, cfg, policy)
            phase = 'ADMISSION_AND_PEAK'
            identities = pause['snapshot']['account_position_identity_and_protection_sha256']
            admission = B.Admission(rid, path.name, target, rid, path.name, request_sha,
                                    B.digest(proof), key.consumer_review_sha256,
                                    B.digest(request['peak_review']), identities['MAIN'],
                                    identities['SUB'], (datetime.now(UTC)+timedelta(minutes=10)).isoformat(),
                                    mode='ONE_TIME', pause_proof_sha256=B.digest(pause))
            budget = B.PeakReview(**request['peak_review'], receipt_sha256=admission.budget_review_sha256)
            providers = Providers(path, request, window, pause, proof, admission, budget)
            providers.verify_budget(admission, screen)
            # Fresh monitor, exact pg target re-checked again inside native worker.
            phase = 'MONITOR'
            monitor = R.read_monitor()
            phase = 'NATIVE_EXECUTOR'
            result = N.run_native(path, admission, screen, cfg, policy, monitor,
                                  providers, journal)
        except E.OutcomeUnknown as exc:
            # Never repeat DDL; reconcile actual PostgreSQL identity below.
            record_primary_failure(history, rid, phase, exc)
        except Exception as exc:
            record_primary_failure(history, rid, phase, exc)
            raise
        finally:
            evidence = finish_window(path, request, window, journal, start, result)
    E.need(evidence['status'] != 'NO_DDL_ATTEMPT', 'HEAP_JOB_RESULT_MISSING')
    return {'status': ('REWRITE_TECHNICAL_RECOVERY_RECORDED'
                       if evidence['status'] == 'REWRITE_IDENTITY_OBSERVED'
                       else 'ORIGINAL_IDENTITY_RECONCILED_NO_REWRITE'), 'request_id': rid,
            'outcome': 'outcome-'+rid+'.json', 'trading_recovery_verified': False}


def main() -> int:
    E.need(sys.argv == [sys.argv[0]], 'HEAP_JOB_NO_ARGUMENTS')
    path = Path(__file__).resolve(strict=True).parents[3]
    with missing_context('INSTALLED'):
        installed(path)
    with missing_context('RECOVERY_CHECK'):
        recovering = recovery_needed()
    if recovering:
        result = recover_existing(path)
    elif not os.path.lexists(REQUEST):
        result = preview(path)
    else:
        result = execute(path, load_request(path))
    print(json.dumps(result, sort_keys=True))
    return 0


def record_primary_failure(history: Path, rid: str, phase: str, exc: Exception) -> None:
    # Persist the first sanitized reason before recovery can raise another error.
    value = {'request_id': rid, 'stage': phase, **failure_result(exc)}
    print(json.dumps(value, sort_keys=True), flush=True)
    record(history/('failure-'+rid+'.json'), value)


def failure_result(exc: Exception) -> dict:
    reason = str(exc)
    result = {'status': 'HEAP_JOB_BLOCKED',
              'reason': reason if re.fullmatch('[A-Z][A-Z0-9_]{1,80}', reason)
              else type(exc).__name__, 'completion_verified': False}
    if isinstance(exc, MissingObject):
        result['missing_context'] = exc.details
    return result


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps(failure_result(exc)))
        raise SystemExit(1) from None
