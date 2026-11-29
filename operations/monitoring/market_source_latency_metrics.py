"""Opt-in bounded public MarketSource timing. No database, transport or trade authority."""
from __future__ import annotations

import hashlib
import json
import os
import queue
import threading
import time
from bisect import bisect_left
from collections import deque
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

Frame = tuple[str, str, dict[str, object], datetime]
Stamp = tuple[int, int, int]  # receive monotonic, decoded monotonic, receive wall
_LIMITS = (100_000, 500_000, 1_000_000, 2_000_000, 5_000_000, 10_000_000,
           25_000_000, 50_000_000, 100_000_000, 250_000_000, 500_000_000,
           1_000_000_000, 2_000_000_000, 5_000_000_000, 10_000_000_000,
           30_000_000_000, 60_000_000_000, 120_000_000_000)
_MAX_TOPICS = 256
_MAX_EARLY = 16384
_INTERVAL = 30.0
_MAX_SECONDS = 600
_MAX_REPORTS = 21
_MAX_REPORT_BYTES = 32768
_FINAL_JOIN_SECONDS = 0.05
_NO_STAGE = nullcontext()


class ReportBudget:
    """Bounded across source sessions in one process; restart needs external deadline."""

    def __init__(self) -> None:
        self.deadline_ns: int | None = None
        self.remaining = _MAX_REPORTS
        self.lock = threading.Lock()
        self.sink_lock = threading.Lock()

    def start(self) -> int:
        with self.lock:
            if self.deadline_ns is None:
                self.deadline_ns = time.monotonic_ns() + _MAX_SECONDS * 1_000_000_000
            return self.deadline_ns

    def reserve(self) -> bool:
        with self.lock:
            if self.remaining <= 0:
                return False
            self.remaining -= 1
            return True


_PROCESS_BUDGET = ReportBudget()


def observe(metrics: Any, call: Callable[..., Any], *args: Any) -> Any:
    """Diagnostic-only boundary: NEVER pass a market/DB operation here."""
    if not metrics.enabled:
        return None
    try:
        if time.monotonic_ns() >= metrics._deadline_ns:
            metrics.enabled = False
            return None
        return call(*args)
    except Exception:
        metrics.disable()
        return None


class DisabledMetrics:
    enabled = False
    metrics_internal_errors = 0

    def stage(self, _name: str):
        return _NO_STAGE

    def start_emitter(self, _session: str) -> None:
        return None

    def finish_report(self, _emitter: object, _reason: str) -> None:
        pass

    @staticmethod
    def clock():
        return None

    @staticmethod
    def stamp(_clock):
        return None

    @staticmethod
    def receive(*_args):
        return None

    @staticmethod
    def record_stage(*_args):
        return None


class Stage:
    def __init__(self, metrics: SourceLatencyMetrics, name: str) -> None:
        self.metrics, self.name = metrics, name
        self.started: int | None = None

    def __enter__(self) -> None:
        self.started = observe(self.metrics, time.monotonic_ns)

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        if self.started is not None:
            observe(self.metrics, self.metrics.record_stage, self.name,
                    self.started, exc_type is None)
        return False


def make_metrics(union: Any, *, enabled: bool, producer_release_commit: str,
                 manifest_bytes: bytes | None, closed_only: bool,
                 publish_seconds: bool):
    if not enabled:
        return DisabledMetrics()
    try:
        deadline = _PROCESS_BUDGET.start()
        if time.monotonic_ns() >= deadline or _PROCESS_BUDGET.remaining <= 0:
            return DisabledMetrics()
        topics = tuple((x.product, x.dataset_topic) for x in union.websocket_topics)
        minimal_topics = {
            ("LINEAR", prefix + symbol)
            for symbol in ("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT")
            for prefix in ("kline.1.", "kline.5.", "kline.15.",
                           "orderbook.50.", "tickers.", "publicTrade.")
        }
        minimal = (not closed_only and publish_seconds and set(topics) == minimal_topics
                   and union.consumer_requirements == 55 and not union.rest_inputs
                   and all(x.product == "LINEAR" and x.required
                           for x in union.websocket_topics))
        profile = ("P90_MINIMAL" if minimal else
                   "CLOSED_ONLY" if closed_only else "EXPLICIT_UNION")
        return SourceLatencyMetrics(
            topics, enabled=True, producer_release_commit=producer_release_commit,
            source_profile=profile,
            manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest()
            if manifest_bytes is not None else None,
            budget=_PROCESS_BUDGET,
        )
    except Exception:
        disabled = DisabledMetrics()
        disabled.metrics_internal_errors = 1
        return disabled


