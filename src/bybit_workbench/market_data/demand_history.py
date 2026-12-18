"""Bounded public history fulfillment by the existing MarketSource owner only."""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from bybit_workbench.domain.models import Candle
from bybit_workbench.market_identity import BYBIT_PUBLIC_MARKET_SOURCE_ID, bybit_instrument_id

from .demand_union import PhysicalDemand
from .public_closed_kline_gap_repair import (
    ClosedGapPage,
    ClosedGapRepairUnavailable,
    fetch_verified_bybit_closed_page,
)
from .shared_closed_candles import MarketCandleKey, SharedClosedCandleStore, verify_closed_window

# Same existing producer lock and provider-settlement guard; no second writer.
_LOCK_KEY = "cripta:market-source:native-public-trade:one-producer:v1"
_SETTLE_SECONDS = 10
_PAGE_SIZE = 200


def demand_candle_key(need: PhysicalDemand) -> MarketCandleKey:
    key = need.key
    if (
        key.source_id != BYBIT_PUBLIC_MARKET_SOURCE_ID
        or key.data_type_id != "closed_candle.v1"
        or key.grain not in ("1m", "5m", "15m", "60m")
        or not need.consumers
        or not 0 <= need.history_units <= 10000
    ):
        raise ClosedGapRepairUnavailable("DEMAND_CLOSED_HISTORY_UNSUPPORTED")
    first = need.consumers[0]
    if (
        first.product not in ("LINEAR", "SPOT")
        or key.instrument_id != bybit_instrument_id(first.product.lower(), first.symbol)
        or any(d.key != key or d.product != first.product or d.symbol != first.symbol
               for d in need.consumers)
    ):
        raise ClosedGapRepairUnavailable("DEMAND_CLOSED_HISTORY_IDENTITY_MISMATCH")
    return MarketCandleKey(key.source_id, "venue-bybit", key.instrument_id,
                           first.symbol, first.product, key.grain.removesuffix("m"))


def settled_close(now: datetime, timeframe: str) -> datetime:
    if now.utcoffset() != timedelta(0):
        raise ClosedGapRepairUnavailable("DEMAND_CLOCK_NOT_UTC")
    step = int(timeframe) * 60
    seconds = int((now - timedelta(seconds=_SETTLE_SECONDS)).timestamp())
    return datetime.fromtimestamp(seconds - seconds % step, UTC)


def missing_pages(
    connection: Any, need: PhysicalDemand, through: datetime,
) -> tuple[ClosedGapPage, ...]:
    """Read the existing canonical table; group only missing exact slots."""
    key = demand_candle_key(need)
    step = timedelta(minutes=int(key.timeframe))
    if (
        through.utcoffset() != timedelta(0) or through.microsecond
        or int(through.timestamp()) % int(step.total_seconds())
    ):
        raise ClosedGapRepairUnavailable("DEMAND_CLOSED_BOUNDARY_INVALID")
    count = max(1, need.history_units)  # even zero lookback requires the current fact
    first = through - step * (count - 1)
    rows = connection.execute("""
        SELECT closed_at FROM analytics.closed_candles_effective
        WHERE market_source_id=%s AND instrument_id=%s AND timeframe=%s
          AND closed_at BETWEEN %s AND %s ORDER BY closed_at
    """, (key.market_source_id, key.instrument_id, key.timeframe, first, through)).fetchall()
    present: set[datetime] = set()
    for (at,) in rows:
        if (
            not isinstance(at, datetime) or at.utcoffset() != timedelta(0)
            or not first <= at <= through or (at-first) % step or at in present
        ):
            raise ClosedGapRepairUnavailable("DEMAND_CLOSED_HISTORY_INVALID")
        present.add(at)
    missing = [first + index * step for index in range(count)
               if first + index * step not in present]
    pages: list[ClosedGapPage] = []
    for at in missing:
        if pages and pages[-1].count < _PAGE_SIZE and at == pages[-1].last_closed_at + step:
            previous = pages[-1]
            pages[-1] = ClosedGapPage(previous.first_closed_at, at, previous.count + 1)
        else:
            pages.append(ClosedGapPage(at, at, 1))
    return tuple(pages)


