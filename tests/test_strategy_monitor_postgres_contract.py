from collections.abc import Iterator
from contextlib import contextmanager
from unittest import TestCase

from bybit_workbench.strategy_monitor.demands import ContractError, DataDemand, DemandSet
from bybit_workbench.strategy_monitor.postgres import publish_demands
from bybit_workbench.universal_entry.contracts import FrozenPolicy

DEMAND = DataDemand(
    "closed_candle.v1", "source", "instrument", "AAA", "5m", 48, 60, "closed", "original",
)
VALUE = DemandSet("activation", "strategy", "1", "fingerprint", "algorithm",
                  FrozenPolicy.from_mapping(), (DEMAND,))
CURRENT = (42, "strategy", "1", "fingerprint")
MANIFEST = ("strategy", "1", "fingerprint", "algorithm", 1)
ROW = ("closed_candle.v1", "5m", "source", "instrument", "AAA", 48, 60, "closed", "original")


class Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple[object, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class ScriptedConnection:
    autocommit = True

    def __init__(self, script: list[tuple[str, list[tuple[object, ...]]]]) -> None:
        self.script = script
        self.outcome = "not_started"

    @contextmanager
    def transaction(self) -> Iterator[object]:
        try:
            yield object()
        except Exception:
            self.outcome = "rollback"
            raise
        else:
            self.outcome = "commit"

    def execute(self, query: str, params: tuple[object, ...] = ()) -> Result:
        expected, rows = self.script.pop(0)
        assert expected in query
        assert params
        return Result(rows)


class PublicationContractTests(TestCase):
    def test_exact_replay_and_current_view(self) -> None:
        connection = ScriptedConnection([
            ("SELECT e.activation_event_id", [CURRENT]),
            ("INSERT INTO strategy_monitor.demand_manifests", []),
            ("SELECT strategy_id", [MANIFEST]),
            ("SELECT data_type_id", [ROW]),
            ("SELECT e.activation_event_id", [CURRENT]),
            ("SELECT count(*)", [(1,)]),
        ])
        self.assertTrue(publish_demands(connection, 42, VALUE))
        self.assertEqual(connection.outcome, "commit")
        self.assertEqual(connection.script, [])

    def test_new_publication_is_one_transaction(self) -> None:
        connection = ScriptedConnection([
            ("SELECT e.activation_event_id", [CURRENT]),
            ("INSERT INTO strategy_monitor.demand_manifests", [(42,)]),
            ("INSERT INTO strategy_monitor.data_demands", [(1,)]),
            ("SELECT strategy_id", [MANIFEST]),
            ("SELECT data_type_id", [ROW]),
            ("SELECT e.activation_event_id", [CURRENT]),
            ("SELECT count(*)", [(1,)]),
        ])
        self.assertTrue(publish_demands(connection, 42, VALUE))
        self.assertEqual(connection.outcome, "commit")
        self.assertEqual(connection.script, [])

    def test_stale_activation_no_write(self) -> None:
        connection = ScriptedConnection([("SELECT e.activation_event_id", [])])
        self.assertFalse(publish_demands(connection, 42, VALUE))
        self.assertEqual(connection.script, [])

    def test_identity_rejection_rolls_back(self) -> None:
        connection = ScriptedConnection([
            ("SELECT e.activation_event_id", [CURRENT]),
            ("INSERT INTO strategy_monitor.demand_manifests", [(42,)]),
            ("INSERT INTO strategy_monitor.data_demands", []),
        ])
        with self.assertRaises(ContractError):
            publish_demands(connection, 42, VALUE)
        self.assertEqual(connection.outcome, "rollback")

    def test_conflicting_retry_rolls_back(self) -> None:
        connection = ScriptedConnection([
            ("SELECT e.activation_event_id", [CURRENT]),
            ("INSERT INTO strategy_monitor.demand_manifests", []),
            ("SELECT strategy_id", [MANIFEST]),
            ("SELECT data_type_id", []),
        ])
        with self.assertRaises(ContractError):
            publish_demands(connection, 42, VALUE)
        self.assertEqual(connection.outcome, "rollback")

    def test_caller_outer_transaction_rejected(self) -> None:
        connection = ScriptedConnection([])
        connection.autocommit = False
        with self.assertRaises(ContractError):
            publish_demands(connection, 42, VALUE)
        self.assertEqual(connection.outcome, "not_started")
