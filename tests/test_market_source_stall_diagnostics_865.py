"""Measurement-only source stall regression: actual marker boundaries, no Exchange."""
from __future__ import annotations

import json
import os
import queue
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from bybit_workbench.market_data import market_publication as publication
from bybit_workbench.market_data import source_stall_diagnostics as diag
from operations.monitoring import native_public_trade_source as native
from operations.monitoring import public_market_source_union_capture as union

BASE = datetime(2026, 12, 2, 12, 8, 25, tzinfo=UTC)
RELEASE = "a" * 40
SESSION = "b" * 32


@pytest.fixture
def witness(tmp_path, monkeypatch):
    now = [0]
    wall = int(BASE.timestamp() * 1_000_000_000)
    monkeypatch.setattr(diag, "_stamp", lambda: (now[0], wall + now[0]))
    monkeypatch.setattr(diag.time, "monotonic_ns", lambda: now[0])
    required = queue.Queue(maxsize=2)
    optional = queue.Queue(maxsize=2)
    obj = diag.SourceStallDiagnostics(
        root=tmp_path, session=SESSION, release=RELEASE, backend_pid=123,
        required_queue=required, optional_queue=optional, dsn="NEVER_SERIALIZE_SECRET",
    )
    return obj, now, required, optional


class Row:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.row


def test_default_off_never_inspects_backend_or_starts_thread(tmp_path, monkeypatch):
    class Poison:
        @property
        def info(self):
            pytest.fail("disabled diagnostics touched writer")
    monkeypatch.delenv(diag._ENABLED, raising=False)
    assert diag.start_source_stall_diagnostics(
        root=tmp_path, session=SESSION, release=RELEASE, connection=Poison(), dsn="unused",
        required_queue=object(), optional_queue=object(),
    ) is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("delay_stage", ["NATIVE_FRAME_INSERT", "NATIVE_COMMIT"])
def test_native_actual_transaction_markers_and_lock_wait(witness, monkeypatch, delay_stage):
    obj, now, _required, _optional = witness
    calls = []
    before = []
    facts = (SimpleNamespace(external_symbol="LTCUSDT", exchange_sequence=1,
                             event_at=BASE, market_source_id="ms",
                             instrument_id="inst", exec_id="native-private-payload"),)

    class Sample:
        def execute(self, sql, params):
            assert params == (123,)
            assert "pg_stat_activity" in sql and "pg_locks" in sql
            assert "a.query," not in sql and "a.query " not in sql
            wait = "Lock" if delay_stage == "NATIVE_FRAME_INSERT" else "IO"
            return Row((BASE, "active", wait, "transactionid" if wait == "Lock" else "WALSync",
                        BASE, BASE, int(wait == "Lock")))

    def delay():
        obj._sample_pg(Sample())
        now[0] += 19_000_000_000
        obj._sample_pg(Sample())
        before.append(obj.snapshot())

    class Database:
        @contextmanager
        def transaction(self):
            calls.append("begin")
            yield
            calls.append("commit")
            if delay_stage == "NATIVE_COMMIT":
                delay()

        def execute(self, sql, _params=()):
            if "SELECT exchange_sequence" in sql:
                calls.append("cursor-read")
                if delay_stage == "NATIVE_FRAME_INSERT":
                    delay()
                return Row()
            calls.append("event" if "source_events" in sql else
                         "cursor" if "source_cursors" in sql else "session")
            return Row()

    class Journal:
        def __init__(self, _db):
            pass

        def append(self, _event):
            calls.append("native")
            return True

    monkeypatch.setattr(native, "NativePublicTradeJournal", Journal)
    native._persist_frame(Database(), session=SESSION, frame_number=1, facts=facts,
                          diagnostics=obj)
    assert calls == ["begin", "cursor-read", "native", "event", "cursor", "session", "commit"]
    stall = before[0]["active_stall"]
    assert stall["STALL_STAGE"] == delay_stage
    assert stall["STALL_DURATION"] == 19
    assert stall["PG_WAIT_EVENT"] == ("transactionid" if delay_stage == "NATIVE_FRAME_INSERT"
                                     else "WALSync")
    if delay_stage == "NATIVE_FRAME_INSERT":
        assert stall["PG_LOCK_WAIT_SAMPLED_SECONDS_LOWER_BOUND"] == 19
    assert before[0]["last_native_committed"] is None
    finished = obj.snapshot()
    assert finished["sql_transactions_last_completed"]["NATIVE"]["duration_seconds"] == 19
    assert finished["stages"]["WRITER"]["last_completed"][delay_stage]["duration_seconds"] == 19
    assert finished["native_input_fact_counts"]["processed"] == 1
    assert "native-private-payload" not in json.dumps(finished)
    assert "NEVER_SERIALIZE_SECRET" not in json.dumps(finished)


