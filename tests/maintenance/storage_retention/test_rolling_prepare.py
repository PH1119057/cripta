"""Rolling exact archive preparation and ledger preservation regression."""
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from operations.maintenance.storage_retention import rolling_ledger as L
from operations.maintenance.storage_retention import rolling_plan as P
from operations.maintenance.storage_retention import rolling_prepare as R
from operations.maintenance.storage_retention import state_retention as S
from operations.maintenance.storage_retention.archive_evidence import ArchiveEvidence
from operations.maintenance.storage_retention.archive_match import compare
from operations.maintenance.storage_retention.attempt_plan import prepare
from operations.maintenance.storage_retention.db_evidence import DatabaseEvidence

AT = datetime(2026, 12, 6, tzinfo=UTC)
TABLE = S.SPECS['generation'].table


def page():
    cursor = P.Cursor.first('generation', AT, 10)
    batch = S.Batch('generation', AT, AT, 10, None, 'a'*64, ('middle',))
    plan = prepare(TABLE, ('generation_id',), [b'first\n', b'middle\n', b'last\n'],
                   ('middle',))
    return P.Page(cursor, TABLE, batch, plan, None, 3, 'REVIEW_CANDIDATE')


def test_archive_request_does_not_authorize(monkeypatch):
    p = page()
    match = compare(TABLE, p.plan.columns, p.plan.delete_ids, [b'middle\n'],
                    [f'COPY {TABLE} (generation_id) FROM stdin;\n'.encode(),
                     b'middle\n', b'\\.\n'])
    read = R.ReadPage(p, (b'middle\n',), DatabaseEvidence({}, {}, 'b'*64),
                      'REVIEW_CANDIDATE')
    archive = ArchiveEvidence(match, 'c'*64, 'd'*64)
    pin = R.ArchivePin(R.archive_evidence.ARCHIVE_ROOT/'state_retention_restore_642_20261207',
                       'c'*64, 'd'*64)
    monkeypatch.setattr(R.archive_evidence, 'collect', lambda *a, **k: archive)
    prepared = R.match_archive(read, pin)
    assert prepared.summary()['authorized'] is False
    request = R.exact_approval(
        prepared, installed_sha='a'*40, manifest_sha='b'*64, consumer_sha='c'*64,
        policy_sha='d'*64, approved_cursor_sha=P.cursor_digest(p.cursor))
    assert request['authorized'] is False
    assert request['operation'] == 'ROLLING_RETENTION_REQUEST'
    assert request['plan_sha256'] == p.plan.sha256
    with pytest.raises(RuntimeError, match='REQUEST_SCOPE'):
        R.exact_approval(
            prepared, installed_sha='a'*40, manifest_sha='b'*64, consumer_sha='c'*64,
            policy_sha='d'*64, approved_cursor_sha='0'*64)
    with pytest.raises(RuntimeError, match='ARCHIVE_PAGE_SCOPE'):
        R.match_archive(R.ReadPage(p, (), None, 'PINNED_KEEP'), pin)


