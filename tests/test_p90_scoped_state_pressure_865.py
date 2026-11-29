"""#865: required current-state pressure is not loss of native trades."""
from __future__ import annotations

import json
import queue
import threading
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import websocket

from bybit_workbench.market_data.public_source_event_codec import decode_bybit_public_frame
from bybit_workbench.market_data.public_source_second_store import PublicSecondAccumulator
from bybit_workbench.market_data.publication_compact_refs import collect_compact_public_references
from bybit_workbench.market_data.source_required_feed_manifest import RequiredPublicFeed
from operations.monitoring import native_public_trade_source as native
from operations.monitoring import public_market_source_union_capture as source
from operations.monitoring.public_market_source_union_capture import (
    _enqueue_source_frame,
    _next_source_frame,
    _p90_scoped_state_topics,
    _ScopedStatePipe,
    parse_explicit_source_manifest,
)

_BOOK = ("LINEAR", "orderbook.50.APTUSDT")
_TICKER = ("LINEAR", "tickers.APTUSDT")
_OTHER = ("LINEAR", "tickers.LTCUSDT")
_AT = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)


def frame(topic, i, typ="delta"):
    return ("LINEAR", "a" * 32, {"topic": topic, "type": typ,
            "data": [{"seq": i, "i": str(i)}]}, _AT + timedelta(milliseconds=i))


