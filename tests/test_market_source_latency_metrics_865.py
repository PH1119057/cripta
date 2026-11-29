"""Measurement-only #865: preserve exact required FIFO and original failure semantics."""
from __future__ import annotations

import queue
import threading
import time
import unittest
from datetime import UTC, datetime

from operations.monitoring.market_source_latency_metrics import (
    Histogram,
    MeasuredQueue,
    SourceLatencyMetrics,
)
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
            assert _linear_transport_failure_reason(failure.exception) == "PUBLIC_LINEAR_TRANSPORT_FATAL_FULL"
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
        assert probe.timed("native_transaction", lambda: original) is original
        with self.assertRaisesRegex(ValueError, "original"):
            probe.timed("publication_commit", lambda: (_ for _ in ()).throw(ValueError("original")))
        report = probe.snapshot()
        assert report["stages"]["native_transaction"]["success"] == 1
        assert report["stages"]["publication_commit"]["failed"] == 1
        disabled = SourceLatencyMetrics(_TOPICS, enabled=False)
        assert disabled.timed("native_transaction", lambda: original) is original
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
