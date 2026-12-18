"""Selection of a DB-driven MarketSource capture epoch, without network I/O."""
from __future__ import annotations

from dataclasses import dataclass

from .demand_union import CapturePlan, Demand, Inventory, compile_capture_plan
from .source_required_feed_manifest import SourceManifestInvalid


@dataclass(frozen=True, slots=True)
class EpochSelection:
    plan: CapturePlan | None
    blockers: tuple[tuple[str, str], ...]


def _implemented(demand: Demand) -> bool:
    # The current owner publishes original LINEAR trades and confirmed
    # candles. Do not equate compact ticker/SPOT frames with original tape.
    if demand.product != "LINEAR":
        return False
    if demand.key.data_type_id == "closed_candle.v1":
        return (
            demand.causal_anchor == "closed_event"
            and demand.provenance in ("original", "confirmed_effective")
            and 0 <= demand.history_units <= 10000
        )
    return demand.key.data_type_id == "public_trade.v1" and demand.provenance == "original"


def choose_epoch(inventory: Inventory, previous: CapturePlan | None) -> EpochSelection:
    """No withdrawal on incomplete inventory; add proven new demands safely.

    A cold start with an incomplete inventory cannot prove what the previous
    deployment needed. DB-driven activation must first pass the owner gate.
    """
    blockers = set(inventory.blockers)
    supported: list[Demand] = []
    for demand in inventory.demands:
        if _implemented(demand):
            supported.append(demand)
        else:
            blockers.add((demand.owner_kind, demand.owner_id))
    current = compile_capture_plan(Inventory(tuple(supported), tuple(sorted(blockers))))
    blockers.update(current.blockers)
    if blockers and previous is None:
        return EpochSelection(None, tuple(sorted(blockers)))

    # Retain every already-established requirement while any owner is unknown.
    # Existing immutable revisions cannot be silently shrunk during ambiguity.
    valid = {
        (d.owner_kind, d.owner_id, d.revision, d.key): d
        for p in current.physical for d in p.consumers
    }
    if blockers and previous is not None:
        for p in previous.physical:
            for d in p.consumers:
                identity = (d.owner_kind, d.owner_id, d.revision, d.key)
                if identity in valid and valid[identity] != d:
                    raise SourceManifestInvalid("DEMAND_IMMUTABLE_REQUIREMENT_CHANGED")
                valid.setdefault(identity, d)
    plan = compile_capture_plan(Inventory(tuple(valid[k] for k in sorted(valid)), ()))
    if plan.blockers:
        raise SourceManifestInvalid("DEMAND_EPOCH_PLAN_INVALID")
    if len({d.symbol for p in plan.physical for d in p.consumers}) > 40:
        raise SourceManifestInvalid("DEMAND_EPOCH_SYMBOL_BUDGET")
    return EpochSelection(plan, tuple(sorted(blockers)))


def epoch_symbols(plan: CapturePlan) -> tuple[str, ...]:
    return tuple(sorted({d.symbol for p in plan.physical for d in p.consumers}))