def _require_owner(connection: Any, key: MarketCandleKey, session: str, commit: str) -> None:
    if not re.fullmatch("[a-f0-9]{32}", session) or not re.fullmatch("[a-f0-9]{40}", commit):
        raise ClosedGapRepairUnavailable("DEMAND_PRODUCER_IDENTITY_INVALID")
    row = connection.execute("""
        SELECT EXISTS (
            SELECT 1 FROM pg_locks l
            WHERE l.pid=pg_backend_pid() AND l.locktype='advisory' AND l.granted
              AND l.mode='ExclusiveLock' AND l.objsubid=1
              AND l.classid::bigint=((hashtextextended(%s,0)>>32) & 4294967295)
              AND l.objid::bigint=(hashtextextended(%s,0) & 4294967295)
        ), EXISTS (
            SELECT 1 FROM analytics.native_public_trade_source_sessions
            WHERE source_session_id=%s AND market_source_id=%s
              AND producer_release_commit=%s AND state='ACTIVE'
        )
    """, (_LOCK_KEY, _LOCK_KEY, session, key.market_source_id, commit)).fetchone()
    if row != (True, True):
        raise ClosedGapRepairUnavailable("DEMAND_REPAIR_OWNER_OR_EPOCH_UNVERIFIED")


def repair_demand_history(
    connection: Any, need: PhysicalDemand, *, source_session_id: str,
    producer_release_commit: str, max_pages: int,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    fetch_page: Callable[..., tuple[Candle, ...]] = fetch_verified_bybit_closed_page,
) -> bool:
    """One bounded cycle; True only after continuous exact cache readback.

    Caller is the existing lock-holding producer. No lock acquisition,
    no launch of another producer; no native-trade gap fabrication.
    """
    if type(max_pages) is not int or not 1 <= max_pages <= 20:
        raise ClosedGapRepairUnavailable("DEMAND_REPAIR_PAGE_BUDGET_INVALID")
    key = demand_candle_key(need)
    _require_owner(connection, key, source_session_id, producer_release_commit)
    through = settled_close(clock(), key.timeframe)
    pages = missing_pages(connection, need, through)[:max_pages]
    batches = tuple(fetch_page(key, page, received_at=clock()) for page in pages)
    return commit_demand_pages(
        connection, need, source_session_id=source_session_id,
        producer_release_commit=producer_release_commit, through=through,
        pages=pages, batches=batches, observed_at=clock(),
    )


def commit_demand_pages(
    connection: Any, need: PhysicalDemand, *, source_session_id: str,
    producer_release_commit: str, through: datetime,
    pages: tuple[ClosedGapPage, ...], batches: tuple[tuple[Candle, ...], ...],
    observed_at: datetime,
) -> bool:
    """Commit bounded network-worker receipts on the single producer thread."""
    key = demand_candle_key(need)
    if (
        observed_at.utcoffset() != timedelta(0) or through > observed_at
        or len(pages) != len(batches) or len(pages) > 20
    ):
        raise ClosedGapRepairUnavailable("DEMAND_REPAIR_PAGE_BUDGET_INVALID")
    for page, batch in zip(pages, batches, strict=True):
        if not 1 <= page.count <= _PAGE_SIZE:
            raise ClosedGapRepairUnavailable("DEMAND_REPAIR_PAGE_SIZE_INVALID")
        verified = verify_closed_window(key, batch, minimum=page.count,
                                        through=page.last_closed_at)
        if len(verified) != page.count or verified[0].closed_at != page.first_closed_at:
            raise ClosedGapRepairUnavailable("DEMAND_REPAIR_PAGE_MISMATCH")
    store = SharedClosedCandleStore(connection, key)
    with connection.transaction():
        _require_owner(connection, key, source_session_id, producer_release_commit)
        # Only pages from the current explicit warmup window are authorized.
        missing = missing_pages(connection, need, through)
        expected = set(missing)
        # A WS close may have filled part of a requested page meanwhile. In
        # that case replan instead of accepting a stale page manifest.
        if any(page not in expected for page in pages):
            raise ClosedGapRepairUnavailable("DEMAND_REPAIR_WINDOW_CHANGED")
        for batch in batches:
            store.ingest(batch, producer_release_commit=producer_release_commit,
                         transport="BYBIT_REST_KLINE", observed_at=observed_at)
        if missing_pages(connection, need, through):
            return False
        store.history(through=through, required=max(1, need.history_units))
    return True