def test_unknown_and_pending_never_advance(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(L, 'read_record', lambda p: json.loads(p.read_bytes()))
    ledger = L.Ledger(tmp_path)
    p = page()
    ledger.begin(p, 'a'*64)
    with pytest.raises(RuntimeError, match='EXISTING_ATTEMPT'):
        ledger.begin(p, 'a'*64)
    with pytest.raises(RuntimeError, match='OUTCOME_RECONCILE'):
        ledger.terminal(p, disposition='OUTCOME_UNKNOWN', observed_plan_sha=p.plan.sha256,
                        independent={})
    observation = dict(disposition='ORIGINAL_PAGE_PRESENT', plan_sha256=p.plan.sha256,
                       authorized=False)
    journal = ledger.active/'journal'
    journal.mkdir()
    (journal/'pending.json').write_text('pending')
    with pytest.raises(RuntimeError, match='PENDING_RECONCILE'):
        ledger.terminal(p, disposition='DEFERRED_PRE_DELETE',
                        observed_plan_sha=p.plan.sha256, independent=observation)
    assert not (ledger.active/'terminal.json').exists()
    (journal/'pending.json').unlink()
    ledger.terminal(p, disposition='DEFERRED_PRE_DELETE',
                    observed_plan_sha=p.plan.sha256, independent=observation)
    result = ledger.retire()
    assert result['disposition'] == 'DEFERRED_PRE_DELETE'
    assert not ledger.active.exists()
    assert len(list(tmp_path.glob('terminal-*'))) == 1


def test_snapshot_requires_readonly():
    conn = SimpleNamespace(info=SimpleNamespace(transaction_status=0))
    with pytest.raises(RuntimeError, match='SNAPSHOT_REQUIRED'):
        P.inspect_snapshot(conn, P.Cursor.first('generation', AT, 10))


@pytest.mark.parametrize("failure", [None, "PG_TEMPORAL_PIN", "HISTORICAL_LEGACY_ROW_DRIFT"])
def test_reconciliation_reader_uses_exact_historical_proof(monkeypatch, failure):
    from contextlib import nullcontext

    table = "runtime.reconciliation_runs"
    cursor = P.Cursor.first("reconciliation", AT, 3)
    plan = prepare(table, ("id",), [b"1\n", b"2\n", b"3\n"], ("2",))
    p = P.Page(cursor, table, SimpleNamespace(), plan, None, 3, "REVIEW_CANDIDATE")
    rows = [object(), object(), object()]
    conn, fence = object(), object()
    routes = {"MAIN": ("a", "ca", "uid-a"), "SUB": ("b", "cb", "uid-b")}
    identity = {"MAIN": "a"*64, "SUB": "b"*64}
    evidence = DatabaseEvidence({}, identity, "c"*64)
    calls = []

    def check(connection, **kwargs):
        assert connection is conn
        assert kwargs["rows"] is rows and kwargs["fence"] is fence
        assert kwargs["legacy_id"] == "legacy" and kwargs["legacy_sha"] == "d"*64
        assert kwargs["delete_ids"] == ("2",)
        calls.append(True)
        if failure:
            raise RuntimeError(failure)
        return evidence

    monkeypatch.setattr(P, "reader_snapshot", lambda *a: nullcontext())
    monkeypatch.setattr(P, "inspect_snapshot", lambda *a: (p, rows))
    monkeypatch.setattr(R.db_evidence, "routes", lambda *a: routes)
    monkeypatch.setattr(R.historical_fence, "from_audit", lambda *a: fence)
    monkeypatch.setattr(R.db_evidence, "check", check)
    monkeypatch.setattr(R.db_evidence, "identity_digests", lambda *a: identity)
    monkeypatch.setattr(R.db_evidence, "copy_rows", lambda *a: (("id",), [b"2\n"]))
    kwargs = dict(audit=b"audit", audit_sha="e"*64, legacy_id="legacy", legacy_sha="d"*64)
    if failure == "HISTORICAL_LEGACY_ROW_DRIFT":
        with pytest.raises(RuntimeError, match=failure):
            R.read_page(conn, cursor, **kwargs)
    else:
        read = R.read_page(conn, cursor, **kwargs)
        assert read.disposition == ("PINNED_KEEP" if failure else "REVIEW_CANDIDATE")
        assert read.evidence == (None if failure else evidence)
        assert read.selected == (() if failure else (b"2\n",))
    assert calls == [True]


def test_lossless_noop_pack_and_interrupted_retirement(tmp_path, monkeypatch):
    import json

    from operations.maintenance.storage_retention.gate_receipt import canonical, digest

    monkeypatch.setattr(L, 'read_record', lambda p: json.loads(p.read_bytes()))
    monkeypatch.setattr(L, 'PACK_COUNT', 2)
    ledger = L.Ledger(tmp_path)
    records = {}
    for n in range(2):
        p = page()
        ledger.begin(p, 'a'*64)
        L.write_once(ledger.active/'terminal.json', {
            'page_sha256': digest(L.read_record(ledger.active/'page.json')),
            'disposition': 'PINNED_KEEP', 'next_cursor': None,
            'observation': {'disposition': 'ORIGINAL_PAGE_PRESENT',
                            'plan_sha256': p.plan.sha256, 'authorized': False}})
        result = ledger.retire()
        name = 'terminal-'+digest(result)
        records[name] = L.sealed_noop(tmp_path/name)
    # A committed/deferred terminal with extra evidence is never selected.
    excluded = tmp_path/('terminal-'+'f'*64)
    excluded.mkdir()
    (excluded/'receipt.json').write_bytes(b'protected')
    pack = L.publish_pack(tmp_path, records)
    assert L.read_pack(pack) == records
    ledger._checkpoint(tmp_path/'pack-pending.json', {'pack': pack.name})
    first = next(iter(records))
    hidden = tmp_path/('.retired-'+pack.name[12:76]+'-'+first)
    (tmp_path/first).rename(hidden)
    (hidden/'page.json').unlink()
    assert ledger.compact_noop() == 2
    assert not hidden.exists()
    assert not (tmp_path/'pack-pending.json').exists()
    assert excluded.exists()
    # Excluded fixture is not a valid audit terminal: remove only the fixture.
    (excluded/'receipt.json').unlink()
    excluded.rmdir()
    restored = {name: (p, t) for name, p, t in L.iter_terminal_records(tmp_path)}
    assert set(restored) == set(records)
    for name, record in records.items():
        original = L.validate_packed_terminal(name, record)
        assert tuple(canonical(x) for x in restored[name]) == tuple(
            canonical(x) for x in original)
    assert ledger.compact_noop() == 0
    pack.chmod(0o644)
    with pack.open('ab') as out:
        out.write(b'tampered')
    pack.chmod(0o444)
    with pytest.raises(RuntimeError, match='PACK_HASH'):
        L.read_pack(pack)


def test_noop_pack_never_handles_active_or_wrong_outcome(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(L, 'read_record', lambda p: json.loads(p.read_bytes()))
    ledger = L.Ledger(tmp_path)
    p = page()
    ledger.begin(p, 'a'*64)
    with pytest.raises(RuntimeError, match='PACK_ACTIVE'):
        ledger.compact_noop()
    ledger.terminal(p, disposition='DEFERRED_PRE_DELETE',
                    observed_plan_sha=p.plan.sha256,
                    independent={'disposition': 'ORIGINAL_PAGE_PRESENT',
                                 'plan_sha256': p.plan.sha256, 'authorized': False})
    result = ledger.retire()
    from operations.maintenance.storage_retention.gate_receipt import digest
    path = tmp_path/('terminal-'+digest(result))
    with pytest.raises(RuntimeError, match='PACK_TERMINAL_DRIFT'):
        L.sealed_noop(path)
