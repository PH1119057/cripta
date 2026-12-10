"""Isolated durable-attempt tests: no production access."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from operations.maintenance.disk_housekeeping.reclaim_executor import ReclaimBlocked
from operations.maintenance.disk_housekeeping.reclaim_journal import Journal

RID, NEXT, SHA, DIGEST = 'a'*32, 'b'*32, 'c'*40, 'd'*64


def baseline():
    return {'relation': 'analytics.market_publications', 'table_oid': 123,
            'relfilenode': 456, 'relation_bytes': 8192, 'database_bytes': 65536,
            'catalog_sha256': '1'*64, 'row_count': 1, 'row_sha256': '2'*64,
            'linked_tables': []}


def observe(original, *, status='REWRITE_IDENTITY_OBSERVED', **changes):
    return {'status': status, 'actual': {**original, **changes},
            'retry_authorized': False, 'physical_reclaim_verified': False}


@pytest.fixture
def root(tmp_path: Path):
    result = tmp_path/'journal'
    result.mkdir(mode=0o700)
    return result


def test_interrupted_attempt_blocks_different_request_and_reuse(root):
    with Journal(root).locked() as journal:
        journal.begin(RID, SHA, DIGEST, baseline())
    # A fresh process (new instance) must see the unresolved durable intent.
    with Journal(root).locked() as journal:
        assert journal.pending() == (RID,)
        assert journal.intent(RID)['baseline'] == baseline()
        with pytest.raises(ReclaimBlocked, match='RECONCILIATION_REQUIRED'):
            journal.begin(NEXT, SHA, DIGEST, baseline())
        with pytest.raises(ReclaimBlocked, match='PRESERVATION'):
            journal.seal_reconciled(RID, observe(baseline(), relfilenode=789,
                                                 row_sha256='3'*64), DIGEST)
        assert journal.pending() == (RID,)
        journal.seal_reconciled(RID, observe(baseline(), relfilenode=789), DIGEST)
        assert journal.pending() == ()
        with pytest.raises(ReclaimBlocked, match='REQUEST_CONSUMED'):
            journal.begin(RID, SHA, DIGEST, baseline())
        journal.begin(NEXT, SHA, DIGEST, baseline())
        assert journal.pending() == (NEXT,)


def test_torn_intent_fails_closed(root):
    p = root/('intent-'+RID+'.json')
    p.touch(mode=0o600)
    with Journal(root).locked() as journal:
        assert journal.pending() == (RID,)
        with pytest.raises(ReclaimBlocked, match='RECONCILIATION_REQUIRED'):
            journal.begin(NEXT, SHA, DIGEST, baseline())
        with pytest.raises(ReclaimBlocked, match='RECORD_IDENTITY'):
            journal.intent(RID)


def test_torn_terminal_never_clears_intent(root):
    with Journal(root).locked() as journal:
        journal.begin(RID, SHA, DIGEST, baseline())
    p = root/('terminal-'+RID+'.json')
    p.write_bytes(b'{')
    p.chmod(0o600)
    with Journal(root).locked() as journal:
        with pytest.raises(ReclaimBlocked, match='RECORD_TORN'):
            journal.begin(NEXT, SHA, DIGEST, baseline())


def test_lock_and_exact_observation(root):
    with Journal(root).locked() as journal:
        with pytest.raises(ReclaimBlocked, match='JOURNAL_LOCKED'):
            with Journal(root).locked():
                pytest.fail('competing lock accepted')
        journal.begin(RID, SHA, DIGEST, baseline())
        for value in (observe(baseline()), observe(baseline(), status='PRESERVATION_DIVERGED')):
            with pytest.raises(ReclaimBlocked):
                journal.seal_reconciled(RID, value, DIGEST)
        assert journal.pending() == (RID,)
        journal.seal_reconciled(
            RID, observe(baseline(), status='ORIGINAL_IDENTITY_OBSERVED'), DIGEST)
        assert journal.pending() == ()
    assert all((p.stat().st_mode & 0o777) == 0o600 for p in root.iterdir())


def test_untrusted_record_and_root_rejected(root):
    with Journal(root).locked() as journal:
        journal.begin(RID, SHA, DIGEST, baseline())
    os.chmod(root/('intent-'+RID+'.json'), 0o644)
    with Journal(root).locked() as journal:
        with pytest.raises(ReclaimBlocked, match='RECORD_IDENTITY'):
            journal.intent(RID)
    root.chmod(0o755)
    with pytest.raises(ReclaimBlocked, match='JOURNAL_DIRECTORY'):
        with Journal(root).locked():
            pytest.fail('unprotected journal')
