from copy import deepcopy

import pytest

from operations.maintenance.storage_retention.archive_evidence import (
    IDENTITY,
    STATE,
    validate_restore,
)


@pytest.mark.parametrize('table', sorted(STATE | {'runtime.reconciliation_runs'}))
def test_real_restore_format_and_scope(table):
    state = table in STATE
    scope = (IDENTITY | STATE | {'identity.instruments'} if state
             else IDENTITY | {table})
    sha = 'a' * 64
    row = {'rows': 1, 'sum256': sha, 'sum_square256': sha, 'sha256': sha}
    proof = {'status': ('SCOPED_ARCHIVE_RESTORE_PASS' if state
                       else 'SCOPED_RECONCILIATION_RESTORE_PASS'),
             'restart': 'PASS', 'production_write': False,
             'full_cluster_restore': False, 'roles_and_acl_restored': False,
             'scope': sorted(scope), 'rows': {name: dict(row) for name in scope},
             'archive_sha256': sha, 'archive_bytes': 100, 'constraints': 2,
             'indexes': 14, 'triggers': 1, 'exact_batch_archive_match_required': True}
    validate_restore(proof, table, sha, 100)
    for key, value in [('restart', 'NOT_RUN'), ('archive_bytes', 99),
                       ('archive_sha256', 'b'*64), ('production_write', True),
                       ('full_cluster_restore', True), ('constraints', 0)]:
        with pytest.raises(ValueError):
            validate_restore(dict(proof, **{key: value}), table, sha, 100)
    missing = deepcopy(proof)
    del missing['rows'][table]
    with pytest.raises(ValueError):
        validate_restore(missing, table, sha, 100)
    wrong = deepcopy(proof)
    wrong['rows'][table]['sum256' if state else 'sha256'] = 'not a hash'
    with pytest.raises(ValueError):
        validate_restore(wrong, table, sha, 100)
