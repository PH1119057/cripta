"""Generic geometry regression and exact old-engine parity on synthetic input."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest import TestCase

from bybit_workbench.strategy_monitor.demands import ContractError
from bybit_workbench.strategy_monitor.range_geometry import (
    CrossingMemory,
    RangeBar,
    RangePolicy,
    compute_geometry,
    observe_crossing,
)
from bybit_workbench.universal_entry.contracts import FrozenPolicy, TradeDirection

NOW = datetime(2026, 12, 19, 12, tzinfo=UTC)
PARAMETERS: dict[str, object] = {
    "primary_minutes": 5, "secondary_minutes": 15,
    "local_bars": 36, "primary_context_bars": 108, "secondary_context_bars": 36,
    "atr_period": 200, "zone_half_width_atr": "0.5", "previous_days": 7,
    "width_tolerance_pp": "0.5", "depth_min_pct": "0", "depth_max_pct": "15",
    "precision": 50,
}
POLICY = RangePolicy.from_policy(FrozenPolicy.from_mapping(PARAMETERS))


def bars(varied: bool = False) -> tuple[tuple[RangeBar, ...], tuple[RangeBar, ...]]:
    step = timedelta(minutes=5)
    count = 9 * 288
    begin = NOW - count * step
    primary: list[RangeBar] = []
    for idx in range(count):
        center = Decimal(100) + (Decimal(idx % 17) / Decimal(10) if varied else Decimal(0))
        width = Decimal(2) + (Decimal(idx % 7) / Decimal(20) if varied else Decimal(0))
        primary.append(RangeBar(
            begin + idx * step, begin + (idx + 1) * step,
            center + width, center - width, center,
        ))
    other = []
    for idx in range(0, count, 3):
        group = primary[idx:idx + 3]
        other.append(RangeBar(
            group[0].opened_at, group[-1].closed_at,
            max(x.high for x in group), min(x.low for x in group), group[-1].close,
        ))
    return tuple(primary), tuple(other)


class RangeGeometryTests(TestCase):
    def test_every_strategy_parameter_explicit(self) -> None:
        for key in PARAMETERS:
            with self.assertRaises(ContractError):
                RangePolicy.from_policy(FrozenPolicy.from_mapping({
                    k: v for k, v in PARAMETERS.items() if k != key
                }))
        with self.assertRaises(ContractError):
            RangePolicy.from_policy(FrozenPolicy.from_mapping({
                **PARAMETERS, "atr_period": True,
            }))

    def test_complete_geometry_and_parameter_change(self) -> None:
        primary, secondary = bars()
        state = compute_geometry(POLICY, primary, secondary, effective_at=NOW)
        assert state is not None
        self.assertEqual(state.local_low, Decimal(98))
        self.assertEqual(state.local_high, Decimal(102))
        self.assertEqual(state.long_depth_pct, Decimal(0))
        self.assertEqual(state.short_depth_pct, Decimal(0))
        changed = compute_geometry(
            replace(POLICY, depth_min_pct=Decimal(1)), primary, secondary, effective_at=NOW,
        )
        assert changed is not None
        self.assertIsNone(changed.long_depth_pct)
        self.assertIsNone(changed.short_depth_pct)

    def test_gap_or_incomplete_day_not_ready(self) -> None:
        primary, secondary = bars()
        self.assertIsNone(compute_geometry(
            POLICY, primary[1:100] + primary[101:], secondary, effective_at=NOW,
        ))
        self.assertIsNone(compute_geometry(
            POLICY, primary[-500:], secondary, effective_at=NOW,
        ))

    def test_adjacent_touch_only_once_per_geometry_and_side(self) -> None:
        primary, secondary = bars()
        geometry = compute_geometry(POLICY, primary, secondary, effective_at=NOW)
        assert geometry is not None
        state = CrossingMemory().update_geometry(geometry)
        directions = []
        for idx, value in enumerate((100, 98, 100, 98, 102, 100, 102)):
            state, events = observe_crossing(
                POLICY, state, price=Decimal(value), event_at=NOW + timedelta(seconds=idx),
            )
            directions.extend(event.direction for event in events)
        self.assertEqual(directions, [TradeDirection.LONG, TradeDirection.SHORT])
        updated = state.update_geometry(replace(geometry, effective_at=NOW + timedelta(minutes=5)))
        self.assertFalse(updated.seen)
        self.assertEqual(updated.previous_price, state.previous_price)


class LegacyParityTests(TestCase):
    def test_exact_geometry_and_crossing_parity(self) -> None:
        from bybit_workbench.domain.models import Candle
        from bybit_workbench.universal_entry.p90l90_causal import (
            P90L90CausalEntry,
            causal_entry_state,
        )

        for varied in (False, True):
            primary, secondary = bars(varied)

            def original(items: tuple[RangeBar, ...], tf: str) -> tuple[Candle, ...]:
                return tuple(Candle(
                    "TEST", tf, b.opened_at, b.closed_at, b.close, b.high, b.low,
                    b.close, Decimal(1),
                ) for b in items)

            old = causal_entry_state(
                original(primary, "5"), original(secondary, "15"), effective_at=NOW,
            )
            new = compute_geometry(POLICY, primary, secondary, effective_at=NOW)
            assert old is not None and new is not None
            self.assertEqual(
                (old.effective_at, old.l53_low_raw, old.l53_high_raw,
                 old.h9_5m_low_raw, old.h9_5m_high_raw, old.h9_15m_low_raw, old.h9_15m_high_raw,
                 old.raw_h9_union_span, old.working_width_pct, old.previous_seven_day_median,
                 old.long_depth_pct, old.short_depth_pct),
                (new.effective_at, new.local_low, new.local_high,
                 new.primary_low, new.primary_high, new.secondary_low, new.secondary_high,
                 new.union_span, new.width_pct, new.previous_days_median,
                 new.long_depth_pct, new.short_depth_pct),
            )
            old_entry = P90L90CausalEntry()
            old_entry.update_geometry(old)
            new_entry = CrossingMemory().update_geometry(new)
            for idx, price in enumerate((
                Decimal(100), new.local_low, Decimal(100), new.local_low,
                new.local_high, Decimal(100), new.local_high,
            )):
                at = NOW + timedelta(seconds=idx)
                before = old_entry.on_trade(price=price, event_at=at)
                new_entry, after = observe_crossing(POLICY, new_entry, price=price, event_at=at)
                self.assertEqual(
                    [(x.side, x.event_at, x.effective_at, x.current_price, x.previous_price,
                      x.boundary, x.depth_pct, old.opposite_tp(x.side)) for x in before],
                    [(x.direction.value, x.event_at, x.effective_at, x.price, x.previous_price,
                      x.boundary, x.depth_pct, x.opposite_boundary) for x in after],
                )
