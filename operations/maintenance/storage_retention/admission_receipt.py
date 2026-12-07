"""Root admission receipt publication for one reviewed retention batch.

An installed admission owner must supply independently collected archive,
consumer, DB and signed evidence. No CLI, caller JSON authorization, dynamic
actor switch, or direct database mutation. The exact approved manifest is
independent of the short-lived signed receipt.
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .attempt_plan import AttemptPlan
from .gate_receipt import (
    EVIDENCE_KEYS,
    FINANCIAL,
    HEX,
    MAX_RECEIPT,
    Evidence,
    batch_digest,
    canonical,
    digest,
    need,
    read_protected,
    validate,
)

# A one-batch approval is not a rolling retention policy. Never generate this
# approval automatically from a review, a disk threshold or signed FLAT.
APPROVAL_FIELDS = {
    'schema_version', 'operation', 'authorization', 'installed_sha',
    'installed_manifest_sha256', 'table', 'batch_sha256', 'plan_sha256',
    'archive_match_sha256', 'archive_sha256', 'restore_proof_sha256',
    'consumer_proof_sha256', 'temporal_proof_sha256',
}


def build(approval: dict[str, Any], *, expected_approval_sha: str,
          table: str, batch: Any, plan: AttemptPlan, evidence: Evidence,
          signed: dict[str, Any], installed_sha: str, installed_manifest_sha: str,
          now: datetime) -> dict[str, Any]:
    """Bind independently approved exact scope to actual fresh proof.

    This is an internal constructor, not an authorization interface. The
    installed caller must independently check the approval provenance and
    all actual evidence sources. A hash supplied by a user is not approval.
    """
    need(set(approval) == APPROVAL_FIELDS and type(approval['schema_version']) is int
         and approval['schema_version'] == 1
         and approval['operation'] == 'RETENTION_DELETE'
         and approval['authorization'] == 'EXACT_BATCH', 'ADMISSION_APPROVAL_SCHEMA')
    need(HEX.fullmatch(expected_approval_sha) is not None
         and digest(approval) == expected_approval_sha, 'ADMISSION_APPROVAL_DRIFT')
    need(plan.table == table
         and plan.delete_ids == tuple(sorted(str(i) for i in batch.candidate_ids)),
         'ADMISSION_PLAN_SCOPE')
    need(set(evidence.local_financial) == FINANCIAL
         and all(type(v) is int and v == 0 for v in evidence.local_financial.values()),
         'ADMISSION_LOCAL_FINANCIAL')
    need(set(evidence.digests) == EVIDENCE_KEYS
         and evidence.digests['policy_sha256'] == expected_approval_sha,
         'ADMISSION_POLICY_EVIDENCE')
    exact = {
        'installed_sha': installed_sha,
        'installed_manifest_sha256': installed_manifest_sha,
        'table': table,
        'batch_sha256': batch_digest(table, batch),
        'plan_sha256': plan.sha256,
        'archive_match_sha256': digest(asdict(evidence.match)),
        **{k: v for k, v in evidence.digests.items() if k != 'policy_sha256'},
    }
    need(all(approval[k] == v for k, v in exact.items()), 'ADMISSION_SCOPE_DRIFT')
    receipt = {
        **approval, 'policy_sha256': expected_approval_sha,
        'issued_at': now.astimezone(UTC).isoformat(),
        'account_identities': evidence.account_identities,
        'signed_proof': signed,
    }
    validate(receipt, table=table, batch=batch, match=evidence.match,
             installed_sha=installed_sha, installed_manifest_sha=installed_manifest_sha,
             now=now, evidence=evidence.digests, account_identities=evidence.account_identities,
             plan_sha256=plan.sha256)
    return receipt


def publish(approval_path: Path, receipt_path: Path, *, expected_approval_sha: str,
            table: str, batch: Any, plan: AttemptPlan, evidence: Evidence,
            signed: dict[str, Any], installed_sha: str,
            installed_manifest_sha: str) -> str:
    """Create one root-owned immutable receipt without overwriting another.

    Only called under the installed admission owner's interlock. Policy and
    receipt directories must be protected independently of the postgres actor.
    A crash can leave an inert staging file, never a partial readable receipt.
    """
    need(os.geteuid() == os.getegid() == 0, 'ADMISSION_ROOT_ACTOR')
    need(approval_path != receipt_path and receipt_path.name == 'receipt.json'
         and approval_path.name == 'approval.json', 'ADMISSION_FILE_SCOPE')
    for directory in (receipt_path.parent, *receipt_path.parent.parents):
        st = directory.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == st.st_gid == 0
             and not st.st_mode & 0o022, 'ADMISSION_RECEIPT_PARENT')
    need(receipt_path.is_absolute() and receipt_path.parent.resolve() == receipt_path.parent,
         'ADMISSION_RECEIPT_PATH')
    approval = read_protected(approval_path)
    receipt = build(approval, expected_approval_sha=expected_approval_sha,
                    table=table, batch=batch, plan=plan, evidence=evidence, signed=signed,
                    installed_sha=installed_sha, installed_manifest_sha=installed_manifest_sha,
                    now=datetime.now(UTC))
    payload = canonical(receipt)+b'\n'
    need(len(payload) <= MAX_RECEIPT, 'ADMISSION_RECEIPT_SIZE')
    with tempfile.NamedTemporaryFile(dir=receipt_path.parent, prefix='.admission-',
                                     delete=False) as out:
        stage = Path(out.name)
        try:
            os.fchmod(out.fileno(), 0o444)
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
            # link creates the final name atomically and refuses overwrite.
            os.link(stage, receipt_path, follow_symlinks=False)
        finally:
            stage.unlink()
            fd = os.open(receipt_path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    need(canonical(read_protected(receipt_path)) == canonical(receipt),
         'ADMISSION_PUBLISHED_DRIFT')
    return digest(receipt)
