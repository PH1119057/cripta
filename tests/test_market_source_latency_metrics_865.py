"""Measurement-only #865: preserve exact required FIFO and original failure semantics."""
from __future__ import annotations

import json
import queue
import threading
import time
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

import psycopg

from bybit_workbench.market_data.public_source_event_codec import (
    PublicSourceFrameInvalid,
    decode_bybit_public_frame,
)
from bybit_workbench.market_data.public_source_second_store import PublicSecondAccumulator
from operations.monitoring.market_source_latency_metrics import (
    Histogram,
    MeasuredQueue,
    ReportBudget,
    SourceLatencyMetrics,
    observe,
)
from operations.monitoring.native_public_trade_source import decode_native_trades
from operations.monitoring.public_market_source_union_capture import (
    _enqueue_source_frame,
    _linear_transport_failure_reason,
    _next_source_frame,
)

_BOOK = "orderbook.50.APTUSDT"
_TICKER = "tickers.APTUSDT"
_TRADE = "publicTrade.APTUSDT"
_TOPICS = tuple(("LINEAR", t) for t in (_BOOK, _TICKER, _TRADE))


def _frame(topic: str, index: int = 0):
    return ("LINEAR", "epoch", {"topic": topic, "data": [{"T": 1760000000000,
            "seq": index, "i": str(index)}]}, datetime.now(UTC))


