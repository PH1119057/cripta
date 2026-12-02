"""Opt-in, measurement-only MarketSource stall witness (#865).

No market payload, decision, SQL mutation, ownership wrapper or queue policy.
Only the sampler thread does diagnostic I/O. Hot-path markers contain bounded
scalar evidence; any diagnostic failure is deliberately non-fatal.
"""
from __future__ import annotations

import contextlib
import importlib
import json
import os
import re
import stat
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ENABLED = "CRIPTA_MARKETSOURCE_STALL_DIAGNOSTICS"
_STALL_NS = 2_000_000_000
_NATIVE_SILENCE_NS = 5_000_000_000
_MAX_STAMPS = 16384
_MAX_SNAPSHOT = 65536
_SAMPLE_SECONDS = 0.25
_PERSIST_NS = 2_000_000_000
_SAFE_WORD = re.compile(r"[A-Za-z0-9_ ]{1,80}\Z")
_STAGES = frozenset({
    "READER_LOOP", "WS_RECEIVE", "WS_JSON_DECODE", "ENQUEUE", "BUFFERED_FRAME",
    "LOOP_MAINTENANCE", "DEQUEUE", "FRAME_ROUTE", "NATIVE_DECODE",
    "NATIVE_TRANSACTION_BEGIN", "NATIVE_FRAME_INSERT", "NATIVE_COMMIT",
    "NATIVE_COMMITTED", "R09_MIRROR", "CLOSED_KLINE_WRITE", "COMPACT_DECODE",
    "COMPACT_APPLY", "QUALITY_FLUSH", "REST_WRITE", "CLOSED_REPAIR_COMMIT",
    "CLOSED_REPAIR_PLAN", "COMPACT_BUILD", "COMPACT_WRITE",
    "OPTIONAL_ORIGINAL_FLUSH", "PUBLICATION_TRANSACTION_BEGIN",
    "PUBLICATION_BUILD", "PUBLICATION_INSERT", "PUBLICATION_GUARD_WAIT",
    "PUBLICATION_COMMIT", "PUBLICATION_COMMITTED", "PUBLICATION_RECEIPT",
    "TERMINAL_CLEANUP",
})
_LANES = ("WRITER", "LINEAR", "SPOT")
# One exact writer backend, same role/database and exclusive producer lock.
# Never select query text, connection strings, account or credential columns.
_PG_SAMPLE = """
SELECT a.backend_start, a.state, a.wait_event_type, a.wait_event,
       a.xact_start, a.query_start,
       CASE WHEN a.wait_event_type='Lock' THEN cardinality(pg_blocking_pids(a.pid)) ELSE 0 END
FROM pg_stat_activity a
WHERE a.pid=%s AND a.datname=current_database() AND a.usename=current_user
  AND EXISTS (
    SELECT 1 FROM pg_locks l
    CROSS JOIN (SELECT hashtextextended(
      'cripta:market-source:native-public-trade:one-producer:v1',0) h) k
    WHERE l.pid=a.pid AND l.locktype='advisory' AND l.granted
      AND l.mode='ExclusiveLock' AND l.objsubid=1
      AND l.classid::bigint=((k.h>>32)&4294967295)
      AND l.objid::bigint=(k.h&4294967295)
  )
"""


def _stamp() -> tuple[int, int]:
    return time.monotonic_ns(), time.time_ns()


def _utc(ns: int) -> str:
    return datetime.fromtimestamp(ns / 1_000_000_000, UTC).isoformat()


def _seconds(ns: int) -> float:
    return round(max(0, ns) / 1_000_000_000, 6)


def _word(value: object) -> str | None:
    return value if isinstance(value, str) and _SAFE_WORD.fullmatch(value) else None


def _db_utc(value: object) -> str | None:
    if isinstance(value, datetime) and value.utcoffset() is not None:
        return value.astimezone(UTC).isoformat()
    return None


