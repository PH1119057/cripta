"""R06 input evidence uses exact five symbols and original reader refusals."""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from bybit_workbench.component_compatibility_registry import ActiveSelection
from bybit_workbench.market_data.entry_publication_reader import (
    EntryPublicationPin,
    EntryPublicationUnavailable,
)
from bybit_workbench.p90_component_contracts import MARKET_PUBLICATION

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_registry_backfill as backfill  # noqa: E402
import component_registry_observer_market_shadow as shadow  # noqa: E402
from component_registry_writer import build_plan  # noqa: E402

NOW = datetime(2026, 12, 10, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[1]


def setup(monkeypatch):
    from bybit_workbench.market_data import entry_publication_reader as reader
    from bybit_workbench.universal_entry import p90l90_scoped_native_source as source
    from operations.monitoring import r06_entry_publication_shadow_probe as scope

    members = tuple(
        backfill.PhysicalMember(
            name, str(i)*40, str(i)*64, "a"*64, NOW, "b"*64,
            (backfill.ProcessIdentity(name, i+100, "1000"),),
        )
        for i, name in enumerate(("ENTRY_OBSERVER", "MARKET_SOURCE"), 1)
    )
    consumer, provider = (m.release() for m in members)
    provided = (MARKET_PUBLICATION.provides(provider),)
    required = (MARKET_PUBLICATION.requires(consumer, "market-publication", "MARKET_SOURCE"),)
    plan = build_plan(
        generation_id="observer-market", previous_generation=None,
        selected=tuple(ActiveSelection("observer-market", r, "observer-market", r)
                       for r in (consumer, provider)),
        provided=provided, required=required,
        installed_at={m.component: NOW for m in members},
    )
    db = Mock()

    def query(sql, _params=None):
        result = Mock()
        if sql == "SHOW transaction_isolation":
            result.fetchone.return_value = ("repeatable read",)
        elif sql == "SHOW transaction_read_only":
            result.fetchone.return_value = ("on",)
        elif "native_public_trade_source_sessions" in sql:
            result.fetchall.return_value = [("a"*32, provider.source_commit)]
        else:
            pytest.fail(sql)
        return result

    db.execute.side_effect = query
    monkeypatch.setattr(scope, "verify_current_entry_plan_scope",
                        Mock(return_value=shadow._SYMBOLS))
    compat = Mock(return_value=frozenset({provider.source_commit}))
    monkeypatch.setattr(source, "verify_native_producer_code_compatibility", compat)
    pin = EntryPublicationPin(
        42, "a"*32, provider.source_commit, NOW,
        {s: {"frame_number": 10, "frame_index": 0, "exchange_sequence": 7, "exec_id": s}
         for s in shadow._SYMBOLS},
        {s: {"5": NOW.isoformat(), "15": NOW.isoformat()} for s in shadow._SYMBOLS},
    )
    read_pin = Mock(return_value=pin)
    monkeypatch.setattr(reader, "read_entry_publication_pin", read_pin)
    blobs = {path: (ROOT / path).read_bytes() for path in shadow._SOURCE_BLOBS}
    args = dict(connection=db, consumer=consumer, provider=provider,
                receipt=dict(plan.receipts)[consumer.component_id],
                installed_sources=blobs, reviewed_sources=blobs, observed_at=NOW,
                source_checkout=ROOT)
    kwargs = dict(generation_id=plan.generation_id, inventory=members, provided=provided,
                  required=required, reviewed_lanes=frozenset({shadow.LANE}),
                  legacy={shadow.LANE: "COMPATIBLE"})
    return args, kwargs, plan, pin, read_pin, compat


def test_exact_r06_reader_and_admission(monkeypatch):
    args, kwargs, plan, _, read_pin, compat = setup(monkeypatch)
    proof = shadow.attest_observer_market_input(**args)
    assert proof["publication_id"] == 42 and proof["history_verified"] is False
    assert proof["financial_readiness"] == "NOT_CHECKED_HERE"
    assert proof["source_blobs"][shadow._WORKER] == shadow._STALE_SOURCE_RECOVERY_WORKER_BLOB
    assert shadow.source_blobs_match(shadow._SOURCE_BLOBS)
    assert not shadow.source_blobs_match({**shadow._SOURCE_BLOBS, shadow._WORKER: "f"*40})
    assert read_pin.call_count == 2 and compat.call_count == 1
    for call in read_pin.call_args_list:
        assert call.args == (args["connection"],)
        assert call.kwargs["symbols"] == shadow._SYMBOLS
        assert call.kwargs["intervals"] == ("5", "15")
        assert call.kwargs["observer_closed_ref_wait"] is True
        assert call.kwargs["max_publication_age"] == timedelta(seconds=5)
        assert call.kwargs["accepted_producer_commits"] == frozenset({
            args["provider"].source_commit,
        })
    with pytest.raises(shadow.ObserverMarketShadowBlocked, match="COVERAGE"):
        backfill.build_initial_plan(**kwargs)
    assert backfill.build_initial_plan(**kwargs, market_shadow=(proof,)) == plan
    # Retained initial-generation evidence uses the exact historical worker blob.
    retained = {**proof, "source_blobs": dict(shadow._SOURCE_BLOBS)}
    assert backfill.build_initial_plan(**kwargs, market_shadow=(retained,)) == plan
    with pytest.raises(shadow.ObserverMarketShadowBlocked, match="COVERAGE"):
        backfill.build_initial_plan(**kwargs, market_shadow=(proof, proof))
    for field, value in (
        ("receipt_sha256", "0"*64), ("generation_id", "other"),
        ("activation_authority", True), ("history_verified", True),
        ("financial_readiness", "READY"), ("source_blobs", {}),
        ("publication_id", 43), ("checked_at", (NOW+timedelta(seconds=6)).isoformat()),
    ):
        with pytest.raises(shadow.ObserverMarketShadowBlocked, match="OBSERVER_MARKET_SHADOW"):
            backfill.build_initial_plan(**kwargs, market_shadow=({**proof, field: value},))
    forged = json.loads(json.dumps(proof))
    forged["pin"]["closed_refs"]["LTCUSDT"].pop("15")
    forged["pin_sha256"] = backfill.digest(shadow._canonical(forged["pin"]))
    with pytest.raises(shadow.ObserverMarketShadowBlocked, match="PIN_REFS"):
        backfill.build_initial_plan(**kwargs, market_shadow=(forged,))


def test_refuses_divergent_missing_or_wrong_producer(monkeypatch):
    args, _, _, pin, read_pin, compat = setup(monkeypatch)
    read_pin.side_effect = [pin, replace(pin, publication_id=43)]
    with pytest.raises(shadow.ObserverMarketShadowBlocked, match="PIN_PARITY"):
        shadow.attest_observer_market_input(**args)
    read_pin.side_effect = EntryPublicationUnavailable("R06_CLOSED_REF_TEMPORARILY_UNAVAILABLE")
    with pytest.raises(EntryPublicationUnavailable, match="TEMPORARILY_UNAVAILABLE"):
        shadow.attest_observer_market_input(**args)
    read_pin.reset_mock()
    compat.return_value = frozenset({"f"*40})
    with pytest.raises(shadow.ObserverMarketShadowBlocked, match="LEGACY_PRODUCER"):
        shadow.attest_observer_market_input(**args)
    read_pin.assert_not_called()


def test_refuses_unreviewed_reader_and_foreign_provider(monkeypatch):
    args, _, _, _, read_pin, _ = setup(monkeypatch)
    altered = {**args["installed_sources"], shadow._WORKER: b"wrong"}
    with pytest.raises(shadow.ObserverMarketShadowBlocked, match="SOURCE_IDENTITY"):
        shadow.attest_observer_market_input(**{**args, "installed_sources": altered})
    with pytest.raises(shadow.ObserverMarketShadowBlocked, match="SELECTED_PROVIDER"):
        shadow.attest_observer_market_input(**{
            **args, "provider": replace(args["provider"], source_commit="0"*40),
        })
    read_pin.assert_not_called()


def test_observer_peer_uses_exact_legacy_abi_bytes_without_git_child(monkeypatch):
    args, kwargs, plan, _, read_pin, compat = setup(monkeypatch)
    abi = {path: (path.encode(), path.encode()) for path in shadow._ABI_PATHS}
    proof = shadow.attest_observer_market_input(**args, reviewed_abi_sources=abi)
    assert backfill.build_initial_plan(**kwargs, market_shadow=(proof,)) == plan
    compat.assert_not_called()
    assert read_pin.call_count == 2
    read_pin.reset_mock()
    for changed in (
        {},
        {**abi, shadow._ABI_PATHS[0]: (b"producer", b"consumer")},
        {**abi, "foreign.py": (b"same", b"same")},
    ):
        with pytest.raises(shadow.ObserverMarketShadowBlocked, match="LEGACY_ABI"):
            shadow.attest_observer_market_input(**args, reviewed_abi_sources=changed)
    compat.assert_not_called()
    read_pin.assert_not_called()