@dataclass
class Histogram:
    """Fixed bins; quantiles are upper bounds, max is exact; negative clock samples separate."""
    bins: list[int] = field(default_factory=lambda: [0] * (len(_LIMITS) + 1))
    maximum: int = 0
    negative: int = 0

    def add(self, ns: int) -> None:
        if ns < 0:
            self.negative += 1
            return
        self.bins[bisect_left(_LIMITS, ns)] += 1
        self.maximum = max(self.maximum, ns)

    def summary(self) -> dict[str, int | float | None]:
        count = sum(self.bins)

        def percentile(numerator: int) -> float | None:
            if count == 0:
                return None
            target = (count * numerator + 99) // 100
            total = 0
            for i, value in enumerate(self.bins):
                total += value
                if total >= target:
                    return round(min(self.maximum, _LIMITS[i] if i < len(_LIMITS)
                                     else self.maximum) / 1e6, 3)
            return None

        return {"n": count, "negative": self.negative, "p50_ms_upper": percentile(50),
                "p95_ms_upper": percentile(95), "p99_ms_upper": percentile(99),
                "max_ms": round(self.maximum / 1e6, 3) if count else None}


@dataclass
class TopicStats:
    received: int = 0
    enqueued: int = 0
    dequeued: int = 0
    enqueue_failed: int = 0
    trades: int = 0
    trade_frames: int = 0
    timing_missing: int = 0
    recv_decode: Histogram = field(default_factory=Histogram)
    decode_enqueue: Histogram = field(default_factory=Histogram)
    queue_wait: Histogram = field(default_factory=Histogram)
    recv_dequeue: Histogram = field(default_factory=Histogram)
    provider_wall: Histogram = field(default_factory=Histogram)


@dataclass
class StageStats:
    duration: Histogram = field(default_factory=Histogram)
    success: int = 0
    failed: int = 0


