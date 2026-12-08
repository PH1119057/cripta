"""Independent rolling batch preparation and real archive matching.

No new TTL, no caller boolean authorization, no receipt publication or SQL
mutation. The root admission owner supplies independently reviewed scope and
archive/restore identities, never a self-issued consumer proof.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import archive_evidence, db_evidence, historical_fence, rolling_plan
from .archive_match import row_id
from .gate_receipt import HEX, batch_digest, digest, need
from .reconciliation_temporal import temporal_pins


@dataclass(frozen=True)
class ReadPage:
    page: rolling_plan.Page
    selected: tuple[bytes, ...]
    evidence: db_evidence.DatabaseEvidence | None
    disposition: str


@dataclass(frozen=True)
class ArchivePin:
    directory: Path
    archive_sha256: str
    restore_proof_sha256: str

    def validate(self) -> None:
        need(self.directory.parent == archive_evidence.ARCHIVE_ROOT
             and HEX.fullmatch(self.archive_sha256) is not None
             and HEX.fullmatch(self.restore_proof_sha256) is not None,
             'ROLLING_ARCHIVE_SCOPE')


@dataclass(frozen=True)
class Prepared:
    read: ReadPage
    archive: archive_evidence.ArchiveEvidence

    def summary(self) -> dict:
        need(self.read.page.plan is not None and self.read.evidence is not None,
             'ROLLING_PREPARED_SCOPE')
        return {**self.read.page.report(),
                'archive_match_sha256': digest(asdict(self.archive.match)),
                'archive_sha256': self.archive.archive_sha256,
                'restore_proof_sha256': self.archive.restore_proof_sha256,
                'temporal_sha256': self.read.evidence.temporal_sha256,
                'authorized': False}


# Only these explicit historical exclusions classify a page as pinned.
# Query errors, unknown identity, changed schema/route, and actor errors are
# not treated as an empty result or a successful completed page.
PINNED = frozenset({'HISTORICAL_PAGE_OUT_OF_SCOPE', 'PG_TEMPORAL_PIN',
                    'CAPACITY_CORRELATOR_PIN', 'HISTORICAL_SUPERVISOR_PIN',
                    'HISTORICAL_LINKED_POSITION_EVIDENCE'})


def read_page(connection: Any, cursor: rolling_plan.Cursor, *, audit: bytes,
              audit_sha: str, legacy_id: str, legacy_sha: str) -> ReadPage:
    """All exact row bytes, classification and pin proof in one DB snapshot."""
    with rolling_plan.reader_snapshot(connection, cursor):
        page, rows = rolling_plan.inspect_snapshot(connection, cursor)
        if page.plan is None:
            return ReadPage(page, (), None, 'KEEP_PAGE')
        if cursor.family == 'reconciliation' and temporal_pins(connection, rows):
            # Existing reconciliation executor is stricter than historical
            # fence review; never prepare a batch it must reject.
            return ReadPage(page, (), None, 'PINNED_KEEP')
        now = datetime.now(UTC)
        routes = db_evidence.routes(connection, now)
        fence = historical_fence.from_audit(audit, audit_sha, routes)
        try:
            evidence = db_evidence.check(
                connection, table=page.table, rows=rows, fence=fence,
                legacy_id=legacy_id, legacy_sha=legacy_sha, now=now,
                delete_ids=page.plan.delete_ids)
        except RuntimeError as exc:
            if str(exc) not in PINNED:
                raise
            return ReadPage(page, (), None, 'PINNED_KEEP')
        need(evidence.account_identities == db_evidence.identity_digests(routes),
             'ROLLING_ROUTE_DRIFT')
        columns, selected = db_evidence.copy_rows(
            connection, page.table, page.plan.delete_ids)
        need(columns == page.plan.columns, 'ROLLING_COPY_COLUMNS')
        hashes = dict(page.plan.row_hashes)
        from hashlib import sha256

        need(all(sha256(row).hexdigest() ==
                 hashes[row_id(row, columns, page.table).decode('ascii')]
                 for row in selected), 'ROLLING_COPY_DRIFT')
        return ReadPage(page, tuple(selected), evidence, 'REVIEW_CANDIDATE')


def match_archive(read: ReadPage, pin: ArchivePin) -> Prepared:
    """Actual sealed pg_restore stream comparison, not a backup timestamp."""
    pin.validate()
    page = read.page
    need(read.disposition == 'REVIEW_CANDIDATE' and page.plan is not None
         and read.evidence is not None and len(read.selected) == len(page.plan.delete_ids),
         'ROLLING_ARCHIVE_PAGE_SCOPE')
    archive = archive_evidence.collect(
        pin.directory, table=page.table, columns=page.plan.columns,
        ids=page.plan.delete_ids, live_rows=read.selected,
        expected_archive_sha=pin.archive_sha256,
        expected_proof_sha=pin.restore_proof_sha256)
    need(archive.match.table == page.table and archive.match.columns == page.plan.columns
         and archive.archive_sha256 == pin.archive_sha256
         and archive.restore_proof_sha256 == pin.restore_proof_sha256,
         'ROLLING_ARCHIVE_DRIFT')
    db_evidence.match_live(page.table, page.plan.columns, list(read.selected), archive.match)
    return Prepared(read, archive)


def exact_approval(prepared: Prepared, *, installed_sha: str, manifest_sha: str,
                   consumer_sha: str, policy_sha: str,
                   approved_cursor_sha: str) -> dict:
    """Form an exact manifest *request* for the independent rolling authority.

    It is not an admission_receipt approval and deliberately cannot be passed
    to its publish function. A trusted policy owner must verify the full
    scope/consumer/archive contract and bind this manifest to that authority.
    """
    page, evidence = prepared.read.page, prepared.read.evidence
    need(page.plan is not None and evidence is not None
         and rolling_plan.cursor_digest(page.cursor) == approved_cursor_sha
         and all(HEX.fullmatch(v) for v in
                 (manifest_sha, consumer_sha, policy_sha, approved_cursor_sha)),
         'ROLLING_REQUEST_SCOPE')
    from .gate_receipt import SHA

    need(SHA.fullmatch(installed_sha) is not None, 'ROLLING_INSTALL_SCOPE')
    return {'operation': 'ROLLING_RETENTION_REQUEST', 'authorized': False,
            'installed_sha': installed_sha, 'installed_manifest_sha256': manifest_sha,
            'consumer_proof_sha256': consumer_sha, 'rolling_policy_sha256': policy_sha,
            'cursor_sha256': approved_cursor_sha, 'table': page.table,
            'batch_sha256': batch_digest(page.table, page.batch),
            'plan': asdict(page.plan), 'plan_sha256': page.plan.sha256,
            'archive_match_sha256': digest(asdict(prepared.archive.match)),
            'archive_sha256': prepared.archive.archive_sha256,
            'restore_proof_sha256': prepared.archive.restore_proof_sha256,
            'temporal_proof_sha256': evidence.temporal_sha256}
