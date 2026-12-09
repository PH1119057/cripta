from datetime import UTC, datetime

import pytest

from operations.maintenance.storage_retention import archive_evidence as A
from operations.maintenance.storage_retention import rolling_archive as R


def test_copy_block_exact_multiset():
    table = 'runtime.account_state_generations'
    lines = [f'COPY {table} (generation_id, reason) FROM stdin;\n'.encode(),
             b'first\tperiodic\n', b'second\tperiodic\n', b'\\.\n']
    columns, result = R.copy_block(table, lines)
    assert columns == ('generation_id', 'reason')
    assert result == R.fingerprint(reversed(lines[1:3]))
    assert result != R.fingerprint([lines[1], lines[1]])
    for invalid in (lines[:-1], lines+lines, [*lines[:1], b'bad\n', *lines[2:]]):
        with pytest.raises(RuntimeError):
            R.copy_block(table, invalid)


def test_combined_restore_proof_not_listing_only():
    at = datetime(2026, 12, 8, tzinfo=UTC).isoformat()
    proof = dict(schema_version=1, status=A.ROLLING_STATUS, archive_sha256='a'*64,
                 archive_bytes=100, coverage_before=at, utc=at, scope=list(R.TABLES),
                 rows={t: R.fingerprint([b'x\n']) for t in R.TABLES}, restart='PASS',
                 production_write=False, full_cluster_restore=False,
                 roles_and_acl_restored=False, exact_batch_archive_match_required=True,
                 constraints=42, indexes=14, triggers=1, catalog_sha256='b'*64)
    for table in A.KEYS:
        A.validate_restore(proof, table, 'a'*64, 100)
        assert A.archive_name(proof, table) == 'rolling.dump'
    with pytest.raises(ValueError, match='RESTORE_STATUS'):
        A.validate_restore(dict(proof, restart='NOT_RUN'), next(iter(A.KEYS)), 'a'*64, 100)
    with pytest.raises(ValueError, match='RESTORE_TABLE_SET'):
        A.validate_restore(dict(proof, rows={}), next(iter(A.KEYS)), 'a'*64, 100)
