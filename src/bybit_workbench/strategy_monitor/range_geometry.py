"""Generic causal range geometry and first adjacent native-price crossing.

All numerical strategy choices come from an explicit immutable policy.
No Strategy identity, account, exchange, financial, or persistence dependency.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from statistics import median

from bybit_workbench.universal_entry.contracts import FrozenPolicy, TradeDirection

from .demands import ContractError

_ZERO = Decimal(0)
_PERCENT = Decimal(100)


@dataclass(frozen=True, slots=True)
class RangePolicy:
    primary_minutes: int
    secondary_minutes: int
    local_bars: int
    primary_context_bars: int
    secondary_context_bars: int
    atr_period: int
    zone_half_width_atr: Decimal
    previous_days: int
    width_tolerance_pp: Decimal
    depth_min_pct: Decimal
    depth_max_pct: Decimal
    precision: int

    def __post_init__(self) -> None:
        if (
            not 1 <= self.primary_minutes <= self.secondary_minutes <= 1440
            or 1440 % self.primary_minutes or 1440 % self.secondary_minutes
            or self.secondary_minutes % self.primary_minutes
            or not 1 <= self.local_bars <= self.primary_context_bars <= 10000
            or not 1 <= self.secondary_context_bars <= 10000
            or not 1 <= self.atr_period <= 10000
            or not 1 <= self.previous_days <= 31
            or not 28 <= self.precision <= 100
            or not all(x.is_finite() and x >= _ZERO for x in (
                self.zone_half_width_atr, self.width_tolerance_pp,
                self.depth_min_pct, self.depth_max_pct,
            ))
            or not self.depth_min_pct <= self.depth_max_pct <= _PERCENT
        ):
            raise ContractError("invalid range geometry parameters")

    @classmethod
    def from_policy(cls, policy: FrozenPolicy) -> RangePolicy:
        raw = policy.to_dict()
        int_keys = (
            "primary_minutes", "secondary_minutes", "local_bars", "primary_context_bars",
            "secondary_context_bars", "atr_period", "previous_days", "precision",
        )
        decimal_keys = (
            "zone_half_width_atr", "width_tolerance_pp", "depth_min_pct", "depth_max_pct",
        )
        if set(raw) != set(int_keys + decimal_keys):
            raise ContractError("range geometry parameters must be explicit")

        def integer(key: str) -> int:
            value = raw[key]
            if type(value) is not int:
                raise ContractError("range geometry integer parameter invalid")
            return value

        def decimal(key: str) -> Decimal:
            value = raw[key]
            if not isinstance(value, (str, int)) or isinstance(value, bool):
                raise ContractError("range geometry decimal parameter invalid")
            try:
                return Decimal(str(value))
            except InvalidOperation as exc:
                raise ContractError("range geometry decimal parameter invalid") from exc

        return cls(
            integer("primary_minutes"), integer("secondary_minutes"), integer("local_bars"),
            integer("primary_context_bars"), integer("secondary_context_bars"),
            integer("atr_period"), decimal("zone_half_width_atr"), integer("previous_days"),
            decimal("width_tolerance_pp"), decimal("depth_min_pct"),
            decimal("depth_max_pct"), integer("precision"),
        )


@dataclass(frozen=True, slots=True)
class RangeBar:
    opened_at: datetime
    closed_at: datetime
    high: Decimal
    low: Decimal
    close: Decimal


def _valid_bars(bars: tuple[RangeBar, ...], step: timedelta, effective: datetime) -> bool:
    previous: datetime | None = None
    for bar in bars:
        if (
            bar.opened_at.utcoffset() != timedelta(0) or bar.closed_at.utcoffset() != timedelta(0)
            or bar.opened_at + step != bar.closed_at or bar.closed_at > effective
            or (previous is not None and bar.closed_at - previous != step)
            or not all(x.is_finite() and x > _ZERO for x in (bar.high, bar.low, bar.close))
            or not bar.low <= bar.close <= bar.high
        ):
            return False
        previous = bar.closed_at
    return bool(bars)


def _wilder(bars: tuple[RangeBar, ...], period: int) -> tuple[Decimal | None, ...]:
    # Wilder's exact arithmetic and initial mean; no EMA shortcut.
    ranges: list[Decimal] = []
    previous: Decimal | None = None
    for bar in bars:
        ranges.append(bar.high - bar.low if previous is None else max(
            bar.high - bar.low, abs(bar.high - previous), abs(bar.low - previous),
        ))
        previous = bar.close
    values: list[Decimal | None] = [None] * len(ranges)
    if len(ranges) < period:
        return tuple(values)
    current = sum(ranges[:period], _ZERO) / Decimal(period)
    values[period - 1] = current
    for idx in range(period, len(ranges)):
        current = (current * Decimal(period - 1) + ranges[idx]) / Decimal(period)
        values[idx] = current
    return tuple(values)


@dataclass(frozen=True, slots=True)
class RangeGeometry:
    effective_at: datetime
    local_low: Decimal
    local_high: Decimal
    primary_low: Decimal
    primary_high: Decimal
    secondary_low: Decimal
    secondary_high: Decimal
    union_span: Decimal
    width_pct: Decimal
    previous_days_median: Decimal
    long_depth_pct: Decimal | None
    short_depth_pct: Decimal | None


def compute_geometry(
    policy: RangePolicy, primary: tuple[RangeBar, ...], secondary: tuple[RangeBar, ...],
    *, effective_at: datetime,
) -> RangeGeometry | None:
    """A missing completed day/bar/ATR is unavailable, not a fabricated seed."""
    if effective_at.utcoffset() != timedelta(0):
        raise ContractError("range geometry requires UTC")
    step = timedelta(minutes=policy.primary_minutes)
    second_step = timedelta(minutes=policy.secondary_minutes)
    seconds = int(effective_at.timestamp())
    if effective_at.microsecond or seconds % int(step.total_seconds()):
        raise ContractError("range geometry boundary invalid")
    other_boundary = datetime.fromtimestamp(
        seconds - seconds % int(second_step.total_seconds()), UTC,
    )
    if (
        not _valid_bars(primary, step, effective_at)
        or not _valid_bars(secondary, second_step, effective_at)
        or primary[-1].closed_at != effective_at or secondary[-1].closed_at != other_boundary
        or len(primary) < max(policy.atr_period, policy.primary_context_bars)
        or len(secondary) < max(policy.atr_period, policy.secondary_context_bars)
    ):
        return None
    with localcontext(prec=policy.precision):
        atrs = _wilder(primary, policy.atr_period)
        latest = atrs[-1]
        if latest is None or latest <= _ZERO or _wilder(secondary, policy.atr_period)[-1] is None:
            return None
        expected_days = {
            effective_at.date() - timedelta(days=k) for k in range(1, policy.previous_days + 1)
        }
        widths: dict[date, list[Decimal]] = {day: [] for day in expected_days}
        for idx, bar in enumerate(primary):
            day = bar.closed_at.date()
            if day not in widths:
                continue
            atr = atrs[idx]
            if idx < policy.local_bars - 1 or atr is None or atr <= _ZERO:
                return None
            window = primary[idx - policy.local_bars + 1:idx + 1]
            lower = min(x.low for x in window) + atr * policy.zone_half_width_atr
            upper = max(x.high for x in window) - atr * policy.zone_half_width_atr
            if lower <= _ZERO:
                return None
            widths[day].append((upper - lower) / lower * _PERCENT)
        if any(len(values) != 1440 // policy.primary_minutes for values in widths.values()):
            return None
        baseline = median(value for values in widths.values() for value in values)
        local = primary[-policy.local_bars:]
        long_window = primary[-policy.primary_context_bars:]
        other = secondary[-policy.secondary_context_bars:]
        local_low, local_high = min(x.low for x in local), max(x.high for x in local)
        lo1, hi1 = min(x.low for x in long_window), max(x.high for x in long_window)
        lo2, hi2 = min(x.low for x in other), max(x.high for x in other)
        span = max(hi1, hi2) - min(lo1, lo2)
        lower = local_low + latest * policy.zone_half_width_atr
        upper = local_high - latest * policy.zone_half_width_atr
        if span <= _ZERO or lower <= _ZERO:
            return None
        width = (upper - lower) / lower * _PERCENT
        width_ok = abs(width - baseline) <= policy.width_tolerance_pp
        long_depth = (local_low - lo1) * _PERCENT / span
        short_depth = (hi1 - local_high) * _PERCENT / span
        return RangeGeometry(
            effective_at, local_low, local_high, lo1, hi1, lo2, hi2, span, width, baseline,
            long_depth if (
                width_ok and lo1 == lo2
                and policy.depth_min_pct <= long_depth <= policy.depth_max_pct
            ) else None,
            short_depth if (
                width_ok and hi1 == hi2
                and policy.depth_min_pct <= short_depth <= policy.depth_max_pct
            ) else None,
        )


@dataclass(frozen=True, slots=True)
class CrossingMemory:
    geometry: RangeGeometry | None = None
    previous_price: Decimal | None = None
    previous_at: datetime | None = None
    seen: frozenset[TradeDirection] = frozenset()

    def update_geometry(self, geometry: RangeGeometry) -> CrossingMemory:
        if self.geometry is not None and geometry.effective_at <= self.geometry.effective_at:
            raise ContractError("non-monotone range geometry")
        return replace(self, geometry=geometry, seen=frozenset())


@dataclass(frozen=True, slots=True)
class RangeCrossing:
    direction: TradeDirection
    event_at: datetime
    effective_at: datetime
    price: Decimal
    previous_price: Decimal
    boundary: Decimal
    depth_pct: Decimal
    opposite_boundary: Decimal


def observe_crossing(
    policy: RangePolicy, state: CrossingMemory, *, price: Decimal, event_at: datetime,
) -> tuple[CrossingMemory, tuple[RangeCrossing, ...]]:
    if not price.is_finite() or price <= _ZERO or event_at.utcoffset() != timedelta(0):
        raise ContractError("invalid native trade")
    if state.previous_at is not None and event_at < state.previous_at:
        raise ContractError("non-monotone native trade time")
    updated = replace(state, previous_price=price, previous_at=event_at)
    previous, geometry = state.previous_price, state.geometry
    if previous is None or geometry is None or not (
        geometry.effective_at <= event_at
        < geometry.effective_at + timedelta(minutes=policy.primary_minutes)
    ):
        return updated, ()
    events: list[RangeCrossing] = []
    seen = set(state.seen)
    for direction, edge, depth, target in (
        (TradeDirection.LONG, geometry.local_low, geometry.long_depth_pct, geometry.local_high),
        (TradeDirection.SHORT, geometry.local_high, geometry.short_depth_pct, geometry.local_low),
    ):
        if direction in seen or depth is None:
            continue
        crossed = (previous > edge >= price) if direction == TradeDirection.LONG else (
            previous < edge <= price
        )
        if crossed:
            seen.add(direction)
            events.append(RangeCrossing(
                direction, event_at, geometry.effective_at, price, previous, edge, depth, target,
            ))
    return replace(updated, seen=frozenset(seen)), tuple(events)
