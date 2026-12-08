"""Shared exact-batch receipt and write-ahead journal for retention.

A verified installed producer must supply the archive, consumer, temporal and
signed proofs. This module is not a producer or an authorization CLI. It
never interprets a review report or a disk threshold as execution authority.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .archive_match import KEYS, Match

if TYPE_CHECKING:
    from .attempt_plan import AttemptPlan

HEX = re.compile(r'[0-9a-f]{64}\Z')
SHA = re.compile(r'[0-9a-f]{40}\Z')
FINANCIAL = {'mainnet', 'permissions', 'arms', 'account_arms', 'queued', 'running'}
LABELS = {'MAIN', 'SUB'}
MAX_RECEIPT = 128 * 1024
EVIDENCE_KEYS = {'archive_sha256', 'restore_proof_sha256', 'consumer_proof_sha256',
                 'temporal_proof_sha256', 'policy_sha256'}


def need(ok: bool, code: str) -> None:
    if not ok:
        raise RuntimeError(code)


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def batch_digest(table: str, batch: Any) -> str:
    need(table in KEYS, 'RECEIPT_TABLE')
    data = asdict(batch)
    # Preserve exact pre-keyset canary identities. A real keyset ID remains
    # part of the digest and cannot be added or removed after admission.
    if 'before_id' in data and data['before_id'] is None:
        del data['before_id']
    for k, v in data.items():
        if isinstance(v, datetime):
            need(v.utcoffset() is not None, 'RECEIPT_BATCH_TIME')
            data[k] = v.astimezone(UTC).isoformat()
    return digest({'table': table, 'batch': data})


def age(now: datetime, value: Any) -> float:
    try:
        at = datetime.fromisoformat(value)
        if at.utcoffset() is None or now.utcoffset() is None:
            raise ValueError
        return (now - at).total_seconds()
    except (ValueError, TypeError, AttributeError) as exc:
        raise RuntimeError('RECEIPT_TIME') from exc


def validate_signed(signed: dict[str, Any], now: datetime,
                    identities: dict[str, str]) -> None:
    """Exact pair, flat-only, independent recovery proof; no synthetic success."""
    need(set(identities) == LABELS and len(set(identities.values())) == 2
         and all(HEX.fullmatch(v) for v in identities.values()), 'RECEIPT_IDENTITIES')
    financial = signed['financial']
    need(set(financial) == FINANCIAL and all(type(v) is int and v == 0
         for v in financial.values()), 'RECEIPT_FINANCIAL')
    need(0 <= age(now, signed['observed_at']) <= 15, 'RECEIPT_SIGNED_STALE')
    need(set(signed['signed']) == LABELS, 'RECEIPT_SIGNED_PAIR')
    for proof in signed['signed'].values():
        need(proof['state'] == 'FLAT' and all(type(proof[k]) is int and proof[k] == 0
             for k in ('positions', 'orders', 'commands'))
             and 0 <= age(now, proof['observed_at']) <= 15, 'RECEIPT_SIGNED_INVENTORY')
    recovery = signed['recovery_snapshot']
    need(recovery['state'] == 'SIGNED_EXIT_POSITION_SNAPSHOT_READ_ONLY'
         and recovery['immutable_exit_plan_lineage_checked'] is True
         and recovery['account_position_counts'] == {'MAIN': 0, 'SUB': 0}
         and recovery['account_position_identity_and_protection_sha256'] == identities
         and all(recovery[k] is False for k in ('release_authorized', 'rollback_ready',
                 'runtime_behavior_verified', 'financial_mutation_authorized'))
         and 0 <= age(now, recovery['observed_at']) <= 15, 'RECEIPT_RECOVERY')


def signed_lock_window(receipt: dict[str, Any], now: datetime) -> float:
    """Scheduling budget only; never a substitute for full receipt validation.

    All five timestamps contribute to the earliest 15-second expiry.
    Reserve three seconds for the locked/after phases. Every phase still
    validates the real wall-clock freshness and exact receipt independently.
    """
    signed = receipt['signed_proof']
    values = [receipt['issued_at'], signed['observed_at'],
              signed['recovery_snapshot']['observed_at'],
              *(signed['signed'][label]['observed_at'] for label in sorted(LABELS))]
    ages = [age(now, value) for value in values]
    need(all(0 <= seconds <= 15 for seconds in ages), 'GATE_LOCK_WINDOW_STALE')
    return min(4.0, max(0.0, 15.0-max(ages)-3.0))


def validate(receipt: dict[str, Any], *, table: str, batch: Any, match: Match,
             installed_sha: str, installed_manifest_sha: str, now: datetime,
             evidence: dict[str, str], account_identities: dict[str, str],
             plan_sha256: str) -> str:
    """Validate exact scope of a trusted, independently produced receipt.

    A caller must establish producer identity and independently verify the
    referenced artifacts before invoking this check. Never mint the receipt
    from this function or from a caller-selected boolean.
    """
    try:
        need(type(receipt['schema_version']) is int and receipt['schema_version'] == 1
             and receipt['operation'] == 'RETENTION_DELETE'
             and receipt['authorization'] == 'EXACT_BATCH', 'RECEIPT_AUTHORIZATION')
        need(SHA.fullmatch(installed_sha) is not None
             and HEX.fullmatch(installed_manifest_sha) is not None
             and receipt['installed_sha'] == installed_sha
             and receipt['installed_manifest_sha256'] == installed_manifest_sha,
             'RECEIPT_INSTALLED_IDENTITY')
        need(receipt['table'] == table and receipt['batch_sha256'] == batch_digest(table, batch),
             'RECEIPT_BATCH_DRIFT')
        need(HEX.fullmatch(plan_sha256) is not None
             and receipt['plan_sha256'] == plan_sha256, 'RECEIPT_PLAN_DRIFT')
        ids = sorted(str(i).encode('ascii') for i in batch.candidate_ids)
        need(0 < len(ids) <= 1000 and len(set(ids)) == len(ids)
             and match.table == table and match.count == len(ids)
             and match.ids_sha256 == hashlib.sha256(b'\n'.join(ids)+b'\n').hexdigest()
             and receipt['archive_match_sha256'] == digest(asdict(match)), 'RECEIPT_ARCHIVE_MATCH')
        need(set(evidence) == EVIDENCE_KEYS, 'RECEIPT_EVIDENCE_SET')
        for key in EVIDENCE_KEYS:
            need(isinstance(evidence[key], str) and HEX.fullmatch(evidence[key]) is not None
                 and receipt[key] == evidence[key], 'RECEIPT_EVIDENCE_DIGEST')
        need(0 <= age(now, receipt['issued_at']) <= 15, 'RECEIPT_AUTHORIZATION_STALE')
        need(receipt['account_identities'] == account_identities, 'RECEIPT_ACCOUNT_DRIFT')
        validate_signed(receipt['signed_proof'], now, account_identities)
        return digest(receipt)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise RuntimeError('RECEIPT_MALFORMED') from exc


def read_protected(path: Path) -> dict[str, Any]:
    """Accept a root-owned regular receipt below root-controlled directories."""
    need(path.is_absolute() and path.resolve() == path, 'RECEIPT_PATH')
    for parent in path.parents:
        st = parent.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == st.st_gid == 0
             and not st.st_mode & 0o022, 'RECEIPT_PARENT')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0
             and st.st_nlink == 1 and not st.st_mode & 0o222, 'RECEIPT_FILE')
        raw = stream.read(MAX_RECEIPT + 1)
    need(len(raw) <= MAX_RECEIPT, 'RECEIPT_SIZE')
    result = json.loads(raw)
    need(isinstance(result, dict), 'RECEIPT_OBJECT')
    return result


def record_attempt(directory: Path, receipt_sha: str, batch_sha: str,
                   plan: AttemptPlan) -> Path:
    """Create one durable pending record, never replay an existing attempt.

    The installed service owns its protected StateDirectory. A pending record
    survives transaction rollback, crash or unknown COMMIT outcome. Only an
    independent reconciliation may retire it; no auto-unlink or retry.
    """
    from .attempt_journal import MAX_RECORD, make_record

    payload = canonical(make_record(plan, receipt_sha, batch_sha)) + b'\n'
    need(len(payload) <= MAX_RECORD, 'JOURNAL_RECORD_SIZE')
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        need(st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700,
             'JOURNAL_DIRECTORY')
        # One outstanding attempt across all families; not a per-batch bypass.
        name = 'pending.json'
        out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                      0o600, dir_fd=fd)
        with os.fdopen(out, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(fd)
        return directory / name
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Evidence:
    """Results of the installed independent verifier, not caller JSON flags."""

    match: Match
    digests: dict[str, str]
    local_financial: dict[str, int]
    account_identities: dict[str, str]


class ExactBatchGate:
    """Implements both existing executor Gate protocols.

    The sealed component supplies the verifier, fixed root-owned receipt
    path, installed identity and private journal. The verifier must check
    actual artifacts and transaction-local pins on every phase. A failed
    after-check raises inside the deletion transaction, causing rollback.
    Receipt and evidence validation alone are not installation authorization.
    """

    def __init__(self, *, table: str, receipt_path: Path, journal: Path,
                 installed_sha: str, installed_manifest_sha: str,
                 verifier: Callable[[Any, str], Evidence], plan: AttemptPlan):
        need(plan.table == table, 'GATE_PLAN_TABLE')
        self.plan = plan
        self.table = table
        self.path = receipt_path
        self.journal = journal
        self.installed_sha = installed_sha
        self.manifest_sha = installed_manifest_sha
        self.verifier = verifier
        self.phase = 'new'
        self.receipt_sha: str | None = None
        self.batch_sha: str | None = None
        self._lock_deadline: float | None = None

    def acquire_pin_locks(self, connection: Any, batch: Any) -> None:
        """Acquire external pin locks early without advancing the gate phase."""
        from . import db_evidence

        need(self.phase == 'before' and self.batch_sha == batch_digest(self.table, batch)
             and getattr(self.verifier, 'connection', None) is connection,
             'GATE_LOCK_SCOPE')
        db_evidence.lock_pin_owners(connection, self.table)

    def lock_retry_deadline(self, batch: Any) -> float | None:
        need(self.phase == 'before' and self.batch_sha == batch_digest(self.table, batch),
             'GATE_LOCK_SCOPE')
        return self._lock_deadline

    def verify(self, batch: Any, *, phase: str) -> None:
        need((self.phase, phase) in {('new', 'before'), ('before', 'locked'),
                                     ('attempted', 'after')}, 'GATE_PHASE')
        need(tuple(sorted(str(i) for i in batch.candidate_ids)) == self.plan.delete_ids,
             'GATE_PLAN_SCOPE')
        receipt = read_protected(self.path)
        evidence = self.verifier(batch, phase)
        local = evidence.local_financial
        need(set(local) == FINANCIAL and all(type(v) is int and v == 0
             for v in local.values()), 'GATE_LOCAL_FINANCIAL_DRIFT')
        now = datetime.now(UTC)
        monotonic_now = time.monotonic()
        identity = validate(
            receipt, table=self.table, batch=batch, match=evidence.match,
            installed_sha=self.installed_sha, installed_manifest_sha=self.manifest_sha,
            now=now, evidence=evidence.digests,
            account_identities=evidence.account_identities, plan_sha256=self.plan.sha256,
        )
        exact = batch_digest(self.table, batch)
        need(self.phase == 'new' or (identity == self.receipt_sha
                                     and exact == self.batch_sha), 'GATE_RECEIPT_DRIFT')
        if phase == 'before' and self.table in ('runtime.account_state_generations',
                                                'dispatcher_v2.trading_capacity_snapshots'):
            self._lock_deadline = monotonic_now + signed_lock_window(receipt, now)
        self.receipt_sha, self.batch_sha = identity, exact
        self.phase = phase

    def record_attempt(self, batch: Any) -> None:
        need(self.phase == 'locked' and self.batch_sha == batch_digest(self.table, batch)
             and self.receipt_sha is not None, 'GATE_ATTEMPT_PHASE')
        assert self.receipt_sha is not None and self.batch_sha is not None
        record_attempt(self.journal, self.receipt_sha, self.batch_sha, self.plan)
        self.phase = 'attempted'
