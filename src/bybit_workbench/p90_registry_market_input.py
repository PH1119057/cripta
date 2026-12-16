"""Selected MarketSource identity plus the existing R08/R10 data checks.

No market/Exchange write, no cached data substitution, no new TTL. Runtime
takes an independently verified online selection once at a control-plane
boundary. The ordinary per-tick data transaction remains unchanged.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any

from .component_compatibility_registry import (
    ComponentRelease,
    ResolutionState,
    resolve_receipt_input,
)
from .component_registry_runtime import RuntimeSelection
from .market_data.exit_publication_reader import (
    ExitPublicationPin,
    ExitPublicationUnavailable,
    read_market_publication_pin,
)
from .market_data.r10_execution_publication import (
    R10ExecutionPublicationUnavailable,
    R10ExecutionQuote,
    read_r10_execution_quote,
)
from .p90_component_contracts import MARKET_PUBLICATION, MARKET_QUOTE, SemanticContract


class DirectedMarketInputBlocked(RuntimeError):
    def __init__(self, reason: str, *, component: str | None = None,
                 lane: str | None = None, symbol: str | None = None):
        super().__init__(reason)
        self.market_component = component
        self.market_lane = lane
        self.market_symbol = symbol


class MarketQuoteSamplePending(DirectedMarketInputBlocked):
    """All quote samples refused for exact, reviewed freshness predicates."""


class MarketQuoteRefAgePending(DirectedMarketInputBlocked):
    """The original combined ref/age refusal is proved age-only in this snapshot."""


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


# This is the fixed P90 contract-attestation scope, not a runtime market universe
# selector. Additional instruments require their own reviewed contract.
_SHADOW_SYMBOLS = ("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT")
_SHADOW_LANES = (("EXIT", "market-publication", MARKET_PUBLICATION),
                 ("EXIT", "market-quote", MARKET_QUOTE),
                 ("PRIVATE_RUNTIME", "market-quote", MARKET_QUOTE))
_QUOTE_FRESHNESS_REFUSALS = frozenset({
    "R10_EXECUTION_TICKER_FIELDS_NOT_FRESH",
    "R10_EXECUTION_TICKER_FIELD_TTL_EXPIRED",
})


def _quote_ref_age_only(pin: ExitPublicationPin, symbol: str, observed_at: datetime) -> bool:
    """Disambiguate the pinned R10 reader's combined refusal without accepting it.

    The reader's default bound is two seconds. This observation can request
    another complete read-only snapshot, never turn stale data into evidence.
    Unknown, mismatched, malformed or future references remain fatal.
    """
    if not isinstance(pin.compact_refs, dict):
        return False
    ref = pin.compact_refs.get("TICKER")
    if not isinstance(ref, dict) or (
        ref.get("source_session_id") != pin.source_session_id
        or ref.get("instrument_id") != pin.instrument_id
        or ref.get("external_symbol") != symbol
        or ref.get("product_category") != "LINEAR"
    ):
        return False
    try:
        stamps = tuple(
            datetime.fromisoformat(value) if isinstance(value, str) else value
            for value in (ref.get("observed_second"), ref.get("source_time_max"))
        )
        if observed_at.utcoffset() != timedelta(0) or any(
            not isinstance(value, datetime) or value.utcoffset() != timedelta(0)
            for value in stamps
        ):
            return False
        ages = tuple(observed_at - value for value in stamps)
    except (TypeError, ValueError, OverflowError):
        return False
    return all(age >= timedelta(0) for age in ages) and any(
        age > timedelta(seconds=2) for age in ages
    )


def attest_market_input_lanes(
    connection: Any, *, observed_at: datetime, provider: ComponentRelease,
    consumers: Mapping[str, ComponentRelease], receipts: Mapping[str, bytes],
) -> tuple[dict[str, Any], ...]:
    """Fixed R08/R10 shadow proof, bound to exact candidate receipts.

    The trusted controller attestor must independently verify physical
    provider/consumer artifacts and original reader source bytes first.
    This helper neither creates an online selection nor attests provider
    implementation, account permission or position readiness. In particular,
    matching freshness refusals are preserved as unavailable data, not READY.
    """
    if (connection.execute("SHOW transaction_isolation").fetchone() != ("repeatable read",)
            or connection.execute("SHOW transaction_read_only").fetchone() != ("on",)):
        raise DirectedMarketInputBlocked("MARKET_SHADOW_REQUIRES_ATOMIC_READ_ONLY")
    if (provider.component_id != "MARKET_SOURCE"
            or set(consumers) != {"EXIT", "PRIVATE_RUNTIME"}
            or set(receipts) != set(consumers)
            or any(component != release.component_id for component, release in consumers.items())):
        raise DirectedMarketInputBlocked("MARKET_SHADOW_SCOPE")
    selected = {}
    generation = None
    for component, lane, contract in _SHADOW_LANES:
        raw = receipts[component]
        try:
            body = json.loads(raw)
            if (not isinstance(body, dict)
                    or json.dumps(body, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=True, allow_nan=False).encode("ascii") != raw):
                raise ValueError("receipt format")
            decision = resolve_receipt_input(
                receipt=body, consumer=consumers[component],
                requirement=contract.requires(consumers[component], lane, "MARKET_SOURCE"),
            )
        except (KeyError, TypeError, ValueError, UnicodeError) as exc:
            raise DirectedMarketInputBlocked(
                "MARKET_SHADOW_RECEIPT_IDENTITY", component=component, lane=lane,
            ) from exc
        if (decision.state != ResolutionState.COMPATIBLE or decision.provider != provider
                or (generation is not None and decision.generation_id != generation)):
            raise DirectedMarketInputBlocked(
                "MARKET_SHADOW_SELECTED_PROVIDER", component=component, lane=lane,
            )
        generation = decision.generation_id
        selected[(component, lane)] = hashlib.sha256(raw).hexdigest()

    # Independently verify actual publication identity even for a quote that
    # later refuses due to field freshness before returning its provider.
    pins = {}
    publication_pins = {}
    for symbol in _SHADOW_SYMBOLS:
        try:
            pin = read_market_publication_pin(connection, symbol=symbol, observed_at=observed_at)
            verify_source(pin, provider)
        except (ExitPublicationUnavailable, DirectedMarketInputBlocked) as exc:
            failure: Any = exc
            failure.market_component = "MARKET_SOURCE"
            failure.market_lane = "market-publication"
            failure.market_symbol = symbol
            raise
        pins[symbol] = (pin.source_session_id, pin.publication_id)
        publication_pins[symbol] = pin
    if len(set(pins.values())) != 1:
        raise DirectedMarketInputBlocked("MARKET_SHADOW_PUBLICATION_SPLIT")

    evidence = []
    reader: Callable[..., ExitPublicationPin | R10ExecutionQuote]
    blocked: type[Exception]
    for component, lane, contract in _SHADOW_LANES:
        if lane == "market-publication":
            reader, blocked = read_market_publication_pin, ExitPublicationUnavailable
        else:
            reader, blocked = read_r10_execution_quote, R10ExecutionPublicationUnavailable
        results = []
        for symbol in _SHADOW_SYMBOLS:
            result = compare_market_input(
                connection, symbol=symbol, observed_at=observed_at,
                provider=provider, reader=reader, blocked=blocked,
            )
            if not result["same_result"]:
                raise DirectedMarketInputBlocked(
                    "MARKET_SHADOW_DIVERGENCE:" + lane,
                    component=component, lane=lane, symbol=symbol,
                )
            if result["data_available"]:
                if result["publication_id"] != pins[symbol][1]:
                    raise DirectedMarketInputBlocked(
                        "MARKET_SHADOW_PUBLICATION_SPLIT",
                        component=component, lane=lane, symbol=symbol,
                    )
            elif lane != "market-quote" or result["legacy_reason"] not in _QUOTE_FRESHNESS_REFUSALS:
                reason = result["legacy_reason"]
                safe = reason if isinstance(reason, str) and re.fullmatch(
                    r"R(?:08|10)_[A-Z0-9_:]{1,140}", reason,
                ) else "UNCLASSIFIED"
                refusal = (
                    MarketQuoteRefAgePending
                    if lane == "market-quote"
                    and safe == "R10_EXECUTION_TICKER_REF_OR_AGE_INVALID"
                    and _quote_ref_age_only(publication_pins[symbol], symbol, observed_at)
                    else DirectedMarketInputBlocked
                )
                raise refusal(
                    f"MARKET_SHADOW_INPUT_UNVERIFIED:{lane}:{symbol}:{safe}",
                    component=component, lane=lane, symbol=symbol,
                )
            results.append(result)
        if not any(row["data_available"] for row in results):
            blocked_type = (
                MarketQuoteSamplePending
                if lane == "market-quote" and all(
                    row["same_result"] and row["legacy_reason"] in _QUOTE_FRESHNESS_REFUSALS
                    for row in results
                ) else DirectedMarketInputBlocked
            )
            raise blocked_type("MARKET_SHADOW_NO_POSITIVE_SAMPLE:" + lane,
                               component=component, lane=lane)
        evidence.append({
            "consumer": component, "lane": lane, "contract_id": contract.contract_id,
            "generation_id": generation, "receipt_sha256": selected[(component, lane)],
            "consumer_release": asdict(consumers[component]),
            "provider_release": asdict(provider),
            "source_session_id": next(iter(pins.values()))[0],
            "publication_id": next(iter(pins.values()))[1],
            "results": results, "all_available": all(row["data_available"] for row in results),
            "evidence_kind": "R08_R10_EXACT_INPUT_SHADOW",
            "trading_effect": "NONE", "activation_authority": False,
        })
    return tuple(evidence)
