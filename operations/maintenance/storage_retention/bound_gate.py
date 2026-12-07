"""Bind shared archive and DB evidence to the exact existing executor Gate.

All source inputs come from the independent installed admission owner. This
module does not accept JSON booleans as a substitute for that owner, and is
not a job entrypoint. In particular, the installed consumer and policy
attestation must be established independently before this binding is used.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from . import attempt_plan, db_evidence
from .archive_evidence import ArchiveEvidence
from .gate_receipt import HEX, Evidence, batch_digest, digest, need
from .historical_fence import Fence


class BoundVerifier:
    def __init__(self, connection: Any, *, table: str, batch: Any, page: list[Any],
                 archive: ArchiveEvidence, fence: Fence, legacy_id: str, legacy_sha: str,
                 consumer_sha: str, policy_sha: str, plan: attempt_plan.AttemptPlan):
        need(plan.table == archive.match.table == table and
             tuple(sorted(str(i) for i in batch.candidate_ids)) == plan.delete_ids,
             'BOUND_BATCH_PLAN_SCOPE')
        need(all(HEX.fullmatch(x) is not None for x in (legacy_sha, consumer_sha, policy_sha,
                  archive.archive_sha256, archive.restore_proof_sha256)), 'BOUND_EVIDENCE_HASH')
        if table == 'runtime.reconciliation_runs':
            page_ids = {str(row.id) for row in page}
            encoded = json.dumps([asdict(row) for row in page], sort_keys=True,
                                 separators=(',', ':'), ensure_ascii=True)
        else:
            page_ids = {str(row[0]) for row in page}
            encoded = json.dumps(page, default=str, separators=(',', ':'), ensure_ascii=True)
        need(len(page_ids) == len(page) == len(plan.row_hashes)
             and page_ids == {k for k, _ in plan.row_hashes}
             and hashlib.sha256(encoded.encode('ascii')).hexdigest() == batch.page_sha256,
             'BOUND_ORIGINAL_PAGE_DRIFT')
        self.connection = connection
        self.table = table
        self.batch = batch
        self.page = page
        self.archive = archive
        self.fence = fence
        self.legacy_id = legacy_id
        self.legacy_sha = legacy_sha
        self.consumer_sha = consumer_sha
        self.policy_sha = policy_sha
        self.plan = plan
        self.exact = batch_digest(table, batch)

    def __call__(self, batch: Any, phase: str) -> Evidence:
        need(batch_digest(self.table, batch) == self.exact, 'BOUND_BATCH_DRIFT')
        need(phase in ('before', 'locked', 'after'), 'BOUND_PHASE')
        if phase == 'locked':
            db_evidence.lock_pin_owners(self.connection, self.table)
        if phase in ('locked', 'after'):
            need(self.connection.info.transaction_status == 2, 'BOUND_TRANSACTION_REQUIRED')
        expected = ('EXACT_DELETE_AND_KEEP_PRESENT' if phase == 'after'
                    else 'ORIGINAL_PAGE_PRESENT')
        need(attempt_plan.observe(self.connection, self.plan) == expected, 'BOUND_PAGE_DRIFT')
        if phase != 'after':
            columns, rows = db_evidence.copy_rows(self.connection, self.table, self.plan.delete_ids)
            db_evidence.match_live(self.table, columns, rows, self.archive.match)
        live = db_evidence.check(self.connection, table=self.table, rows=self.page,
                                 fence=self.fence, legacy_id=self.legacy_id,
                                 legacy_sha=self.legacy_sha, now=datetime.now(UTC),
                                 delete_ids=self.plan.delete_ids)
        # All KEEP/DELETE bytes belong to the admission digest. In the after
        # phase the deleted rows must be absent, so compare the original match
        # only with the independently attested immutable archive result.
        return Evidence(self.archive.match, {
            'archive_sha256': self.archive.archive_sha256,
            'restore_proof_sha256': self.archive.restore_proof_sha256,
            'consumer_proof_sha256': self.consumer_sha,
            'temporal_proof_sha256': live.temporal_sha256,
            'policy_sha256': self.policy_sha,
        }, live.local_financial, live.account_identities)

    def attempt_manifest(self) -> dict[str, Any]:
        """Include the actual row IDs and hashes, not only a page digest."""
        result = asdict(self.plan)
        return {'batch_sha256': self.exact, 'plan': result, 'plan_sha256': digest(result)}