@pytest.mark.parametrize("delay_stage", ["PUBLICATION_BUILD", "PUBLICATION_COMMIT"])
def test_actual_publication_markers_keep_existing_guard_and_receipt_order(
    witness, monkeypatch, delay_stage,
):
    obj, now, _r, _o = witness
    calls = []
    snapshots = []
    obj.publication_committed((10,))

    def delay():
        now[0] += 19_000_000_000
        snapshots.append(obj.snapshot())

    class DB:
        autocommit = True
        info = SimpleNamespace(transaction_status=0)

        @contextmanager
        def transaction(self):
            calls.append("begin")
            yield
            calls.append("commit")
            if delay_stage == "PUBLICATION_COMMIT":
                delay()

        def execute(self, sql, _params=()):
            if "FROM analytics.native_public_trade_source_sessions" in sql:
                return Row(("ACTIVE", publication.BYBIT_PUBLIC_MARKET_SOURCE_ID, RELEASE))
            if "INSERT INTO analytics.market_publications" in sql:
                calls.append("insert")
                return Row((11,))
            return Row([])

    def compact(*_a, **_kw):
        if delay_stage == "PUBLICATION_BUILD":
            delay()
        return {}, {}

    @contextmanager
    def guard(_refs):
        calls.append("guard-enter")
        yield
        calls.append("guard-exit")

    def receipt(pid, *_args):
        assert pid == 11 and obj.last_publication[0] == 11
        calls.append("receipt")

    monkeypatch.setattr(publication, "collect_compact_public_references", compact)
    for name in ("collect_public_rest_references", "collect_forming_minute_references",
                 "collect_instrument_closed_candle_references"):
        monkeypatch.setattr(publication, name, lambda *_a, **_kw: ({}, {}))
    assert publication.publish_market_source_second(
        DB(), source_session_id=SESSION, producer_release_commit=RELEASE,
        symbols=("LTCUSDT",), observed_at=BASE, diagnostics=obj,
        publication_commit_guard=guard, publication_committed=receipt,
    ) == 11
    assert calls == ["begin", "insert", "guard-enter", "commit", "guard-exit", "receipt"]
    snap = snapshots[0]
    assert snap["active_stall"]["STALL_STAGE"] == delay_stage
    assert snap["active_stall"]["LAST_PUBLICATION"] == 10
    assert snap["candidate_publication_uncommitted"] == (
        11 if delay_stage == "PUBLICATION_COMMIT" else None
    )
    assert obj.last_publication[0] == 11


def test_queue_delay_and_pressure_keep_real_fifo_and_original_capacity(witness):
    obj, now, required, optional = witness
    frames = [("LINEAR", SESSION, {"topic": "publicTrade.LTCUSDT", "i": i}, BASE)
              for i in range(3)]
    # A previously dequeued frame anchors the last successful dequeue.
    obj.enqueue(frames[0])
    obj.dequeue(frames[0])
    obj.stage("WRITER", "DEQUEUE")
    for frame in frames[:2]:
        obj.enqueue(frame)
        assert union._enqueue_source_frame(required, optional, frame, required=True)
    now[0] += 19_000_000_000
    snap = obj.snapshot()
    assert snap["active_stall"]["STALL_STAGE"] == "QUEUE_BACKLOG"
    assert snap["active_stall"]["QUEUE_DEPTH"]["required"] == 2
    assert snap["queue_high_water_sampled"]["required"] == 2
    assert required.maxsize == 2
    with pytest.raises(queue.Full):
        union._enqueue_source_frame(required, optional, frames[2], required=True)
    for original in frames[:2]:
        frame = union._next_source_frame(required, optional)
        assert frame is original
        obj.dequeue(frame)
    assert obj.snapshot()["max_queue_residence_including_enqueue_seconds"] == 19