class MarketSourceLatencyTests(unittest.TestCase):
    def test_existing_fifo_saturation_is_not_hidden_by_instrumentation(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        required = MeasuredQueue(8192, "required", probe)
        optional = MeasuredQueue(8192, "optional", probe)
        for i in range(8192):
            frame = _frame(_BOOK if i % 2 == 0 else _TICKER, i)
            stamp = (time.monotonic_ns(), time.monotonic_ns(), time.time_ns())
            probe.receive(frame[0], frame[2]["topic"], frame[2], stamp)
            required.prepare(frame, stamp)
            try:
                assert _enqueue_source_frame(required, optional, frame, required=True)
            finally:
                required.finish(frame)
        trade = _frame(_TRADE)
        probe.receive(trade[0], _TRADE, trade[2], None)
        required.prepare(trade, None)
        try:
            with self.assertRaises(queue.Full) as failure:
                _enqueue_source_frame(required, optional, trade, required=True)
            assert (
                _linear_transport_failure_reason(failure.exception)
                == "PUBLIC_LINEAR_TRANSPORT_FATAL_FULL"
            )
        finally:
            required.finish(trade)
        assert required.qsize() == 8192
        assert _next_source_frame(required, optional)[2]["topic"] == _BOOK
        report = probe.snapshot()
        assert report["queues"]["required"] == {"depth": 8191, "high_water": 8192}
        assert report["topics"]["LINEAR:" + _TRADE]["enqueue_failed"] == 1
        assert report["topics"]["LINEAR:" + _BOOK]["dequeued"] == 1
        assert not required._pending
        assert len(required._queued) == required.qsize()


    def test_interleaving_native_identity_and_fifo_unchanged(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        required = MeasuredQueue(32, "required", probe)
        optional = MeasuredQueue(32, "optional", probe)
        expected = [_frame(t, i) for i, t in enumerate((_BOOK, _TRADE, _TICKER, _TRADE))]
        for frame in expected:
            stamp = (time.monotonic_ns(), time.monotonic_ns(), time.time_ns())
            probe.receive(frame[0], frame[2]["topic"], frame[2], stamp)
            required.prepare(frame, stamp)
            try:
                assert _enqueue_source_frame(required, optional, frame, required=True)
            finally:
                required.finish(frame)
        for frame in expected:
            assert _next_source_frame(required, optional) is frame
        report = probe.snapshot()
        trades = report["topics"]["LINEAR:" + _TRADE]
        assert trades["received"] == trades["enqueued"] == trades["dequeued"] == 2
        assert trades["trade_rows_per_trade_frame"] == 1
        assert trades["queue_wait"]["n"] == 2
        assert trades["recv_to_decode"]["n"] == 2
        assert trades["decode_to_enqueue"]["n"] == 2
        assert trades["recv_to_dequeue"]["n"] == 2
        assert trades["provider_wall_delta_first_trade"]["n"] == 2
        assert not required._pending and not required._queued
        assert probe.snapshot()["topics"] == {}


    def test_early_and_stage_measurement_are_bounded_and_non_mutating(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        item = _frame(_TRADE)[2]
        stamp = (10, 20, 30)
        probe.remember_early(item, stamp)
        assert probe.take_early(item) == stamp
        assert probe.take_early(item) is None
        original = {"seq": 9, "exec_id": "same"}
        with probe.stage("native_transaction"):
            result = original
        assert result is original
        with self.assertRaisesRegex(ValueError, "original"), probe.stage("publication_commit"):
            raise ValueError("original")
        report = probe.snapshot()
        assert report["stages"]["native_transaction"]["success"] == 1
        assert report["stages"]["publication_commit"]["failed"] == 1
        disabled = SourceLatencyMetrics(_TOPICS, enabled=False)
        with disabled.stage("native_transaction"):
            result = original
        assert result is original
        assert disabled.snapshot()["stages"] == {}
        hist = Histogram()
        for value in (-1, 100, 200000, 30_000_000_001):
            hist.add(value)
        result = hist.summary()
        assert result["negative"] == 1 and result["n"] == 3
        assert result["p99_ms_upper"] == result["max_ms"]

    def test_concurrent_mixed_fifo_preserves_native_identity_and_metrics(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        required = MeasuredQueue(512, "required", probe)
        optional = MeasuredQueue(512, "optional", probe)
        expected = [_frame((_BOOK, _TICKER, _TRADE)[i % 3], i) for i in range(2048)]
        errors = []
        received = []

        def producer():
            try:
                for frame in expected:
                    stamp = (time.monotonic_ns(), time.monotonic_ns(), time.time_ns())
                    probe.receive(frame[0], frame[2]["topic"], frame[2], stamp)
                    required.prepare(frame, stamp)
                    try:
                        assert _enqueue_source_frame(required, optional, frame, required=True)
                    finally:
                        required.finish(frame)
            except Exception as exc:
                errors.append(exc)

        def consumer():
            try:
                for _ in expected:
                    received.append(required.get(timeout=3))
            except Exception as exc:
                errors.append(exc)

        reader = threading.Thread(target=producer, daemon=True)
        writer = threading.Thread(target=consumer, daemon=True)
        writer.start()
        reader.start()
        reader.join(8)
        writer.join(8)
        assert not reader.is_alive() and not writer.is_alive() and not errors
        assert all(x is y for x, y in zip(expected, received, strict=True))
        assert len(received) == len(expected)
        report = probe.snapshot()
        assert sum(x["received"] for x in report["topics"].values()) == len(expected)
        assert sum(x["dequeued"] for x in report["topics"].values()) == len(expected)
        assert not required._queued and not required._pending
        assert report["queues"]["required"]["depth"] == 0
        assert report["queues"]["required"]["high_water"] <= 512

    def test_same_object_enqueue_twice_preserves_queue_api(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        required = MeasuredQueue(2, "required", probe)
        frame = _frame(_TRADE)
        required.put_nowait(frame)
        required.put_nowait(frame)
        assert required.get_nowait() is frame
        assert required.get_nowait() is frame
        assert not required._queued

    def test_scoped_recovery_primitives_never_forge_book_or_native_trade(self):
        # Existing contracts, NOT a new queue routing or live recovery implementation.
        symbol = "APTUSDT"
        instrument = "inst-bybit-linear-aptusdt"
        at = datetime(2026, 11, 28, 17, 0, 0, tzinfo=UTC)
        aggregate = PublicSecondAccumulator(session="a" * 32)

        def message(topic, data, now, typ="snapshot"):
            return {"topic": topic, "data": data,
                    "ts": int(now.timestamp() * 1000), "type": typ}

        def accept(topic, data, now, typ="snapshot"):
            frame = message(topic, data, now, typ)
            for fact in decode_bybit_public_frame(
                frame, product="LINEAR", allowed_symbols=frozenset({symbol}),
                received_at=now,
            ):
                aggregate.accept(fact, received_at=now)

        accept(_TICKER, {"symbol": symbol, "lastPrice": "10",
                         "bid1Price": "9.9", "ask1Price": "10.1", "markPrice": "10"}, at)
        accept(_BOOK, {"s": symbol, "u": 2, "seq": 20,
                       "b": [["9.9", "2"]], "a": [["10.1", "2"]]}, at)
        later = at + timedelta(seconds=1)
        aggregate.mark_committed(aggregate.ready_seconds(before=later))

        # Losing an arbitrary book delta requires invalidation and a new snapshot,
        # never treating the latest delta as a self-contained book.
        aggregate.invalidate_book(instrument)
        with self.assertRaisesRegex(
            PublicSourceFrameInvalid, "PUBLIC_BOOK_DELTA_WITHOUT_SNAPSHOT",
        ):
            accept(_BOOK, {"s": symbol, "u": 4, "seq": 22,
                           "b": [["9.9", "3"]], "a": []}, later, "delta")

        # Scope invalidation preserves unrelated ticker fields with original clocks.
        accept(_TICKER, {"symbol": symbol, "bid1Price": "9.95"}, later, "delta")
        native = message(_TRADE, [
            {"s": symbol, "seq": 50, "i": exec_id,
             "T": int(later.timestamp() * 1000), "p": "10", "v": "1", "S": "Buy"}
            for exec_id in ("distinct-a", "distinct-b")
        ], later)
        facts = decode_native_trades(native, symbols=frozenset({symbol}), release="b" * 40)
        assert [(f.exchange_sequence, f.exec_id) for f in facts] == [
            (50, "distinct-a"), (50, "distinct-b"),
        ]
        accept(_TRADE, native["data"], later)
        row = aggregate.ready_seconds(before=later + timedelta(seconds=1))[0]
        assert row["book"] is None
        assert row["trade_count"] == 2
        assert row["ticker"]["ask1Price"] == "10.1"
        assert row["ticker_field_times"]["ask1Price"] == at.isoformat()
        assert row["ticker_field_times"]["bid1Price"] == later.isoformat()

        # Lost ticker deltas cannot be silently coalesced to fresh bid AND ask.
        last = later + timedelta(seconds=1)
        aggregate.mark_committed(aggregate.ready_seconds(before=last))
        aggregate.invalidate_ticker(instrument)
        accept(_TICKER, {"symbol": symbol, "bid1Price": "9.96"}, last, "delta")
        accept(_BOOK, {"s": symbol, "u": 7, "seq": 30,
                       "b": [["9.96", "2"]], "a": [["10.1", "2"]]}, last)
        row = aggregate.ready_seconds(before=last + timedelta(seconds=1))[0]
        assert row["ticker"] == {"bid1Price": "9.96"}
        assert row["book"]["best_bid"] == "9.96"

    def test_post_commit_metrics_failure_never_changes_success(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        connection = Mock()
        connection.commit.return_value = "committed"
        with (
            patch.object(Histogram, "add", side_effect=RuntimeError("diagnostic")),
            probe.stage("native_transaction"),
        ):
            result = connection.commit()
        assert result == "committed"
        connection.commit.assert_called_once_with()
        assert not probe.enabled and probe.metrics_internal_errors == 1

    def test_original_exception_identity_preserved(self):
        for original in (psycopg.OperationalError("original-db"),
                         PublicSourceFrameInvalid("original-decoder")):
            probe = SourceLatencyMetrics(_TOPICS, enabled=True)
            with (
                patch.object(probe, "record_stage", side_effect=RuntimeError("diagnostic")),
                self.assertRaises(type(original)) as caught,
                probe.stage("native_transaction"),
            ):
                raise original
            assert caught.exception is original
            assert not probe.enabled and probe.metrics_internal_errors == 1

    def test_queue_fault_injection_keeps_counters_fifo_and_full(self):
        for method in ("enqueued", "dequeued", "enqueue_failed"):
            with self.subTest(method=method):
                probe = SourceLatencyMetrics(_TOPICS, enabled=True)
                q = MeasuredQueue(1, "required", probe)
                first, second = _frame(_TRADE, 1), _frame(_TRADE, 2)
                with patch.object(probe, method, side_effect=RuntimeError("diagnostic")):
                    q.prepare(first, None)
                    q.put_nowait(first)
                    q.finish(first)
                    assert q.qsize() == 1 and q.unfinished_tasks == 1
                    q.prepare(second, None)
                    try:
                        with self.assertRaises(queue.Full):
                            q.put_nowait(second)
                    finally:
                        q.finish(second)
                    assert q.get_nowait() is first
                    q.task_done()
                    assert q.unfinished_tasks == 0 and q.empty()
                    q.put_nowait(second)
                    assert q.get_nowait() is second
                    q.task_done()
                assert not probe.enabled and probe.metrics_internal_errors == 1

    def test_receive_and_histogram_faults_disable_only_metrics(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        frame = _frame(_TRADE)
        with patch.object(Histogram, "add", side_effect=RuntimeError("diagnostic")):
            observe(probe, probe.receive, frame[0], _TRADE, frame[2], (1, 2, 3))
        assert not probe.enabled and probe.metrics_internal_errors == 1
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        with patch.object(probe, "receive", side_effect=RuntimeError("diagnostic")):
            observe(probe, probe.receive, frame[0], _TRADE, frame[2], None)
        assert not probe.enabled and probe.metrics_internal_errors == 1

    def test_final_full_report_and_provenance(self):
        probe = SourceLatencyMetrics(
            _TOPICS, enabled=True, producer_release_commit="a" * 40,
            source_profile="P90_MINIMAL", manifest_sha256="b" * 64,
        )
        q = MeasuredQueue(1, "required", probe)
        q.put_nowait(_frame(_BOOK))
        trade = _frame(_TRADE)
        q.prepare(trade, None)
        try:
            with self.assertRaises(queue.Full):
                q.put_nowait(trade)
        finally:
            q.finish(trade)
        reports = []
        with patch.object(probe, "_write_report", side_effect=reports.append):
            emitter = probe.start_emitter("c" * 32)
            probe.finish_report(emitter, "PUBLIC_LINEAR_TRANSPORT_FATAL_FULL")
            emitter.join(timeout=1)
        assert not emitter.is_alive()
        report = json.loads(reports[0])
        assert report["final_reason"] == "PUBLIC_LINEAR_TRANSPORT_FATAL_FULL"
        assert report["queues"]["required"]["high_water"] == 1
        assert report["topics"]["LINEAR:" + _TRADE]["enqueue_failed"] == 1
        assert report["producer_release_commit"] == "a" * 40
        assert report["manifest_sha256"] == "b" * 64
        assert report["source_session_id"] == "c" * 32
        assert report["source_profile"] == "P90_MINIMAL"
        assert report["window_sequence"] == 1
        assert report["window_end_monotonic_ns"] >= report["window_start_monotonic_ns"]

    def test_snapshot_and_emitter_failure_cannot_escape(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        with patch.object(probe, "snapshot", side_effect=RuntimeError("snapshot")):
            reports = []
            with patch.object(probe, "_write_report", side_effect=reports.append):
                assert not probe._emit("CLEAN_STOP")
            report = json.loads(reports[0])
            assert report["measurement_valid"] is False
            assert report["metrics_internal_errors"] == 1
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        with patch.object(probe, "_write_report", side_effect=OSError("sink")):
            assert not probe._emit("WRITER_EXCEPTION:ValueError")
        assert not probe.enabled and probe.metrics_internal_errors == 1

    def test_final_report_clean_stop_transport_and_writer_exception(self):
        for reason in ("CLEAN_STOP", "PUBLIC_LINEAR_TRANSPORT_FATAL_TIMEOUTERROR",
                       "WRITER_EXCEPTION:ValueError"):
            with self.subTest(reason=reason):
                probe = SourceLatencyMetrics(_TOPICS, enabled=True)
                reports = []
                with patch.object(probe, "_write_report", side_effect=reports.append):
                    emitter = probe.start_emitter("a" * 32)
                    probe.finish_report(emitter, reason)
                    emitter.join(timeout=1)
                assert not emitter.is_alive()
                assert json.loads(reports[0])["final_reason"] == reason

    def test_blocked_diagnostic_sink_does_not_delay_source_finalization(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        release = threading.Event()
        entered = threading.Event()

        def blocked_sink(_payload):
            entered.set()
            release.wait(2)

        with patch.object(probe, "_write_report", side_effect=blocked_sink):
            emitter = probe.start_emitter("a" * 32)
            try:
                started = time.monotonic()
                probe.finish_report(emitter, "CLEAN_STOP")
                assert time.monotonic() - started < 0.5
                assert entered.wait(0.5)
            finally:
                release.set()
                emitter.join(timeout=1)
        assert not emitter.is_alive()

    def test_shared_report_budget_limits_output_across_sessions(self):
        budget = ReportBudget()
        budget.remaining = 2
        reports = []
        first = SourceLatencyMetrics(_TOPICS, enabled=True, budget=budget)
        second = SourceLatencyMetrics(_TOPICS, enabled=True, budget=budget)
        with patch.object(first, "_write_report", side_effect=reports.append):
            assert not first._emit("CLEAN_STOP")
        with patch.object(second, "_write_report", side_effect=reports.append):
            assert not second._emit(None)
            assert not second._emit("CLEAN_STOP")
        assert len(reports) == 2
        assert json.loads(reports[-1])["final_reason"] == "MEASUREMENT_REPORT_BUDGET"
        assert budget.remaining == 0

    def test_pre_ack_fault_still_reports_invalid_measurement(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        with patch.object(probe, "clock", side_effect=OSError("clock")):
            assert observe(probe, probe.clock) is None
        reports = []
        with patch.object(probe, "_write_report", side_effect=reports.append):
            emitter = probe.start_emitter("a" * 32)
            assert emitter is not None
            probe.finish_report(emitter, "CLEAN_STOP")
            emitter.join(timeout=1)
        report = json.loads(reports[0])
        assert report["measurement_valid"] is False
        assert report["metrics_internal_errors"] == 1

    def test_final_terminal_counters_survive_periodic_window_swap(self):
        probe = SourceLatencyMetrics(_TOPICS, enabled=True)
        q = MeasuredQueue(1, "required", probe)
        q.put_nowait(_frame(_BOOK))
        trade = _frame(_TRADE)
        q.prepare(trade, None)
        try:
            with self.assertRaises(queue.Full):
                q.put_nowait(trade)
        finally:
            q.finish(trade)
        prior = probe.snapshot()
        assert prior["topics"]["LINEAR:" + _TRADE]["enqueue_failed"] == 1
        q.get_nowait()
        q.task_done()
        reports = []
        with patch.object(probe, "_write_report", side_effect=reports.append):
            emitter = probe.start_emitter("a" * 32)
            assert emitter is not None
            probe.finish_report(emitter, "PUBLIC_LINEAR_TRANSPORT_FATAL_FULL")
            emitter.join(timeout=1)
        final = json.loads(reports[0])
        assert final["window_sequence"] == 2
        assert final["session_queue_high_water"]["required"] == 1
        assert final["session_enqueue_failed"]["LINEAR:" + _TRADE] == 1
