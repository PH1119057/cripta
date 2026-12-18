from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest import TestCase

from bybit_workbench.strategy_monitor.engine import InputUnavailable, ScopeKey
from bybit_workbench.strategy_monitor.native_publication import (
    NativePublication,
    decode_publication,
    load_native_delta,
    read_native_delta,
)

KEY = ScopeKey("a", 1, "s", "1", "fp", "plan", "source", "instrument", "ZZZ")
NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)
COMMIT = "a" * 40


def publication_row(pid: int, index: int, time: datetime) -> tuple[object, ...]:
    return (
        pid, KEY.source_id, "epoch", COMMIT, time, time + timedelta(seconds=1),
        {KEY.symbol: {
            "instrument_id": KEY.instrument_id, "frame_number": 7,
            "frame_index": index, "exchange_sequence": 10,
            "exec_id": f"exec-{index}", "event_at": NOW.isoformat(),
            "accepted_at": (NOW + timedelta(microseconds=5)).isoformat(),
        }}, "WATERMARKS_ONLY",
    )


def publication(pid: int, index: int, time: datetime) -> NativePublication:
    return decode_publication(publication_row(pid, index, time), KEY, frozenset({COMMIT}))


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
        self.rows: list[tuple[object, ...]] = [
            (7, i, 10, f"exec-{i}", NOW, NOW, NOW, Decimal("2.5"),
             Decimal("1.2"), "Buy", "BYBIT_WS_PUBLIC_TRADE", COMMIT)
            for i in range(3)
        ]

    def transaction(self) -> nullcontext[object]:
        return nullcontext()

    def execute(self, query: str, params: tuple[object, ...] = ()) -> Rows:
        if "SET TRANSACTION" in query:
            return Rows([])
        if "analytics.market_publications" in query:
            return Rows([
                publication_row(2, 2, NOW + timedelta(seconds=1)),
                publication_row(1, 0, NOW),
            ])
        if query == "SHOW transaction_isolation":
            return Rows([("repeatable read",)])
        if query == "SHOW transaction_read_only":
            return Rows([("on",)])
        if "native_public_trade_source_events" in query:
            return Rows(self.rows)
        raise AssertionError(query)


class NativePublicationTests(TestCase):
    def test_multiple_original_events_distinct_and_ordered(self) -> None:
        before = publication(1, 0, NOW)
        after = publication(2, 2, NOW + timedelta(seconds=1))
        trades = read_native_delta(Database(), KEY, before=before, after=after)
        self.assertEqual([trade.mark.exec_id for trade in trades], ["exec-1", "exec-2"])
        self.assertNotEqual(trades[0].event_id, trades[1].event_id)
        self.assertEqual(trades[0].price, Decimal("2.5"))

    def test_rejects_epoch_change_missing_tail_and_budget(self) -> None:
        db = Database()
        before = publication(1, 0, NOW)
        after = publication(2, 2, NOW + timedelta(seconds=1))
        with self.assertRaisesRegex(InputUnavailable, "BOUNDARY"):
            read_native_delta(
                db, KEY, before=before, after=replace(after, source_session_id="other"),
            )
        with self.assertRaisesRegex(InputUnavailable, "WINDOW"):
            read_native_delta(db, KEY, before=before, after=after, max_events=1)
        db.rows.pop()
        with self.assertRaisesRegex(InputUnavailable, "UPPER_MARK"):
            read_native_delta(db, KEY, before=before, after=after)

    def test_loads_exact_pair_read_only(self) -> None:
        after, trades = load_native_delta(
            Database(), KEY, publication_id=2, accepted_commits=frozenset({COMMIT}),
        )
        self.assertEqual(after.publication_id, 2)
        self.assertEqual(len(trades), 2)
        with self.assertRaisesRegex(InputUnavailable, "PAIR_MISSING"):
            load_native_delta(
                Database(), KEY, publication_id=3, accepted_commits=frozenset({COMMIT}),
            )

    def test_cursor_must_not_precede_event_commit(self) -> None:
        db = Database()
        before = publication(1, 0, NOW)
        after = publication(2, 2, NOW + timedelta(seconds=1))
        after = replace(after, mark=replace(
            after.mark, accepted_at=NOW - timedelta(microseconds=1),
        ))
        with self.assertRaisesRegex(InputUnavailable, "UPPER_MARK"):
            read_native_delta(db, KEY, before=before, after=after)

    def test_same_mark_is_not_new_event(self) -> None:
        db = Database()
        db.rows = db.rows[:1]
        before = publication(1, 0, NOW)
        after = publication(2, 0, NOW + timedelta(seconds=1))
        self.assertEqual(read_native_delta(db, KEY, before=before, after=after), ())