class _Lane:
    """One mutation owner per lane, immutable current sample, fixed stage keys."""

    def __init__(self) -> None:
        self.current: tuple[str, int, int] | None = None
        self.last: dict[str, tuple[int, int, int, int]] = {}
        self.maximum: dict[str, tuple[int, int, int, int]] = {}

    def mark(self, stage: str, now: tuple[int, int]) -> None:
        if stage not in _STAGES:
            return
        current = self.current
        if current is not None:
            name, mono, wall = current
            span = (mono, wall, now[0], now[1])
            self.last[name] = span
            prior = self.maximum.get(name)
            if prior is None or now[0] - mono > prior[2] - prior[0]:
                self.maximum[name] = span
        self.current = (stage, *now)

    @staticmethod
    def describe(span: tuple[int, int, int, int]) -> dict[str, object]:
        mono, wall, ended_mono, ended_wall = span
        return {"started_utc": _utc(wall), "finished_utc": _utc(ended_wall),
                "started_monotonic_ns": mono, "finished_monotonic_ns": ended_mono,
                "duration_seconds": _seconds(ended_mono - mono)}

    def snapshot(self, now: tuple[int, int]) -> dict[str, object]:
        current = self.current
        active = None if current is None else {
            "stage": current[0], "started_utc": _utc(current[2]),
            "started_monotonic_ns": current[1],
            "duration_seconds": _seconds(now[0] - current[1]),
        }
        return {"active": active,
                "last_completed": {k: self.describe(v) for k, v in self.last.copy().items()},
                "max_completed": {k: self.describe(v) for k, v in self.maximum.copy().items()}}


