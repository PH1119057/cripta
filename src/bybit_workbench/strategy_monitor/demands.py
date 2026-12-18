"""Compile immutable strategy policy into explicit market-data demands.

Pure contract layer: no runtime I/O, exchange calls, financial decisions,
or assumptions about specific strategies, instruments or venues.
The supplied catalogue and algorithm IDs describe supported capabilities;
persistence and actual data readiness are separate responsibilities.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from bybit_workbench.universal_entry.contracts import (
    FrozenPolicy,
    StrategyActivation,
    StrategyCard,
)


class ContractError(ValueError):
    """An affected activation cannot produce valid data requirements."""


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ContractError(f"missing or invalid {field}")
    return value


def _object(value: object, field: str) -> dict[str, object]:
    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        raise ContractError(f"invalid {field} object")
    return dict(value)


def _integer(value: object, field: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ContractError(f"invalid {field}")
    return value


@dataclass(frozen=True, slots=True)
class DataType:
    """Versioned catalogue entry; grains are explicit supported units."""

    data_type_id: str
    grains: frozenset[str]

    def __post_init__(self) -> None:
        _text(self.data_type_id, "data_type_id")
        if not self.grains:
            raise ContractError("empty supported grains")
        for grain in self.grains:
            _text(grain, "grain")


@dataclass(frozen=True, slots=True)
class DataDemand:
    data_type_id: str
    source_id: str
    instrument_id: str
    symbol: str
    grain: str
    history_units: int
    freshness_seconds: int
    causal_anchor: str
    provenance: str


@dataclass(frozen=True, slots=True)
class DemandSet:
    activation_id: str
    strategy_id: str
    strategy_version: str
    card_fingerprint: str
    algorithm_id: str | None
    parameters: FrozenPolicy | None
    demands: tuple[DataDemand, ...]


def compile_demands(
    card: StrategyCard,
    activation: StrategyActivation,
    catalogue: Mapping[str, DataType],
    supported_algorithms: frozenset[str],
) -> DemandSet:
    """Compile one activation; a disabled activation publishes no demands.

    Every requirement specifies its own instrument mapping, avoiding implicit
    venue/product assumptions. Reject incomplete and duplicate definitions
    rather than silently guessing or merging conflicting contracts.
    """
    identity = (
        card.strategy_id, card.strategy_version, card.strategy_config_fingerprint,
    )
    if identity != (
        activation.strategy_id, activation.strategy_version,
        activation.strategy_config_fingerprint,
    ):
        raise ContractError("activation/card identity mismatch")
    _text(activation.activation_id, "activation_id")
    if not activation.enabled:
        return DemandSet(activation.activation_id, *identity, None, None, ())

    monitor = _object(card.entry_policy.to_dict().get("monitor"), "monitor")
    if _integer(monitor.get("contract_version"), "contract_version", 1) != 1:
        raise ContractError("unsupported monitor contract version")
    algorithm_id = _text(monitor.get("algorithm_id"), "algorithm_id")
    if algorithm_id not in supported_algorithms:
        raise ContractError("unsupported algorithm")
    parameters = FrozenPolicy.from_mapping(_object(monitor.get("parameters"), "parameters"))
    requirements = monitor.get("requirements")
    if not isinstance(requirements, list) or not requirements:
        raise ContractError("missing data requirements")
    symbols = set(card.symbols)
    if not symbols or len(symbols) != len(card.symbols):
        raise ContractError("invalid card universe")
    for symbol in symbols:
        _text(symbol, "symbol")

    demands: list[DataDemand] = []
    seen: set[tuple[str, str, str, str]] = set()
    for raw in requirements:
        item = _object(raw, "requirement")
        data_type_id = _text(item.get("data_type_id"), "data_type_id")
        descriptor = catalogue.get(data_type_id)
        grain = _text(item.get("grain"), "grain")
        if (
            descriptor is None or descriptor.data_type_id != data_type_id
            or grain not in descriptor.grains
        ):
            raise ContractError("unsupported data type or grain")
        source_id = _text(item.get("source_id"), "source_id")
        instruments = _object(item.get("instruments"), "instruments")
        if set(instruments) != symbols:
            raise ContractError("instrument mapping does not match card universe")
        history_units = _integer(item.get("history_units"), "history_units", 0)
        freshness_seconds = _integer(item.get("freshness_seconds"), "freshness_seconds", 1)
        anchor = _text(item.get("causal_anchor"), "causal_anchor")
        provenance = _text(item.get("provenance"), "provenance")
        for symbol in sorted(symbols):
            instrument_id = _text(instruments[symbol], "instrument_id")
            key = (data_type_id, source_id, instrument_id, grain)
            if key in seen:
                raise ContractError("duplicate physical data requirement")
            seen.add(key)
            demands.append(DataDemand(
                data_type_id, source_id, instrument_id, symbol, grain,
                history_units, freshness_seconds, anchor, provenance,
            ))
    return DemandSet(
        activation.activation_id, *identity, algorithm_id, parameters, tuple(demands),
    )
