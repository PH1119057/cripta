"""Independently published, protected rolling-retention scope.

No default retention age or archive budget is invented here. An operator's
exact rolling decision and independent consumer/restore review must be
represented by a root-owned sealed policy. The job may narrow but never
expand that policy. The existing exact canary proof is not a rolling proof.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import canary_admission, canary_review, rolling_plan
from .gate_receipt import HEX, SHA, digest, need, read_protected
from .rolling_prepare import ArchivePin

OWNER_DECISION = 7493128290
TOKENS = (b'account_state_generations', b'trading_capacity_snapshots',
          b'position_mode_states', b'reconciliation_runs')
SCOPES = {'generation', 'capacity', 'mode', 'reconciliation'}
MAX_SCOPES = 64


@dataclass(frozen=True)
class Scope:
    family: str
    instrument: str | None
    minimum_age_seconds: int
    limit: int
    archive: ArchivePin
    coverage_before: datetime

    @property
    def key(self) -> str:
        return self.family + ('-'+self.instrument if self.instrument else '')

    def first(self, now: datetime) -> rolling_plan.Cursor:
        cutoff = min(now-timedelta(seconds=self.minimum_age_seconds), self.coverage_before)
        return rolling_plan.Cursor.first(self.family, cutoff, self.limit, self.instrument)

    def covers(self, cursor: rolling_plan.Cursor, now: datetime) -> bool:
        cursor.validate()
        return (cursor.family == self.family and cursor.instrument == self.instrument
                and cursor.limit == self.limit and cursor.cutoff <= self.first(now).cutoff)


@dataclass(frozen=True)
class Policy:
    installed_sha: str
    consumer_sha256: str
    sha256: str
    scopes: tuple[Scope, ...]
    max_ledger_bytes: int


def scope_from_wire(value: dict) -> Scope:
    need(set(value) == {'family', 'instrument', 'minimum_age_seconds', 'limit',
                       'archive_directory', 'archive_sha256', 'restore_proof_sha256',
                       'coverage_before'}, 'ROLLING_POLICY_SCOPE_FIELDS')
    age = value['minimum_age_seconds']
    need(type(age) is int and 0 < age <= 365*86400, 'ROLLING_POLICY_AGE')
    before = datetime.fromisoformat(value['coverage_before'])
    need(before.utcoffset() is not None, 'ROLLING_POLICY_COVERAGE')
    archive = ArchivePin(Path(value['archive_directory']), value['archive_sha256'],
                         value['restore_proof_sha256'])
    archive.validate()
    scope = Scope(value['family'], value['instrument'], age, value['limit'],
                  archive, before.astimezone(UTC))
    scope.first(datetime.now(UTC)).validate()
    need(before < datetime.now(UTC), 'ROLLING_POLICY_FUTURE_COVERAGE')
    return scope


def decode(value: dict, review: dict, installed_sha: str) -> Policy:
    need(set(value) == {'schema_version', 'owner_decision', 'operation', 'installed_sha',
                       'consumer_review_sha256', 'scopes', 'max_ledger_bytes'}
         and type(value['schema_version']) is int and value['schema_version'] == 1
         and value['owner_decision'] == OWNER_DECISION
         and value['operation'] == 'ROLLING_STATE_RETENTION'
         and SHA.fullmatch(installed_sha) is not None
         and value['installed_sha'] == installed_sha, 'ROLLING_POLICY_IDENTITY')
    need(set(review) == {'owner_decision', 'operation', 'installed_sha',
                        'scope_sha256', 'roots', 'sources', 'review_receipts'}
         and review['owner_decision'] == OWNER_DECISION
         and review['operation'] == 'ROLLING_CONSUMER_AND_RETENTION_REVIEW'
         and review['installed_sha'] == installed_sha
         and review['scope_sha256'] == digest(value['scopes'])
         and value['consumer_review_sha256'] == digest(review),
         'ROLLING_POLICY_REVIEW_DRIFT')
    need(isinstance(review['review_receipts'], list) and bool(review['review_receipts'])
         and all(type(i) is int and i > 0 for i in review['review_receipts']),
         'ROLLING_POLICY_REVIEW_RECEIPTS')
    need(isinstance(review['roots'], dict) and bool(review['roots'])
         and isinstance(review['sources'], dict) and bool(review['sources'])
         and all(HEX.fullmatch(s) is not None for s in review['sources'].values()),
         'ROLLING_POLICY_INVENTORY')
    need(isinstance(value['scopes'], list) and 0 < len(value['scopes']) <= MAX_SCOPES,
         'ROLLING_POLICY_SCOPE_COUNT')
    scopes = tuple(scope_from_wire(s) for s in value['scopes'])
    need(len({s.key for s in scopes}) == len(scopes)
         and {s.family for s in scopes} <= SCOPES, 'ROLLING_POLICY_DUPLICATE_SCOPE')
    budget = value['max_ledger_bytes']
    need(type(budget) is int and 4*1024*1024 <= budget <= 1024**3, 'ROLLING_LEDGER_BUDGET')
    return Policy(installed_sha, digest(review), digest(value), scopes, budget)


def load(root: Path, installed_sha: str, *, verify_inventory: bool = True) -> Policy:
    """Read protected independent receipts; workers cannot publish these files."""
    canary_review.protected_directory(root)
    value = read_protected(root/'policy.json')
    review = read_protected(root/'consumer-review.json')
    policy = decode(value, review, installed_sha)
    if verify_inventory:
        roots = canary_admission.consumer_roots()
        need(review['roots'] == roots and review['sources'] ==
             canary_admission.consumer_source_inventory(roots, tokens=TOKENS),
             'ROLLING_POLICY_CONSUMER_DRIFT')
    return policy