class ScopedStatePressureTests(unittest.TestCase):
    def test_book_ticker_burst_cannot_fill_native_fifo(self):
        native = queue.Queue(8192)
        state = _ScopedStatePipe(frozenset({_BOOK, _TICKER, _OTHER}), 8192)
        first = frame(_OTHER[1], 0)
        state.put_nowait(first)
        for i in range(16384):
            key = _BOOK if i % 2 else _TICKER
            state.put_nowait(frame(key[1], i))
        trades = [frame("publicTrade.APTUSDT", i) for i in range(32)]
        for trade in trades:
            assert _enqueue_source_frame(native, state, trade, required=True)
        for trade in trades:
            assert _next_source_frame(native, state) is trade
        assert set(state.take_losses()) == {_BOOK, _TICKER}
        assert _next_source_frame(native, state) is first

    def test_book_requires_new_snapshot_after_overflow(self):
        state = _ScopedStatePipe(frozenset({_BOOK}), 2)
        state.put_nowait(frame(_BOOK[1], 1, "snapshot"))
        state.put_nowait(frame(_BOOK[1], 2))
        state.put_nowait(frame(_BOOK[1], 3))
        state.put_nowait(frame(_BOOK[1], 4))
        with self.assertRaises(queue.Empty):
            state.get_nowait()
        assert state.take_losses()[_BOOK].at == frame(_BOOK[1], 3)[3]
        recovered = frame(_BOOK[1], 5, "snapshot")
        state.put_nowait(recovered)
        assert state.get_nowait() is recovered

    def test_ticker_loss_removes_pending_fields_but_not_trade(self):
        aggregate = PublicSecondAccumulator(session="a" * 32)
        symbol = "APTUSDT"
        instrument = "inst-bybit-linear-aptusdt"
        def accept(topic, data, typ="snapshot"):
            message = {"topic": topic, "data": data, "type": typ,
                       "ts": int(_AT.timestamp() * 1000)}
            for event in decode_bybit_public_frame(
                message, product="LINEAR", allowed_symbols=frozenset({symbol}),
                received_at=_AT,
            ):
                aggregate.accept(event, received_at=_AT)
        accept(_TICKER[1], {"symbol": symbol, "lastPrice": "100", "bid1Price": "99",
                            "ask1Price": "101", "markPrice": "100"})
        accept("publicTrade.APTUSDT", [
            {"s": symbol, "seq": 1, "i": "first", "T": int(_AT.timestamp()*1000),
             "p": "100", "v": "1", "S": "Buy"},
            {"s": symbol, "seq": 1, "i": "second", "T": int(_AT.timestamp()*1000),
             "p": "100", "v": "1", "S": "Buy"},
        ])
        aggregate.invalidate_scoped_pending(instrument, dataset="TICKER")
        aggregate.invalidate_ticker(instrument)
        accept(_TICKER[1], {"symbol": symbol, "bid1Price": "98"}, "delta")
        row = aggregate.ready_seconds(before=_AT + timedelta(seconds=1))[0]
        assert row["trade_count"] == 2
        assert row["ticker"] == {"bid1Price": "98"}
        assert set(row["ticker_field_times"]) == {"bid1Price"}

    def test_only_discarded_ticker_fields_lose_continuity(self):
        state = _ScopedStatePipe(frozenset({_TICKER}), 2)
        def ticker(i, fields, typ="delta"):
            f = frame(_TICKER[1], i, typ)
            f[2]["data"] = {"symbol": "APTUSDT", **fields}
            return f
        state.put_nowait(ticker(1, {"bid1Price": "99"}))
        state.put_nowait(ticker(2, {"markPrice": "100"}))
        state.put_nowait(ticker(3, {"lastPrice": "101"}))
        loss = state.take_losses()[_TICKER]
        assert loss.ticker_fields == {"bid1Price", "markPrice", "lastPrice"}
        # An untouched original ask retains its timestamp, never a fabricated refresh.
        aggregate = PublicSecondAccumulator(session="a" * 32)
        symbol = "APTUSDT"
        instrument = "inst-bybit-linear-aptusdt"
        def accept(fields, typ="delta"):
            msg = {"topic": _TICKER[1], "type": typ, "data": {"symbol": symbol, **fields},
                   "ts": int(_AT.timestamp() * 1000)}
            for event in decode_bybit_public_frame(
                msg, product="LINEAR", allowed_symbols=frozenset({symbol}), received_at=_AT,
            ):
                aggregate.accept(event, received_at=_AT)
        accept({"bid1Price": "98", "ask1Price": "102", "lastPrice": "100",
                "markPrice": "100"}, "snapshot")
        aggregate.invalidate_scoped_pending(
            instrument, dataset="TICKER", fields=loss.ticker_fields,
        )
        aggregate.invalidate_ticker_fields(instrument, loss.ticker_fields)
        accept({"bid1Price": "97"})
        row = aggregate.ready_seconds(before=_AT + timedelta(seconds=1))[0]
        assert row["ticker"] == {"bid1Price": "97", "ask1Price": "102"}
        assert row["ticker_field_times"]["ask1Price"] == _AT.isoformat()
        state.put_nowait(ticker(4, {"bid1Price": "99"}, "snapshot"))
        state.put_nowait(ticker(5, {"bid1Price": "99"}))
        state.put_nowait(ticker(6, {"markPrice": "100"}))
        assert state.take_losses()[_TICKER].ticker_fields is None

    def test_publication_fence_rejects_fresh_but_pre_loss_rows_only(self):
        inst = "inst-bybit-linear-aptusdt"
        other = "inst-bybit-linear-ltcusdt"
        source = "ms-bybit-mainnet-public-v1"
        session = "a" * 32
        requirements = tuple(
            RequiredPublicFeed("POSITION", source, i, "LINEAR", sym, dataset, 3)
            for i, sym, dataset in (
                (inst, "APTUSDT", "ORDERBOOK_50"),
                (inst, "APTUSDT", "TICKER"),
                (other, "LTCUSDT", "TICKER"),
            )
        )
        conn = Mock()
        second = _AT
        data = {"ticker": {"ask1Price": "101"},
                "ticker_field_times": {"ask1Price": _AT.isoformat()}, "book": {}}
        rows = [
            (inst, "LINEAR", "APTUSDT", second, second, data),
            (other, "LINEAR", "LTCUSDT", second, second, data),
        ]
        conn.execute.return_value.fetchall.side_effect = [[rows[0]], rows]
        refs, quality = collect_compact_public_references(
            conn, source_session_id=session, as_of_second=_AT + timedelta(seconds=1),
            requirements=requirements,
            scoped_invalidated_after={(inst, "ORDERBOOK_50"): _AT},
        )
        assert "ORDERBOOK_50" not in refs[inst]
        assert quality[inst]["ORDERBOOK_50"]["status"] == "MISSING_OR_STALE"
        assert refs[inst]["TICKER"] and refs[other]["TICKER"]
        conn.execute.return_value.fetchall.side_effect = [[rows[0]], rows]
        refs, quality = collect_compact_public_references(
            conn, source_session_id=session, as_of_second=_AT + timedelta(seconds=1),
            requirements=requirements,
            scoped_invalidated_after={(inst, "TICKER"): _AT},
        )
        assert "TICKER" not in refs[inst] and refs[inst]["ORDERBOOK_50"]
        assert quality[inst]["TICKER"]["status"] == "MISSING_OR_STALE"
        assert refs[other]["TICKER"]
        newer = _AT + timedelta(seconds=1)
        conn.execute.return_value.fetchall.side_effect = [
            [rows[0]], [(inst, "LINEAR", "APTUSDT", newer, newer, data), rows[1]],
        ]
        refs, _ = collect_compact_public_references(
            conn, source_session_id=session, as_of_second=_AT + timedelta(seconds=2),
            requirements=requirements,
            scoped_invalidated_after={(inst, "TICKER"): _AT},
        )
        assert refs[inst]["TICKER"]["observed_second"] == newer.isoformat()

    def test_exact_p90_scope_and_real_source_loop_preserve_native_trade_owner(self):
        p90 = ("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT")
        manifest = json.loads((
            Path(__file__).resolve().parents[1]
            / "operations/monitoring/required_public_feeds.json"
        ).read_text())
        owners = {"ENTRY_P90", "EXIT_P90", "EXECUTION_P90", "POSITION"}
        union = parse_explicit_source_manifest(
            json.dumps([x for x in manifest if x["consumer_id"] in owners]),
            native_symbols=p90,
        )
        args = dict(closed_only=False, publish_seconds=True, p90_symbols=p90)
        assert len(_p90_scoped_state_topics(union, r11_original_enabled=False, **args)) == 10
        assert not _p90_scoped_state_topics(union, r11_original_enabled=True, **args)

        sent_all = threading.Event()
        persisted = []
        gaps = []
        publications = []
        quality = []
        state_pipes = []
        raced = []
        stamp = int(datetime.now(UTC).timestamp() * 1000)

        def market_messages():
            for i in range(9000):
                if i % 2:
                    msg = {"topic": _BOOK[1], "type": "snapshot" if i == 1 else "delta",
                           "ts": stamp, "data": {"s": "APTUSDT", "seq": i, "u": i,
                                                 "b": [["99", "1"]], "a": [["101", "1"]]}}
                else:
                    msg = {"topic": _TICKER[1], "type": "delta", "ts": stamp,
                           "data": {"symbol": "APTUSDT", "bid1Price": "99"}}
                yield json.dumps(msg)
            for i in range(4):
                yield json.dumps({
                    "topic": "publicTrade.APTUSDT", "type": "snapshot", "ts": stamp,
                    "data": [{"s": "APTUSDT", "T": stamp, "seq": i,
                              "i": f"trade-{i}-{j}", "p": "100", "v": "1", "S": "Buy"}
                             for j in (0, 1)],
                })

        messages = iter(market_messages())

        class Socket:
            def recv(self):
                try:
                    return next(messages)
                except StopIteration:
                    sent_all.set()
                    time.sleep(0.005)
                    raise websocket.WebSocketTimeoutException("offline") from None
            def send(self, _raw):
                pass
            def close(self):
                pass

        def next_frame(required, optional):
            assert isinstance(optional, _ScopedStatePipe)
            if not state_pipes:
                state_pipes.append(optional)
                # Force initial saturation, then let the writer advance
                # committed publication receipts while the reader continues.
                deadline = time.monotonic() + 2
                while not optional._awaiting_publication:
                    assert time.monotonic() < deadline, "initial overflow not reached"
                    time.sleep(0.001)
            if not sent_all.is_set():
                # Keep the original burst pressure deterministic without
                # deadlocking the newly required loss acknowledgment.
                time.sleep(0.005)
                return None
            return _next_source_frame(required, optional)

        def persist(_conn, *, session, frame_number, facts):
            persisted.extend((frame_number, x.exchange_sequence, x.exec_id) for x in facts)

        def publish(_conn, **kwargs):
            guard = kwargs["publication_commit_guard"]
            if not raced:
                # Force a new loss after the source loop's preliminary loss
                # drain. The real guard must reject a referenced LTC ticker.
                pipe = state_pipes[0]
                for i in range(pipe._limit + 1):
                    f = frame(_OTHER[1], i)
                    pipe.put_nowait((f[0], kwargs["source_session_id"], f[2], f[3]))
                raced.append(True)
                with guard({"inst-bybit-linear-ltcusdt": {"TICKER": {}}}):
                    raise AssertionError("unsafe source publication")
            with guard({}):
                publications.append(dict(kwargs.get("scoped_invalidated_after", {})))
            kwargs["publication_committed"](len(publications), kwargs["observed_at"], {})
            return len(publications)

        def stop():
            return len(persisted) >= 8 and bool(publications)

        with (
            patch.object(source, "r11_optional_original_frames_enabled", return_value=False),
            patch.object(source, "_closed_repair_windows", return_value=()),
            patch.object(source, "_connect_subscribe", return_value=(Socket(), [])),
            patch.object(source, "_next_source_frame", side_effect=next_frame),
            patch.object(source, "persist_compact_source_seconds"),
            patch.object(source, "persist_public_source_quality_events",
                         side_effect=lambda _c, **kw: quality.extend(kw["events"])),
            patch.object(source, "publish_market_source_second", side_effect=publish),
            patch.object(native, "_session_start"),
            patch.object(native, "_session_gap",
                         side_effect=lambda _c, _s, reason: gaps.append(reason)),
            patch.object(native, "_status"),
            patch.object(native, "_new_r09_postfill_mirror", return_value=None),
            patch.object(native, "_start_r09_postfill_broker", return_value=None),
            patch.object(native, "_stop_r09_postfill_broker"),
            patch.object(native, "_record_r09_postfill_message"),
            patch.object(native, "_persist_frame", side_effect=persist),
        ):
            source.run_source_union(
                Mock(), p90_symbols=p90, union=union, producer_release_commit="d" * 40,
                publish_seconds=True, should_stop=stop,
            )
        assert persisted == [(i + 1, i, f"trade-{i}-{j}") for i in range(4) for j in (0, 1)]
        assert raced == [True]
        assert gaps == ["OWNER_CONTROLLED_STOP"]
        assert any(("inst-bybit-linear-ltcusdt", "TICKER") in p for p in publications)
        assert any(
            {("inst-bybit-linear-aptusdt", "ORDERBOOK_50"),
             ("inst-bybit-linear-aptusdt", "TICKER")} <= set(p)
            for p in publications
        )
        assert {q.topic for q in quality if q.reason == "PUBLIC_SCOPED_STATE_QUEUE_OVERFLOW"} == {
            _BOOK[1], _TICKER[1], _OTHER[1],
        }

    def test_stalled_publication_fence_requires_durable_gap_before_reconnect(self):
        p90 = ("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT")
        manifest = json.loads((
            Path(__file__).resolve().parents[1]
            / "operations/monitoring/required_public_feeds.json"
        ).read_text())
        owners = {"ENTRY_P90", "EXIT_P90", "EXECUTION_P90", "POSITION"}
        union = parse_explicit_source_manifest(
            json.dumps([x for x in manifest if x["consumer_id"] in owners]),
            native_symbols=p90,
        )
        def run_case(gap_failure):
            commit_started = threading.Event()
            reader_timed_out = threading.Event()
            gaps = []
            stamp = int(datetime.now(UTC).timestamp() * 1000)
            message = json.dumps({
                "topic": _TICKER[1], "type": "delta", "ts": stamp,
                "data": {"symbol": "APTUSDT", "bid1Price": "99"},
            })

            class Socket:
                def recv(self):
                    assert commit_started.wait(2)
                    return message

                def send(self, _raw):
                    pass

                def close(self):
                    pass

            def stalled_publish(_conn, **kwargs):
                with kwargs["publication_commit_guard"]({}):
                    commit_started.set()
                    # Simulate a commit that cannot finish until the
                    # reader's real fence timeout has been reached.
                    assert reader_timed_out.wait(2)
                kwargs["publication_committed"](1, kwargs["observed_at"], {})
                return 1

            wait_for_stop = source._await_scoped_writer_stop

            def observed_watchdog(finished, signal=reader_timed_out, wait=wait_for_stop):
                signal.set()
                wait(finished)

            def session_gap(_conn, _session, reason, fail=gap_failure, recorded=gaps):
                recorded.append(reason)
                if fail:
                    raise RuntimeError("GAP commit unknown")

            with (
                patch.object(source, "_MAX_QUEUE", 10),
                patch.object(source, "_SCOPED_FENCE_WAIT_SECONDS", 0.05),
                patch.object(source, "_await_scoped_writer_stop",
                             side_effect=observed_watchdog),
                patch.object(source, "r11_optional_original_frames_enabled",
                             return_value=False),
                patch.object(source, "_closed_repair_windows", return_value=()),
                patch.object(source, "_connect_subscribe", return_value=(Socket(), [])),
                patch.object(source, "persist_compact_source_seconds"),
                patch.object(source, "persist_public_source_quality_events"),
                patch.object(source, "publish_market_source_second",
                             side_effect=stalled_publish),
                patch.object(native, "_session_start"),
                patch.object(native, "_session_gap", side_effect=session_gap),
                patch.object(native, "_status"),
                patch.object(native, "_new_r09_postfill_mirror", return_value=None),
                patch.object(native, "_start_r09_postfill_broker", return_value=None),
                patch.object(native, "_stop_r09_postfill_broker"),
                patch.object(native, "_persist_frame") as persist,
            ):
                expected = RuntimeError if gap_failure else native.NativeSourceInputUnverified
                reason = ("GAP commit unknown" if gap_failure
                          else "NATIVE_SOURCE_REQUIRED_LINEAR_RECONNECT_AFTER_GAP")
                with self.assertRaisesRegex(expected, reason):
                    source.run_source_union(
                        Mock(), p90_symbols=p90, union=union,
                        producer_release_commit="d" * 40,
                        publish_seconds=True,
                    )
                persist.assert_not_called()
            assert reader_timed_out.is_set()
            assert gaps == ["PUBLIC_LINEAR_TRANSPORT_FATAL_"
                            "PUBLIC_SCOPED_PUBLICATION_FENCE_TIMEOUT"]

        for gap_failure in (False, True):
            with self.subTest(gap_failure=gap_failure):
                run_case(gap_failure)
