from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest import TestCase

from bybit_workbench.strategy_monitor.closed_frame_reader import ClosedFrameReader
from bybit_workbench.strategy_monitor.demands import DataDemand
from bybit_workbench.strategy_monitor.engine import InputUnavailable, Scope, ScopeKey
from bybit_workbench.universal_entry.contracts import FrozenPolicy, TradeDirection

NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)
COMMIT = "a" * 40
DEMAND = DataDemand(
    "closed_candle.v1", "source", "instrument", "AAA", "5m", 2, 60,
    "closed_event", "original",
)
KEY = ScopeKey("a", 1, "strategy", "1", "fp", "plan", "source", "instrument", "AAA")
SCOPE = Scope(
    KEY, "test.v1", FrozenPolicy.from_mapping(), (DEMAND,),
    frozenset({TradeDirection.LONG}), 30, DEMAND.data_type_id, DEMAND.grain,
)


class Rows:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    def fetchone(self) -> tuple[object, ...] | None:
        return self.rows[0] if self.rows else None


class Database:
    autocommit = True

    def __init__(self) -> None:
        self.publication_time = NOW
        self.refs = {"instrument": {"5": {
            "market_source_id": "source", "instrument_id": "instrument",
            "external_symbol": "AAA", "timeframe": "5", "closed_at": NOW.isoformat(),
        }}}
        self.bars: list[tuple[object, ...]] = [
            (NOW - timedelta(minutes=10), NOW - timedelta(minutes=5),
             1, 2, 1, 2, 3, "BYBIT_REST_KLINE", None, None, None, None, None, None),
            (NOW - timedelta(minutes=5), NOW,
             2, 3, 2, 3, 4, "BYBIT_WS_KLINE", None, None, None, None, None, None),
        ]

    def transaction(self) -> nullcontext[object]:
        return nullcontext()

    def execute(self, query: str, params: tuple[object, ...] = ()) -> Rows:
        if "SET TRANSACTION" in query:
            return Rows([])
        if "native_public_trade_source_sessions" in query:
            return Rows([("session", COMMIT)])
        if "market_publications" in query:
            return Rows([(1, self.publication_time, NOW, self.refs, COMMIT)])
        if "closed_candles c" in query:
            return Rows(self.bars)
        raise AssertionError(query)


class ClosedFrameReaderTests(TestCase):
    def test_exact_closed_history(self) -> None:
        db = Database()
        reader = ClosedFrameReader(db, frozenset({COMMIT}), lambda: NOW)
        frame = reader(SCOPE, None)
        self.assertEqual(frame.event_at, NOW)
        self.assertEqual(frame.facts[0].history_units, 2)
        self.assertTrue(frame.seed_proven)
        self.assertEqual(frame, reader(SCOPE, None))

    def test_missing_history_and_stale_source_rejected(self) -> None:
        db = Database()
        reader = ClosedFrameReader(db, frozenset({COMMIT}), lambda: NOW)
        db.bars.pop()
        with self.assertRaisesRegex(InputUnavailable, "HISTORY_INCOMPLETE"):
            reader(SCOPE, None)
        db.publication_time -= timedelta(minutes=5)
        with self.assertRaisesRegex(InputUnavailable, "PUBLICATION_STALE"):
            reader(SCOPE, None)

    def test_native_anchor_is_not_approximated(self) -> None:
        reader = ClosedFrameReader(Database(), frozenset({COMMIT}), lambda: NOW)
        with self.assertRaisesRegex(InputUnavailable, "NOT_IMPLEMENTED"):
            reader(replace(SCOPE, anchor_data_type_id="public_trade.v1"), None)