class SourceLatencyMetrics:
    """Only declared topics; aggregate counters/histograms; no retained market payloads."""

    def __init__(self, topics: Iterable[tuple[str, str]], *, enabled: bool,
                 producer_release_commit: str = "", source_profile: str = "TEST",
                 manifest_sha256: str | None = None,
                 budget: ReportBudget | None = None) -> None:
        self.enabled = enabled
        self.metrics_internal_errors = 0
        self._producer_commit = producer_release_commit
        self._source_profile = source_profile
        self._manifest_sha256 = manifest_sha256
        self._budget = budget if budget is not None else ReportBudget()
        self._deadline_ns = self._budget.start() if enabled else 0
        self._window_sequence = 0
        self._final = threading.Event()
        self._final_reason = "CLEAN_STOP"
        self._session = ""
        self._known = frozenset(sorted(set(topics))[:_MAX_TOPICS])
        self._lock = threading.Lock()
        self._start_ns = time.monotonic_ns()
        self._topics: dict[str, TopicStats] = {}
        self._stages: dict[str, StageStats] = {}
        self._depth: dict[str, tuple[int, int]] = {}
        self._session_high_water: dict[str, int] = {}
        self._session_enqueue_failed: dict[str, int] = {}
        self._early: dict[int, Stamp] = {}

    def disable(self) -> None:
        # No lock, I/O or histogram on the last-resort error path.
        self.enabled = False
        self.metrics_internal_errors += 1

    @staticmethod
    def clock() -> tuple[int, int]:
        return time.monotonic_ns(), time.time_ns()

    @staticmethod
    def stamp(clock: tuple[int, int] | None) -> Stamp | None:
        if clock is None:
            return None
        return clock[0], time.monotonic_ns(), clock[1]

    def _key(self, product: str, topic: str) -> str:
        return product + ":" + topic if (product, topic) in self._known else "OTHER"

    def _topic_stats(self, key: str) -> TopicStats:
        stat = self._topics.get(key)
        if stat is None:
            stat = TopicStats()
            self._topics[key] = stat
        return stat

    def remember_early(self, item: dict[str, object], stamp: Stamp | None) -> None:
        with self._lock:
            if stamp is not None and len(self._early) < _MAX_EARLY:
                self._early[id(item)] = stamp

    def take_early(self, item: dict[str, object]) -> Stamp | None:
        with self._lock:
            return self._early.pop(id(item), None)

    def receive(self, product: str, topic: str, item: dict[str, object],
                stamp: Stamp | None) -> None:
        """T0 uses wall clock and one original trade timestamp per frame, not monotonic."""
        if not self.enabled:
            return
        data = item.get("data")
        native = topic.startswith("publicTrade.") and isinstance(data, list)
        with self._lock:
            stat = self._topic_stats(self._key(product, topic))
            stat.received += 1
            if native and isinstance(data, list):
                stat.trades += len(data)
                stat.trade_frames += 1
            if stamp is None:
                stat.timing_missing += 1
                return
            recv_ns, decoded_ns, wall_ns = stamp
            stat.recv_decode.add(decoded_ns - recv_ns)
            if native and isinstance(data, list) and data and isinstance(data[0], dict):
                value = data[0].get("T")
                if type(value) is int and 946684800000 <= value <= 4102444800000:
                    stat.provider_wall.add(wall_ns - value * 1_000_000)

    def enqueued(self, name: str, key: str, stamp: Stamp | None,
                 now_ns: int, depth: int) -> None:
        with self._lock:
            stat = self._topic_stats(key)
            stat.enqueued += 1
            if stamp is not None:
                stat.decode_enqueue.add(now_ns - stamp[1])
            _, peak = self._depth.get(name, (0, 0))
            self._depth[name] = (depth, max(peak, depth))
            self._session_high_water[name] = max(self._session_high_water.get(name, 0), depth)

    def dequeued(self, name: str, key: str, stamp: Stamp | None,
                 enqueued_ns: int, now_ns: int, depth: int) -> None:
        with self._lock:
            stat = self._topic_stats(key)
            stat.dequeued += 1
            stat.queue_wait.add(now_ns - enqueued_ns)
            if stamp is not None:
                stat.recv_dequeue.add(now_ns - stamp[0])
            _, peak = self._depth.get(name, (0, 0))
            self._depth[name] = (depth, max(peak, depth))
            self._session_high_water[name] = max(self._session_high_water.get(name, 0), depth)

    def enqueue_failed(self, key: str) -> None:
        with self._lock:
            self._topic_stats(key).enqueue_failed += 1
            self._session_enqueue_failed[key] = self._session_enqueue_failed.get(key, 0) + 1

    def stage(self, name: str):
        if self.enabled:
            try:
                return Stage(self, name)
            except Exception:
                self.disable()
        return _NO_STAGE

    def record_stage(self, stage: str, started: int, ok: bool) -> None:
        elapsed = time.monotonic_ns() - started
        with self._lock:
            stat = self._stages.get(stage)
            if stat is None:
                stat = StageStats()
                self._stages[stage] = stat
            stat.duration.add(elapsed)
            if ok:
                stat.success += 1
            else:
                stat.failed += 1

    def snapshot(self, *, final_reason: str | None = None) -> dict[str, object]:
        """Swap windows under the lock; summarize outside the hot path."""
        with self._lock:
            now = time.monotonic_ns()
            start = self._start_ns
            elapsed = max((now - start) / 1e9, 1e-9)
            self._window_sequence += 1
            sequence = self._window_sequence
            topics, stages, depth = self._topics, self._stages, self._depth
            session_high_water = dict(self._session_high_water)
            session_enqueue_failed = dict(self._session_enqueue_failed)
            self._topics, self._stages = {}, {}
            self._depth = {k: (v[0], v[0]) for k, v in depth.items()}
            self._start_ns = now
        return {
            "schema": "MARKET_SOURCE_LATENCY_V2",
            "source_session_id": self._session,
            "producer_release_commit": self._producer_commit,
            "source_profile": self._source_profile,
            "source_profile_basis": "effective_manifest_shape",
            "manifest_sha256": self._manifest_sha256,
            "window_sequence": sequence,
            "window_start_monotonic_ns": start,
            "window_end_monotonic_ns": now,
            "final_reason": final_reason,
            "metrics_internal_errors": self.metrics_internal_errors,
            "measurement_valid": self.metrics_internal_errors == 0,
            "window_seconds": round(elapsed, 3),
            "session_queue_high_water": session_high_water,
            "session_enqueue_failed": session_enqueue_failed,
            "topics": {key: {
                "received": s.received, "enqueued": s.enqueued, "dequeued": s.dequeued,
                "enqueue_failed": s.enqueue_failed, "timing_missing": s.timing_missing,
                "input_frames_sec": round(s.received / elapsed, 3),
                "dequeue_frames_sec": round(s.dequeued / elapsed, 3),
                "trade_rows_per_trade_frame": round(s.trades / s.trade_frames, 3)
                if s.trade_frames else None,
                "recv_to_decode": s.recv_decode.summary(),
                "decode_to_enqueue": s.decode_enqueue.summary(),
                "queue_wait": s.queue_wait.summary(),
                "recv_to_dequeue": s.recv_dequeue.summary(),
                "provider_wall_delta_first_trade": s.provider_wall.summary(),
            } for key, s in topics.items()},
            "queues": {key: {"depth": v[0], "high_water": v[1]}
                       for key, v in depth.items()},
            "stages": {key: {"success": s.success, "failed": s.failed,
                              "duration": s.duration.summary()} for key, s in stages.items()},
        }

    def start_emitter(self, session: str) -> threading.Thread | None:
        # Even a pre-ACK measurement failure may still emit an invalid report.
        self._session = session
        try:
            thread = threading.Thread(target=self.emit_loop, daemon=True)
            thread.start()
            return thread
        except Exception:
            self.disable()
            return None

    def finish_report(self, emitter: threading.Thread | None, reason: str) -> None:
        try:
            self._final_reason = reason[:127]
            self._final.set()
            if emitter is not None:
                emitter.join(timeout=_FINAL_JOIN_SECONDS)
        except Exception:
            self.disable()

    def _invalid_report(self, reason: str) -> dict[str, object]:
        return {
            "schema": "MARKET_SOURCE_LATENCY_V2",
            "source_session_id": self._session,
            "producer_release_commit": self._producer_commit,
            "source_profile": self._source_profile,
            "manifest_sha256": self._manifest_sha256,
            "window_sequence": self._window_sequence,
            "window_start_monotonic_ns": self._start_ns,
            "window_end_monotonic_ns": time.monotonic_ns(),
            "metrics_internal_errors": self.metrics_internal_errors,
            "measurement_valid": False,
            "final_reason": reason,
        }

    def _write_report(self, payload: str) -> None:
        # No Python buffered stdout lock in a daemon during process shutdown.
        # A blocked sink cannot accumulate one blocked thread per reconnect.
        data = (payload + "\n").encode("utf-8")
        if not self._budget.sink_lock.acquire(blocking=False):
            raise OSError("DIAGNOSTIC_SINK_BUSY")
        try:
            if os.write(1, data) != len(data):
                raise OSError("DIAGNOSTIC_SINK_PARTIAL_WRITE")
        finally:
            self._budget.sink_lock.release()

    def _emit(self, reason: str | None) -> bool:
        try:
            if not self._budget.reserve():
                self.enabled = False
                return False
            # The last report must close measurement, even across reconnects.
            if reason is None and self._budget.remaining == 0:
                reason = "MEASUREMENT_REPORT_BUDGET"
            try:
                report = self.snapshot(final_reason=reason)
            except Exception:
                self.disable()
                report = self._invalid_report(reason or "SNAPSHOT_FAILED")
            payload = json.dumps(report, separators=(",", ":"))
            if len(payload.encode("utf-8")) + 1 > _MAX_REPORT_BYTES:
                self.disable()
                payload = json.dumps(self._invalid_report("REPORT_SIZE_LIMIT"),
                                     separators=(",", ":"))
            self._write_report(payload)
            if reason is not None:
                self.enabled = False
                return False
            return True
        except Exception:
            self.disable()
            return False

    def emit_loop(self) -> None:
        """Sink I/O outside the writer; final signal independent of transport done."""
        try:
            while True:
                remaining = (self._deadline_ns - time.monotonic_ns()) / 1e9
                if self._final.wait(max(0.0, min(_INTERVAL, remaining))):
                    self._emit(self._final_reason)
                    return
                if remaining <= _INTERVAL:
                    self._emit("MEASUREMENT_DEADLINE")
                    self.enabled = False
                    return
                if not self._emit(None):
                    return
        except Exception:
            self.disable()


