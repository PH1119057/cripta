"""Selected MarketSource identity plus the existing R08/R10 data checks.

No market/Exchange write, no cached data substitution, no new TTL. Runtime
takes an independently verified online selection once at a control-plane
boundary. The ordinary per-tick data transaction remains unchanged.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from .component_compatibility_registry import ComponentRelease, ResolutionState
from .component_registry_runtime import RuntimeSelection
from .market_data.exit_publication_reader import ExitPublicationPin, read_market_publication_pin
from .market_data.r10_execution_publication import R10ExecutionQuote, read_r10_execution_quote
from .p90_component_contracts import MARKET_PUBLICATION, MARKET_QUOTE, SemanticContract


class DirectedMarketInputBlocked(RuntimeError):
    pass


def selected_provider(selection: RuntimeSelection, lane: str,
                      contract: SemanticContract) -> ComponentRelease:
    selection.require_online()
    component = selection.release.component_id
    if (component, lane, contract.contract_id) not in {
        ("EXIT", "market-publication", MARKET_PUBLICATION.contract_id),
        ("EXIT", "market-quote", MARKET_QUOTE.contract_id),
        ("PRIVATE_RUNTIME", "market-quote", MARKET_QUOTE.contract_id),
    }:
        raise DirectedMarketInputBlocked("BLOCKED_INPUT_CONTRACT:MARKET_CONSUMER_SCOPE")
    requirement = contract.requires(selection.release, lane, "MARKET_SOURCE")
    decision = selection.resolve(requirement)
    if decision.state != ResolutionState.COMPATIBLE or decision.provider is None:
        raise DirectedMarketInputBlocked("BLOCKED_INPUT_CONTRACT:" + lane + ":" + decision.reason)
    return decision.provider


def verify_source(value: ExitPublicationPin | R10ExecutionQuote,
                  provider: ComponentRelease) -> ExitPublicationPin | R10ExecutionQuote:
    if (provider.component_id != "MARKET_SOURCE"
            or value.producer_release_commit != provider.source_commit):
        raise DirectedMarketInputBlocked("BLOCKED_INPUT_CONTRACT:MARKET_PROVIDER_IDENTITY")
    return value


def read_selected_market_input(
    connection: Any, *, symbol: str, observed_at: datetime,
    selection: RuntimeSelection, lane: str,
) -> ExitPublicationPin | R10ExecutionQuote:
    """Use the original physical reader unchanged, then exact selected provider."""
    if lane == "market-publication":
        provider = selected_provider(selection, lane, MARKET_PUBLICATION)
        return verify_source(
            read_market_publication_pin(connection, symbol=symbol, observed_at=observed_at),
            provider,
        )
    if lane == "market-quote":
        provider = selected_provider(selection, lane, MARKET_QUOTE)
        return verify_source(
            read_r10_execution_quote(connection, symbol=symbol, observed_at=observed_at),
            provider,
        )
    raise DirectedMarketInputBlocked("BLOCKED_INPUT_CONTRACT:MARKET_LANE_SCOPE")


def compare_market_input(
    connection: Any, *, symbol: str, observed_at: datetime,
    provider: ComponentRelease, reader: Callable[..., ExitPublicationPin | R10ExecutionQuote],
    blocked: type[Exception],
) -> dict[str, Any]:
    """Read-only shadow, independent legacy input and directed identity result.

    A real freshness refusal is retained in both paths. Matching rejection
    is preservation evidence, not positive market availability or activation.
    """
    if (connection.execute("SHOW transaction_isolation").fetchone() != ("repeatable read",)
            or connection.execute("SHOW transaction_read_only").fetchone() != ("on",)):
        raise DirectedMarketInputBlocked("MARKET_SHADOW_REQUIRES_ATOMIC_READ_ONLY")
    old: ExitPublicationPin | R10ExecutionQuote | None = None
    new: ExitPublicationPin | R10ExecutionQuote | None = None
    old_reason = new_reason = None
    try:
        old = reader(connection, symbol=symbol, observed_at=observed_at)
    except blocked as exc:
        old_reason = str(exc)
    try:
        new = verify_source(
            reader(connection, symbol=symbol, observed_at=observed_at), provider,
        )
    except (blocked, DirectedMarketInputBlocked) as exc:
        new_reason = str(exc)
    return {
        "symbol": symbol, "legacy_reason": old_reason, "directed_reason": new_reason,
        "same_result": old == new and old_reason == new_reason,
        "data_available": new is not None,
        "publication_id": new.publication_id if new is not None else None,
        "trading_effect": "NONE", "activation_authority": False,
    }
