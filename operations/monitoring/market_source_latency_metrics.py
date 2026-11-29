"""Opt-in bounded public MarketSource timing. No database, transport or trade authority."""
from __future__ import annotations

import json
import queue
import threading
import time
from bisect import bisect_left
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import ParamSpec, TypeVar

_P = ParamSpec("_P")
_R = TypeVar("_R")
Frame = tuple[str, str, dict[str, object], datetime]
Stamp = tuple[int, int, int]  # receive monotonic, decoded monotonic, receive wall
_LIMITS = (100_000, 500_000, 1_000_000, 2_000_000, 5_000_000, 10_000_000,
           25_000_000, 50_000_000, 100_000_000, 250_000_000, 500_000_000,
           1_000_000_000, 2_000_000_000, 5_000_000_000, 10_000_000_000,
           30_000_000_000, 60_000_000_000, 120_000_000_000)
_MAX_TOPICS = 256
_MAX_EARLY = 16384
_INTERVAL = 30.0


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

    def __init__(self, topics: Iterable[tuple[str, str]], *, enabled: bool) -> None:
        self.enabled = enabled
        self._known = frozenset(sorted(set(topics))[:_MAX_TOPICS])
        self._lock = threading.Lock()
        self._start_ns = time.monotonic_ns()
        self._topics: dict[str, TopicStats] = {}
        self._stages: dict[str, StageStats] = {}
        self._depth: dict[str, tuple[int, int]] = {}
        self._early: dict[int, Stamp] = {}

    def _key(self, product: str, topic: str) -> str:
        return product + ":" + topic if (product, topic) in self._known else "OTHER"

    def _topic_stats(self, key: str) -> TopicStats:
        stat = self._topics.get(key)
        if stat is None:
            stat = TopicStats()
            self._topics[key] = stat
        return stat

    def remember_early(self, item: dict[str, object], stamp: Stamp) -> None:
        with self._lock:
            if len(self._early) < _MAX_EARLY:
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

    def enqueue_failed(self, key: str) -> None:
        with self._lock:
            self._topic_stats(key).enqueue_failed += 1

    def timed(self, stage: str, call: Callable[_P, _R],
              *args: _P.args, **kwargs: _P.kwargs) -> _R:
        if not self.enabled:
            return call(*args, **kwargs)
        start = time.monotonic_ns()
        ok = False
        try:
            result = call(*args, **kwargs)
            ok = True
            return result
        finally:
            elapsed = time.monotonic_ns() - start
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

    def snapshot(self) -> dict[str, object]:
        """Swap windows under the lock; summarize outside the hot path."""
        with self._lock:
            now = time.monotonic_ns()
            elapsed = max((now - self._start_ns) / 1e9, 1e-9)
            topics, stages, depth = self._topics, self._stages, self._depth
            self._topics, self._stages = {}, {}
            self._depth = {k: (v[0], v[0]) for k, v in depth.items()}
            self._start_ns = now
        return {
            "schema": "MARKET_SOURCE_LATENCY_V1",
            "window_seconds": round(elapsed, 3),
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

    def emit_loop(self, done: threading.Event, session: str) -> None:
        """Separate bounded-rate diagnostics only; no PG calls or capture decisions."""
        while not done.wait(_INTERVAL):
            try:
                report = self.snapshot()
                report["source_session_id"] = session
                print(json.dumps(report, separators=(",", ":")), flush=True)
            except (OSError, ValueError):
                # Diagnostic sink failure is not transport/market evidence.
                return


class MeasuredQueue(queue.Queue[Frame]):
    """Preserve Queue put/get/Full semantics. Timestamp actual _put/_get under mutex."""

    def __init__(self, capacity: int, name: str, metrics: SourceLatencyMetrics) -> None:
        super().__init__(maxsize=capacity)
        self._name = name
        self._metrics = metrics
        self._pending: dict[int, Stamp | None] = {}
        self._queued: deque[tuple[Stamp | None, int]] = deque()

    def prepare(self, frame: Frame, stamp: Stamp | None) -> None:
        with self.mutex:
            self._pending[id(frame)] = stamp

    def finish(self, frame: Frame) -> None:
        with self.mutex:
            if id(frame) in self._pending:
                del self._pending[id(frame)]
                self._metrics.enqueue_failed(self._frame_key(frame))

    def _frame_key(self, frame: Frame) -> str:
        return self._metrics._key(frame[0], str(frame[2].get("topic") or ""))

    def _put(self, item: Frame) -> None:
        super()._put(item)
        now = time.monotonic_ns()
        stamp = self._pending.pop(id(item), None)
        self._queued.append((stamp, now))
        self._metrics.enqueued(self._name, self._frame_key(item), stamp, now,
                               self._qsize())

    def _get(self) -> Frame:
        item = super()._get()
        now = time.monotonic_ns()
        stamp, enqueued_ns = self._queued.popleft()
        self._metrics.dequeued(self._name, self._frame_key(item), stamp,
                               enqueued_ns, now, self._qsize())
        return item