class SourceStallDiagnostics:
    """Fixed memory, sampled queue high-water, bounded overwrite-only files."""

    def __init__(
        self, *, root: Path, session: str, release: str, backend_pid: int,
        required_queue: Any, optional_queue: Any, dsn: str,
    ) -> None:
        self.root = root
        self.session = session
        self.release = release
        self.backend_pid = backend_pid
        self.required_queue = required_queue
        self.optional_queue = optional_queue
        self._dsn = dsn  # never serialized or logged
        self.lanes = {name: _Lane() for name in _LANES}
        self.started = _stamp()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._stamp_lock = threading.Lock()
        self._stamps: OrderedDict[int, tuple[datetime, int]] = OrderedDict()
        self.last_dequeue: tuple[int, int, float | None] | None = None
        self.max_queue_residence = 0.0
        self.last_received: tuple[int, int, int | None, int] | None = None
        self.last_decoded: tuple[int, int, int, str | None] | None = None
        self.last_committed: tuple[int, int, int, str | None] | None = None
        self.received_events = 0
        self.decoded_events = 0
        self.processed_events = 0
        self.queue_high = [0, 0]
        self.last_publication: tuple[int, int, int] | None = None
        self.candidate_publication: int | None = None
        self.tx_started: dict[str, tuple[int, int]] = {}
        self.tx_completed: dict[str, tuple[int, int, int, int]] = {}
        self.pg: dict[str, Any] = {"available": False}
        self._pg_backend_start: str | None = None
        self._lock_sample: tuple[object, int] | None = None
        self.last_stall: dict[str, Any] | None = None
        self.stalls_by_stage: dict[str, dict[str, Any]] = {}
        self._buckets: dict[str, OrderedDict[int, int]] = {
            name: OrderedDict() for name in ('received', 'decoded', 'processed')
        }
        self._last_counts = (0, 0, 0)
        self._last_sample = self.started
        self.last_interval: dict[str, object] = {}

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="market-source-stall-sampler", daemon=True,
        )
        self._thread.start()

    def finish(self) -> None:
        self._stop.set()
        if self._thread is not None:
            # Never wait on diagnostic disk/network indefinitely during stop.
            self._thread.join(timeout=0.75)

    def stage(self, lane: str, stage: str) -> None:
        if lane in self.lanes:
            self.lanes[lane].mark(stage, _stamp())

    def _count(self, kind: str, amount: int, wall_ns: int) -> None:
        bucket = self._buckets[kind]
        second = wall_ns // 1_000_000_000
        bucket[second] = bucket.get(second, 0) + amount
        bucket.move_to_end(second)
        if len(bucket) > 60:
            bucket.popitem(last=False)

    def _remember_stall(self, stall: dict[str, Any]) -> None:
        self.last_stall = stall
        stage = stall["STALL_STAGE"]
        previous = self.stalls_by_stage.get(stage)
        if previous is None or stall["STALL_DURATION"] >= previous["STALL_DURATION"]:
            self.stalls_by_stage[stage] = stall

    def receive(self, product: str, item: object) -> None:
        if product != "LINEAR" or not isinstance(item, dict):
            return
        topic = item.get("topic")
        rows = item.get("data")
        if not isinstance(topic, str) or not topic.startswith("publicTrade."):
            return
        if not isinstance(rows, list) or not rows:
            return
        last = rows[-1]
        stamp = last.get("T") if isinstance(last, dict) else None
        exchange_ms = (
            stamp if type(stamp) is int and 946684800000 <= stamp <= 4102444800000 else None
        )
        self.received_events += len(rows)
        self.last_received = (*_stamp(), exchange_ms, len(rows))
        self._count('received', len(rows), self.last_received[1])

    def enqueue(self, frame: tuple[Any, ...]) -> None:
        # Sidecar stamp ONLY. Do not wrap/replace the frame or queue, hold
        # an ownership lock, or wait for this diagnostic lock.
        if not self._stamp_lock.acquire(blocking=False):
            return
        try:
            key = id(frame)
            self._stamps[key] = (frame[3], time.monotonic_ns())
            self._stamps.move_to_end(key)
            if len(self._stamps) > _MAX_STAMPS:
                self._stamps.popitem(last=False)
        finally:
            self._stamp_lock.release()

    def dequeue(self, frame: tuple[Any, ...] | None) -> None:
        if frame is None:
            return
        now = _stamp()
        duration = None
        if self._stamp_lock.acquire(blocking=False):
            try:
                saved = self._stamps.pop(id(frame), None)
                if saved is not None and saved[0] is frame[3]:
                    duration = _seconds(now[0] - saved[1])
                    self.max_queue_residence = max(self.max_queue_residence, duration)
            finally:
                self._stamp_lock.release()
        self.last_dequeue = (*now, duration)

    def native_decoded(self, facts: tuple[Any, ...]) -> None:
        if facts:
            self.decoded_events += len(facts)
            self.last_decoded = (*_stamp(), len(facts), _db_utc(facts[-1].event_at))
            self._count('decoded', len(facts), self.last_decoded[1])

    def native_committed(self, facts: tuple[Any, ...]) -> None:
        if facts:
            # Count input facts, not unique inserted rows: duplicate provider
            # identities remain governed by the unchanged native journal.
            self.processed_events += len(facts)
            self.last_committed = (*_stamp(), len(facts), _db_utc(facts[-1].event_at))
            self._count('processed', len(facts), self.last_committed[1])

    def transaction_start(self, kind: str) -> None:
        if kind in ("NATIVE", "PUBLICATION"):
            self.tx_started[kind] = _stamp()

    def transaction_end(self, kind: str) -> None:
        started = self.tx_started.pop(kind, None)
        if started is not None:
            self.tx_completed[kind] = (*started, *_stamp())

    def publication_candidate(self, row: object) -> None:
        self.candidate_publication = (
            row[0] if isinstance(row, (tuple, list)) and row and type(row[0]) is int
            else None
        )

    def publication_committed(self, row: object) -> None:
        if isinstance(row, (tuple, list)) and row and type(row[0]) is int:
            self.last_publication = (row[0], *_stamp())
        self.candidate_publication = None

    def _queue_depth(self) -> list[int]:
        # Read-only instantaneous deque lengths in CPython. No queue mutex,
        # no ownership gate, no queue drain/reorder. These are sampled HWM.
        required = len(self.required_queue.queue)
        optional = len(self.optional_queue.queue if hasattr(self.optional_queue, "queue")
                       else self.optional_queue._frames)
        self.queue_high = [max(a, b) for a, b in zip(self.queue_high, (required, optional),
                                                   strict=True)]
        return [required, optional]

    def _sample_pg(self, connection: Any) -> None:
        now = _stamp()
        before = self.lanes["WRITER"].current
        row = connection.execute(_PG_SAMPLE, (self.backend_pid,)).fetchone()
        after = self.lanes["WRITER"].current
        if row is None or before != after:
            self.pg = {"available": False, "sampled_at_utc": _utc(now[1])}
            self._lock_sample = None
            return
        backend_start, state, kind, event, xact, query, blockers = row
        start = _db_utc(backend_start)
        if start is None or self._pg_backend_start not in (None, start):
            self.pg = {"available": False, "sampled_at_utc": _utc(now[1])}
            self._lock_sample = None
            return
        self._pg_backend_start = start
        wait_type, wait_event = _word(kind), _word(event)
        query_start = _db_utc(query)
        key = (before, query_start, wait_event)
        lower_bound = None
        if wait_type == "Lock":
            if self._lock_sample is None or self._lock_sample[0] != key:
                self._lock_sample = (key, now[0])
            lower_bound = _seconds(now[0] - self._lock_sample[1])
        else:
            self._lock_sample = None
        self.pg = {
            "available": True, "backend_start": start, "state": _word(state),
            "wait_event_type": wait_type, "wait_event": wait_event,
            "transaction_started_utc": _db_utc(xact), "query_started_utc": query_start,
            "blocking_pid_count": blockers if type(blockers) is int else None,
            "lock_wait_sampled_seconds_lower_bound": lower_bound,
            "sampled_at_utc": _utc(now[1]), "sampled_monotonic_ns": now[0],
            "writer_stage_started_monotonic_ns": before[1] if before else None,
        }

    def _stall(self, now: tuple[int, int], depth: list[int]) -> dict[str, Any] | None:
        writer = self.lanes["WRITER"].current
        reader = self.lanes["LINEAR"].current
        stage: str | None = None
        started: tuple[int, int] | None = None
        if writer and writer[0] != "DEQUEUE" and now[0] - writer[1] >= _STALL_NS:
            stage, started = writer[0], (writer[1], writer[2])
        elif reader and reader[0] in {
            "ENQUEUE", "WS_JSON_DECODE", "BUFFERED_FRAME", "READER_LOOP",
        } and now[0] - reader[1] >= _STALL_NS:
            stage, started = reader[0], (reader[1], reader[2])
        elif depth[0] > 0:
            last = self.last_dequeue or self.started
            if now[0] - last[0] >= _STALL_NS:
                stage, started = "QUEUE_BACKLOG", (last[0], last[1])
        if stage is None and depth[0] == 0:
            last_native = self.last_received or self.started
            if now[0] - last_native[0] >= _NATIVE_SILENCE_NS:
                stage, started = "NO_NATIVE_WS_FRAMES", (last_native[0], last_native[1])
        if stage is None or started is None:
            return None
        pg = self.pg
        matched = (
            writer is not None and stage == writer[0]
            and pg.get("writer_stage_started_monotonic_ns") == writer[1]
            and 0 <= now[0] - pg.get("sampled_monotonic_ns", -10**18) <= 1_000_000_000
        )
        return {
            "STALL_STAGE": stage, "STALL_STARTED": _utc(started[1]),
            "STALL_DURATION": _seconds(now[0] - started[0]),
            "QUEUE_DEPTH": {"required": depth[0], "optional": depth[1]},
            "PG_WAIT_EVENT": pg.get("wait_event") if matched else None,
            "PG_WAIT_EVENT_TYPE": pg.get("wait_event_type") if matched else None,
            "PG_LOCK_WAIT_SAMPLED_SECONDS_LOWER_BOUND":
                pg.get("lock_wait_sampled_seconds_lower_bound") if matched else None,
            "LAST_NATIVE_EVENT": self.last_committed[3] if self.last_committed else None,
            "LAST_PUBLICATION": self.last_publication[0] if self.last_publication else None,
        }

    def snapshot(self, *, terminal: bool = False) -> dict[str, object]:
        now = _stamp()
        depth = self._queue_depth()
        active_stall = self._stall(now, depth)
        if active_stall is not None:
            self._remember_stall(active_stall)
        received, decoded, processed = (
            self.received_events, self.decoded_events, self.processed_events
        )
        counts = (received, decoded, processed)
        self.last_interval = {
            "started_utc": _utc(self._last_sample[1]), "finished_utc": _utc(now[1]),
            "duration_seconds": _seconds(now[0] - self._last_sample[0]),
            "received": received - self._last_counts[0],
            "decoded": decoded - self._last_counts[1],
            "processed": processed - self._last_counts[2],
        }
        self._last_counts, self._last_sample = counts, now
        latest = self.last_received
        return {
            "schema": 1, "session": self.session, "producer_commit": self.release,
            "backend_pid": self.backend_pid, "sampled_at_utc": _utc(now[1]),
            "sampled_monotonic_ns": now[0], "terminal": terminal,
            "queue_depth": dict(zip(("required", "optional"), depth, strict=True)),
            "queue_high_water_sampled": dict(zip(("required", "optional"), self.queue_high,
                                                 strict=True)),
            "last_dequeue_utc": _utc(self.last_dequeue[1]) if self.last_dequeue else None,
            "last_queue_residence_including_enqueue_seconds":
                self.last_dequeue[2] if self.last_dequeue else None,
            "max_queue_residence_including_enqueue_seconds": self.max_queue_residence,
            "last_native_received_utc": _utc(latest[1]) if latest else None,
            "last_native_received_provider_timestamp_ms": latest[2] if latest else None,
            "last_native_decoded": self.last_decoded,
            "last_native_committed": self.last_committed,
            "last_publication": self.last_publication,
            "candidate_publication_uncommitted": self.candidate_publication,
            "native_input_fact_counts": dict(zip(("received", "decoded", "processed"), counts,
                                                 strict=True)),
            "native_interval_counts": self.last_interval,
            "native_input_fact_counts_by_utc_second": {
                k: {str(sec): count for sec, count in v.copy().items()}
                for k, v in self._buckets.items()
            },
            "stages": {k: lane.snapshot(now) for k, lane in self.lanes.items()},
            "sql_transactions_active": {
                k: {"started_utc": _utc(v[1]), "duration_seconds": _seconds(now[0] - v[0])}
                for k, v in self.tx_started.copy().items()
            },
            "sql_transactions_last_completed": {
                k: _Lane.describe(v) for k, v in self.tx_completed.copy().items()
            },
            "pg": self.pg, "active_stall": active_stall, "last_stall": self.last_stall,
            "max_sampled_stall_by_stage": self.stalls_by_stage.copy(),
            "trading_effect": "NONE",
        }

    def _write(self, *, terminal: bool) -> None:
        name = "stall_terminal.json" if terminal else "stall_latest.json"
        path = self.root / name
        tmp = self.root / (name + ".tmp")
        data = (json.dumps(self.snapshot(terminal=terminal), sort_keys=True,
                           separators=(",", ":")) + "\n").encode("utf-8")
        if len(data) > _MAX_SNAPSHOT:
            return
        # No symlink following, no unbounded append/log rotation. Existing
        # source state directory only; sampler owns these two fixed names.
        platform = _posix_file_ops()
        if platform is None:
            return
        flags, owner, chmod = platform
        fd = os.open(tmp, flags, 0o640)
        with os.fdopen(fd, "wb") as out:
            meta = os.fstat(out.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_uid != owner:
                return
            chmod(out.fileno(), 0o640)
            os.ftruncate(out.fileno(), 0)
            out.write(data)
        os.replace(tmp, path)

    def _run(self) -> None:
        pg = None
        try:
            # Dedicated read-only session in the same DB role. It cannot
            # acquire producer ownership or perform any persistent write.
            psycopg = importlib.import_module("psycopg")

            pg = psycopg.connect(
                self._dsn, autocommit=True, connect_timeout=2,
                options="-c default_transaction_read_only=on -c statement_timeout=500",
                application_name="cripta_market_source_stall_sampler",
            )
            if pg.execute("SHOW transaction_read_only").fetchone() != ("on",):
                pg.close()
                pg = None
        except Exception:
            if pg is not None:
                with contextlib.suppress(Exception):
                    pg.close()
            pg = None
        last_write = -_PERSIST_NS
        try:
            while not self._stop.is_set():
                if pg is not None:
                    try:
                        self._sample_pg(pg)
                    except Exception:
                        self.pg = {"available": False}
                        self._lock_sample = None
                # Sample the depths independent of disk cadence; short peaks
                # are never misrepresented as exact queue maxima.
                try:
                    depth = self._queue_depth()
                    current = self._stall(_stamp(), depth)
                    if current is not None:
                        self._remember_stall(current)
                    now = time.monotonic_ns()
                    if now - last_write >= _PERSIST_NS:
                        last_write = now
                        self._write(terminal=False)
                except Exception:
                    pass
                self._stop.wait(_SAMPLE_SECONDS)
        finally:
            with contextlib.suppress(Exception):
                self._write(terminal=True)
            if pg is not None:
                with contextlib.suppress(Exception):
                    pg.close()


def diagnostic_event(diagnostics: SourceStallDiagnostics | None, method: str, *args: Any) -> None:
    """Only diagnostic calls are guarded; never wrap a source operation."""
    if diagnostics is not None:
        with contextlib.suppress(Exception):
            getattr(diagnostics, method)(*args)


def _posix_file_ops() -> tuple[int, int, Any] | None:
    """Require real POSIX no-follow and nonblocking file operations."""
    if os.name != "posix":
        return None
    nofollow = getattr(os, "O_NOFOLLOW", None)
    nonblock = getattr(os, "O_NONBLOCK", None)
    geteuid = getattr(os, "geteuid", None)
    fchmod = getattr(os, "fchmod", None)
    if (type(nofollow) is not int or type(nonblock) is not int
            or not callable(geteuid) or not callable(fchmod)):
        return None
    return os.O_WRONLY | os.O_CREAT | nofollow | nonblock, geteuid(), fchmod


def start_source_stall_diagnostics(
    *, root: Path, session: str, release: str, connection: Any, dsn: str,
    required_queue: Any, optional_queue: Any,
) -> SourceStallDiagnostics | None:
    if os.environ.get(_ENABLED) != "ENABLED":
        return None
    try:
        if _posix_file_ops() is None or not root.is_dir() or root.is_symlink():
            return None
        if not re.fullmatch(r"[a-f0-9]{32}", session) or not re.fullmatch(r"[a-f0-9]{40}", release):
            return None
        pid = connection.info.backend_pid
        if type(pid) is not int or pid <= 0:
            return None
        obj = SourceStallDiagnostics(
            root=root, session=session, release=release, backend_pid=pid, dsn=dsn,
            required_queue=required_queue, optional_queue=optional_queue,
        )
        obj.start()
        return obj
    except Exception:
        return None
