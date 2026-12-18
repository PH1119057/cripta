from dataclasses import replace
from datetime import UTC, datetime
from unittest import TestCase

from bybit_workbench.strategy_monitor.demands import (
    ContractError,
    DataType,
    DemandSet,
    compile_demands,
)
from bybit_workbench.universal_entry.contracts import (
    FrozenPolicy,
    StrategyActivation,
    StrategyCard,
    TouchPolicy,
    TradeDirection,
)


def card(version: str = "1", *, history: int = 48) -> StrategyCard:
    policy = FrozenPolicy.from_mapping({
        "monitor": {
            "contract_version": 1,
            "algorithm_id": "crossing.v1",
            "parameters": {"threshold": "0.5"},
            "requirements": [{
                "data_type_id": "bars.v1",
                "source_id": "venue.public",
                "instruments": {"AAA": "venue:AAA", "BBB": "venue:BBB"},
                "grain": "5m",
                "history_units": history,
                "freshness_seconds": 60,
                "causal_anchor": "closed_event",
                "provenance": "original",
            }],
        },
    })
    empty = FrozenPolicy.from_mapping()
    return StrategyCard.build(
        strategy_id="example", strategy_version=version, name="Example",
        description="", scope=empty, symbols=("AAA", "BBB"),
        direction_policy=(TradeDirection.LONG,), entry_policy=policy,
        exit_policy=empty, capital_policy=empty, protection_policy=empty,
        lifecycle_policy=empty, touch_policy=TouchPolicy(),
    )


def activation(value: StrategyCard) -> StrategyActivation:
    return StrategyActivation(
        "activation", value.strategy_id, value.strategy_version,
        value.strategy_config_fingerprint, True, datetime.now(UTC),
    )


class DemandTests(TestCase):
    def setUp(self) -> None:
        self.catalogue = {
            "bars.v1": DataType("bars.v1", frozenset({"5m", "15m"})),
        }
        self.algorithms = frozenset({"crossing.v1"})

    def compile(self, value: StrategyCard, active: StrategyActivation) -> DemandSet:
        return compile_demands(value, active, self.catalogue, self.algorithms)

    def test_expands_exact_card_universe(self) -> None:
        value = card()
        result = self.compile(value, activation(value))
        self.assertEqual(len(result.demands), 2)
        self.assertEqual({d.symbol for d in result.demands}, {"AAA", "BBB"})
        self.assertEqual({d.history_units for d in result.demands}, {48})
        self.assertEqual(result.algorithm_id, "crossing.v1")

    def test_version_change_and_deactivation(self) -> None:
        first, second = card(), card("2", history=96)
        before = self.compile(first, activation(first))
        after = self.compile(second, activation(second))
        self.assertNotEqual(before.card_fingerprint, after.card_fingerprint)
        self.assertEqual({d.history_units for d in after.demands}, {96})
        self.assertEqual(self.compile(second, replace(
            activation(second), enabled=False,
        )).demands, ())

    def test_identity_mismatch_and_unsupported_type_fail_closed(self) -> None:
        value = card()
        with self.assertRaises(ContractError):
            self.compile(value, replace(activation(value), strategy_version="other"))
        with self.assertRaises(ContractError):
            compile_demands(value, activation(value), {}, self.algorithms)
        with self.assertRaises(ContractError):
            compile_demands(value, activation(value), self.catalogue, frozenset())

    def test_missing_monitor_policy_is_not_a_default(self) -> None:
        value = replace(card(), entry_policy=FrozenPolicy.from_mapping())
        with self.assertRaises(ContractError):
            self.compile(value, activation(value))

    def test_invalid_history_is_rejected(self) -> None:
        value = card(history=-1)
        with self.assertRaises(ContractError):
            self.compile(value, activation(value))

    def test_independent_activations_share_physical_identity_not_consumer(self) -> None:
        value = card()
        first = self.compile(value, activation(value))
        second = self.compile(value, replace(activation(value), activation_id="second"))
        self.assertNotEqual(first.activation_id, second.activation_id)
        self.assertEqual(first.demands, second.demands)

    def test_catalogue_can_extend_without_compiler_change(self) -> None:
        value = card()
        policy = value.entry_policy.to_dict()
        monitor = policy["monitor"]
        assert isinstance(monitor, dict)
        requirements = monitor["requirements"]
        assert isinstance(requirements, list)
        requirements[0]["grain"] = "1h"
        # Only a new immutable card is valid; use the normal builder.
        revised = StrategyCard.build(
            strategy_id=value.strategy_id, strategy_version="2", name=value.name,
            description=value.description, scope=value.scope, symbols=value.symbols,
            direction_policy=value.direction_policy,
            entry_policy=FrozenPolicy.from_mapping(policy), exit_policy=value.exit_policy,
            capital_policy=value.capital_policy, protection_policy=value.protection_policy,
            lifecycle_policy=value.lifecycle_policy, touch_policy=value.touch_policy,
        )
        with self.assertRaises(ContractError):
            self.compile(revised, activation(revised))
        compiled = compile_demands(
            revised, activation(revised),
            {"bars.v1": DataType("bars.v1", frozenset({"1h"}))}, self.algorithms,
        )
        self.assertEqual({d.grain for d in compiled.demands}, {"1h"})