def test_native_silence_distinct_from_writer_stall_and_other_topics(witness):
    obj, now, _r, _o = witness
    obj.stage("WRITER", "DEQUEUE")
    obj.stage("LINEAR", "WS_RECEIVE")
    obj.receive("LINEAR", {"topic": "tickers.LTCUSDT", "data": {"T": 99}})
    now[0] += 19_000_000_000
    s = obj.snapshot()["active_stall"]
    assert s["STALL_STAGE"] == "NO_NATIVE_WS_FRAMES"
    assert s["STALL_DURATION"] == 19
    assert s["PG_WAIT_EVENT"] is None


def test_33_78_burst_counts_and_fixed_memory(witness):
    obj, now, _r, _o = witness
    obj.stage("WRITER", "NATIVE_FRAME_INSERT")
    now[0] += 19_000_000_000
    assert obj.snapshot()["active_stall"]["STALL_DURATION"] == 19
    for size in (33, 78):
        rows = [{"T": 1796213305977, "price": "must-not-be-stored"}] * size
        obj.receive("LINEAR", {"topic": "publicTrade.LTCUSDT", "data": rows})
        facts = (SimpleNamespace(event_at=BASE),) * size
        obj.native_decoded(facts)
        obj.native_committed(facts)
        now[0] += 1_000_000_000
    snap = obj.snapshot()
    assert list(snap["native_input_fact_counts_by_utc_second"]["processed"].values()) == [33, 78]
    assert snap["native_input_fact_counts"]["processed"] == 111
    assert "must-not-be-stored" not in json.dumps(snap)
    for _ in range(100):
        obj.native_committed((SimpleNamespace(event_at=BASE),))
        now[0] += 1_000_000_000
    assert len(obj._buckets["processed"]) == 60
    # Retained sidecar contains only identity/timing, never a frame payload.
    retained = [("LINEAR", SESSION, {}, BASE) for _ in range(diag._MAX_STAMPS + 100)]
    for frame in retained:
        obj.enqueue(frame)
    assert len(obj._stamps) == diag._MAX_STAMPS


def test_diagnostic_fault_cannot_change_business_result(witness):
    obj, _now, _r, _o = witness

    class Fault:
        def stage(self, *_a):
            raise OSError("disk failure")

    diag.diagnostic_event(Fault(), "stage", "WRITER", "NATIVE_FRAME_INSERT")
    diag.diagnostic_event(obj, "not-a-method")
    diag.diagnostic_event(None, "stage", "WRITER", "NATIVE_COMMIT")


@pytest.mark.skipif(os.name != "posix", reason="Linux source state writer")
def test_periodic_and_terminal_snapshots_are_bounded_and_replace_only(witness, tmp_path):
    obj, now, _r, _o = witness
    obj.stage("WRITER", "NATIVE_FRAME_INSERT")
    for _ in range(10):
        now[0] += 2_000_000_000
        obj._write(terminal=False)
    obj._write(terminal=True)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "stall_latest.json", "stall_terminal.json",
    ]
    for path in tmp_path.iterdir():
        assert path.stat().st_size <= diag._MAX_SNAPSHOT
        assert path.stat().st_mode & 0o777 == 0o640
        body = json.loads(path.read_text())
        assert body["active_stall"]["STALL_DURATION"] == 20
        assert body["terminal"] == ("terminal" in path.name)
        assert body["trading_effect"] == "NONE"



def test_platform_adapter_blocks_missing_posix_operations(tmp_path, monkeypatch):
    monkeypatch.setenv(diag._ENABLED, "ENABLED")
    monkeypatch.setattr(diag.os, "name", "nt")
    assert diag._posix_file_ops() is None
    assert diag.start_source_stall_diagnostics(
        root=tmp_path, session=SESSION, release=RELEASE, connection=object(), dsn="unused",
        required_queue=object(), optional_queue=object(),
    ) is None


