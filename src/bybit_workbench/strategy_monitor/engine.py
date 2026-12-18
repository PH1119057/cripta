"""Causal, exchange-free Strategy Monitor computation, one scope at a time."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol

from bybit_workbench.universal_entry.contracts import EntryPlan, FrozenPolicy, TradeDirection
from bybit_workbench.universal_entry.fingerprint import fingerprint

from .demands import ContractError, DataDemand, DemandSet


@dataclass(frozen=True, slots=True)
class ScopeKey:
    activation_id: str
    activation_event_id: int
    strategy_id: str
    strategy_version: str
    card_fingerprint: str
    entry_plan_fingerprint: str
    source_id: str
    instrument_id: str
    symbol: str


@dataclass(frozen=True, slots=True)
class Scope:
    key: ScopeKey
    algorithm_id: str
    parameters: FrozenPolicy
    demands: tuple[DataDemand, ...]
    directions: frozenset[TradeDirection]
    validity_seconds: int
    anchor_data_type_id: str
    anchor_grain: str

    @classmethod
    def from_plan(
        cls, value: DemandSet, event_id: int, plan: EntryPlan, *,
        source_id: str, instrument_id: str, symbol: str, validity_seconds: int,
        anchor_data_type_id: str, anchor_grain: str,
    ) -> Scope:
        if (
            type(event_id) is not int or event_id <= 0
            or not value.algorithm_id or value.parameters is None
            or type(validity_seconds) is not int or validity_seconds <= 0
            or not plan.entry_plan_fingerprint or not plan.directions
            or (plan.strategy_activation_id, plan.strategy_id, plan.strategy_version,
                plan.strategy_config_fingerprint) != (
                    value.activation_id, value.strategy_id, value.strategy_version,
                    value.card_fingerprint,
                )
            or symbol not in plan.symbols
        ):
            raise ContractError("invalid strategy monitor scope/plan identity")
        demands = tuple(d for d in value.demands if d.symbol == symbol)
        if not any(
            d.source_id == source_id and d.instrument_id == instrument_id
            and d.data_type_id == anchor_data_type_id and d.grain == anchor_grain
            for d in demands
        ):
            raise ContractError("anchor instrument not demanded")
        return cls(
            ScopeKey(value.activation_id, event_id, value.strategy_id, value.strategy_version,
                     value.card_fingerprint, plan.entry_plan_fingerprint,
                     source_id, instrument_id, symbol),
            value.algorithm_id, value.parameters, demands, frozenset(plan.directions),
            validity_seconds, anchor_data_type_id, anchor_grain,
        )


@dataclass(frozen=True, slots=True)
class InputFact:
    demand: DataDemand
    observed_at: datetime
    history_units: int
    continuous: bool
    payload: FrozenPolicy


@dataclass(frozen=True, slots=True)
class MarketFrame:
    source_id: str
    instrument_id: str
    publication_id: int
    previous_publication_id: int | None
    source_event_id: str
    event_at: datetime
    seed_proven: bool
    facts: tuple[InputFact, ...]
    event_index: int = 0
    previous_event_index: int | None = None


@dataclass(frozen=True, slots=True)
class CandidateDraft:
    direction: TradeDirection
    reference_price: Decimal
    details: FrozenPolicy


@dataclass(frozen=True, slots=True)
class AlgorithmResult:
    state: FrozenPolicy
    candidates: tuple[CandidateDraft, ...]


class Algorithm(Protocol):
    def __call__(
        self, parameters: FrozenPolicy, previous: FrozenPolicy | None, frame: MarketFrame,
    ) -> AlgorithmResult: ...


@dataclass(frozen=True, slots=True)
class EntryCandidateFact:
    candidate_id: str
    direction: TradeDirection
    reference_price: Decimal
    event_at: datetime
    valid_until: datetime
    details: FrozenPolicy


@dataclass(frozen=True, slots=True)
class Checkpoint:
    key: ScopeKey
    publication_id: int
    previous_publication_id: int | None
    source_event_id: str
    event_at: datetime
    input_digest: str
    algorithm_state: FrozenPolicy
    candidates: tuple[EntryCandidateFact, ...]
    event_index: int = 0
    previous_event_index: int | None = None


@dataclass(frozen=True, slots=True)
class ScopeStatus:
    input_ok: bool | None
    output_ok: bool | None
    reason: str
    publication_id: int | None = None
    event_index: int = 0


class InputUnavailable(ValueError):
    """No causal computation may be published for this scope."""


class OutputRejected(ValueError):
    """Algorithm or output violated the exact contract."""


class Store(Protocol):
    def read_checkpoint(self, key: ScopeKey) -> Checkpoint | None: ...
    def commit(self, checkpoint: Checkpoint) -> bool: ...
    def record_status(self, key: ScopeKey, status: ScopeStatus, now: datetime) -> None: ...


def _aware(value: datetime) -> bool:
    return value.tzinfo is not None and value.utcoffset() is not None


def validate_frame(
    scope: Scope, previous: Checkpoint | None, frame: MarketFrame, now: datetime,
) -> None:
    if (
        not _aware(now) or not _aware(frame.event_at) or frame.event_at > now
        or (frame.source_id, frame.instrument_id) != (
            scope.key.source_id, scope.key.instrument_id,
        )
        or type(frame.publication_id) is not int or frame.publication_id <= 0
        or type(frame.event_index) is not int or frame.event_index < 0
        or not frame.source_event_id.strip()
    ):
        raise InputUnavailable("MARKET_IDENTITY_OR_TIME_INVALID")
    if previous is None:
        if (
            frame.previous_publication_id is not None or frame.previous_event_index is not None
            or frame.event_index != 0 or not frame.seed_proven
        ):
            raise InputUnavailable("SEED_NOT_PROVEN")
    elif (
        previous.key != scope.key
        or frame.previous_publication_id != previous.publication_id
        or (frame.previous_event_index if frame.previous_event_index is not None else 0)
           != previous.event_index
        or (frame.publication_id, frame.event_index)
           <= (previous.publication_id, previous.event_index)
        or (frame.publication_id == previous.publication_id
            and frame.event_index != previous.event_index + 1)
        or (frame.publication_id > previous.publication_id and frame.event_index != 0)
        or frame.event_at < previous.event_at
        or frame.source_event_id == previous.source_event_id
    ):
        raise InputUnavailable("CURSOR_GAP_OR_REPLAY")
    expected = set(scope.demands)
    if not expected or {fact.demand for fact in frame.facts} != expected:
        raise InputUnavailable("REQUIRED_FACT_MISSING")
    if len(frame.facts) != len(expected):
        raise InputUnavailable("DUPLICATE_INPUT_FACT")
    for fact in frame.facts:
        if (
            not _aware(fact.observed_at) or fact.observed_at > frame.event_at
            or fact.continuous is not True
            or type(fact.history_units) is not int
            or fact.history_units < fact.demand.history_units
            or frame.event_at - fact.observed_at > timedelta(
                seconds=fact.demand.freshness_seconds,
            )
        ):
            raise InputUnavailable("INPUT_GAP_STALE_OR_INSUFFICIENT")


def calculate(
    scope: Scope, previous: Checkpoint | None, frame: MarketFrame,
    algorithm: Algorithm, now: datetime,
) -> Checkpoint:
    validate_frame(scope, previous, frame, now)
    result = algorithm(scope.parameters, previous.algorithm_state if previous else None, frame)
    candidates: list[EntryCandidateFact] = []
    seen: set[TradeDirection] = set()
    for draft in result.candidates:
        if (
            draft.direction not in scope.directions or draft.direction in seen
            or not draft.reference_price.is_finite() or draft.reference_price <= 0
        ):
            raise OutputRejected("INVALID_CANDIDATE")
        seen.add(draft.direction)
        candidate_id = fingerprint({
            "scope": scope.key, "event": frame.source_event_id, "direction": draft.direction,
        })
        candidates.append(EntryCandidateFact(
            candidate_id, draft.direction, draft.reference_price, frame.event_at,
            frame.event_at + timedelta(seconds=scope.validity_seconds), draft.details,
        ))
    return Checkpoint(
        scope.key, frame.publication_id, frame.previous_publication_id,
        frame.source_event_id, frame.event_at, fingerprint(frame), result.state,
        tuple(sorted(candidates, key=lambda c: c.direction.value)),
        frame.event_index,
        (frame.previous_event_index if frame.previous_event_index is not None else 0)
        if frame.previous_publication_id is not None else None,
    )


def run_scope(
    scope: Scope, store: Store, read_frame: Callable[[Scope, Checkpoint | None], MarketFrame],
    algorithms: Mapping[str, Algorithm], now: datetime,
) -> ScopeStatus:
    """One bounded cycle. Unknown commits are re-read on the next cycle."""
    input_ok: bool | None = None
    try:
        previous = store.read_checkpoint(scope.key)
        frame = read_frame(scope, previous)
        if previous is not None and (frame.publication_id, frame.event_index) == (
            previous.publication_id, previous.event_index,
        ):
            if fingerprint(frame) != previous.input_digest:
                raise InputUnavailable("REPLAY_CONTENT_MISMATCH")
            status = ScopeStatus(
                True, True, "EXACT_REPLAY", previous.publication_id, previous.event_index,
            )
        else:
            validate_frame(scope, previous, frame, now)
            input_ok = True
            algorithm = algorithms.get(scope.algorithm_id)
            if algorithm is None:
                raise OutputRejected("UNSUPPORTED_ALGORITHM")
            checkpoint = calculate(scope, previous, frame, algorithm, now)
            try:
                committed = store.commit(checkpoint)
            except Exception:
                # The database may have committed before transport failed.
                status = ScopeStatus(True, None, "COMMIT_OUTCOME_UNKNOWN")
            else:
                if not committed:
                    raise OutputRejected("STALE_SCOPE_OR_CONCURRENT_CURSOR")
                status = ScopeStatus(
                    True, True, "COMPUTED", checkpoint.publication_id, checkpoint.event_index,
                )
    except InputUnavailable as exc:
        status = ScopeStatus(False, None, str(exc))
    except OutputRejected as exc:
        status = ScopeStatus(input_ok, False, str(exc))
    except Exception:
        # A backend/algorithm failure is not proof of bad market data.
        status = ScopeStatus(input_ok, None if input_ok is None else False, "SCOPE_FAILURE")
    try:
        store.record_status(scope.key, status, now)
    except Exception:
        # No false durable health claim when status publication itself failed.
        return ScopeStatus(status.input_ok, None, "STATUS_WRITE_FAILED")
    return status


def run_cycle(
    scopes: tuple[Scope, ...], store: Store,
    read_frame: Callable[[Scope, Checkpoint | None], MarketFrame],
    algorithms: Mapping[str, Algorithm], now: datetime,
) -> dict[ScopeKey, ScopeStatus]:
    return {scope.key: run_scope(scope, store, read_frame, algorithms, now) for scope in scopes}
