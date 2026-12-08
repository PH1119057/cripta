from datetime import UTC, datetime

import pytest

from operations.maintenance.storage_retention import rolling_plan as P
from operations.maintenance.storage_retention import rolling_policy as Policy
from operations.maintenance.storage_retention import rolling_prepare as Prep
from operations.maintenance.storage_retention import rolling_wire as W
from operations.maintenance.storage_retention import state_retention as S
from operations.maintenance.storage_retention.gate_receipt import digest

AT = datetime(2026, 12, 6, tzinfo=UTC)


def policy_values():
    scope = {'family': 'generation', 'instrument': None, 'minimum_age_seconds': 86400,
             'limit': 100, 'archive_directory':
                 '/data/cripta/script_archive/state_retention_restore_642_20261207',
             'archive_sha256': 'a'*64, 'restore_proof_sha256': 'b'*64,
             'coverage_before': AT.isoformat()}
    review = {'owner_decision': Policy.OWNER_DECISION,
              'operation': 'ROLLING_CONSUMER_AND_RETENTION_REVIEW',
              'installed_sha': 'c'*40, 'scope_sha256': digest([scope]),
              'roots': {'unit': 'root'}, 'sources': {'source': 'd'*64},
              'review_receipts': [1]}
    policy = {'schema_version': 1, 'owner_decision': Policy.OWNER_DECISION,
              'operation': 'ROLLING_STATE_RETENTION', 'installed_sha': 'c'*40,
              'consumer_review_sha256': digest(review), 'scopes': [scope],
              'max_ledger_bytes': 4*1024*1024}
    return policy, review


def test_policy_binds_scope_archive_and_explicit_age():
    p, review = policy_values()
    result = Policy.decode(p, review, 'c'*40)
    scope = result.scopes[0]
    cursor = scope.first(datetime(2026, 12, 8, tzinfo=UTC))
    assert cursor.cutoff == AT and scope.covers(cursor, datetime(2026, 12, 8, tzinfo=UTC))
    p['scopes'][0]['limit'] = 1000
    with pytest.raises(RuntimeError, match='REVIEW_DRIFT'):
        Policy.decode(p, review, 'c'*40)


def test_wire_roundtrip_and_tamper():
    cursor = P.Cursor.first('generation', AT, 100)
    batch = S.Batch('generation', AT, AT, 100, None, 'a'*64, ())
    page = P.Page(cursor, S.SPECS['generation'].table, batch, None, None, 0, 'KEEP_PAGE')
    read = Prep.ReadPage(page, (), None, 'KEEP_PAGE')
    encoded = W.encode(read)
    assert W.decode(encoded, cursor) == read
    encoded['page_sha256'] = 'b'*64
    with pytest.raises(RuntimeError, match='WIRE_BATCH'):
        W.decode(encoded, cursor)
