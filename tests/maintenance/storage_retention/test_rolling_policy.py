from datetime import UTC, datetime, timedelta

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


def test_reviewed_refresh_pointer_preserves_policy_scope(tmp_path, monkeypatch):
    from operations.maintenance.storage_retention import rolling_refresh as R

    p, review = policy_values()
    p['archive_refresh'] = dict(interval_seconds=86400, maximum_generation_bytes=10**8,
                                maximum_total_bytes=10**9, reserve_bytes=2**30)
    review['refresh_sha256'] = digest(p['archive_refresh'])
    p['consumer_review_sha256'] = digest(review)
    policy = Policy.decode(p, review, 'c'*40)
    now = datetime(2026, 12, 8, tzinfo=UTC)
    assert R.due(policy, now, {})
    assert not R.due(policy, now, dict(policy_sha256=policy.sha256,
                                       attempted_at=now.isoformat()))
    current = dict(policy_sha256=policy.sha256,
                   directory='/data/cripta/script_archive/rolling_restore_642_20261207T010101Z',
                   archive_sha256='e'*64, restore_proof_sha256='f'*64,
                   coverage_before=datetime(2026, 12, 7, tzinfo=UTC).isoformat(),
                   archive_bytes=10**7, status='SCOPED_ROLLING_RESTORE_PASS')
    (tmp_path/'archive-current.json').touch()
    monkeypatch.setattr(Policy, 'read_protected', lambda _: current)
    effective = Policy.effective_archive(tmp_path, policy)
    assert effective.sha256 == policy.sha256
    assert effective.scopes[0].archive.archive_sha256 == 'e'*64
    assert effective.scopes[0].minimum_age_seconds == policy.scopes[0].minimum_age_seconds
    assert effective.scopes[0].limit == policy.scopes[0].limit
    current['coverage_before'] = datetime(2026, 12, 5, tzinfo=UTC).isoformat()
    with pytest.raises(RuntimeError, match='REGRESSION'):
        Policy.effective_archive(tmp_path, policy)


def test_generation_refinement_does_not_expand_sealed_scope():
    from dataclasses import replace

    p, review = policy_values()
    scope = Policy.decode(p, review, 'c'*40).scopes[0]
    now = datetime(2026, 12, 8, tzinfo=UTC)
    cursor = scope.first(now)
    assert scope.page_limits() == (100, 32)
    assert scope.covers(replace(cursor, limit=32), now)
    assert not scope.covers(replace(cursor, limit=33), now)
    assert not scope.covers(replace(cursor, limit=128), now)
    assert replace(scope, limit=1000).page_limits() == (1000, 128, 32)
    assert replace(scope, limit=16).page_limits() == (16,)
    assert not scope.covers(replace(cursor, cutoff=now, before=now, limit=32), now)
    mode = replace(scope, family='mode', instrument='LTCUSDT', limit=1000)
    mode_cursor = mode.first(now)
    assert mode.page_limits() == (1000, 128, 32)
    assert mode.covers(replace(mode_cursor, limit=128), now)
    assert mode.covers(replace(mode_cursor, limit=32), now)
    assert not mode.covers(replace(mode_cursor, limit=64), now)
    assert not mode.covers(replace(mode_cursor, instrument='DOTUSDT', limit=32), now)
    assert not mode.covers(replace(mode_cursor, cutoff=now, before=now, limit=32), now)
    assert replace(mode, limit=16).page_limits() == (16,)
    for family, instrument in [('capacity', None), ('reconciliation', None)]:
        other = replace(scope, family=family, instrument=instrument)
        assert other.page_limits() == (100,)
        assert not other.covers(replace(other.first(now), limit=32), now)


@pytest.mark.parametrize('status', ['STARTED', 'ARCHIVE_REFRESH_BLOCKED',
                                    'ARCHIVE_BUDGET_REACHED', 'ARCHIVE_REFRESHED'])
def test_refresh_interval_survives_code_only_policy_rebind(status):
    from operations.maintenance.storage_retention import rolling_refresh as R

    p, review = policy_values()
    p['archive_refresh'] = dict(interval_seconds=86400, maximum_generation_bytes=10**8,
                                maximum_total_bytes=10**9, reserve_bytes=2**30)
    review['refresh_sha256'] = digest(p['archive_refresh'])
    p['consumer_review_sha256'] = digest(review)
    old = Policy.decode(p, review, 'c'*40)
    p['installed_sha'] = review['installed_sha'] = 'e'*40
    p['consumer_review_sha256'] = digest(review)
    new = Policy.decode(p, review, 'e'*40)
    assert old.sha256 != new.sha256
    assert old.scopes == new.scopes and old.refresh == new.refresh
    attempted = datetime(2026, 12, 8, tzinfo=UTC)
    previous = {'policy_sha256': old.sha256, 'attempted_at': attempted.isoformat(),
                'status': status}
    assert R.due(new, attempted, {})
    assert not R.due(new, attempted + timedelta(hours=2), previous)
    assert not R.due(new, attempted + timedelta(seconds=86399), previous)
    assert R.due(new, attempted + timedelta(seconds=86400), previous)
    assert previous['policy_sha256'] == old.sha256
    with pytest.raises(RuntimeError, match='CHECKPOINT_IDENTITY'):
        R.due(new, attempted, {**previous, 'policy_sha256': 'invalid'})
    with pytest.raises(RuntimeError, match='REFRESH_CLOCK'):
        R.due(new, attempted - timedelta(seconds=1), previous)


def test_archive_reference_inventory_preserves_history_and_receipts(tmp_path, monkeypatch):
    import json

    from operations.maintenance.storage_retention import rolling_ledger as L
    from operations.maintenance.storage_retention import rolling_refresh as R

    monkeypatch.setattr(L, 'read_record', lambda p: json.loads(p.read_bytes()))
    old = tmp_path/('policy-history-'+'a'*64)
    terminal = tmp_path/('terminal-'+'b'*64)
    old.mkdir()
    terminal.mkdir()
    for path, value in (
        (tmp_path/'policy.json', {'scopes': [{'archive_sha256': '1'*64}]}),
        (old/'policy.json', {'scopes': [{'archive_sha256': '2'*64}]}),
        (old/'archive-current.json', {'archive_sha256': '3'*64}),
        (terminal/'approval.json', {'archive_sha256': '3'*64}),
    ):
        path.write_text(json.dumps(value))
    assert R.reference_inventory(tmp_path) == {'1'*64: 1, '2'*64: 1, '3'*64: 2}
    (terminal/'approval.json').write_text(json.dumps({'archive_sha256': 'invalid'}))
    with pytest.raises(RuntimeError, match='REFERENCE_HASH'):
        R.reference_inventory(tmp_path)
