"""#865: reproduce the actual 16:50 closed-reference transition and ownership."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from bybit_workbench.market_data import entry_publication_reader as reader
from bybit_workbench.market_identity import (
    BYBIT_PUBLIC_MARKET_SOURCE_ID,
    bybit_instrument_id,
)
from operations.monitoring import r06_entry_resume
from operations.monitoring import r06_pg_only_entry as worker

SYMS = tuple(sorted(reader.ENTRY_SYMBOLS))
COMMIT = "a" * 40
EPOCH = "b" * 32
OTHER = "c" * 32
BASE = datetime(2026, 11, 30, 16, 50, tzinfo=UTC)
OLD = BASE - timedelta(minutes=5)
ARRIVALS = dict(zip(SYMS, (29.673950, 27.927772, 28.948782, 28.677184, 29.160156), strict=True))


class Row:
    def __init__(self, value: Any):
        self.value = value

    def fetchone(self) -> Any:
        return self.value

    def fetchall(self) -> Any:
        return self.value


class PublicationDB:
    """Immutable publication projection from five independently arriving rows."""

    def __init__(self, second: int, *, epoch: str = EPOCH,
                 missing: bool = False, never: bool = False) -> None:
        self.at = BASE + timedelta(seconds=second)
        self.epoch = epoch
        self.pid = 930482 + second - 15
        self.physical: dict[tuple[str, str], list[tuple[datetime, datetime]]] = {}
        self.native: dict[str, dict[str, object]] = {}
        self.times: dict[str, dict[str, str]] = {}
        self.refs: dict[str, dict[str, dict[str, object]]] = {}
        self.quality: dict[str, dict[str, dict[str, object]]] = {}
        for symbol in SYMS:
            inst = bybit_instrument_id("linear", symbol)
            self.native[symbol] = {
                "instrument_id": inst, "frame_number": 123 + second,
                "frame_index": 0, "exchange_sequence": 123 + second,
                "exec_id": "provider-" + symbol, "accepted_at": self.at.isoformat(),
            }
            self.times[symbol] = {}
            self.refs[inst] = {}
            self.quality[inst] = {}
            for tf, ttl, n in (("5", 315, 2600), ("15", 915, 999)):
                rows = [] if missing and tf == "5" else [
                    (OLD, OLD + timedelta(seconds=1)),
                ]
                if tf == "5" and not never and not missing:
                    new_created = BASE + timedelta(seconds=ARRIVALS[symbol] + 0.01)
                    if self.at >= new_created:
                        rows.append((BASE, new_created))
                self.physical[symbol, tf] = rows
                scope = {"required": True, "history_window": "NOT_VERIFIED",
                         "freshness_seconds": ttl, "history_required_bars": n}
                if not rows:
                    self.quality[inst][tf] = {**scope, "status": "MISSING_OR_STALE"}
                    continue
                close = rows[-1][0]
                age = (self.at - close).total_seconds()
                status = "STALE" if age > ttl else "LAST_CLOSED_OBSERVED_WINDOW_UNVERIFIED"
                self.quality[inst][tf] = {**scope, "status": status, "age_seconds": age}
                self.times[symbol][tf] = close.isoformat()
                if status != "STALE":
                    self.refs[inst][tf] = {
                        "closed_at": close.isoformat(), "timeframe": tf,
                        "market_source_id": BYBIT_PUBLIC_MARKET_SOURCE_ID,
                        "instrument_id": inst, "external_symbol": symbol,
                        "product_category": "LINEAR",
                    }

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Row:
        assert sql.lstrip().startswith(("SHOW", "SELECT"))
        if sql == "SHOW transaction_isolation":
            return Row(("repeatable read",))
        if sql == "SHOW transaction_read_only":
            return Row(("on",))
        if "FROM analytics.native_public_trade_source_sessions" in sql:
            return Row([(self.epoch, COMMIT)])
        if "FROM analytics.market_publications" in sql:
            return Row((self.pid, self.epoch, COMMIT, self.at, "WATERMARKS_ONLY",
                        self.native, self.times, self.refs, self.quality))
        if "FROM analytics.native_public_trade_source_events" in sql:
            return Row((1,))
        if "FROM analytics.closed_candles_effective" in sql:
            rows = self.physical[params[2], params[3]]
            if "SELECT EXISTS" in sql:
                if "closed_at>%s" in sql:
                    return Row((any(params[4] < close <= params[5] and created <= params[6]
                                    for close, created in rows),))
                return Row((any(close <= params[4] and created <= params[5]
                                for close, created in rows),))
            return Row((sum(close == params[4] for close, _ in rows),))
        raise AssertionError(sql)

    def pin(self) -> reader.EntryPublicationPin:
        return reader.read_entry_publication_pin(
            self, observed_at=self.at, accepted_producer_commits=frozenset({COMMIT}),
            max_publication_age=timedelta(seconds=5), symbols=SYMS,
            intervals=("5", "15"), observer_closed_ref_wait=True,
        )


def test_exact_boundary_and_partial_five_physical_arrivals() -> None:
    p = PublicationDB(15).pin()
    assert p.publication_id == 930482
    assert all(p.closed_refs[s]["5"] == OLD.isoformat() for s in SYMS)
    for second in range(16, 30):
        with pytest.raises(reader.ClosedRefTemporarilyUnavailable) as caught:
            PublicationDB(second).pin()
        assert all(x.timeframe == "5" and x.coverage_status == "STALE"
                   and x.predicate == "confirmed_closed_ref_stale"
                   for x in caught.value.diagnostics)
        assert {x.symbol for x in caught.value.diagnostics} == {
            s for s in SYMS if ARRIVALS[s] + 0.01 > second
        }
    assert all(PublicationDB(30).pin().closed_refs[s]["5"] == BASE.isoformat()
               for s in SYMS)


def test_missing_scope_proof_never_yields_a_pin() -> None:
    with pytest.raises(reader.ClosedRefTemporarilyUnavailable) as caught:
        PublicationDB(16, missing=True).pin()
    assert len(caught.value.diagnostics) == 5
    assert all(x.coverage_status == "MISSING_OR_STALE" for x in caught.value.diagnostics)


@pytest.mark.parametrize("field,value", [
    ("instrument_id", "forged"), ("external_symbol", "BTCUSDT"),
    ("product_category", "SPOT"), ("timeframe", "1"),
    ("closed_at", "2026-11-30T16:00:00+00:00"),
    ("market_source_id", "other"),
])
def test_bad_ref_is_terminal_even_with_other_stale_scopes(field: str, value: str) -> None:
    db = PublicationDB(16)
    inst = bybit_instrument_id("linear", SYMS[-1])
    db.refs[inst]["15"][field] = value
    with pytest.raises(reader.ClosedRefStructuralError) as caught:
        db.pin()
    assert caught.value.diagnostic.predicate == "ref_" + field
    assert caught.value.diagnostic.symbol == SYMS[-1]
    assert worker._worker_exit_status(caught.value) == 44
    assert not worker._bootstrap_transient_retryable(
        caught.value, detached_at=BASE, observed_at=BASE + timedelta(seconds=16),
    )


@pytest.mark.parametrize("field,value", [
    ("required", False), ("history_window", "UNKNOWN"),
    ("history_required_bars", 1), ("freshness_seconds", 9000),
    ("age_seconds", 315), ("status", "UNKNOWN"),
])
def test_bad_scope_is_never_reclassified_as_wait(field: str, value: object) -> None:
    db = PublicationDB(16)
    inst = bybit_instrument_id("linear", SYMS[-1])
    db.quality[inst]["5"][field] = value
    with pytest.raises(reader.ClosedRefStructuralError):
        db.pin()


def test_later_physical_rows_do_not_retroactively_validate_a_publication() -> None:
    db = PublicationDB(16, never=True)
    db.physical[SYMS[-1], "5"].append((BASE, BASE + timedelta(seconds=27)))
    with pytest.raises(reader.ClosedRefTemporarilyUnavailable):
        db.pin()
    db = PublicationDB(16, missing=True)
    db.physical[SYMS[-1], "5"].append((BASE, BASE + timedelta(seconds=27)))
    with pytest.raises(reader.ClosedRefTemporarilyUnavailable):
        db.pin()
    # A STALE ref with a purported usable pointer, or a MISSING scope
    # containing a watermark, IS structurally inconsistent.
    db = PublicationDB(16, never=True)
    db.refs[bybit_instrument_id("linear", SYMS[-1])]["5"] = {}
    with pytest.raises(reader.ClosedRefStructuralError) as caught:
        db.pin()
    assert caught.value.diagnostic.predicate == "stale_ref_must_be_absent"
    db = PublicationDB(16, missing=True)
    db.times[SYMS[-1]]["5"] = OLD.isoformat()
    with pytest.raises(reader.ClosedRefStructuralError) as caught:
        db.pin()
    assert caught.value.diagnostic.predicate == "missing_ref_and_watermark"


@pytest.mark.parametrize("mode", [
    "recover", "timeout", "forged", "new_epoch", "same_pin", "existing_cursor",
])
def test_actual_worker_wait_holds_owner_and_both_checkpoints(monkeypatch: pytest.MonkeyPatch,
                                                           mode: str) -> None:
    class Finished(BaseException):
        pass

    second = 16 if mode == "existing_cursor" else 15
    statuses: list[dict[str, Any]] = []
    evaluations: list[tuple[str, int, int]] = []
    commits: list[tuple[int, tuple[int, int]]] = []
    checkpoints = {name: 930482 if mode == "existing_cursor" else 930481
                   for name in worker._STRATEGIES}
    owner_acquisitions = 0
    owner_released = False
    bundle_rows = tuple(SimpleNamespace(card=SimpleNamespace(strategy_id=name))
                        for name in worker._STRATEGIES)

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = UTC) -> datetime:
            return BASE + timedelta(seconds=second)

    class Connection:
        info = SimpleNamespace(transaction_status=worker.psycopg.pq.TransactionStatus.IDLE)

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *_args: Any) -> bool:
            nonlocal owner_released
            if self is writer:
                owner_released = True
            return False

        def execute(self, sql: str, _params: Any = ()) -> Row:
            nonlocal owner_acquisitions
            assert self is writer
            if "pg_try_advisory_lock" in sql:
                owner_acquisitions += 1
                return Row((True,))
            assert mode == "existing_cursor" and _params == (EPOCH,)
            assert "FROM strategy_entry.p90_scoped_native_consumer_checkpoints" in sql
            return Row([(name, worker.VERSION, EPOCH, 930000, 930482, {"version": 1})
                        for name in worker._STRATEGIES])

        @contextmanager
        def transaction(self):
            assert self is writer
            old = dict(checkpoints)
            try:
                yield self
            except BaseException:
                checkpoints.update(old)
                raise
            else:
                commits.append((second, tuple(checkpoints[n] for n in worker._STRATEGIES)))

    writer, readonly = Connection(), Connection()
    conns = iter((writer, readonly))

    def sleep(_seconds: float) -> None:
        nonlocal second
        assert not owner_released and owner_acquisitions == 1
        if 16 <= second < 30:
            assert set(checkpoints.values()) == {930482}
            assert all(t == 15 for _, _, t in evaluations)
        if second == 30 and mode in ("recover", "existing_cursor"):
            raise Finished()
        second += 1

    def one_pin(_db: Any, **_kw: Any):
        epoch = OTHER if mode == "new_epoch" and second >= 20 else EPOCH
        db = PublicationDB(second, epoch=epoch, never=mode == "timeout")
        if mode == "same_pin" and second > 16:
            db = PublicationDB(16, never=True)
            return reader.read_entry_publication_pin(
                db, observed_at=Clock.now(UTC), accepted_producer_commits=frozenset({COMMIT}),
                max_publication_age=timedelta(seconds=5), symbols=SYMS,
                intervals=("5", "15"), observer_closed_ref_wait=True,
            ), {}, frozenset({COMMIT})
        if mode == "forged" and second == 20:
            db.refs[bybit_instrument_id("linear", SYMS[-1])]["15"]["external_symbol"] = "BAD"
        return db.pin(), {}, frozenset({COMMIT})

    def observe(_writer: Any, **kw: Any) -> int:
        name = kw["bundle"].card.strategy_id
        p = kw["pin"]
        assert second == 15 or second >= 30
        evaluations.append((name, p.publication_id, second))
        checkpoints[name] = p.publication_id
        return 0

    monkeypatch.setenv("CRIPTA_R06_PG_ONLY", "ENABLED")
    monkeypatch.setattr(worker, "_require_exclusive_systemd_owner", lambda: None)
    monkeypatch.setattr(worker.signal, "signal", lambda *_a: None)
    monkeypatch.setattr(worker, "datetime", Clock)
    monkeypatch.setattr(worker.time, "monotonic", lambda: float(second))
    monkeypatch.setattr(worker.time, "sleep", sleep)
    monkeypatch.setattr(worker.psycopg, "connect", lambda *_a, **_kw: next(conns))
    monkeypatch.setattr(worker, "_bundles", lambda *_a: bundle_rows)
    monkeypatch.setattr(worker, "_engines", lambda *_a: {n: object() for n in worker._STRATEGIES})
    monkeypatch.setattr(worker, "_exact_scope_identity", lambda b: (b.card.strategy_id,))
    monkeypatch.setattr(
        worker, "entry_native_ttls", lambda *_a: {s: timedelta(seconds=60) for s in SYMS},
    )
    monkeypatch.setattr(worker, "_has_durable_decision_checkpoint", lambda *_a: True)
    monkeypatch.setattr(worker, "_one_pin", one_pin)
    gap_checks = []

    def no_terminal_gap(db, session, producer):
        assert db is readonly
        gap_checks.append((session, producer))
        return False

    monkeypatch.setattr(worker, "_confirmed_terminal_gap", no_terminal_gap)
    monkeypatch.setattr(worker, "_checkpoints", lambda *_a, **_kw: [
        (n, worker.VERSION, EPOCH, COMMIT) for n in worker._STRATEGIES
    ])
    monkeypatch.setattr(
        worker, "read_scoped_native_source", lambda *_a, **_kw: SimpleNamespace(
            ready=True, session_id=EPOCH, producer_release_commit=COMMIT),
    )
    monkeypatch.setattr(r06_entry_resume, "scope_waits_at_bootstrap", lambda *_a, **_kw: False)
    monkeypatch.setattr(worker, "scope_geometry_ready", lambda *_a: True)
    monkeypatch.setattr(worker, "_observe_one", observe)
    expected = Finished if mode in ("recover", "existing_cursor") else SystemExit
    with pytest.raises(expected) as caught:
        worker.run_pg_only(
            loaded_commit=COMMIT, dsn="fake", write_status=lambda **s: statuses.append(s),
        )
    assert owner_acquisitions == 1
    assert gap_checks == ([(EPOCH, COMMIT)] if mode == "new_epoch" else [])
    assert all(s["fact_source_id"] == BYBIT_PUBLIC_MARKET_SOURCE_ID for s in statuses)
    degraded = [s for s in statuses if s["state"] == "DEGRADED_WAITING_CLOSED_REF"]
    assert degraded
    assert degraded[0]["sensor_status"]["closed_ref_wait"]["first_publication_id"] == 930483
    assert all(s["sensor_status"]["financial_ready"] is False for s in degraded)
    assert all(s["sensor_status"]["closed_ref_wait"]["wait_started_at"] ==
               (BASE + timedelta(seconds=16)).isoformat() for s in degraded)
    assert all(s["sensor_status"]["last_accepted_publication_id"] == 930482 for s in degraded)
    if mode in ("recover", "existing_cursor"):
        expected_commits = [(30, (930497, 930497))]
        if mode == "recover":
            expected_commits.insert(0, (15, (930482, 930482)))
        assert commits == expected_commits
        assert len(evaluations) == (4 if mode == "recover" else 2)
        assert statuses[-1]["state"] == "R06_PG_NO_ORDER_SOURCE_ONLY"
        recovery = statuses[-1]["sensor_status"]["last_closed_ref_recovery"]
        assert recovery["wait_elapsed_seconds"] == 14
    else:
        assert commits == [(15, (930482, 930482))]
        assert len(evaluations) == 2
        assert caught.value.code == (44 if mode == "forged" else 43)
        assert statuses[-1]["state"] == "BLOCKED"
        if mode in ("timeout", "same_pin"):
            assert second == 46
            diagnostic = statuses[-1]["sensor_status"]["closed_ref_diagnostic"]
            assert diagnostic["wait_elapsed_seconds"] == 30
        if mode == "forged":
            assert second == 20
            diagnostic = statuses[-1]["sensor_status"]["closed_ref_diagnostic"]
            assert diagnostic["predicate"] == "ref_external_symbol"


@pytest.mark.parametrize("age,session,producer,expected", [
    (4.999, EPOCH, COMMIT, "pass"),
    (5.0, EPOCH, COMMIT, "pass"),
    (5.001, EPOCH, COMMIT, "expired"),
    (7.264704, EPOCH, COMMIT, "expired"),
    (7.264704, OTHER, COMMIT, "structural"),
    (7.264704, EPOCH, "d" * 40, "structural"),
    (-0.001, EPOCH, COMMIT, "structural"),
])
def test_dispatch_pin_expiry_is_not_identity_relaxation(age, session, producer, expected):
    from bybit_workbench.universal_entry.p90l90_scoped_native_source import (
        NativeSourceEvidence,
        NativeSourceSymbolEvidence,
    )

    pin = PublicationDB(35).pin()
    at = pin.as_of_second + timedelta(seconds=age)
    source = NativeSourceEvidence(
        BYBIT_PUBLIC_MARKET_SOURCE_ID, session, producer, at,
        {s: NativeSourceSymbolEvidence(s, True, "READY") for s in SYMS},
    )
    if expected == "pass":
        worker._require_current_dispatch_pin(pin, source=source, at=at)
    elif expected == "expired":
        with pytest.raises(worker.DispatchPinExpired) as error:
            worker._require_current_dispatch_pin(pin, source=source, at=at)
        assert error.value.evidence["publication_id"] == pin.publication_id
        assert error.value.evidence["source_session_id"] == EPOCH
        assert error.value.evidence["producer_release_commit"] == COMMIT
        assert error.value.evidence["age_seconds"] == age
    else:
        with pytest.raises(worker.R06PublishedEntryBlocked) as error:
            worker._require_current_dispatch_pin(pin, source=source, at=at)
        assert not isinstance(error.value, worker.DispatchPinExpired)


def test_expiry_of_second_scope_rolls_back_both(monkeypatch):
    from bybit_workbench.universal_entry.p90l90_scoped_native_source import (
        NativeSourceEvidence,
        NativeSourceSymbolEvidence,
    )

    pin = PublicationDB(35).pin()
    checkpoints = {name: pin.publication_id - 1 for name in worker._STRATEGIES}
    initial = dict(checkpoints)
    scopes = tuple(SimpleNamespace(card=SimpleNamespace(strategy_id=n))
                   for n in worker._STRATEGIES)
    clocks = iter((pin.as_of_second + timedelta(seconds=4),
                   pin.as_of_second + timedelta(seconds=5.001)))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=UTC):
            return next(clocks)

    class Writer:
        @contextmanager
        def transaction(self):
            try:
                yield self
            except BaseException:
                checkpoints.update(initial)
                raise

    def source(_db, *, symbols, observed_at, **_kw):
        return NativeSourceEvidence(
            BYBIT_PUBLIC_MARKET_SOURCE_ID, EPOCH, COMMIT, observed_at,
            {s: NativeSourceSymbolEvidence(s, True, "READY") for s in symbols},
        )

    def observe(_db, **kw):
        checkpoints[kw["bundle"].card.strategy_id] = pin.publication_id
        return 0

    monkeypatch.setattr(worker, "datetime", Clock)
    monkeypatch.setattr(worker, "read_scoped_native_source", source)
    monkeypatch.setattr(r06_entry_resume, "scope_waits_at_bootstrap", lambda *_a, **_k: False)
    monkeypatch.setattr(worker, "scope_geometry_ready", lambda *_a: True)
    monkeypatch.setattr(worker, "_observe_one", observe)
    with pytest.raises(worker.DispatchPinExpired):
        worker._process_publication(
            Writer(), pin=pin, history={}, bundles=scopes,
            engines=dict.fromkeys(worker._STRATEGIES, object()), commits=frozenset({COMMIT}),
            loaded=COMMIT, ttls=dict.fromkeys(SYMS, timedelta(seconds=30)),
        )
    assert checkpoints == initial


@pytest.mark.parametrize("mode", ["recover", "timeout", "wrong_epoch"])
def test_worker_repin_preserves_owner_and_committed_checkpoints(monkeypatch, mode):
    class Finished(BaseException):
        pass

    second = 10.0
    attempts = []
    commits = []
    statuses = []
    cursors = dict.fromkeys(worker._STRATEGIES, 100)
    initial = dict(cursors)
    acquired = 0
    engine_builds = 0
    bundles = tuple(SimpleNamespace(card=SimpleNamespace(strategy_id=n))
                    for n in worker._STRATEGIES)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=UTC):
            return BASE + timedelta(seconds=second)

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def execute(self, sql, *_a):
            nonlocal acquired
            assert "pg_try_advisory_lock" in sql
            acquired += 1
            return Row((True,))

        @contextmanager
        def transaction(self):
            previous = dict(cursors)
            try:
                yield self
            except BaseException:
                cursors.update(previous)
                raise
            else:
                commits.append(dict(cursors))

    writer, readonly = Connection(), Connection()
    conns = iter((writer, readonly))

    def sleep(_seconds):
        nonlocal second
        assert acquired == 1
        if commits:
            raise Finished()
        assert cursors == initial
        second += 1

    def pin(_db, **_kw):
        if second == 10:
            return reader.EntryPublicationPin(
                101, EPOCH, COMMIT, BASE + timedelta(seconds=6), {}, {}
            ), {}, frozenset({COMMIT})
        if mode == "timeout":
            raise reader.ObserverPublicationPending(101, EPOCH)
        epoch = OTHER if mode == "wrong_epoch" else EPOCH
        return reader.EntryPublicationPin(
            102, epoch, COMMIT, Clock.now(), {}, {}
        ), {}, frozenset({COMMIT})

    def observe(_db, **kw):
        nonlocal second
        strategy = kw["bundle"].card.strategy_id
        current = kw["pin"].publication_id
        attempts.append((strategy, current))
        cursors[strategy] = current
        if current == 101:
            # First scope has changed state in its uncommitted transaction.
            second = 12.0
        return 0

    def engines(*_a):
        nonlocal engine_builds
        engine_builds += 1
        return dict.fromkeys(worker._STRATEGIES, object())

    monkeypatch.setenv("CRIPTA_R06_PG_ONLY", "ENABLED")
    monkeypatch.setattr(worker, "_require_exclusive_systemd_owner", lambda: None)
    monkeypatch.setattr(worker.signal, "signal", lambda *_a: None)
    monkeypatch.setattr(worker, "datetime", Clock)
    monkeypatch.setattr(worker.time, "monotonic", lambda: second)
    monkeypatch.setattr(worker.time, "sleep", sleep)
    monkeypatch.setattr(worker.psycopg, "connect", lambda *_a, **_kw: next(conns))
    monkeypatch.setattr(worker, "_bundles", lambda *_a: bundles)
    monkeypatch.setattr(worker, "_engines", engines)
    monkeypatch.setattr(worker, "_exact_scope_identity", lambda b: (b.card.strategy_id,))
    monkeypatch.setattr(worker, "entry_native_ttls",
                        lambda *_a: dict.fromkeys(SYMS, timedelta(seconds=60)))
    monkeypatch.setattr(worker, "_has_durable_decision_checkpoint", lambda *_a: True)
    monkeypatch.setattr(worker, "_one_pin", pin)
    monkeypatch.setattr(worker, "_checkpoints", lambda *_a, **_kw: [
        (name, worker.VERSION, EPOCH, COMMIT) for name in worker._STRATEGIES
    ])
    monkeypatch.setattr(worker, "read_scoped_native_source", lambda *_a, **_kw:
                        SimpleNamespace(ready=True, session_id=EPOCH,
                                        producer_release_commit=COMMIT))
    monkeypatch.setattr(r06_entry_resume, "scope_waits_at_bootstrap", lambda *_a, **_kw: False)
    monkeypatch.setattr(worker, "scope_geometry_ready", lambda *_a: True)
    monkeypatch.setattr(worker, "_observe_one", observe)

    with pytest.raises(Finished if mode == "recover" else SystemExit) as stopped:
        worker.run_pg_only(loaded_commit=COMMIT, dsn="fake",
                           write_status=lambda **s: statuses.append(s))
    assert acquired == 1 and engine_builds == 2
    expired = [s for s in statuses if s["reason"] == "R06_DISPATCH_PIN_EXPIRED"]
    assert len(expired) == 1
    assert expired[0]["sensor_status"]["financial_ready"] is False
    assert expired[0]["sensor_status"]["expired_pin"]["publication_id"] == 101
    if mode == "recover":
        assert commits == [dict.fromkeys(worker._STRATEGIES, 102)]
        assert attempts == [(worker._STRATEGIES[0], 101),
                            *[(name, 102) for name in worker._STRATEGIES]]
        assert statuses[-1]["state"] == "R06_PG_NO_ORDER_SOURCE_ONLY"
    else:
        assert not commits and cursors == initial
        assert len(attempts) == 1
        assert stopped.value.code == 43
        assert statuses[-1]["state"] == "BLOCKED"



@pytest.mark.parametrize("mode", [
    "recover", "timeout", "wrong_epoch", "wrong_producer",
    "late_read", "edge_read", "rolling_stale", "late_checkpoint_read",
    "aged_during_read",
])
def test_worker_rejects_old_publication_during_19_second_source_stall(monkeypatch, mode):
    """Dec 2 transition: committed dual cursor, same source stalls, stale read."""
    class Finished(BaseException):
        pass

    second = 35
    old_publication = PublicationDB(second)
    old_id = old_publication.pid
    statuses = []
    status_cursors = []
    serialized_statuses = []
    processed = []
    checkpoint_reads = []
    read_deadlines = []
    cursors = dict.fromkeys(worker._STRATEGIES, old_id - 1)
    acquired = 0
    bundles = tuple(SimpleNamespace(
        card=SimpleNamespace(strategy_id=n),
        entry_plan=SimpleNamespace(entry_plan_fingerprint="entry-"+n),
        exit_plan=SimpleNamespace(exit_plan_fingerprint="exit-"+n),
    ) for n in worker._STRATEGIES)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=UTC):
            return BASE + timedelta(seconds=second)

    class Connection:
        @contextmanager
        def transaction(self):
            yield self

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql, *_args):
            nonlocal acquired
            assert "pg_try_advisory_lock" in sql
            acquired += 1
            return Row((True,))

    writer, readonly = Connection(), Connection()
    connections = iter((writer, readonly))

    def read_pin(_db, **_kw):
        nonlocal second
        read_deadlines.append((second, _kw.get("publication_wait_deadline")))
        db = PublicationDB(second) if second == 35 or mode == "recover" and second >= 54 \
            else old_publication
        if mode == "rolling_stale" and second >= 51:
            db = PublicationDB(44)
        if mode in ("late_read", "edge_read", "late_checkpoint_read") and second == 70:
            db = PublicationDB(70)
            second = 72 if mode == "late_read" else 70.9
        if second >= 41 and mode == "wrong_epoch":
            db = PublicationDB(35, epoch=OTHER)
        allowed = {COMMIT}
        if second >= 41 and mode == "wrong_producer":
            db = PublicationDB(35)
            original_execute = db.execute
            different = "d" * 40
            allowed.add(different)

            def execute(sql, params=()):
                if "FROM analytics.native_public_trade_source_sessions" in sql:
                    return Row([(EPOCH, different)])
                if "FROM analytics.market_publications" in sql:
                    row = list(original_execute(sql, params).fetchone())
                    row[2] = different
                    return Row(tuple(row))
                return original_execute(sql, params)

            db.execute = execute
        if mode == "aged_during_read" and second == 54:
            pin = PublicationDB(54).pin()
            second = 60
            return pin, {}, frozenset(allowed)
        if mode == "aged_during_read" and second == 61:
            db = PublicationDB(61)
        pin = reader.read_entry_publication_pin(
            db, observed_at=Clock.now(UTC), accepted_producer_commits=frozenset(allowed),
            max_publication_age=timedelta(seconds=5), symbols=SYMS,
            intervals=("5", "15"), observer_closed_ref_wait=True,
        )
        return pin, {}, frozenset(allowed)

    def process(_writer, *, pin, **_kw):
        assert (Clock.now(UTC) - pin.as_of_second).total_seconds() <= 5
        processed.append(pin.publication_id)
        cursors.update(dict.fromkeys(worker._STRATEGIES, pin.publication_id))
        return 0, {}

    def sleep(_seconds):
        nonlocal second
        assert acquired == 1
        if second == 61 and mode == "aged_during_read":
            raise Finished()
        if second == 54 and mode == "recover":
            assert cursors == dict.fromkeys(worker._STRATEGIES, old_id + 19)
            raise Finished()
        if second >= 70.9 and mode in ("late_read", "edge_read", "late_checkpoint_read"):
            raise Finished()
        assert cursors == dict.fromkeys(worker._STRATEGIES, old_id)
        second += 1

    monkeypatch.setenv("CRIPTA_R06_PG_ONLY", "ENABLED")
    monkeypatch.setattr(worker, "_require_exclusive_systemd_owner", lambda: None)
    monkeypatch.setattr(worker.signal, "signal", lambda *_a: None)
    monkeypatch.setattr(worker, "datetime", Clock)
    monkeypatch.setattr(worker.time, "monotonic", lambda: float(second))
    monkeypatch.setattr(worker.time, "sleep", sleep)
    monkeypatch.setattr(worker.psycopg, "connect", lambda *_a, **_kw: next(connections))
    monkeypatch.setattr(worker, "_bundles", lambda *_a: bundles)
    monkeypatch.setattr(worker, "_engines", lambda *_a: dict.fromkeys(worker._STRATEGIES, object()))
    monkeypatch.setattr(worker, "_exact_scope_identity", lambda b: (b.card.strategy_id,))
    monkeypatch.setattr(worker, "entry_native_ttls",
                        lambda *_a: dict.fromkeys(SYMS, timedelta(seconds=60)))
    monkeypatch.setattr(worker, "_has_durable_decision_checkpoint", lambda *_a: True)
    monkeypatch.setattr(worker, "_one_pin", read_pin)
    def read_checkpoints(*_a, **_kw):
        nonlocal second
        checkpoint_reads.append(second)
        if mode == "late_checkpoint_read" and second == 70.9:
            second = 72
        return [(name, worker.VERSION, EPOCH, COMMIT) for name in worker._STRATEGIES]

    monkeypatch.setattr(worker, "_checkpoints", read_checkpoints)
    monkeypatch.setattr(worker, "_process_publication", process)
    monkeypatch.setattr(worker, "bridge_checkpoint_release",
                        lambda *_a, **_kw: pytest.fail("bridge reset"))
    monkeypatch.setattr(worker, "bootstrap_future_entry_checkpoints",
                        lambda *_a, **_kw: pytest.fail("re-registration"))

    from operations.monitoring import universal_entry_shadow as shadow

    monkeypatch.setattr(shadow, "_atomic_json",
                        lambda _path, payload: serialized_statuses.append(payload))

    def record_status(**status):
        statuses.append(status)
        status_cursors.append(dict(cursors))
        shadow._observer_status(**status)

    success = mode in ("recover", "edge_read", "aged_during_read")
    with pytest.raises(Finished if success else SystemExit) as stopped:
        worker.run_pg_only(
            loaded_commit=COMMIT, dsn="fake", write_status=record_status,
        )
    assert acquired == 1
    waits = [s for s in statuses if s["reason"] == "R06_PUBLICATION_AGE_WAIT"]
    if mode not in ("wrong_epoch", "wrong_producer"):
        assert waits
        assert all(s["sensor_status"]["financial_ready"] is False for s in waits)
        assert all(s["sensor_status"]["last_accepted_publication_id"] == old_id for s in waits)
        assert waits[0]["sensor_status"]["publication_age_wait"]["age_seconds"] == 6
        assert waits[0]["sensor_status"]["publication_age_wait"]["max_age_seconds"] == 5
        for i, status in enumerate(statuses):
            if status["reason"] != "R06_PUBLICATION_AGE_WAIT":
                continue
            assert status["state"] == "R06_PG_NO_ORDER_DEGRADED"
            assert status["fact_source_id"] == BYBIT_PUBLIC_MARKET_SOURCE_ID
            assert serialized_statuses[i]["observer_ready"] is False
            assert serialized_statuses[i]["trading_effect"] == "NONE"
            assert status_cursors[i] == dict.fromkeys(worker._STRATEGIES, old_id)
            evidence = status["sensor_status"]["publication_age_wait"]
            assert datetime.fromisoformat(evidence["observed_at"]) - datetime.fromisoformat(
                evidence["publication_as_of"]) == timedelta(seconds=evidence["age_seconds"])
    if mode in ("recover", "edge_read", "aged_during_read"):
        assert processed == [old_id, old_id + {"recover": 19, "edge_read": 35,
                                               "aged_during_read": 26}[mode]]
        assert serialized_statuses[-1]["observer_ready"] is True
    else:
        assert processed == [old_id]
        assert stopped.value.code == (44 if mode in ("wrong_epoch", "wrong_producer") else 43)
        assert cursors == dict.fromkeys(worker._STRATEGIES, old_id)
        assert serialized_statuses[-1]["observer_ready"] is False
        if mode in ("timeout", "rolling_stale", "late_read", "late_checkpoint_read"):
            assert "R06_PUBLICATION_AGE_WAIT_EXPIRED" in statuses[-1]["reason"]
            assert second == (71 if mode in ("timeout", "rolling_stale") else 72)
            if mode == "late_read":
                assert all(t < 70 for t in checkpoint_reads)
            if mode == "rolling_stale":
                assert waits[-1]["sensor_status"]["publication_age_wait"]["publication_id"] > old_id
        else:
            assert second == 41
    assert all(deadline == 71 for t, deadline in read_deadlines if t > 41)



@pytest.mark.parametrize(
    "mode", ["deadline_timeout", "ordinary_timeout", "user_cancel", "pg_error"],
)
def test_age_wait_read_timeout_preserves_unrelated_pg_errors(monkeypatch, mode):
    import psycopg

    now = 10.0 if mode == "ordinary_timeout" else 29.0
    deadline = 30.0
    statements = []
    if mode == "pg_error":
        error = psycopg.errors.SerializationFailure("serialization failure")
    else:
        message = ("canceling statement due to user request" if mode == "user_cancel"
                   else "canceling statement due to statement timeout")
        error = psycopg.errors.QueryCanceled(message)

    class Connection:
        def execute(self, sql, *_args, **_kw):
            statements.append(sql)
            if sql.startswith("SET LOCAL"):
                return Row(None)
            raise error

    monkeypatch.setattr(worker.time, "monotonic", lambda: now)
    db = worker._PublicationWaitDB(Connection(), deadline)
    if mode == "deadline_timeout":
        with pytest.raises(worker.R06PublishedEntryBlocked,
                           match="R06_PUBLICATION_AGE_WAIT_EXPIRED"):
            db.execute("SELECT 1")
    else:
        with pytest.raises(type(error)) as caught:
            db.execute("SELECT 1")
        assert caught.value is error
    assert statements == [
        f"SET LOCAL statement_timeout={20000 if mode == 'ordinary_timeout' else 1000}",
        "SELECT 1",
    ]


def test_age_wait_actual_one_pin_recomputes_sql_budget(monkeypatch):
    now = 10.0
    deadline = 12.0
    statements = []
    pin = PublicationDB(35).pin()

    class Connection:
        @contextmanager
        def transaction(self):
            yield self

        def execute(self, sql, *_args, **_kw):
            nonlocal now
            statements.append(sql)
            if sql.startswith("SET"):
                return Row(None)
            now += 0.25
            if "native_public_trade_source_sessions" in sql:
                return Row([(EPOCH, COMMIT)])
            return Row(None)

    def scope(db):
        db.execute("SELECT scope")
        return worker.FIVE

    def publication(db, **_kw):
        db.execute("SELECT publication")
        return pin

    def counts(db, **_kw):
        db.execute("SELECT counts")
        return {"5": 1}

    def seed(db, **_kw):
        db.execute("SELECT seed")
        return {}

    monkeypatch.setattr(worker.time, "monotonic", lambda: now)
    monkeypatch.setattr(worker, "verify_current_entry_plan_scope", scope)
    monkeypatch.setattr(worker, "verify_native_producer_code_compatibility",
                        lambda **_kw: frozenset({COMMIT}))
    monkeypatch.setattr(worker, "read_entry_publication_pin", publication)
    monkeypatch.setattr(worker, "recovery_counts", counts)
    monkeypatch.setattr(worker, "read_pinned_closed_seed", seed)
    with pytest.raises(worker.R06PublishedEntryBlocked, match="R06_PUBLICATION_AGE_WAIT_EXPIRED"):
        worker._one_pin(Connection(), at=pin.as_of_second, loaded=COMMIT,
                        publication_wait_deadline=deadline, expected_session=EPOCH,
                        expected_producer=COMMIT)
    # All data queries (not merely the first) receive the decreasing budget.
    limits = [int(s.split("=")[1]) for s in statements if s.startswith("SET LOCAL")]
    assert limits[1:] == [2000, 1750, 1500, 1250, 1000, 750, 500, 250]
    assert now == deadline


def test_age_wait_expiry_during_second_scope_rolls_back_both(monkeypatch):
    from bybit_workbench.universal_entry.p90l90_scoped_native_source import (
        NativeSourceEvidence,
        NativeSourceSymbolEvidence,
    )

    now = 70.0
    deadline = 71.0
    pin = PublicationDB(35).pin()
    checkpoints = dict.fromkeys(worker._STRATEGIES, pin.publication_id - 1)
    before = dict(checkpoints)
    scopes = tuple(SimpleNamespace(card=SimpleNamespace(strategy_id=n))
                   for n in worker._STRATEGIES)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=UTC):
            return pin.as_of_second

    class Writer:
        @contextmanager
        def transaction(self):
            try:
                yield self
            except BaseException:
                checkpoints.update(before)
                raise

    def source(_db, *, symbols, observed_at, **_kw):
        return NativeSourceEvidence(
            BYBIT_PUBLIC_MARKET_SOURCE_ID, EPOCH, COMMIT, observed_at,
            {s: NativeSourceSymbolEvidence(s, True, "READY") for s in symbols},
        )

    def observe(_db, **kw):
        nonlocal now
        checkpoints[kw["bundle"].card.strategy_id] = pin.publication_id
        now += 0.6
        return 0

    monkeypatch.setattr(worker, "datetime", Clock)
    monkeypatch.setattr(worker.time, "monotonic", lambda: now)
    monkeypatch.setattr(worker, "read_scoped_native_source", source)
    monkeypatch.setattr(r06_entry_resume, "scope_waits_at_bootstrap", lambda *_a, **_k: False)
    monkeypatch.setattr(worker, "scope_geometry_ready", lambda *_a: True)
    monkeypatch.setattr(worker, "_observe_one", observe)
    with pytest.raises(worker.R06PublishedEntryBlocked, match="R06_PUBLICATION_AGE_WAIT_EXPIRED"):
        worker._process_publication(
            Writer(), pin=pin, history={}, bundles=scopes,
            engines=dict.fromkeys(worker._STRATEGIES, object()), commits=frozenset({COMMIT}),
            loaded=COMMIT, ttls=dict.fromkeys(SYMS, timedelta(seconds=30)),
            publication_wait_deadline=deadline,
        )
    assert checkpoints == before



@pytest.mark.parametrize("session,producer", [(OTHER, COMMIT), (EPOCH, "d"*40)])
def test_age_wait_rejects_foreign_source_before_publication_query(monkeypatch, session, producer):
    class Connection:
        @contextmanager
        def transaction(self):
            yield self

        def execute(self, sql, *_args, **_kw):
            if sql.startswith("SET"):
                return Row(None)
            assert "native_public_trade_source_sessions" in sql
            return Row([(session, producer)])

    monkeypatch.setattr(worker.time, "monotonic", lambda: 10.0)
    monkeypatch.setattr(worker, "verify_current_entry_plan_scope", lambda _db: worker.FIVE)
    monkeypatch.setattr(worker, "read_entry_publication_pin",
                        lambda *_a, **_kw: pytest.fail("foreign source pin read"))
    with pytest.raises(worker.R06PublishedEntryBlocked,
                       match="R06_PUBLICATION_AGE_RECOVERY_IDENTITY_INVALID"):
        worker._one_pin(Connection(), at=BASE, loaded=COMMIT,
                        publication_wait_deadline=20.0, expected_session=EPOCH,
                        expected_producer=COMMIT)


def test_age_wait_never_issues_checkpoint_sql_after_deadline(monkeypatch):
    now = 10.0
    statements = []

    class Connection:
        def execute(self, sql, *_args, **_kw):
            statements.append(sql)
            return Row(None)

    monkeypatch.setattr(worker.time, "monotonic", lambda: now)
    db = worker._PublicationWaitDB(Connection(), 11.0)
    db.execute("SELECT 1")
    now = 11.0
    with pytest.raises(worker.R06PublishedEntryBlocked, match="R06_PUBLICATION_AGE_WAIT_EXPIRED"):
        db.execute("UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints")
    assert statements == ["SET LOCAL statement_timeout=1000", "SELECT 1"]
