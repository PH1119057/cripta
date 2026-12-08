"""Directed MarketSource checks preserve original R08/R10 outcomes."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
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