def test_enabled_sampler_one_readonly_connection_and_no_ownership(tmp_path, monkeypatch):
    import threading

    monkeypatch.setenv(diag._ENABLED, "ENABLED")
    if diag._posix_file_ops() is None:
        assert diag.start_source_stall_diagnostics(
            root=tmp_path, session=SESSION, release=RELEASE, connection=object(), dsn="unused",
            required_queue=object(), optional_queue=object(),
        ) is None
        return
    sample = threading.Event()
    connections = []
    commands = []

    class ReadOnly:
        def execute(self, sql, params=()):
            commands.append(sql)
            if sql == "SHOW transaction_read_only":
                return Row(("on",))
            assert sql == diag._PG_SAMPLE
            assert params == (123,)
            assert "pg_advisory_lock(" not in sql and "pg_try_advisory_lock(" not in sql
            sample.set()
            return Row((BASE, "idle", "Client", "ClientRead", None, None, 0))

        def close(self):
            pass

    def connect(dsn, **kwargs):
        assert dsn == "synthetic"
        assert kwargs["autocommit"] is True
        assert "default_transaction_read_only=on" in kwargs["options"]
        connections.append(kwargs)
        return ReadOnly()

    monkeypatch.setattr(diag.importlib, "import_module", lambda _: SimpleNamespace(connect=connect))
    params = dict(root=tmp_path, session=SESSION, release=RELEASE, dsn="synthetic",
                  connection=SimpleNamespace(info=SimpleNamespace(backend_pid=123)),
                  required_queue=queue.Queue(), optional_queue=queue.Queue())
    monkeypatch.delenv(diag._ENABLED)
    assert diag.start_source_stall_diagnostics(**params) is None
    assert connections == [] and commands == [] and list(tmp_path.iterdir()) == []
    monkeypatch.setenv(diag._ENABLED, "ENABLED")
    obj = diag.start_source_stall_diagnostics(**params)
    assert obj is not None
    try:
        assert sample.wait(3)
        assert len(connections) == 1
    finally:
        obj.finish()
    assert obj._thread is not None and not obj._thread.is_alive()
    assert json.loads((tmp_path / "stall_terminal.json").read_bytes())["session"] == SESSION


def test_diagnostic_error_never_replaces_native_writer_failure(monkeypatch):
    errors = []
    original = RuntimeError("original native failure")
    calls = []

    class DB:
        @contextmanager
        def transaction(self):
            calls.append("begin")
            try:
                yield
            except RuntimeError:
                calls.append("rollback")
                raise

        def execute(self, *_a):
            raise original

    class Fault:
        def __getattr__(self, _name):
            def fail(*_a):
                errors.append("diagnostic")
                raise OSError("diagnostic failure")
            return fail

    monkeypatch.setattr(native, "NativePublicTradeJournal", lambda _db: object())
    fact = SimpleNamespace(external_symbol="LTCUSDT", instrument_id="inst",
                           market_source_id="ms", event_at=BASE, exec_id="e",
                           exchange_sequence=1)
    for witness in (None, Fault()):
        calls.clear()
        with pytest.raises(RuntimeError) as exc:
            native._persist_frame(DB(), session=SESSION, frame_number=1, facts=(fact,),
                                  diagnostics=witness)
        assert exc.value is original
        assert calls == ["begin", "rollback"]
    assert errors


def test_sigkill_preserves_only_completed_periodic_snapshot(tmp_path):
    import subprocess
    import sys

    if diag._posix_file_ops() is None:
        assert os.name != "posix" or diag._posix_file_ops() is None
        return
    root = Path(__file__).resolve().parents[1]
    code = """
import os, queue, signal, sys
from pathlib import Path
from bybit_workbench.market_data.source_stall_diagnostics import SourceStallDiagnostics
obj = SourceStallDiagnostics(
    root=Path(sys.argv[1]), session='b'*32, release='a'*40, backend_pid=123,
    required_queue=queue.Queue(), optional_queue=queue.Queue(), dsn='synthetic',
)
obj.stage('WRITER', 'NATIVE_FRAME_INSERT')
obj._write(terminal=False)
os.kill(os.getpid(), signal.SIGKILL)
"""
    env = {**os.environ, "PYTHONPATH": str(root / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, "-B", "-c", code, str(tmp_path)],
                            env=env, capture_output=True, timeout=10, check=False)
    assert result.returncode == -9
    assert json.loads((tmp_path / "stall_latest.json").read_bytes())["terminal"] is False
    assert not (tmp_path / "stall_terminal.json").exists()