class MeasuredQueue(queue.Queue[Frame]):
    """Preserve Queue put/get/Full semantics. Timestamp actual _put/_get under mutex."""

    def __init__(self, capacity: int, name: str, metrics: SourceLatencyMetrics) -> None:
        super().__init__(maxsize=capacity)
        self._name = name
        self._metrics = metrics
        self._pending: dict[int, Stamp | None] = {}
        self._queued: deque[tuple[Stamp | None, int]] = deque()

    def prepare(self, frame: Frame, stamp: Stamp | None) -> None:
        if not self._metrics.enabled:
            return
        try:
            with self.mutex:
                self._pending[id(frame)] = stamp
        except Exception:
            self._metrics.disable()

    def finish(self, frame: Frame) -> None:
        if not self._metrics.enabled:
            return
        try:
            with self.mutex:
                if id(frame) in self._pending:
                    del self._pending[id(frame)]
                    self._metrics.enqueue_failed(self._frame_key(frame))
        except Exception:
            self._metrics.disable()

    def _frame_key(self, frame: Frame) -> str:
        return self._metrics._key(frame[0], str(frame[2].get("topic") or ""))

    def _put(self, item: Frame) -> None:
        super()._put(item)
        if self._metrics.enabled:
            try:
                now = time.monotonic_ns()
                stamp = self._pending.pop(id(item), None)
                self._queued.append((stamp, now))
                self._metrics.enqueued(self._name, self._frame_key(item), stamp, now,
                                       self._qsize())
            except Exception:
                self._metrics.disable()

    def _get(self) -> Frame:
        item = super()._get()
        if self._metrics.enabled:
            try:
                now = time.monotonic_ns()
                stamp, enqueued_ns = self._queued.popleft()
                self._metrics.dequeued(self._name, self._frame_key(item), stamp,
                                       enqueued_ns, now, self._qsize())
            except Exception:
                self._metrics.disable()
        return item


def make_queue(capacity: int, name: str, metrics: Any) -> queue.Queue[Frame]:
    if metrics.enabled:
        try:
            return MeasuredQueue(capacity, name, metrics)
        except Exception:
            metrics.disable()
    return queue.Queue(maxsize=capacity)
