"""MarketSource-owned PostgreSQL demand planning, with conservative withdrawal."""
from __future__ import annotations

from collections.abc import Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol, cast

from .source_required_feed_manifest import (
    Product,
    PublicFeedUnion,
    RequiredPublicFeed,
    SourceManifestInvalid,
    union_public_feed_requirements,
)


class Cursor(Protocol):
    def fetchall(self) -> list[tuple[object, ...]]: ...


class DemandConnection(Protocol):
    @property
    def autocommit(self) -> bool: ...
    def execute(self, query: str, params: tuple[object, ...] = ()) -> Cursor: ...
    def transaction(self) -> AbstractContextManager[object]: ...


@dataclass(frozen=True, slots=True, order=True)
class PhysicalKey:
    source_id: str
    instrument_id: str
    data_type_id: str
    grain: str


@dataclass(frozen=True, slots=True)
class Demand:
    owner_kind: str
    owner_id: str
    revision: str
    key: PhysicalKey
    symbol: str
    product: str
    history_units: int
    freshness_seconds: int
    causal_anchor: str
    provenance: str

    @property
    def consumer_id(self) -> str:
        raw = repr((self.owner_kind, self.owner_id, self.revision)).encode()
        return "DB:" + sha256(raw).hexdigest().upper()


@dataclass(frozen=True, slots=True)
class Inventory:
    demands: tuple[Demand, ...]
    blockers: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class PhysicalDemand:
    key: PhysicalKey
    history_units: int
    freshness_seconds: int
    consumers: tuple[Demand, ...]


@dataclass(frozen=True, slots=True)
class CapturePlan:
    physical: tuple[PhysicalDemand, ...]
    upstream: PublicFeedUnion
    blockers: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class CaptureDelta:
    add: frozenset[PhysicalKey]
    retain: frozenset[PhysicalKey]
    remove: frozenset[PhysicalKey]


def load_inventory(connection: DemandConnection) -> Inventory:
    """One read-only consistent snapshot: no missing-manifest/removal race."""
    if not connection.autocommit:
        raise SourceManifestInvalid("DEMAND_SNAPSHOT_REQUIRES_AUTOCOMMIT")
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        connection.execute("SET LOCAL statement_timeout='500ms'")
        connection.execute("SET LOCAL lock_timeout='100ms'")
        rows = connection.execute("""
            SELECT owner_kind,owner_id,revision,source_id,instrument_id,data_type_id,grain,
                   symbol,product,history_units,freshness_seconds,causal_anchor,provenance
            FROM market_source.current_demands
            ORDER BY owner_kind,owner_id,revision,source_id,instrument_id,data_type_id,grain
        """).fetchall()
        gaps = connection.execute("""
            SELECT owner_kind,owner_id FROM market_source.demand_inventory_blockers
            ORDER BY owner_kind,owner_id
        """).fetchall()
    return Inventory(tuple(Demand(
        str(r[0]), str(r[1]), str(r[2]),
        PhysicalKey(str(r[3]), str(r[4]), str(r[5]), str(r[6])),
        str(r[7]), str(r[8]), int(str(r[9])), int(str(r[10])), str(r[11]), str(r[12]),
    ) for r in rows), tuple((str(r[0]), str(r[1])) for r in gaps))


def _feed(demand: Demand) -> RequiredPublicFeed:
    if demand.product not in ("SPOT", "LINEAR"):
        raise SourceManifestInvalid("DEMAND_PRODUCT_UNSUPPORTED")
    if demand.history_units < 0 or demand.freshness_seconds <= 0:
        raise SourceManifestInvalid("DEMAND_HORIZON_INVALID")
    product = cast(Product, demand.product)
    key = demand.key
    if key.data_type_id == "closed_candle.v1" and key.grain in ("1m", "5m", "15m", "60m"):
        return RequiredPublicFeed(
            demand.consumer_id, key.source_id, key.instrument_id, product, demand.symbol,
            "CLOSED_KLINE", demand.freshness_seconds,
            timeframe=key.grain.removesuffix("m"), lookback_bars=demand.history_units,
        )
    if key.data_type_id == "public_trade.v1" and key.grain == "event":
        return RequiredPublicFeed(
            demand.consumer_id, key.source_id, key.instrument_id, product, demand.symbol,
            "PUBLIC_TRADE", demand.freshness_seconds,
        )
    if key.data_type_id == "ticker.v1" and key.grain == "event":
        return RequiredPublicFeed(
            demand.consumer_id, key.source_id, key.instrument_id, product, demand.symbol,
            "TICKER", demand.freshness_seconds,
        )
    raise SourceManifestInvalid("DEMAND_TYPE_OR_GRAIN_UNSUPPORTED")


def compile_capture_plan(inventory: Inventory) -> CapturePlan:
    """Use existing wire union; history and freshness stay per consumer."""
    groups: dict[PhysicalKey, list[Demand]] = {}
    feeds: list[RequiredPublicFeed] = []
    blocked = set(inventory.blockers)
    for demand in inventory.demands:
        try:
            feed = _feed(demand)
        except SourceManifestInvalid:
            blocked.add((demand.owner_kind, demand.owner_id))
            continue
        feeds.append(feed)
        groups.setdefault(demand.key, []).append(demand)
    physical = tuple(PhysicalDemand(
        key, max(d.history_units for d in members), min(d.freshness_seconds for d in members),
        tuple(members),
    ) for key, members in sorted(groups.items()))
    upstream = union_public_feed_requirements(tuple(feeds)) if feeds else PublicFeedUnion((), (), 0)
    return CapturePlan(physical, upstream, tuple(sorted(blocked)))


def reconcile_capture(
    previous: Iterable[PhysicalKey], plan: CapturePlan, *, inventory_authoritative: bool,
) -> CaptureDelta:
    """Do not retire a feed while any active or outstanding obligation is unknown."""
    installed = frozenset(previous)
    wanted = frozenset(d.key for d in plan.physical)
    removable = installed - wanted if inventory_authoritative and not plan.blockers else frozenset()
    return CaptureDelta(wanted - installed, installed - removable, removable)
