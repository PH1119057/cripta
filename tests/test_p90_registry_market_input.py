"""Directed MarketSource checks preserve original R08/R10 outcomes."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bybit_workbench import p90_registry_market_input as market
from bybit_workbench.component_compatibility_registry import ComponentRelease
from bybit_workbench.market_data.r10_execution_publication import (
    R10ExecutionPublicationUnavailable,
    R10ExecutionQuote,
)
from bybit_workbench.p90_component_contracts import MARKET_QUOTE

NOW = datetime(2026, 12, 8, tzinfo=UTC)
SOURCE = ComponentRelease("MARKET_SOURCE", "source", "a"*40, "b"*64, "c"*64)
EXIT = ComponentRelease("EXIT", "exit", "d"*40, "e"*64, "c"*64)
QUOTE = R10ExecutionQuote("DOTUSDT", Decimal(5), Decimal(4), Decimal(6),
                         42, "a"*32, SOURCE.source_commit, NOW, (NOW, NOW, NOW))


def selection():
    obj = Mock()
    obj.release = EXIT
    obj.resolve.return_value = SimpleNamespace(
        state=market.ResolutionState.COMPATIBLE, provider=SOURCE, reason="COMPATIBLE",
    )
    return obj


def test_directed_quote_uses_original_reader_and_selected_provider(monkeypatch):
    reader = Mock(return_value=QUOTE)
    monkeypatch.setattr(market, "read_r10_execution_quote", reader)
    s = selection()
    db = Mock()
    assert market.read_selected_market_input(
        db, symbol="DOTUSDT", observed_at=NOW, selection=s, lane="market-quote",
    ) == QUOTE
    s.require_online.assert_called_once_with()
    s.resolve.assert_called_once_with(MARKET_QUOTE.requires(EXIT, "market-quote", "MARKET_SOURCE"))
    reader.assert_called_once_with(db, symbol="DOTUSDT", observed_at=NOW)
    reader.return_value = replace(QUOTE, producer_release_commit="0"*40)
    with pytest.raises(market.DirectedMarketInputBlocked, match="MARKET_PROVIDER_IDENTITY"):
        market.read_selected_market_input(
            db, symbol="DOTUSDT", observed_at=NOW, selection=s, lane="market-quote",
        )


def test_directed_quote_never_weakens_original_typed_refusal(monkeypatch):
    reader = Mock(side_effect=R10ExecutionPublicationUnavailable("R10_TICKER_FIELD_TTL_EXPIRED"))
    monkeypatch.setattr(market, "read_r10_execution_quote", reader)
    with pytest.raises(R10ExecutionPublicationUnavailable, match="TTL_EXPIRED"):
        market.read_selected_market_input(
            Mock(), symbol="DOTUSDT", observed_at=NOW, selection=selection(), lane="market-quote",
        )
    s = selection()
    s.resolve.return_value = SimpleNamespace(
        state=market.ResolutionState.BLOCKED_INPUT_CONTRACT, provider=None, reason="MISSING",
    )
    with pytest.raises(market.DirectedMarketInputBlocked, match="market-quote:MISSING"):
        market.read_selected_market_input(
            Mock(), symbol="DOTUSDT", observed_at=NOW, selection=s, lane="market-quote",
        )
    assert reader.call_count == 1


def test_shadow_equal_refusal_is_not_availability():
    db = Mock()
    db.execute.return_value.fetchone.side_effect = [("repeatable read",), ("on",)]
    reader = Mock(side_effect=R10ExecutionPublicationUnavailable("R10_TICKER_FIELD_TTL_EXPIRED"))
    result = market.compare_market_input(
        db, symbol="DOTUSDT", observed_at=NOW, provider=SOURCE, reader=reader,
        blocked=R10ExecutionPublicationUnavailable,
    )
    assert result["same_result"] and not result["data_available"]
    assert result["activation_authority"] is False


def test_shadow_detects_selected_provider_mismatch():
    db = Mock()
    db.execute.return_value.fetchone.side_effect = [("repeatable read",), ("on",)]
    result = market.compare_market_input(
        db, symbol="DOTUSDT", observed_at=NOW,
        provider=replace(SOURCE, source_commit="0"*40), reader=Mock(return_value=QUOTE),
        blocked=R10ExecutionPublicationUnavailable,
    )
    assert not result["same_result"] and not result["data_available"]
    assert result["directed_reason"].endswith("MARKET_PROVIDER_IDENTITY")


def _shadow_receipts():
    import json
    from dataclasses import asdict

    from bybit_workbench.p90_component_contracts import MARKET_PUBLICATION

    private = replace(EXIT, component_id="PRIVATE_RUNTIME", release_id="private")
    consumers = {"EXIT": EXIT, "PRIVATE_RUNTIME": private}
    receipts = {}
    for component, consumer in consumers.items():
        contracts = ((("market-publication", MARKET_PUBLICATION), ("market-quote", MARKET_QUOTE))
                     if component == "EXIT" else (("market-quote", MARKET_QUOTE),))
        body = {
            "schema": 1, "generation_id": "test-market-shadow", "release": asdict(consumer),
            "resolutions": [
                {"requirement": asdict(spec.requires(consumer, lane, "MARKET_SOURCE")),
                 "state": "COMPATIBLE", "reason": "CONTRACT_MATCH",
                 "provider": asdict(SOURCE), "provider_contract": asdict(spec.provides(SOURCE))}
                for lane, spec in contracts
            ],
        }
        receipts[component] = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return consumers, receipts


def _shadow_db():
    db = Mock()
    db.execute.return_value.fetchone.side_effect = lambda: (
        ("repeatable read",) if db.execute.call_args.args[0] == "SHOW transaction_isolation"
        else ("on",)
    )
    return db


def _pin(symbol):
    from bybit_workbench.market_data.exit_publication_reader import ExitPublicationPin

    return ExitPublicationPin(42, "a"*32, SOURCE.source_commit, NOW, "instrument", symbol,
                              {}, {}, {}, {})


def test_fixed_market_shadow_attests_three_lanes_all_five_symbols(monkeypatch):
    def quote(_db, *, symbol, observed_at):
        if symbol == "INJUSDT":
            raise R10ExecutionPublicationUnavailable("R10_EXECUTION_TICKER_FIELDS_NOT_FRESH")
        return replace(QUOTE, symbol=symbol)

    monkeypatch.setattr(market, "read_market_publication_pin",
                        lambda _db, *, symbol, observed_at: _pin(symbol))
    monkeypatch.setattr(market, "read_r10_execution_quote", quote)
    consumers, receipts = _shadow_receipts()
    rows = market.attest_market_input_lanes(
        _shadow_db(), observed_at=NOW, provider=SOURCE, consumers=consumers, receipts=receipts,
    )
    assert [(r["consumer"], r["lane"]) for r in rows] == [
        ("EXIT", "market-publication"), ("EXIT", "market-quote"),
        ("PRIVATE_RUNTIME", "market-quote"),
    ]
    for row in rows:
        assert len(row["results"]) == 5
        assert {r["symbol"] for r in row["results"]} == {
            "APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT",
        }
        assert all(r["same_result"] for r in row["results"])
        assert row["activation_authority"] is False
        assert row["publication_id"] == 42
    assert rows[0]["all_available"] is True
    assert rows[1]["all_available"] is False and rows[2]["all_available"] is False


@pytest.mark.parametrize(("reason", "expected"), [
    ("R10_EXECUTION_TICKER_FIELDS_NOT_FRESH", "NO_POSITIVE_SAMPLE"),
    ("R10_EXECUTION_TICKER_ORIGINAL_IDENTITY_MISMATCH", "INPUT_UNVERIFIED"),
])
def test_fixed_market_shadow_rejects_all_refused_or_identity_error(monkeypatch, reason, expected):
    monkeypatch.setattr(market, "read_market_publication_pin",
                        lambda _db, *, symbol, observed_at: _pin(symbol))
    monkeypatch.setattr(market, "read_r10_execution_quote",
                        Mock(side_effect=R10ExecutionPublicationUnavailable(reason)))
    consumers, receipts = _shadow_receipts()
    with pytest.raises(market.DirectedMarketInputBlocked, match=expected) as caught:
        market.attest_market_input_lanes(
            _shadow_db(), observed_at=NOW, provider=SOURCE, consumers=consumers, receipts=receipts,
        )
    exc = caught.value
    assert exc.market_component == "EXIT" and exc.market_lane == "market-quote"
    if expected == "NO_POSITIVE_SAMPLE":
        assert isinstance(exc, market.MarketQuoteSamplePending)
        assert exc.market_symbol is None
    else:
        assert not isinstance(exc, market.MarketQuoteSamplePending)
        assert exc.market_symbol == "APTUSDT"


def test_fixed_market_shadow_rejects_scope_receipt_and_publication_split(monkeypatch):
    consumers, receipts = _shadow_receipts()
    with pytest.raises(market.DirectedMarketInputBlocked, match="SHADOW_SCOPE"):
        market.attest_market_input_lanes(
            _shadow_db(), observed_at=NOW, provider=SOURCE, consumers={"EXIT": EXIT},
            receipts=receipts,
        )
    with pytest.raises(market.DirectedMarketInputBlocked, match="SELECTED_PROVIDER"):
        market.attest_market_input_lanes(
            _shadow_db(), observed_at=NOW, provider=replace(SOURCE, source_commit="0"*40),
            consumers=consumers, receipts=receipts,
        )
    monkeypatch.setattr(market, "read_market_publication_pin",
                        lambda _db, *, symbol, observed_at: replace(
                            _pin(symbol), publication_id=43 if symbol == "INJUSDT" else 42))
    with pytest.raises(market.DirectedMarketInputBlocked, match="PUBLICATION_SPLIT"):
        market.attest_market_input_lanes(
            _shadow_db(), observed_at=NOW, provider=SOURCE, consumers=consumers, receipts=receipts,
        )


@pytest.mark.parametrize("case", ["age", "source_age", "identity", "future", "malformed", "fresh"])
def test_quote_combined_ref_age_refusal_only_retries_proved_age(monkeypatch, case):
    def pin_for(symbol):
        pin = _pin(symbol)
        ref = {
            "source_session_id": pin.source_session_id, "instrument_id": pin.instrument_id,
            "external_symbol": symbol, "product_category": "LINEAR",
            "observed_second": NOW - timedelta(seconds=2.5),
            "source_time_max": NOW - timedelta(seconds=1.5),
        }
        if case == "source_age":
            ref.update(observed_second=NOW, source_time_max=NOW - timedelta(seconds=2.5))
        elif case == "identity":
            ref["instrument_id"] = "foreign"
        elif case == "future":
            ref["source_time_max"] = NOW + timedelta(seconds=1)
        elif case == "malformed":
            ref["observed_second"] = "invalid"
        elif case == "fresh":
            ref["observed_second"] = NOW
        return replace(pin, compact_refs={"TICKER": ref})

    monkeypatch.setattr(market, "read_market_publication_pin",
                        lambda _db, *, symbol, observed_at: pin_for(symbol))
    monkeypatch.setattr(market, "read_r10_execution_quote", Mock(
        side_effect=R10ExecutionPublicationUnavailable("R10_EXECUTION_TICKER_REF_OR_AGE_INVALID")
    ))
    consumers, receipts = _shadow_receipts()
    with pytest.raises(market.DirectedMarketInputBlocked, match="REF_OR_AGE_INVALID") as caught:
        market.attest_market_input_lanes(
            _shadow_db(), observed_at=NOW, provider=SOURCE, consumers=consumers, receipts=receipts,
        )
    exc = caught.value
    assert exc.market_component == "EXIT" and exc.market_symbol == "APTUSDT"
    assert isinstance(exc, market.MarketQuoteRefAgePending) == (case in {"age", "source_age"})
