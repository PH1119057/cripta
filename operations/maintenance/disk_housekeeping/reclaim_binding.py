"""Composition of the exact heap-rewrite gates, not a production entrypoint.

The trusted installed coordinator must provide a verified exact authorization,
a genuinely held external fence, an independently measured/reviewed production
peak budget and an attested signed reader. None are supplied by CLI JSON,
readiness booleans, or the isolated test fixtures in this module's tests.
The DB connection belongs to the authorized postgres worker, not the root
archive reader. The caller retains host locks and service recovery ownership.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from ..storage_retention.gate_receipt import validate_signed
from . import audit, reclaim_cycle, reclaim_diagnostics
from . import reclaim_executor as E
from . import reclaim_space as S
from . import system_backup_native as N
from .reclaim_journal import Journal

LIMITS = E.Limits(1000, 120000, 131072, 65536)
HEX32 = re.compile(r'[0-9a-f]{32}')
HEX40 = re.compile(r'[0-9a-f]{40}')
HEX64 = re.compile(r'[0-9a-f]{64}')


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class Admission:
    request_id: str
    release: str
    target: E.HeapTarget
    backup_request_id: str
    backup_release: str
    backup_request_sha256: str
    archive_proof_sha256: str
    consumer_review_sha256: str
    budget_review_sha256: str
    main_identity: str
    sub_identity: str
    not_after_utc: str
    mode: str = 'AUTOMATIC'
    pause_proof_sha256: str | None = None

    def validate(self, *, now: datetime) -> None:
        for value, pattern in (
            (self.request_id, HEX32), (self.release, HEX40),
            (self.backup_request_id, HEX32), (self.backup_release, HEX40),
            (self.backup_request_sha256, HEX64), (self.archive_proof_sha256, HEX64),
            (self.consumer_review_sha256, HEX64), (self.budget_review_sha256, HEX64),
            (self.main_identity, HEX64), (self.sub_identity, HEX64),
        ):
            E.need(isinstance(value, str) and pattern.fullmatch(value) is not None,
                   'HEAP_ADMISSION_IDENTITY')
        E.need(self.main_identity != self.sub_identity
               and S.relation_limit(self.target.relation) >= self.target.current_bytes > 0
               and all(type(x) is int and x > 0 for x in (
                   self.target.table_oid, self.target.relfilenode, self.target.current_bytes)),
               'HEAP_ADMISSION_TARGET')
        E.need(self.mode in ('AUTOMATIC', 'ONE_TIME')
               and (self.pause_proof_sha256 is None if self.mode == 'AUTOMATIC'
                    else isinstance(self.pause_proof_sha256, str)
                    and HEX64.fullmatch(self.pause_proof_sha256) is not None),
               'HEAP_ADMISSION_MODE')
        expiry = datetime.fromisoformat(self.not_after_utc)
        E.need(expiry.utcoffset() is not None and now.utcoffset() is not None
               and 0 < (expiry-now).total_seconds() <= 600, 'HEAP_ADMISSION_EXPIRY')

    @property
    def sha256(self) -> str:
        return digest(asdict(self))


def validate_account_safety(admission: Admission, proof: dict, now: datetime) -> None:
    """Automatic uses live FLAT; current #642 uses real pre-pause protection.

    The one-time snapshot is tied to the root-held window and exact job. It
    is not live inventory during downtime and cannot authorize future manual
    jobs, open orders with unproven protection or any financial mutation.
    """
    identities = {'MAIN': admission.main_identity, 'SUB': admission.sub_identity}
    if admission.mode == 'AUTOMATIC':
        validate_signed(proof, now, identities)
        return
    E.need(admission.mode == 'ONE_TIME' and digest(proof) == admission.pause_proof_sha256
           and set(proof) == {'status', 'window_sha256', 'captured_at', 'snapshot',
                              'local_financial', 'account_open_orders'}
           and proof['status'] == 'ONE_TIME_PROTECTED_PAUSE'
           and HEX64.fullmatch(proof['window_sha256']) is not None,
           'HEAP_PAUSE_PROOF_IDENTITY')
    captured = datetime.fromisoformat(proof['captured_at'])
    snapshot = proof['snapshot']
    at = datetime.fromisoformat(snapshot['observed_at'])
    E.need(0 <= (captured-at).total_seconds() <= 15
           and 0 <= (now-captured).total_seconds() <= 2400,
           'HEAP_PAUSE_PROOF_AGE')
    counts = snapshot['account_position_counts']
    E.need(snapshot['state'] == 'SIGNED_EXIT_POSITION_SNAPSHOT_READ_ONLY'
           and snapshot['immutable_exit_plan_lineage_checked'] is True
           and set(counts) == {'MAIN', 'SUB'}
           and all(type(x) is int and x >= 0 for x in counts.values())
           and snapshot['account_position_identity_and_protection_sha256'] == identities
           and all(snapshot[x] is False for x in ('release_authorized',
                   'rollback_ready', 'runtime_behavior_verified', 'financial_mutation_authorized')),
           'HEAP_PAUSE_PROTECTION')
    # Narrow current system already disarmed. This is not the generic
    # owner-manual OPEN/order gate, which needs its own actual order proof.
    local = proof['local_financial']
    E.need(set(local) == {'mainnet', 'permissions', 'arms', 'account_arms',
                          'queued', 'running'}
           and all(type(x) is int and x == 0 for x in local.values())
           and proof['account_open_orders'] == {'MAIN': 0, 'SUB': 0},
           'HEAP_PAUSE_CURRENT_SCOPE')


@dataclass(frozen=True)
class PeakReview:
    """Numbers from a separately verified review, NOT a self-certifying estimate."""

    relation_copy_bytes: int
    additional_wal_bytes: int
    sort_bytes: int
    unobserved_growth_bytes: int
    receipt_sha256: str

    def check(self, screen: S.Screen, scratch: dict, admission: Admission) -> None:
        E.need(self.receipt_sha256 == admission.budget_review_sha256
               and all(type(v) is int and v > 0 for v in (
                   self.relation_copy_bytes, self.additional_wal_bytes,
                   self.sort_bytes, self.unobserved_growth_bytes)),
               'HEAP_PEAK_REVIEW_IDENTITY')
        E.need(scratch['status'] == 'SCRATCH_HEAP_REWRITE_MEASURED'
               and scratch['relation'] == admission.target.relation
               and scratch['production_peak_bound_verified'] is False
               and scratch['physical_reclaim_authorized'] is False
               and scratch['restart'] == 'PASS' and scratch['catalog_and_rows_preserved'] is True,
               'HEAP_PEAK_TRIAL_REQUIRED')
        E.need(scratch['limits'] == {**asdict(LIMITS), 'parallel_workers': 0},
               'HEAP_PEAK_LIMIT_DRIFT')
        E.need(self.relation_copy_bytes >= max(screen.old_relation_bytes,
                                                scratch['after_relation_bytes'])
               and self.additional_wal_bytes >= max(screen.old_relation_bytes,
                                                     scratch['wal_generated_bytes'])
               and self.sort_bytes >= max(screen.temp_limit_kib*1024,
                                            scratch['sort_temp_peak_sampled_allocated_bytes'])
               and self.unobserved_growth_bytes >= screen.growth_margin_bytes,
               'HEAP_PEAK_REVIEW_INSUFFICIENT')
        # A larger reviewed bound cannot be silently discarded by the
        # existing advisory screen. Block until the actual guard covers it.
        E.need(self.relation_copy_bytes+self.additional_wal_bytes+self.sort_bytes
               +self.unobserved_growth_bytes <= screen.additional_screen_bytes(),
               'HEAP_PEAK_SCREEN_INSUFFICIENT')


def fresh_target_preflight(conn: Any, target: E.HeapTarget, screen: S.Screen, *,
                           expected_role: str) -> dict:
    """Fresh exact-scope read-only SQL; independent of the periodic report.

    No competing locks in this snapshot is not an external fence. The caller
    must still prove durable writer/reader exclusion and finance inhibition.
    """
    E.need(conn.autocommit and conn.info.transaction_status == 0
           and S.relation_limit(target.relation) >= target.current_bytes > 0,
           'HEAP_FRESH_CONNECTION')
    with conn.transaction():
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        conn.execute("SET LOCAL statement_timeout='5s'")
        conn.execute("SET LOCAL lock_timeout='1s'")
        conn.execute("SET LOCAL search_path='pg_catalog'")
        identity = conn.execute(
            "SELECT current_database(),current_user,session_user,"
            "current_setting('transaction_read_only'),"
            "current_setting('server_version_num')::int,pg_is_in_recovery()"
        ).fetchone()
        E.need(identity is not None and identity[:4] == ('cripta', expected_role,
                                                        expected_role, 'on')
               and 160000 <= identity[4] < 170000 and not identity[5],
               'HEAP_FRESH_ACTOR')
        scope = N.heap_scope(target.relation)
        closure = conn.execute(N.heap_scope_sql(target.relation)).fetchone()[0]
        E.need(tuple(tuple(x) for x in closure['tables']) == scope
               and closure['ordinary'] is True
               and 0 < closure['physical_bytes'] <= N.heap_scope_limit(target.relation), 'HEAP_FRESH_SCOPE')
        row = conn.execute(
            'SELECT oid::bigint,relfilenode::bigint,pg_total_relation_size(oid) '
            'FROM pg_class WHERE oid=%s::regclass AND relkind=%s AND reltablespace=0',
            (target.relation, 'r')).fetchone()
        E.need(row == (target.table_oid, target.relfilenode, target.current_bytes),
               'HEAP_FRESH_PHYSICAL_DRIFT')
        locks = conn.execute(
            'SELECT count(*) FROM pg_locks WHERE locktype=%s '
            'AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) '
            'AND pid IS DISTINCT FROM pg_backend_pid() '
            'AND relation IN (SELECT to_regclass(x)::oid FROM unnest(%s::text[]) x)',
            ('relation', ['.'.join(x) for x in scope])).fetchone()[0]
        competing = conn.execute(
            'SELECT (SELECT count(*) FROM pg_stat_progress_create_index) + '
            '(SELECT count(*) FROM pg_stat_progress_vacuum) + '
            '(SELECT count(*) FROM pg_stat_progress_cluster)').fetchone()[0]
        wal = conn.execute('SELECT coalesce(sum(size),0)::bigint FROM pg_ls_waldir()'
                           ).fetchone()[0]
        E.need(locks == competing == 0, 'HEAP_FRESH_COMPETING_ACTIVITY')
        E.need(type(wal) is int and 0 <= wal <= screen.wal_bytes, 'HEAP_FRESH_WAL_DRIFT')
        root, data = S.read_volumes()
        E.need((root.device, data.device) == (screen.root_device, screen.data_device)
               and root.available_bytes >= screen.reserve_bytes+screen.additional_screen_bytes(),
               'HEAP_FRESH_SPACE_DRIFT')
        return {'status': 'EXACT_READ_ONLY_PREFLIGHT', 'scope_relations': len(scope),
                'table_oid': row[0], 'relfilenode': row[1], 'relation_bytes': row[2],
                'wal_bytes': wal, 'root_available_bytes': root.available_bytes,
                'data_available_bytes': data.available_bytes, 'competing_locks': locks,
                'competing_jobs': competing, 'authorized': False}


class IndependentProviders(Protocol):
    def verify_authorization(self, admission: Admission) -> None:
        """Verify protected one-job authorization, actual source/install and actor."""

    def verify_archive(self, admission: Admission) -> dict:
        """Root reader rehashes exact archive and protected terminal receipt."""

    def verify_budget(self, admission: Admission, screen: S.Screen) -> PeakReview:
        """Verify independently reviewed production capacity and bounded uncertainty."""

    def verify_fence(self, admission: Admission) -> None:
        """Prove held producer/consumer exclusion and financial inhibition."""

    def sample_fence(self, admission: Admission) -> None:
        """Bounded thread-safe check of held fence; no DDL connection access."""

    def signed_read(self, admission: Admission) -> dict:
        """Fresh attested independent Bybit pair under canonical cripta actor."""


class BoundGate:
    """Combine actual evidence checks; journal remains pending until recovery.

    A trusted provider implementation is required; this module never asserts
    that a provider is installed. No network/API credentials or service
    operation is implemented here. Fixture providers are not deployable.
    """

    def __init__(self, admission: Admission, providers: IndependentProviders,
                 conn: Any, journal: Journal, screen: S.Screen, *,
                 expected_role: str = 'postgres'):
        self.admission, self.providers, self.conn = admission, providers, conn
        self.journal, self.screen, self.expected_role = journal, screen, expected_role
        self.proof: dict | None = None
        self.space: S.RootSpaceGuard | None = None
        self.post_evidence: dict | None = None
        self.baseline: dict | None = None
        self.fresh: dict | None = None

    def _identity(self, target: E.HeapTarget) -> None:
        E.need(target == self.admission.target, 'HEAP_BOUND_TARGET')

    def _signed(self) -> None:
        value = self.providers.signed_read(self.admission)
        validate_account_safety(self.admission, value, datetime.now(UTC))

    def _archive_equal(self) -> None:
        E.need(self.proof is not None, 'HEAP_BOUND_ARCHIVE_REQUIRED')
        comparison = N.compare_current_heap(self.conn, self.proof,
                                             deadline=time.monotonic()+N.heap_compare_seconds(
                                                 self.admission.target.relation),
                                             expected_role=self.expected_role)
        E.need(comparison['status'] == 'SCOPED_LIVE_EQUAL'
               and not comparison['drifted']
               and set(comparison['matched']) == {
                   '.'.join(x) for x in N.heap_scope(self.admission.target.relation)},
               'HEAP_BOUND_ARCHIVE_LIVE_DRIFT')

    def before(self, target: E.HeapTarget, limits: E.Limits, current_bytes: int) -> None:
        self._identity(target)
        self.admission.validate(now=datetime.now(UTC))
        E.need(limits == LIMITS and current_bytes == target.current_bytes
               and (self.screen.relation, self.screen.table_oid, self.screen.relfilenode,
                    self.screen.old_relation_bytes) == (target.relation, target.table_oid,
                                                        target.relfilenode, current_bytes),
               'HEAP_BOUND_LIMITS')
        E.need(not self.journal.pending(), 'HEAP_JOURNAL_RECONCILIATION_REQUIRED')
        self.providers.verify_authorization(self.admission)
        self.providers.verify_fence(self.admission)
        proof = self.providers.verify_archive(self.admission)
        E.need(digest(proof) == self.admission.archive_proof_sha256
               and (proof['request_id'], proof['release'], proof['request_sha256']) ==
               (self.admission.backup_request_id, self.admission.backup_release,
                self.admission.backup_request_sha256)
               and proof['relation'] == target.relation
               and proof['status'] == 'SCOPED_HEAP_RESTORE_VERIFIED'
               and proof['restart'] == proof['scratch_cleanup'] == 'PASS'
               and all(proof[k] is False for k in ('production_write', 'rotation_authorized',
                       'physical_reclaim_authorized', 'full_database_restore',
                       'full_server_restore')), 'HEAP_BOUND_ARCHIVE_IDENTITY')
        self.proof = proof
        self._archive_equal()
        review = self.providers.verify_budget(self.admission, self.screen)
        review.check(self.screen, proof['scratch_rewrite'], self.admission)
        self.fresh = fresh_target_preflight(self.conn, target, self.screen,
                                            expected_role=self.expected_role)
        self.space = S.RootSpaceGuard(self.screen)
        self._signed()

    def verify_quiesced(self, target: E.HeapTarget) -> None:
        self._identity(target)
        self.providers.verify_fence(self.admission)
        E.need(self.space is not None, 'HEAP_BOUND_SPACE_REQUIRED')
        self.space.check()

    def record_attempt(self, target: E.HeapTarget, baseline: dict[str, Any]) -> None:
        self._identity(target)
        self.admission.validate(now=datetime.now(UTC))
        self.providers.verify_authorization(self.admission)
        self.verify_quiesced(target)
        self._archive_equal()
        self.fresh = fresh_target_preflight(self.conn, target, self.screen,
                                            expected_role=self.expected_role)
        self._signed()
        self.verify_quiesced(target)
        self.journal.begin(self.admission.request_id, self.admission.release,
                           self.admission.sha256, baseline)
        self.baseline = baseline

    def monitor(self, target: E.HeapTarget) -> None:
        self._identity(target)
        E.need(self.space is not None, 'HEAP_BOUND_SPACE_REQUIRED')
        self.space.check()
        self.providers.sample_fence(self.admission)
        self.space.check()

    def after(self, target: E.HeapTarget, evidence: dict[str, Any]) -> None:
        self.verify_quiesced(target)
        self._archive_equal()
        self._signed()
        self.verify_quiesced(target)
        E.need(self.baseline is not None and self.space is not None
               and self.journal.pending() == (self.admission.request_id,)
               and evidence['row_preservation'] is True
               and evidence['catalog_preservation'] is True
               and evidence['linked_row_preservation'] is True,
               'HEAP_BOUND_POSTCHECK')
        self.post_evidence = {'status': 'DDL_PRESERVED_RECOVERY_PENDING',
                              'ddl': evidence, 'space': self.space.evidence(),
                              'fresh_preflight': self.fresh,
                              'authorization_sha256': self.admission.sha256,
                              'production_recovery_verified': False}

    # No terminal journal receipt here: the actual service restoration and
    # independent filesystem/runtime acceptance are owned by the coordinator.



def execute_exact_heap(gate: BoundGate, read_conn: Any, monitor_sample: dict,
                       cfg: dict, policy: dict) -> dict:
    """Trusted worker entry: refresh diagnostics and execute exactly one target.

    The independent read-only connection must be a PostgreSQL peer session.
    The installed coordinator supplies the held fence and protected providers.
    No periodic report, caller-supplied target substitution, restore launch,
    generic SQL command or automatic retry is accepted here.
    """
    E.need(read_conn is not gate.conn, 'HEAP_DIAGNOSTIC_CONNECTION_REQUIRED')
    gate.admission.validate(now=datetime.now(UTC))
    gate.providers.verify_authorization(gate.admission)
    gate.providers.verify_fence(gate.admission)
    selection = native_heap_selection(read_conn, gate.admission.target, monitor_sample, cfg,
                                      policy, expected_role=gate.expected_role)['selection']
    return reclaim_cycle.execute_heap_selected(
        gate.conn, selection, LIMITS, gate, expected_role=gate.expected_role)


def native_heap_selection(read_conn: Any, target: E.HeapTarget, monitor_sample: dict,
                          cfg: dict, policy: dict, *, expected_role: str = 'postgres') -> dict:
    """Same advisory selector for the native executor and read-only preview.

    It supplies neither writer exclusion nor execution authorization.
    """
    E.need(S.relation_limit(target.relation) >= target.current_bytes > 0,
           'HEAP_NATIVE_SELECTION_SCOPE')
    cfg_policy = reclaim_cycle.validate_policy(policy)
    signal = reclaim_cycle.request(monitor_sample, cfg, audit.filesystem('/'), datetime.now(UTC))
    # collect() is connection-scoped; only production_collect() adds the
    # filesystem envelope. The native consumer must capture that same
    # before/after evidence around its own peer connection.
    paths = ('/', '/data/cripta')
    before = {path: reclaim_diagnostics.volume(path) for path in paths}
    group = reclaim_cycle.reclaim_plan.heap_diagnostic_group(target.relation)
    report = reclaim_diagnostics.collect(read_conn, group, expected_role=expected_role)
    report = {**report, 'volumes_before': before,
              'volumes_after': {path: reclaim_diagnostics.volume(path) for path in paths}}
    selection = reclaim_cycle.select_exact_heap(
        report, cfg, cfg_policy, signal, target, now=datetime.now(UTC))
    return {'selection': selection, 'monitor_status': signal.get('monitor_status'),
            'requested': signal['requested'], 'authorized': False}
