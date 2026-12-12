"""Fixed four-lane market child request and readback regressions."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime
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
