"""Execute only the two operator-approved #642 canary manifests.

Root admission is independent of the postgres worker. The worker reads the
fixed, root-owned receipt/context and exact restored archive match; it does
not mint permission from a review or accept arbitrary SQL/IDs/paths.
No schedule, retry, journal retirement or broader retention authorization.
"""
from __future__ import annotations

import json
import os
import pwd
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Imported from the installed flat package by the sealed launcher below.
from . import attempt_journal, attempt_plan, db_evidence, run_batch, state_retention
from .archive_evidence import ArchiveEvidence
from .archive_match import Match
from .bound_gate import BoundVerifier
from .canary_review import AUDIT_SHA, CUTOFF, LEGACY_ID, LEGACY_SHA, PAGES, ROOT
from .gate_receipt import batch_digest, digest, need, read_protected
from .historical_fence import from_audit

# Exact operator decision recorded in issue #642 comment 7493128290.
OWNER_DECISION = 7493128290
APPROVED = {
    'generation': (
        'f975ed5119e99e0172174ed6ae493035950be9ef32cb16b8ee477aa846b1428a',
        'ea0375085d5e29ddf0bb054d1df13d0974d81de857165567fa2a196ac71e138a',
    ),
    'capacity': (
        '5b9d073342b68d68757ad74865a25cc55c01e3a19925162299359ca5def64c2e',
        '7a981cdab05ec06c91bc78792794674f18fca6491507c810ab26b712484427dd',
    ),
}
JOB_ROOT = ROOT / 'canary-642'
DSN = 'dbname=cripta user=postgres host=/var/run/postgresql connect_timeout=5'
FIELDS = {'owner_decision', 'family', 'installed_sha', 'installed_manifest_sha256',
          'batch_sha256', 'plan', 'plan_sha256', 'match', 'archive_sha256',
          'restore_proof_sha256', 'consumer_proof_sha256', 'policy_sha256'}


def approved(family: str, batch: Any, plan: attempt_plan.AttemptPlan) -> None:
    need(family in APPROVED and isinstance(batch, state_retention.Batch),
         'CANARY_APPROVED_FAMILY')
    spec = state_retention.SPECS[family]
    page_hash, count = PAGES[family]
    need(batch.family == family and batch.cutoff == batch.before == CUTOFF
         and batch.limit == 10 and batch.instrument is None
         and batch.page_sha256 == page_hash and plan.table == spec.table
         and len(plan.row_hashes) == 10 and len(plan.delete_ids) == count
         and tuple(sorted(str(x) for x in batch.candidate_ids)) == plan.delete_ids
         and (batch_digest(spec.table, batch), plan.sha256) == APPROVED[family],
         'CANARY_OWNER_SCOPE_DRIFT')


def verifier(connection: Any, family: str, context: dict, receipt: dict,
             audit: bytes, installed_sha: str) -> BoundVerifier:
    """Reconstruct actual page in postgres, not a caller-provided page."""
    need(set(context) == FIELDS and context['owner_decision'] == OWNER_DECISION
         and context['family'] == family and context['installed_sha'] == installed_sha,
         'CANARY_CONTEXT_SCOPE')
    need(family in APPROVED, 'CANARY_APPROVED_FAMILY')
    plan = attempt_journal.decode_plan(context['plan'])
    need((context['batch_sha256'], context['plan_sha256']) == APPROVED[family]
         and plan.sha256 == context['plan_sha256'], 'CANARY_CONTEXT_PLAN')
    for field in ('installed_sha', 'installed_manifest_sha256', 'batch_sha256',
                  'plan_sha256', 'archive_sha256', 'restore_proof_sha256',
                  'consumer_proof_sha256', 'policy_sha256'):
        need(context[field] == receipt[field], 'CANARY_CONTEXT_RECEIPT_DRIFT')
    from .canary_review import ARCHIVE_SHA, PROOF_SHA
    need(context['archive_sha256'] == ARCHIVE_SHA
         and context['restore_proof_sha256'] == PROOF_SHA, 'CANARY_ARCHIVE_SCOPE')
    m = context['match']
    need(set(m) == {'table', 'columns', 'count', 'ids_sha256', 'rows_sha256'},
         'CANARY_MATCH_FIELDS')
    match = Match(m['table'], tuple(m['columns']), m['count'], m['ids_sha256'], m['rows_sha256'])
    need(digest(m) == receipt['archive_match_sha256'] and match.table == plan.table
         and match.columns == plan.columns and match.count == len(plan.delete_ids),
         'CANARY_MATCH_DRIFT')
    batch, page = state_retention.make_batch(
        connection, family, cutoff=CUTOFF, before=CUTOFF, limit=10)
    approved(family, batch, plan)
    state_retention.schema_guard(connection, family)
    # The independently published receipt fixes exact full-row hashes. The
    # BoundVerifier repeats these checks before/locked/after and never trusts
    # a passed boolean from the admission process.
    fence = from_audit(audit, AUDIT_SHA, db_evidence.routes(connection, datetime.now(UTC)))
    return BoundVerifier(connection, table=plan.table, batch=batch, page=page,
                         archive=ArchiveEvidence(match, ARCHIVE_SHA, PROOF_SHA),
                         fence=fence, legacy_id=LEGACY_ID, legacy_sha=LEGACY_SHA,
                         consumer_sha=context['consumer_proof_sha256'],
                         policy_sha=context['policy_sha256'], plan=plan)


def execute(path: Path, family: str) -> dict:
    import psycopg

    need(os.geteuid() == os.getegid() == pwd.getpwnam('postgres').pw_uid,
         'CANARY_POSTGRES_ACTOR')
    need(family in APPROVED, 'CANARY_APPROVED_FAMILY')
    # All ancestors of the receipt/context are root controlled. The child
    # journal is the sole writable directory, prepared by management.
    job = JOB_ROOT / family
    receipt_path = job / 'receipt.json'
    context = read_protected(job / 'context.json')
    receipt = read_protected(receipt_path)
    audit = sys.stdin.buffer.read(8*1024**2 + 1)
    with psycopg.connect(DSN, autocommit=True,
                         options='-c statement_timeout=10000 -c lock_timeout=500 -c jit=off') as c, \
         psycopg.connect(DSN, autocommit=True,
                         options='-c default_transaction_read_only=on -c statement_timeout=5000') as r:
        bound = verifier(c, family, context, receipt, audit, path.name)
        return run_batch.run(
            c, r, bound, receipt_path=receipt_path, journal=job / 'journal',
            installed_sha=path.name, installed_manifest_sha=context['installed_manifest_sha256'])


def main() -> int:
    # Not callable as an unsealed source-checkout script.
    from .canary_review import payload
    try:
        path = payload()
        need(len(sys.argv) == 2 and sys.argv[1] in APPROVED, 'CANARY_WORKER_ARGUMENTS')
        result = execute(path, sys.argv[1])
        print(json.dumps(result, sort_keys=True))
        return 0
    except (RuntimeError, ValueError, KeyError, OSError) as exc:
        # Do not print raw database rows or caller-controlled exception text.
        message = str(exc)
        code = message if message.isascii() and message.replace('_', '').isalnum() else type(exc).__name__
        print(json.dumps({'status': 'BLOCKED', 'reason': code, 'authorized': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
