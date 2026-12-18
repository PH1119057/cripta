from dataclasses import replace
from unittest import TestCase

from bybit_workbench.market_data.demand_epoch import choose_epoch, epoch_symbols
from bybit_workbench.market_data.demand_union import (
    Demand,
    Inventory,
    PhysicalKey,
    compile_capture_plan,
    reconcile_capture,
)
from bybit_workbench.market_identity import BYBIT_PUBLIC_MARKET_SOURCE_ID, bybit_instrument_id

KEY = PhysicalKey(
    BYBIT_PUBLIC_MARKET_SOURCE_ID, bybit_instrument_id("linear", "BTCUSDT"),
    "closed_candle.v1", "5m",
)
FIRST = Demand("STRATEGY", "a", "1", KEY, "BTCUSDT", "LINEAR", 48, 60,
               "closed_event", "original")
SECOND = replace(FIRST, owner_id="b", history_units=300, freshness_seconds=10)


class CapturePlanTests(TestCase):
    def test_shared_data_union_preserves_consumer_requirements(self) -> None:
        result = compile_capture_plan(Inventory((FIRST, SECOND), ()))
        self.assertEqual(len(result.physical), 1)
        self.assertEqual(result.physical[0].history_units, 300)
        self.assertEqual(result.physical[0].freshness_seconds, 10)
        self.assertEqual(len(result.physical[0].consumers), 2)
        self.assertEqual(len(result.upstream.websocket_topics), 1)
        self.assertEqual(result.upstream.websocket_topics[0].dataset_topic, "kline.5.BTCUSDT")

    def test_position_keeps_data_after_strategy_deactivation(self) -> None:
        position = replace(FIRST, owner_kind="POSITION", owner_id="position", revision="exit-plan")
        plan = compile_capture_plan(Inventory((position,), ()))
        delta = reconcile_capture((KEY,), plan, inventory_authoritative=True)
        self.assertEqual(delta.retain, frozenset({KEY}))
        self.assertEqual(delta.remove, frozenset())
        closed = compile_capture_plan(Inventory((), ()))
        self.assertEqual(reconcile_capture(
            (KEY,), closed, inventory_authoritative=True,
        ).remove, frozenset({KEY}))

    def test_missing_inventory_blocks_removals_not_supported_additions(self) -> None:
        extra = replace(KEY, grain="15m")
        plan = compile_capture_plan(Inventory((FIRST,), (("POSITION", "missing"),)))
        delta = reconcile_capture((extra,), plan, inventory_authoritative=True)
        self.assertEqual(delta.add, frozenset({KEY}))
        self.assertEqual(delta.retain, frozenset({extra}))
        self.assertEqual(delta.remove, frozenset())

    def test_unimplemented_need_is_not_silent_default(self) -> None:
        invalid = replace(SECOND, key=replace(KEY, data_type_id="unknown.v1"))
        plan = compile_capture_plan(Inventory((FIRST, invalid), ()))
        self.assertEqual(plan.blockers, (("STRATEGY", "b"),))
        self.assertEqual(len(plan.physical), 1)

    def test_spot_and_linear_never_alias(self) -> None:
        spot = replace(SECOND, product="SPOT", key=replace(
            KEY, instrument_id=bybit_instrument_id("spot", "BTCUSDT"),
        ))
        plan = compile_capture_plan(Inventory((FIRST, spot), ()))
        self.assertEqual(len(plan.physical), 2)
        self.assertEqual(len(plan.upstream.websocket_topics), 2)

    def test_non_authoritative_transition_never_removes_legacy_feed(self) -> None:
        plan = compile_capture_plan(Inventory((), ()))
        self.assertEqual(reconcile_capture(
            (KEY,), plan, inventory_authoritative=False,
        ).retain, frozenset({KEY}))


class DemandEpochTests(TestCase):
    def test_new_symbol_and_shared_contract_without_legacy_manifest(self) -> None:
        selection = choose_epoch(Inventory((FIRST, SECOND), ()), None)
        assert selection.plan is not None
        self.assertEqual(epoch_symbols(selection.plan), ("BTCUSDT",))
        self.assertEqual(len(selection.plan.upstream.websocket_topics), 1)
        self.assertEqual(selection.plan.physical[0].history_units, 300)

    def test_missing_manifest_prevents_cold_start_and_removal(self) -> None:
        complete = choose_epoch(Inventory((FIRST,), ()), None)
        blocked = Inventory((), (("POSITION", "missing"),))
        self.assertIsNone(choose_epoch(blocked, None).plan)
        self.assertEqual(choose_epoch(blocked, complete.plan).plan, complete.plan)
        removed = choose_epoch(Inventory((), ()), complete.plan)
        assert removed.plan is not None
        self.assertEqual(removed.plan.physical, ())

    def test_supported_addition_does_not_remove_unknown_position_feed(self) -> None:
        old = choose_epoch(Inventory((FIRST,), ()), None)
        new = replace(SECOND, key=replace(KEY, grain="15m"))
        result = choose_epoch(Inventory((new,), (("POSITION", "missing"),)), old.plan)
        assert result.plan is not None
        self.assertEqual({p.key.grain for p in result.plan.physical}, {"5m", "15m"})
        self.assertEqual(result.blockers, (("POSITION", "missing"),))

    def test_unsupported_capture_cannot_claim_original_spot_tape(self) -> None:
        unsupported = replace(
            SECOND, product="SPOT",
            key=replace(KEY, instrument_id=bybit_instrument_id("spot", "BTCUSDT")),
        )
        old = choose_epoch(Inventory((FIRST,), ()), None)
        result = choose_epoch(Inventory((unsupported,), ()), old.plan)
        self.assertEqual(result.plan, old.plan)
        self.assertEqual(result.blockers, (("STRATEGY", "b"),))
