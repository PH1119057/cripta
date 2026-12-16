"""Fixed four-lane market child request and readback regressions."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from bybit_workbench.component_compatibility_registry import ComponentRelease

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_registry_market_collector as collector  # noqa: E402


def fixture(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    shared = {path: (root / path).read_bytes() for path in collector._COMMON}
    source = {key: shared[key[1]] if key[1] in shared else (root / key[1]).read_bytes()
              for key in collector._SOURCE_KEYS}
    monkeypatch.setattr(collector, "_COMMON", {
        path: collector.observer._blob(raw) for path, raw in shared.items()
    })
    monkeypatch.setattr(collector.observer, "_SOURCE_BLOBS", {
        path: collector.observer._blob(source["ENTRY_OBSERVER", path])
        for path in collector.observer._SOURCE_BLOBS
    })
    releases = {name: ComponentRelease(name, "release-" + name, "a"*40, "b"*64, "c"*64)
                for name in collector._MEMBERS}
    return dict(
        uid=107, nonce="d"*32, dependency_digest="c"*64,
        modules=tuple((name, b"# fixture") for name, _ in collector._MODULES),
        releases=releases, receipts={name: b"fixture" for name in collector._CONSUMERS},
        installed=source, abi={path: (path.encode(), path.encode())
                               for path in collector.observer._ABI_PATHS},
    )


def test_market_request_binds_full_original_source_scope(monkeypatch):
    args = fixture(monkeypatch)
    raw = collector._request(**args)
    request = json.loads(raw)
    assert collector._canonical(request) == raw
    assert len(request["sources"]) == len(collector._SOURCE_KEYS)
    for key, value in (
        ("uid", 0), ("modules", args["modules"][:-1]), ("receipts", {}),
        ("installed", {**args["installed"], ("EXIT", "extra.py"): b"extra"}),
    ):
        with pytest.raises(collector.MarketCollectorBlocked):
            collector._request(**{**args, key: value})
    changed = dict(args["installed"])
    changed["EXIT", next(iter(collector._COMMON))] = b"foreign reader"
    with pytest.raises(collector.MarketCollectorBlocked, match="SOURCE_IDENTITY"):
        collector._request(**{**args, "installed": changed})
    with pytest.raises(collector.observer.ObserverMarketShadowBlocked, match="LEGACY_ABI_SCOPE"):
        collector._request(**{**args, "abi": {}})


def test_market_snapshot_same_connection_and_publication(monkeypatch):
    from bybit_workbench import p90_registry_market_input as market

    args = fixture(monkeypatch)
    request = json.loads(collector._request(**args))
    observed = datetime(2026, 12, 12, tzinfo=UTC)
    calls = []
    point = {"source_session_id": "a"*32, "publication_id": 42}

    class DB:
        read_only = True

        def execute(self, sql):
            value = {"SHOW transaction_isolation": "repeatable read",
                     "SHOW transaction_read_only": "on" if self.read_only else "off"}[sql]
            return SimpleNamespace(fetchone=lambda: (value,))

    db = DB()

    def first(connection, **kwargs):
        assert connection is db and kwargs["observed_at"] == observed
        assert kwargs["reviewed_abi_sources"] == args["abi"]
        calls.append("observer")
        return {"consumer": "ENTRY_OBSERVER", "lane": "market-publication", **point}

    split = False

    def other(connection, **kwargs):
        assert connection is db and kwargs["observed_at"] == observed
        assert set(kwargs["consumers"]) == {"EXIT", "PRIVATE_RUNTIME"}
        calls.append("other")
        return tuple({"consumer": c, "lane": lane, **point,
                      "publication_id": 43 if split else 42}
                     for c, lane in sorted(collector._LANES - {collector.observer.LANE}))

    monkeypatch.setattr(collector.observer, "attest_observer_market_input", first)
    monkeypatch.setattr(market, "attest_market_input_lanes", other)
    assert len(collector.attest_snapshot(db, request, observed_at=observed)) == 4
    assert calls == ["observer", "other"]
    split = True
    with pytest.raises(collector.MarketCollectorBlocked, match="PUBLICATION_SPLIT"):
        collector.attest_snapshot(db, request, observed_at=observed)
    db.read_only = False
    with pytest.raises(collector.MarketCollectorBlocked, match="ATOMIC_READ_ONLY"):
        collector.attest_snapshot(db, request, observed_at=observed)


def test_market_child_evidence_request_hash_and_verifiers(monkeypatch):
    import component_registry_backfill as backfill

    raw = b"request"
    plan = object()
    point = {"source_session_id": "a"*32, "publication_id": 42}
    first = {"consumer": "ENTRY_OBSERVER", "lane": "market-publication", **point,
             "evidence_kind": collector.observer.OBSERVER_MARKET_KIND}
    other = [{"consumer": c, "lane": lane, **point}
             for c, lane in sorted(collector._LANES - {collector.observer.LANE})]
    payload = {"schema": 1, "uid": 107, "request_sha256": hashlib.sha256(raw).hexdigest(),
               "snapshot": [first, *other]}
    calls = []

    def verify_observer(p, scope, rows):
        assert p is plan and scope == collector._LANES and rows == (first,)
        calls.append("observer")
        return ("a"*32, 42)

    def verify_other(p, scope, rows):
        assert p is plan and scope == collector._LANES
        assert {(row["consumer"], row["lane"]) for row in rows} == (
            collector._LANES - {collector.observer.LANE}
        )
        calls.append("other")

    monkeypatch.setattr(collector.observer, "verify_observer_market_shadow", verify_observer)
    monkeypatch.setattr(backfill, "verify_market_shadow_evidence", verify_other)

    def result(row, rc=0):
        return SimpleNamespace(returncode=rc, stdout=collector._canonical(row))

    assert collector._read_result(result(payload), raw, 107, plan) == (first, *other)
    assert calls == ["observer", "other"]
    for bad in (
        result({**payload, "request_sha256": "0"*64}),
        result({**payload, "uid": 0}),
        result(payload, rc=1),
        result({**payload, "snapshot": [first, *other[:-1]]}),
    ):
        with pytest.raises(collector.MarketCollectorBlocked):
            collector._read_result(bad, raw, 107, plan)
    assert calls == ["observer", "other"]
    with pytest.raises(collector.MarketCollectorBlocked, match="PUBLICATION_SPLIT"):
        collector._read_result(result({
            **payload, "snapshot": [first, {**other[0], "publication_id": 43}, *other[1:]],
        }), raw, 107, plan)

@pytest.mark.parametrize("case", ["pending", "closed_ref", "exhausted", "structural"])
def test_market_retries_only_typed_temporary_whole_snapshot(monkeypatch, case):
    import psycopg

    from bybit_workbench.market_data import entry_publication_reader as reader

    calls, rolled, sleeps = [], [], []

    class DB:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def rollback(self):
            rolled.append(self)

        def execute(self, sql):
            assert sql == "SELECT pg_catalog.clock_timestamp()"
            return SimpleNamespace(fetchone=lambda: (datetime(2026, 12, 14, tzinfo=UTC),))

    def connect(**kwargs):
        assert "default_transaction_read_only=on" in kwargs["options"]
        db = DB()
        calls.append(db)
        return db

    def attest(connection, request, *, observed_at):
        assert connection.read_only
        assert connection.isolation_level == psycopg.IsolationLevel.REPEATABLE_READ
        if case == "structural":
            raise reader.EntryPublicationUnavailable("R06_NATIVE_REF_MALFORMED")
        if case == "exhausted" or len(calls) == 1:
            if case == "closed_ref":
                raise reader.ClosedRefTemporarilyUnavailable(())
            raise reader.ObserverPublicationPending(42, "a"*32)
        return ("all four lanes",)

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(collector, "attest_snapshot", attest)
    monkeypatch.setattr(collector.time, "sleep", sleeps.append)
    if case == "structural":
        with pytest.raises(reader.EntryPublicationUnavailable, match="NATIVE_REF_MALFORMED"):
            collector.serve_snapshot({})
        assert len(calls) == 1 and not sleeps
    elif case == "exhausted":
        with pytest.raises(reader.ObserverPublicationPending):
            collector.serve_snapshot({})
        assert len(calls) == 3 and sleeps == [0.5, 1.0]
    else:
        assert collector.serve_snapshot({}) == ("all four lanes",)
        assert len(calls) == 2 and sleeps == [0.5]
    assert rolled == calls


def test_market_child_refusal_is_diagnostic_only():
    for raw, expected in (
        (b"Traceback...\nObserverPublicationPending: R06_PUBLICATION_IDENTITY_OR_AGE_INVALID",
         "CHILD_R06_PUBLICATION_AGE_PENDING"),
        (b"EntryPublicationUnavailable: R06_PUBLICATION_IDENTITY_OR_AGE_INVALID",
         "CHILD_R06_PUBLICATION_IDENTITY_OR_AGE_INVALID"),
        (b"EntryPublicationUnavailable: R06_NATIVE_REF_MALFORMED",
         "CHILD_R06_NATIVE_REF_MALFORMED"),
        (b"RuntimeError: R06_NATIVE_REF_MALFORMED", "CHILD_REFUSED"),
        (b"EntryPublicationUnavailable: SECRET_DATA", "CHILD_REFUSED"),
        (b"EntryPublicationUnavailable: R06_HAS secret body", "CHILD_REFUSED"),
    ):
        result = SimpleNamespace(returncode=1, stderr=raw, stdout=b"")
        assert collector._child_refusal(result) == expected
        with pytest.raises(collector.MarketCollectorBlocked, match=expected):
            collector._read_result(result, b"x", 107, object())



@pytest.mark.parametrize("offset", [0, -6, 1])
def test_market_snapshot_clock_is_acquired_before_readers(monkeypatch, offset):
    """A new second may become visible after Python starts the probe."""
    import psycopg

    from bybit_workbench.market_data import entry_publication_reader as reader

    before_snapshot = datetime(2026, 12, 14, 0, 0, 0, 999000, tzinfo=UTC)
    snapshot_at = before_snapshot + timedelta(milliseconds=2)
    publication_at = snapshot_at.replace(microsecond=0) + timedelta(seconds=offset)
    calls = []

    class DB:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def execute(self, sql):
            assert sql == "SELECT pg_catalog.clock_timestamp()"
            assert self.read_only
            assert self.isolation_level == psycopg.IsolationLevel.REPEATABLE_READ
            calls.append("snapshot")
            return SimpleNamespace(fetchone=lambda: (snapshot_at,))

        def rollback(self):
            calls.append("rollback")

    def attest(connection, request, *, observed_at):
        assert observed_at == snapshot_at
        assert calls[-1] == "snapshot"
        calls.append("reader")
        if publication_at > observed_at:
            raise reader.EntryPublicationUnavailable("R06_PUBLICATION_IDENTITY_OR_AGE_INVALID")
        if observed_at - publication_at > timedelta(seconds=5):
            raise reader.ObserverPublicationPending(42, "a"*32)
        assert publication_at > before_snapshot
        return ("four lanes",)

    monkeypatch.setattr(psycopg, "connect", lambda **_: DB())
    monkeypatch.setattr(collector, "attest_snapshot", attest)
    monkeypatch.setattr(collector.time, "sleep", lambda _: None)
    if offset == 0:
        assert collector.serve_snapshot({}) == ("four lanes",)
        assert calls == ["snapshot", "reader", "rollback"]
    elif offset < 0:
        with pytest.raises(reader.ObserverPublicationPending):
            collector.serve_snapshot({})
        assert calls == ["snapshot", "reader", "rollback"] * 3
    else:
        with pytest.raises(reader.EntryPublicationUnavailable):
            collector.serve_snapshot({})
        assert calls == ["snapshot", "reader", "rollback"]


@pytest.mark.parametrize("value", [None, (), ("not a clock",), (datetime(2026, 12, 14),)])
def test_market_snapshot_clock_rejects_invalid_evidence(value):
    db = SimpleNamespace(execute=lambda _: SimpleNamespace(fetchone=lambda: value))
    with pytest.raises(collector.MarketCollectorBlocked, match="SNAPSHOT_CLOCK"):
        collector._snapshot_observed_at(db)


@pytest.mark.parametrize("reason", [
    "MARKET_SHADOW_DIVERGENCE:market-quote",
    "MARKET_SHADOW_NO_POSITIVE_SAMPLE:market-quote",
    "MARKET_SHADOW_INPUT_UNVERIFIED:market-publication:APTUSDT:R08_PUBLICATION_MISSING",
])
def test_market_real_lane_reasons_survive_child_boundary(reason, capsys):
    from bybit_workbench.p90_registry_market_input import DirectedMarketInputBlocked

    exc = DirectedMarketInputBlocked(reason, component="EXIT", lane=reason.split(":")[1],
                                     symbol="APTUSDT")
    diagnostic = collector._failure_diagnostic(exc, 1, retry=False)
    result = SimpleNamespace(
        returncode=1, stdout=b"",
        stderr=collector._DIAGNOSTIC_PREFIX.encode() + collector._canonical(diagnostic)
        + b"\nraw traceback secret\n",
    )
    expected = "CHILD_" + reason.replace(":", "_").replace("-", "_").upper()
    assert collector._child_refusal(result) == expected
    with pytest.raises(collector.MarketCollectorBlocked, match=expected):
        collector._read_result(result, b"x", 107, object())
    log = capsys.readouterr().err
    assert reason in log and '"component":"EXIT"' in log and '"attempt":1' in log
    assert "raw traceback secret" not in log


@pytest.mark.parametrize("fault", ["component", "lane", "symbol", "reason", "attempt",
                                  "retry", "type"])
def test_market_child_diagnostic_rejects_fabricated_coordinates(fault):
    from bybit_workbench.p90_registry_market_input import DirectedMarketInputBlocked

    exc = DirectedMarketInputBlocked("MARKET_SHADOW_DIVERGENCE:market-quote",
                                     component="EXIT", lane="market-quote")
    row = collector._failure_diagnostic(exc, 1, retry=False)
    changes = {
        "component": {"component": "GATEWAY"}, "lane": {"lane": "other"},
        "symbol": {"symbol": "SECRET"}, "reason": {"reason": "raw secret"},
        "attempt": {"attempt": 4}, "retry": {"disposition": "RETRY"},
        "type": {"exception": []},
    }
    row.update(changes[fault])
    result = SimpleNamespace(
        returncode=1, stdout=b"",
        stderr=collector._DIAGNOSTIC_PREFIX.encode() + collector._canonical(row),
    )
    assert collector._child_diagnostics(result) == ()
    assert collector._child_refusal(result) == "CHILD_REFUSED"


@pytest.mark.parametrize("case", ["recover", "exhaust", "structural", "invalid_pending_reason"])
def test_market_quote_pending_snapshot_retry_is_bounded(monkeypatch, capsys, case):
    import psycopg

    from bybit_workbench.p90_registry_market_input import (
        DirectedMarketInputBlocked,
        MarketQuoteSamplePending,
    )

    calls, rollbacks, sleeps = [], [], []

    class DB:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def execute(self, sql):
            assert sql == "SELECT pg_catalog.clock_timestamp()"
            return SimpleNamespace(fetchone=lambda: (datetime(2026, 12, 16, tzinfo=UTC),))

        def rollback(self):
            rollbacks.append(self)

    def connect(**kwargs):
        assert "default_transaction_read_only=on" in kwargs["options"]
        db = DB()
        calls.append(db)
        return db

    def attest(db, request, *, observed_at):
        assert db.read_only and db.isolation_level == psycopg.IsolationLevel.REPEATABLE_READ
        if case == "structural":
            raise DirectedMarketInputBlocked(
                "MARKET_SHADOW_DIVERGENCE:market-quote", component="EXIT", lane="market-quote",
            )
        if case == "invalid_pending_reason":
            raise MarketQuoteSamplePending(
                "MARKET_SHADOW_DIVERGENCE:market-quote", component="EXIT", lane="market-quote",
            )
        if case == "exhaust" or len(calls) == 1:
            raise MarketQuoteSamplePending(
                "MARKET_SHADOW_NO_POSITIVE_SAMPLE:market-quote",
                component="PRIVATE_RUNTIME", lane="market-quote",
            )
        return ("fresh complete snapshot",)

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(collector, "attest_snapshot", attest)
    monkeypatch.setattr(collector.time, "sleep", sleeps.append)
    if case == "recover":
        assert collector.serve_snapshot({}) == ("fresh complete snapshot",)
        assert len(calls) == 2 and sleeps == [0.5]
    else:
        with pytest.raises(DirectedMarketInputBlocked):
            collector.serve_snapshot({})
        assert len(calls) == (3 if case == "exhaust" else 1)
        assert sleeps == ([0.5, 1.0] if case == "exhaust" else [])
    assert rollbacks == calls
    rows = collector._child_diagnostics(SimpleNamespace(stderr=capsys.readouterr().err.encode()))
    assert len(rows) == (1 if case != "exhaust" else 3)
    assert rows[-1]["disposition"] == ("RETRY" if case == "recover" else "STOP")
    assert rows[-1]["attempt"] == len(rows)


def test_combined_ref_age_retry_diagnostic_keeps_exact_symbol_and_reason():
    from bybit_workbench.p90_registry_market_input import MarketQuoteRefAgePending

    reason = ("MARKET_SHADOW_INPUT_UNVERIFIED:market-quote:ARBUSDT:"
              "R10_EXECUTION_TICKER_REF_OR_AGE_INVALID")
    exc = MarketQuoteRefAgePending(reason, component="EXIT", lane="market-quote", symbol="ARBUSDT")
    row = collector._failure_diagnostic(exc, 1, retry=True)
    result = SimpleNamespace(
        stderr=collector._DIAGNOSTIC_PREFIX.encode() + collector._canonical(row),
    )
    assert collector._child_diagnostics(result) == (row,)
    assert collector._temporary_reason(type(exc).__name__, reason)
    assert not collector._temporary_reason(type(exc).__name__, reason.replace("ARBUSDT", "OTHER"))
    assert not collector._temporary_reason("DirectedMarketInputBlocked", reason)
