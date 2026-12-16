"""R06 physical PG-only no-order Entry automaton durability and fail-closed tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from bybit_workbench.domain.models import Candle
from bybit_workbench.universal_entry.p90_r06_no_order_state import (
    R06NoOrderStateBlocked,
    advance_symbol,
    dump_symbol,
    restore_symbol,
)
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID
from bybit_workbench.universal_entry.p90l90_real_contract_v3 import ALLOWED_SYMBOLS
from bybit_workbench.universal_entry.p90l90_scoped_native_source import OrderedNativeTrade
from operations.monitoring import r06_pg_only_entry as mod

BASE = datetime(2026, 1, 1, tzinfo=UTC)
BOUNDARY = BASE + timedelta(days=9)
D = Decimal
SYMBOL = "LTCUSDT"

def candles(minutes: int, count: int, symbol: str = SYMBOL) -> tuple[Candle, ...]:
    delta = timedelta(minutes=minutes)
    start = BOUNDARY - count*delta
    return tuple(
        Candle(
            symbol=symbol,timeframe=str(minutes),
            opened_at=start + i*delta,
            closed_at=start + (i+1)*delta,
            open=D("100"),high=D("110"),low=D("90"),
            close=D("100"),volume=D("1"),
        ) for i in range(count)
    )

@pytest.fixture(scope="module")
def history():
    return candles(5,2600),candles(15,1000)

@pytest.mark.parametrize(("previous","price","side"),[
    ("91","90","LONG"),("109","110","SHORT"),
])
def test_exact_first_crossing_durable_after_restart(history,previous,price,side):
    f,q=history
    state=restore_symbol(None,five=f,fifteen=q,published_closed_at=BOUNDARY)
    assert advance_symbol(
        state,price=D(previous),event_at=BOUNDARY+timedelta(seconds=1),
        five=f,fifteen=q,published_closed_at=BOUNDARY,
    ) == ()
    out=advance_symbol(
        state,price=D(price),event_at=BOUNDARY+timedelta(seconds=2),
        five=f,fifteen=q,published_closed_at=BOUNDARY,
    )
    assert len(out)==1 and out[0].side==side
    saved=dump_symbol(state)
    assert saved["seen"]==[side]
    restarted=restore_symbol(saved,five=f,fifteen=q,published_closed_at=BOUNDARY)
    advance_symbol(
        restarted,price=D(previous),event_at=BOUNDARY+timedelta(seconds=3),
        five=f,fifteen=q,published_closed_at=BOUNDARY,
    )
    assert advance_symbol(
        restarted,price=D(price),event_at=BOUNDARY+timedelta(seconds=4),
        five=f,fifteen=q,published_closed_at=BOUNDARY,
    ) == ()
    assert dump_symbol(restarted)["seen"]==[side]

@pytest.mark.parametrize("bad",[
    {"previous_price":"NaN","previous_at":BOUNDARY.isoformat(),
     "geometry_at":BOUNDARY.isoformat(),"seen":[]},
    {"previous_price":"100","previous_at":BOUNDARY.isoformat(),
     "geometry_at":BOUNDARY.isoformat(),"seen":["LONG","LONG"]},
    {"previous_price":"100","previous_at":"not-a-date",
     "geometry_at":BOUNDARY.isoformat(),"seen":[]},
    {"previous_price":"100","previous_at":BOUNDARY.isoformat(),
     "geometry_at":(BOUNDARY+timedelta(minutes=5)).isoformat(),"seen":[]},
])
def test_corrupt_persisted_native_state_never_restores(history,bad):
    f,q=history
    with pytest.raises(R06NoOrderStateBlocked):
        restore_symbol(bad,five=f,fifteen=q,published_closed_at=BOUNDARY)

def test_recovery_rejects_changed_historical_h9_bars(history):
    f,q=history
    state=restore_symbol(None,five=f,fifteen=q,published_closed_at=BOUNDARY)
    advance_symbol(
        state,price=D("91"),event_at=BOUNDARY+timedelta(seconds=1),
        five=f,fifteen=q,published_closed_at=BOUNDARY,
    )
    saved=dump_symbol(state)
    corrupt=f[:-1]+(replace(f[-1],high=D("110.25")),)
    with pytest.raises(R06NoOrderStateBlocked,match="GEOMETRY_CHANGED"):
        restore_symbol(saved,five=corrupt,fifteen=q,published_closed_at=BOUNDARY)


def test_missing_prev7d_never_creates_causal_signal(history):
    f,q=history
    model=restore_symbol(None,five=f,fifteen=q,published_closed_at=BOUNDARY)
    with pytest.raises(R06NoOrderStateBlocked,match="GEOMETRY_UNVERIFIED"):
        advance_symbol(
            model,price=D("91"),event_at=BOUNDARY+timedelta(seconds=1),
            five=f[-200:],fifteen=q,published_closed_at=BOUNDARY,
        )

def test_no_future_or_out_of_order_native_event(history):
    f,q=history
    model=restore_symbol(None,five=f,fifteen=q,published_closed_at=BOUNDARY)
    with pytest.raises(R06NoOrderStateBlocked,match="UNPUBLISHED"):
        advance_symbol(
            model,price=D("91"),event_at=BOUNDARY+timedelta(minutes=5),
            five=f,fifteen=q,published_closed_at=BOUNDARY,
        )
    advance_symbol(
        model,price=D("91"),event_at=BOUNDARY+timedelta(seconds=3),
        five=f,fifteen=q,published_closed_at=BOUNDARY,
    )
    with pytest.raises(R06NoOrderStateBlocked,match="CAUSAL_INVALID"):
        advance_symbol(
            model,price=D("90"),event_at=BOUNDARY+timedelta(seconds=2),
            five=f,fifteen=q,published_closed_at=BOUNDARY,
        )

class Row:
    def __init__(self,data=None,rowcount=1):
        self.data=data
        self.rowcount=rowcount
    def fetchone(self):
        return self.data

class FakeWriter:
    def __init__(self):
        self.queries=[]
        self.state={"version":1,"by_symbol":{}}
        self.last_pub=44
    def execute(self,sql,params=()):
        self.queries.append((sql,params))
        if "SELECT causal_state,last_publication_id" in sql:
            return Row((self.state,self.last_pub,BOUNDARY))
        if "INSERT INTO strategy_entry.p90_r06_publication_observations" in sql:
            return Row()
        if "UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints" in sql:
            self.state=__import__("json").loads(params[0])
            self.last_pub=params[1]
            return Row()
        raise AssertionError(sql)

@pytest.fixture
def controlled(monkeypatch):
    # These geometry/causal-state tests substitute the dispatcher itself.
    # The actual row-lock/clock boundary is tested independently below.
    monkeypatch.setattr(mod, "_locked_dispatch_at", lambda _db, *, at, **_kw: at)
    pin=SimpleNamespace(
        publication_id=45,source_session_id="a"*32,
        closed_refs={sym:{"5":BOUNDARY.isoformat()}
                     for sym in ALLOWED_SYMBOLS[MAIN_ID]},
    )
    bundle=SimpleNamespace(
        card=SimpleNamespace(strategy_id=MAIN_ID),
        entry_plan=SimpleNamespace(entry_plan_fingerprint="b"*64),
        exit_plan=SimpleNamespace(exit_plan_fingerprint="c"*64),
    )
    return pin,bundle

def scoped_history(history):
    f,q=history
    return {sym:{"5":f if sym==SYMBOL else candles(5,2592,sym),
                 "15":q if sym==SYMBOL else candles(15,864,sym)}
            for sym in ALLOWED_SYMBOLS[MAIN_ID]}


def test_pg_only_cutover_cannot_be_launched_from_ordinary_shell(monkeypatch):
    monkeypatch.setattr(
        mod.Path, "read_text",
        lambda _self, **_kw: "0::/user.slice/user-1000.slice",
    )
    monkeypatch.setattr(mod, "_runtime_actor_verified", lambda: True)
    monkeypatch.setenv("INVOCATION_ID", "test")
    with pytest.raises(mod.R06PublishedEntryBlocked,match="EXCLUSIVITY"):
        mod._require_exclusive_systemd_owner()


def test_same_unit_cgroup_is_required_before_source_only_start(monkeypatch):
    monkeypatch.setattr(
        mod.Path, "read_text",
        lambda _self, **_kw:
            "0::/system.slice/cripta-universal-entry-observer.service",
    )
    monkeypatch.setattr(mod, "_runtime_actor_verified", lambda: True)
    monkeypatch.setenv("INVOCATION_ID", "test")
    mod._require_exclusive_systemd_owner()


def test_source_only_native_callback_and_cursor_share_publication_atomic_state(
    monkeypatch,history,controlled,
):
    f,q=history
    pin,bundle=controlled
    writer=FakeWriter()
    batch=(
        OrderedNativeTrade(10,0,SYMBOL,100,"p1",BOUNDARY+timedelta(seconds=1),
                           D("91"),D("1"),"Buy",BOUNDARY+timedelta(seconds=1)),
        OrderedNativeTrade(10,1,SYMBOL,101,"p2",BOUNDARY+timedelta(seconds=2),
                           D("90"),D("1"),"Sell",BOUNDARY+timedelta(seconds=2)),
    )
    def deliver(_writer,*,on_publication_trade,**_kw):
        for event in batch:
            on_publication_trade(event,pin.publication_id)
        return batch
    monkeypatch.setattr(mod,"consume_pinned_entry_native_batch",deliver)
    signal=SimpleNamespace(
        strategy_id=MAIN_ID,entry_plan_fingerprint=bundle.entry_plan.entry_plan_fingerprint,
        signal_id="s1",direction=SimpleNamespace(value="LONG"),
    )
    evaluated=SimpleNamespace(
        decision=None,execution_request=None,notifications=(),
        account_outcomes=(),signal=signal,
    )
    calls = []

    def source_only_process(*args, **kwargs):
        calls.append((args, kwargs))
        return (evaluated,)

    engine=SimpleNamespace(process=source_only_process)
    # Source-only test has no real execution side effects, just audit records.
    count=mod._observe_one(
        writer,pin=pin,history=scoped_history(history),
        source=object(),bundle=bundle,engine=engine,loaded="d"*40,
        at=BOUNDARY+timedelta(seconds=3),
    )
    assert count==1
    assert len(calls) == 1
    assert calls[0][1]["p90_source_only_candidate"] is True
    assert calls[0][1]["allow_new_signals"] is True
    assert "real_admission_required_for" not in calls[0][1]
    assert "account_admissions" not in calls[0][1]
    assert writer.last_pub==45
    assert writer.state["by_symbol"][SYMBOL]["seen"]==["LONG"]
    assert sum(
        "INSERT INTO strategy_entry.p90_r06_publication_observations" in sql
        for sql, _ in writer.queries
    ) == 1
    # A restart reconstructs current previous/seen; never reopens a crossing.
    recovered=restore_symbol(
        writer.state["by_symbol"][SYMBOL],five=f,fifteen=q,
        published_closed_at=BOUNDARY,
    )
    assert recovered.previous_price==D("90")
    assert recovered.seen=={"LONG"}

def test_idle_publication_advances_lineage_without_inventing_signal(
    monkeypatch,history,controlled,
):
    f,q=history
    pin,bundle=controlled
    writer=FakeWriter()
    monkeypatch.setattr(mod,"consume_pinned_entry_native_batch",
                        lambda *_a,**_kw: ())
    engine=SimpleNamespace(process=lambda *_a,**_kw:pytest.fail("ghost Entry"))
    assert mod._observe_one(
        writer,pin=pin,history=scoped_history(history),
        source=object(),bundle=bundle,engine=engine,loaded="d"*40,
        at=BOUNDARY+timedelta(seconds=3),
    ) == 0
    assert writer.last_pub==45
    assert writer.state["by_symbol"]=={}

def test_any_financial_effect_blocks_before_no_order_state_commit(
    monkeypatch,history,controlled,
):
    f,q=history
    pin,bundle=controlled
    writer=FakeWriter()
    batch=(
        OrderedNativeTrade(10,0,SYMBOL,100,"p1",BOUNDARY+timedelta(seconds=1),
                           D("91"),D("1"),"Buy",BOUNDARY+timedelta(seconds=1)),
        OrderedNativeTrade(10,1,SYMBOL,101,"p2",BOUNDARY+timedelta(seconds=2),
                           D("90"),D("1"),"Sell",BOUNDARY+timedelta(seconds=2)),
    )
    def deliver(_writer,*,on_publication_trade,**_kw):
        for event in batch:
            on_publication_trade(event,pin.publication_id)
        return batch
    monkeypatch.setattr(mod,"consume_pinned_entry_native_batch",deliver)
    unsafe=SimpleNamespace(
        decision=object(),execution_request=None,notifications=(),
        account_outcomes=(),signal=SimpleNamespace(
            strategy_id=MAIN_ID,
            entry_plan_fingerprint=bundle.entry_plan.entry_plan_fingerprint,
        ),
    )
    with pytest.raises(mod.R06PublishedEntryBlocked,match="FINANCIAL"):
        mod._observe_one(
            writer,pin=pin,history=scoped_history(history),
            source=object(),bundle=bundle,
            engine=SimpleNamespace(process=lambda *_a,**_kw:(unsafe,)),
            loaded="d"*40,at=BOUNDARY+timedelta(seconds=3),
        )
    assert not any("UPDATE strategy_entry" in sql for sql,_ in writer.queries)



@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (mod.EntryPublicationUnavailable("PUBLICATION_STALE"), True),
        (mod.psycopg.errors.SerializationFailure("PG_CONFLICT"), True),
        (mod.R06FreshCutoverBlocked("R06_NEW_PUBLICATION_UNVERIFIED"), True),
        (mod.R06FreshCutoverBlocked("R06_START_PUBLICATION_STALE_OR_CHANGED"), True),
        (mod.R06FreshCutoverBlocked("R06_FUTURE_CLOSED_BOUNDARY_NOT_REACHED"), True),
        (mod.R06FreshCutoverBlocked("R06_5M_CLOSED_BOUNDARY_NOT_COMMON"), True),
        (mod.R06PublishedEntryBlocked("R06_SOURCE_EPOCH_UNAVAILABLE"), True),
        (mod.R06PublishedEntryBlocked("R06_SOURCE_EPOCH_AMBIGUOUS"), False),
        (mod.R06PublishedEntryBlocked("R06_PLAN_SCOPE_UNVERIFIED"), False),
        (mod.R06FreshCutoverBlocked("R06_BOOTSTRAP_CONTRACT_INVALID"), False),
        (ValueError("program defect"), False),
    ],
)
def test_pre_cursor_transient_retries_only_preapproved_source_wait(error, expected):
    assert mod._bootstrap_transient_retryable(
        error, detached_at=BASE, observed_at=BASE + timedelta(minutes=2),
    ) is expected


@pytest.mark.parametrize("err", [
    mod.EntryPublicationUnavailable("PUBLICATION_STALE"),
    mod.psycopg.errors.SerializationFailure("PG_CONFLICT"),
    mod.R06PublishedEntryBlocked("R06_SOURCE_EPOCH_UNAVAILABLE"),
])
def test_pre_cursor_transient_must_expire_at_existing_10_minute_budget(err):
    assert mod._bootstrap_transient_retryable(
        err, detached_at=BASE, observed_at=BASE + timedelta(minutes=10),
    )
    assert not mod._bootstrap_transient_retryable(
        err, detached_at=BASE,
        observed_at=BASE + timedelta(minutes=10, microseconds=1),
    )
    assert not mod._bootstrap_transient_retryable(
        err, detached_at=BASE, observed_at=BASE - timedelta(seconds=1),
    )



def test_runtime_current_source_loss_or_zero_active_gap_is_recoverable():
    assert mod._worker_exit_status(
        mod.R06PublishedEntryBlocked(
            "R06_PUBLISHED_NATIVE_SOURCE_NOT_CURRENT:scope"
        )
    ) == 43
    assert mod._worker_exit_status(
        mod.R06PublishedEntryBlocked("R06_SOURCE_EPOCH_UNAVAILABLE")
    ) == 43
    assert mod._worker_exit_status(
        mod.R06PublishedEntryBlocked("R06_SOURCE_EPOCH_AMBIGUOUS")
    ) == 44
    assert mod._worker_exit_status(
        mod.R06FreshCutoverBlocked("R06_START_PUBLICATION_STALE_OR_CHANGED")
    ) == 44


def test_observer_systemd_recovery_is_finite_and_terminal_42_44_stay_blocked():
    unit = (
        Path(__file__).resolve().parents[1]
        / "operations/systemd/cripta-universal-entry-observer.service"
    ).read_text(encoding="utf-8")
    assert "Restart=on-failure" in unit
    assert "RestartPreventExitStatus=42 44" in unit
    assert "StartLimitIntervalSec=300" in unit
    assert "StartLimitBurst=3" in unit


def test_worker_failure_classification_never_leaks_private_exception_detail():
    assert mod._worker_block_code(
        mod.R06FreshCutoverBlocked("R06_NEW_PUBLICATION_UNVERIFIED"),
    ) == "R06_NEW_PUBLICATION_UNVERIFIED"
    assert mod._worker_block_code(
        ValueError("API_SECRET=DO_NOT_LOG"),
    ) == "R06_UNCLASSIFIED_RUNTIME_EXCEPTION"
    assert mod._worker_block_code(
        mod.psycopg.errors.SerializationFailure("sensitive DB params"),
    ) == "R06_PG_SERIALIZATION_CONFLICT"
    assert mod._worker_block_code(
        mod.R06PublishedEntryBlocked(
            "R06_PUBLISHED_NATIVE_SOURCE_NOT_CURRENT:private-name"
        ),
    ) == "R06_PUBLISHED_NATIVE_SOURCE_NOT_CURRENT"
    assert mod._worker_block_code(
        RuntimeError("P90L90_PRECOMPUTED_REAL_ADMISSION_FORBIDDEN"),
    ) == "P90L90_PRECOMPUTED_REAL_ADMISSION_FORBIDDEN"
    assert mod._worker_exit_status(
        RuntimeError("P90L90_PRECOMPUTED_REAL_ADMISSION_FORBIDDEN"),
    ) == 44


@pytest.mark.parametrize("legacy", [False, True])
def test_exact_seed_survives_changed_read_windows_restart_and_new_closed_bars(
    monkeypatch, controlled, legacy,
):
    """Non-flat ATR seed exposes the rolling-window fingerprint regression."""
    pin, bundle = controlled
    writer = FakeWriter()

    def variable(tf, count, end, symbol):
        step = timedelta(minutes=tf)
        start = end-count*step
        return tuple(Candle(
            symbol=symbol, timeframe=str(tf), opened_at=start+i*step,
            closed_at=start+(i+1)*step, open=D("100"), close=D("100"),
            high=D("110")+D(int((start+i*step).timestamp())//300 % 19)/100,
            low=D("90")-D(int((start+i*step).timestamp())//300 % 11)/100,
            volume=D("1"),
        ) for i in range(count))

    def histories(end, count):
        fifteen = end.replace(minute=end.minute//15*15)
        return {sym: {"5": variable(5, count, end, sym),
                      "15": variable(15, 1000, fifteen, sym)}
                for sym in ALLOWED_SYMBOLS[MAIN_ID]}

    if legacy:
        # Actual pre-fix recovery seeded a new boundary from 2601 bars.
        close = BOUNDARY+timedelta(minutes=5)
        history = histories(close, 2601)
        model = restore_symbol(None, five=history[SYMBOL]["5"],
                               fifteen=history[SYMBOL]["15"], published_closed_at=close)
        advance_symbol(model, price=D("100"), event_at=close+timedelta(seconds=1),
                       five=history[SYMBOL]["5"], fifteen=history[SYMBOL]["15"],
                       published_closed_at=close)
        writer.state = {"version": 1, "by_symbol": {SYMBOL: dump_symbol(model)}}
        steps = [(close, 2601), (close, 2603),
                 (close+timedelta(minutes=5), 2602),
                 (close+timedelta(minutes=5), 2600)]
    else:
        steps = [(BOUNDARY, 2600), (BOUNDARY, 2603),
                 (BOUNDARY+timedelta(minutes=5), 2601),
                 (BOUNDARY+timedelta(minutes=5), 2600)]
    old = None
    old_close = None
    for i, (close, count) in enumerate(steps):
        pin.publication_id += 1
        pin.closed_refs = {sym: {"5": close.isoformat()}
                           for sym in ALLOWED_SYMBOLS[MAIN_ID]}
        event_at = close+timedelta(seconds=i+2)
        event = OrderedNativeTrade(100+i, 0, SYMBOL, 100+i, f"seed-{i}", event_at,
                                   D("100"), D("1"), "Buy", event_at)

        def deliver(_writer, *, on_publication_trade, _event=event, **_kw):
            on_publication_trade(_event, pin.publication_id)
            return (_event,)

        monkeypatch.setattr(mod, "consume_pinned_entry_native_batch", deliver)
        mod._observe_one(
            writer, pin=pin, history=histories(close, count), source=object(),
            bundle=bundle, engine=SimpleNamespace(process=lambda *_a, **_kw: ()),
            loaded="d"*40, at=event_at,
        )
        current = writer.state["by_symbol"][SYMBOL]["geometry_fingerprint"]
        if close == old_close:
            assert current == old
        old, old_close = current, close
    assert writer.state["seed_counts_by_symbol"][SYMBOL] == {"5": 2600, "15": 1000}



@pytest.mark.parametrize("phase", ["pin", "proof", "bootstrap", "after_commit", "expired"])
def test_worker_retries_conflict_with_fresh_proof_only_before_commit(monkeypatch, phase):
    """Drive the real worker loop; never depend on its source text."""
    from contextlib import contextmanager

    class Finished(BaseException):
        pass

    calls = []
    committed = []
    conflicted = False
    loaded = "d" * 40

    class Clock(datetime):
        @classmethod
        def now(cls, _zone):
            if calls and phase == "expired":
                return BASE + timedelta(minutes=11)
            return BASE

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql, _params=()):
            assert "pg_try_advisory_lock" in sql
            return Row((True,))

        @contextmanager
        def transaction(self):
            calls.append("begin")
            try:
                yield self
            except BaseException:
                calls.append("rollback")
                raise
            else:
                calls.append("commit")

    writer, reader = Connection(), Connection()
    connections = iter((writer, reader))
    pin = SimpleNamespace(
        publication_id=45, source_session_id="a" * 32,
        closed_refs={symbol: {"5": (BASE + timedelta(minutes=5)).isoformat()}
                     for symbol in mod.FIVE},
    )

    def conflict_once(where):
        nonlocal conflicted
        calls.append(where)
        if not conflicted and (
            phase == where or phase == "expired" and where == "bootstrap"
        ):
            conflicted = True
            raise mod.psycopg.errors.SerializationFailure("private DB detail")

    def one_pin(*_args, **_kwargs):
        conflict_once("pin")
        if phase == "after_commit" and committed:
            raise mod.psycopg.errors.SerializationFailure("private DB detail")
        return pin, {}, frozenset()

    def proof(*_args, **_kwargs):
        conflict_once("proof")
        return object()

    def bootstrap(db, **kwargs):
        assert db is writer and kwargs["readonly_connection"] is reader
        with db.transaction():
            conflict_once("bootstrap")
            committed.extend((MAIN_ID, "sub"))
        return tuple(committed)

    def checkpoints(*_args, **_kwargs):
        if committed:
            raise Finished()
        return ()

    def sleep(delay):
        assert delay == 1.0
        calls.append("retry")

    def safety(*_args):
        calls.append("safety")

    monkeypatch.setenv("CRIPTA_R06_PG_ONLY", "ENABLED")
    monkeypatch.setattr(mod, "_require_exclusive_systemd_owner", lambda: None)
    monkeypatch.setattr(mod.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(mod, "datetime", Clock)
    monkeypatch.setattr(mod.psycopg, "connect", lambda *_args, **_kw: next(connections))
    monkeypatch.setattr(mod, "_bundles", lambda *_args: ())
    monkeypatch.setattr(mod, "_engines", lambda *_args: {})
    monkeypatch.setattr(mod, "_has_durable_decision_checkpoint", lambda *_args: False)
    monkeypatch.setattr(mod, "_require_no_exposure_or_requests", safety)
    monkeypatch.setattr(mod, "_one_pin", one_pin)
    monkeypatch.setattr(mod, "_checkpoints", checkpoints)
    monkeypatch.setattr(mod, "verify_r06_fresh_publication", proof)
    monkeypatch.setattr(mod, "bootstrap_future_entry_checkpoints", bootstrap)
    monkeypatch.setattr(mod.time, "sleep", sleep)
    # Reader's SET TRANSACTION is the only statement inside its proof.
    reader.execute = lambda sql, _params=(): Row()
    statuses = []
    terminal = SystemExit if phase in ("after_commit", "expired") else Finished
    with pytest.raises(terminal) as result:
        mod.run_pg_only(
            loaded_commit=loaded, dsn="fake",
            write_status=lambda **state: statuses.append(state),
        )
    if phase in ("after_commit", "expired"):
        assert result.value.code == 44
        assert calls.count("retry") == 0
        assert statuses[-1]["reason"].endswith("R06_PG_SERIALIZATION_CONFLICT")
        assert "private DB detail" not in statuses[-1]["reason"]
        assert len(committed) == (2 if phase == "after_commit" else 0)
    else:
        assert calls.count("retry") == 1
        retry = calls.index("retry")
        # Every retry must revisit safety and select a new immutable pin.
        assert calls[retry + 1:retry + 3] == ["safety", "pin"]
        assert len(committed) == 2
        if phase in ("proof", "bootstrap"):
            assert "rollback" in calls[:retry]
        assert not any(state["state"] == "BLOCKED" for state in statuses)


def test_component_actor_refuses_unpinned_root_without_legacy_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv("CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT",str(tmp_path))
    monkeypatch.setenv("CRIPTA_RELEASE_COMMIT","a"*40)
    (tmp_path/"COMPONENT_INSTALLED_COMMIT").write_text("a"*40+"\n")
    assert mod._runtime_actor_verified() is False


@pytest.mark.parametrize("clock_delta,accepted_delta,state,producer,expected", [
    (3, 3, "ACTIVE", "a" * 40, None),
    (6, 6, "ACTIVE", "a" * 40, "R06_DISPATCH_PIN_EXPIRED"),
    (3, 3, "GAP", "a" * 40, "R06_DISPATCH_SOURCE_IDENTITY_CHANGED"),
    (3, 3, "ACTIVE", "f" * 40, "R06_DISPATCH_SOURCE_IDENTITY_CHANGED"),
    (0, -30, "ACTIVE", "a" * 40, None),
    (0, -31, "ACTIVE", "a" * 40, "R06_DISPATCH_SOURCE_TIMESTAMP_NOT_CURRENT"),
    (0, -40, "ACTIVE", "a" * 40, "R06_DISPATCH_SOURCE_TIMESTAMP_NOT_CURRENT"),
    (0, 2, "ACTIVE", "a" * 40, None),
    (0, 3, "ACTIVE", "a" * 40, "R06_DISPATCH_SOURCE_TIMESTAMP_NOT_CURRENT"),
    (-1, 0, "ACTIVE", "a" * 40, "R06_DISPATCH_SOURCE_CLOCK_INVALID"),
])
def test_dispatch_source_row_is_locked_before_clock(
    clock_delta, accepted_delta, state, producer, expected,
):
    source = SimpleNamespace(
        session_id="b" * 32, producer_release_commit="a" * 40,
        market_source_id="ms-bybit-mainnet-public-v1",
    )
    pin = mod.EntryPublicationPin(
        publication_id=45, source_session_id=source.session_id,
        producer_release_commit=source.producer_release_commit,
        as_of_second=BOUNDARY, native_watermarks={}, closed_refs={},
    )
    queries = []

    def execute(sql, params=()):
        queries.append(sql)
        if "FOR SHARE" in sql:
            assert params == (source.session_id, source.market_source_id)
            return Row((state, producer, None, BOUNDARY + timedelta(seconds=accepted_delta)))
        assert sql == "SELECT clock_timestamp()" and "FOR SHARE" in queries[0]
        return Row((BOUNDARY + timedelta(seconds=clock_delta),))

    db = SimpleNamespace(execute=execute)
    if expected is None:
        assert mod._locked_dispatch_at(db, pin=pin, source=source, at=BOUNDARY) == (
            BOUNDARY + timedelta(seconds=clock_delta)
        )
    else:
        with pytest.raises(mod.R06PublishedEntryBlocked, match=expected) as caught:
            mod._locked_dispatch_at(db, pin=pin, source=source, at=BOUNDARY)
        if expected == "R06_DISPATCH_SOURCE_TIMESTAMP_NOT_CURRENT" and (
            clock_delta - accepted_delta > 30
        ):
            assert type(caught.value) is mod.DispatchSourceStale
            assert caught.value.evidence["source_age_seconds"] == clock_delta - accepted_delta
            assert caught.value.evidence["max_source_age_seconds"] == 30
            assert caught.value.evidence["publication_id"] == pin.publication_id
            assert caught.value.evidence["last_accepted_at"] == (
                BOUNDARY + timedelta(seconds=accepted_delta)
            ).isoformat()
        elif expected != "R06_DISPATCH_PIN_EXPIRED":
            assert type(caught.value) is mod.R06PublishedEntryBlocked


@pytest.mark.parametrize("reason,age,expected", [
    ("P90_SCOPED_PUBLICATION_STALE_BEFORE_DECISION", 6, mod.DispatchPinExpired),
    ("P90_SCOPED_PUBLICATION_STALE_BEFORE_DECISION", 1, mod.P90ScopedConsumerBlocked),
    ("P90_SCOPED_PUBLICATION_STALE_BEFORE_DECISION", -1, mod.P90ScopedConsumerBlocked),
    ("P90_SCOPED_PUBLICATION_STALE_BEFORE_DECISION", None, mod.P90ScopedConsumerBlocked),
    ("P90_SCOPED_PUBLICATION_EPOCH_CHANGED", 6, mod.P90ScopedConsumerBlocked),
])
def test_inner_dispatch_refusal_requires_proved_expired_pin(
    history, controlled, monkeypatch, reason, age, expected,
):
    from bybit_workbench.market_data.entry_publication_reader import EntryPublicationPin

    old_pin, bundle = controlled
    pin = EntryPublicationPin(
        publication_id=old_pin.publication_id,
        source_session_id=old_pin.source_session_id,
        producer_release_commit="a" * 40,
        as_of_second=BOUNDARY,
        native_watermarks={},
        closed_refs=old_pin.closed_refs,
    )
    source = SimpleNamespace(session_id=pin.source_session_id,
                             producer_release_commit=pin.producer_release_commit)

    class ClockWriter(FakeWriter):
        def execute(self, sql, params=()):
            if sql == "SELECT clock_timestamp()":
                self.queries.append((sql, params))
                return Row(None if age is None else (BOUNDARY + timedelta(seconds=age),))
            return super().execute(sql, params)

    writer = ClockWriter()

    def dispatch(*args, **kwargs):
        raise mod.P90ScopedConsumerBlocked(reason)

    monkeypatch.setattr(mod, "consume_pinned_entry_native_batch", dispatch)
    with pytest.raises(expected) as caught:
        mod._observe_one(
            writer, pin=pin, history=scoped_history(history), source=source,
            bundle=bundle, engine=SimpleNamespace(), loaded="d" * 40, at=BOUNDARY,
        )
    assert type(caught.value) is expected
    if expected is mod.DispatchPinExpired:
        assert caught.value.evidence["observed_at"] == (
            BOUNDARY + timedelta(seconds=6)
        ).isoformat()
        assert caught.value.evidence["publication_id"] == pin.publication_id
    assert writer.last_pub == 44
    assert all(sql.startswith("SELECT") for sql, _ in writer.queries)
    if reason != "P90_SCOPED_PUBLICATION_STALE_BEFORE_DECISION":
        assert not any(sql == "SELECT clock_timestamp()" for sql, _ in writer.queries)


@pytest.mark.parametrize("old,active,expected", [
    (("GAP", "b"*40, BASE), [("c"*32,)], True),
    (("GAP", "b"*40, BASE), [], True),
    (("ACTIVE", "b"*40, None), [], False),
    (("GAP", "d"*40, BASE), [], False),
    (("GAP", "b"*40, None), [], False),
    (("GAP", "b"*40, BASE), [("a"*32,)], False),
    (("GAP", "b"*40, BASE), [("c"*32,), ("d"*32,)], False),
    (None, [], False),
])
def test_inprocess_epoch_recovery_requires_exact_terminal_gap(old, active, expected):
    from contextlib import nullcontext

    calls = []

    class Reader:
        def transaction(self):
            return nullcontext()

        def execute(self, sql, params=()):
            calls.append((sql, params))
            if "ended_at" in sql:
                return SimpleNamespace(fetchone=lambda: old)
            if "state='ACTIVE'" in sql:
                return SimpleNamespace(fetchall=lambda: active)
            return None

    assert mod._confirmed_terminal_gap(Reader(), "a"*32, "b"*40) is expected
    assert calls[0][0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
    assert calls[2][1] == (mod._SOURCE, "a"*32)


def test_source_gap_reboots_only_decision_epoch_not_worker_or_pg_owner(monkeypatch):
    """Real run_pg_only loop: two epochs, one owner lock, no stale replay."""
    from contextlib import nullcontext

    class Finished(BaseException):
        pass

    calls, statuses = [], []
    loaded, producer = "d"*40, "b"*40
    idle = SimpleNamespace(transaction_status=mod.psycopg.pq.TransactionStatus.IDLE)

    class Connection:
        info = idle

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def transaction(self):
            return nullcontext()

        def execute(self, sql, params=()):
            if "pg_try_advisory_lock" in sql:
                calls.append("owner_lock")
                return Row((True,))
            if "ended_at" in sql:
                return Row(("GAP", producer, BASE))
            if "state='ACTIVE'" in sql:
                return SimpleNamespace(fetchall=lambda: [("c"*32,)])
            assert sql.startswith("SET ")
            return Row()

    class Clock(datetime):
        @classmethod
        def now(cls, _zone):
            return BASE

    writer, reader = Connection(), Connection()
    connections = iter((writer, reader))
    old = SimpleNamespace(publication_id=45, source_session_id="a"*32,
                          producer_release_commit=producer)
    new = SimpleNamespace(
        publication_id=46, source_session_id="c"*32, producer_release_commit=producer,
        closed_refs={symbol: {"5": (BASE+timedelta(minutes=5)).isoformat()}
                     for symbol in mod.FIVE},
    )
    pins = iter((old, None, new))

    def one_pin(*_args, **_kwargs):
        try:
            pin = next(pins)
        except StopIteration:
            raise Finished() from None
        if pin is None:
            raise mod.R06PublishedEntryBlocked("R06_SOURCE_EPOCH_UNAVAILABLE")
        calls.append(("pin", pin.source_session_id))
        return pin, {}, frozenset()

    def checkpoints(db, *, pin, allow_new_epoch):
        assert db is writer
        if pin is old:
            return ((None, None, None, loaded),)
        assert allow_new_epoch
        return ()

    def process(db, *, pin, **_kwargs):
        assert db is writer and pin is old
        calls.append("old_decision")
        return 0, {}

    def bootstrap(db, **kwargs):
        assert db is writer and kwargs["readonly_connection"] is reader
        calls.append("new_bootstrap")
        return ()

    monkeypatch.setenv("CRIPTA_R06_PG_ONLY", "ENABLED")
    monkeypatch.setattr(mod, "_require_exclusive_systemd_owner", lambda: None)
    monkeypatch.setattr(mod.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(mod, "datetime", Clock)
    monkeypatch.setattr(mod.psycopg, "connect", lambda *_args, **_kwargs: next(connections))
    monkeypatch.setattr(mod, "_bundles", lambda *_args: ())
    monkeypatch.setattr(mod, "_engines", lambda *_args: {})
    monkeypatch.setattr(mod, "_has_durable_decision_checkpoint", lambda *_args: True)
    monkeypatch.setattr(
        mod, "_require_no_exposure_or_requests", lambda *_args: calls.append("safety"),
    )
    monkeypatch.setattr(mod, "_one_pin", one_pin)
    monkeypatch.setattr(mod, "_checkpoints", checkpoints)
    monkeypatch.setattr(mod, "_process_publication", process)
    monkeypatch.setattr(
        mod, "verify_r06_fresh_publication", lambda *_args, **_kw: calls.append("fresh_proof"),
    )
    monkeypatch.setattr(mod, "bootstrap_future_entry_checkpoints", bootstrap)
    monkeypatch.setattr(mod.time, "sleep", lambda _delay: None)
    with pytest.raises(Finished):
        mod.run_pg_only(loaded_commit=loaded, dsn="fake",
                        write_status=lambda **state: statuses.append(state))
    assert calls.count("owner_lock") == 1
    assert calls.count("old_decision") == 1
    assert calls.index("safety") < calls.index("fresh_proof") < calls.index("new_bootstrap")
    assert any(row["reason"] == "R06_SOURCE_EPOCH_RECOVERY_PENDING"
               and row["sensor_status"]["financial_ready"] is False for row in statuses)
    assert not any(row["state"] == "BLOCKED" for row in statuses)


def test_epoch_failure_origin_does_not_serialize_exception_message():
    # A fixed source coordinate is useful without the raw exception text.
    origin = str(Path(mod.__file__).resolve())
    code = compile("raise RuntimeError('SECRET_VALUE_DO_NOT_LOG')", origin, "exec")
    try:
        exec(code, {})
    except RuntimeError as exc:
        frames = mod._failure_origin(exc)
        assert frames[-1] == {
            "file": "operations/monitoring/r06_pg_only_entry.py",
            "function": "<module>", "line": 1,
        }
        assert "SECRET_VALUE_DO_NOT_LOG" not in repr(frames)

@pytest.mark.parametrize(("reason", "expected"), [
    ("R06_DISPATCH_PIN_WAIT_EXPIRED", 43),
    ("R06_PUBLICATION_AGE_WAIT_EXPIRED", 43),
    ("R06_NEW_5M_BOOTSTRAP_TIMEOUT", 43),
    ("R06_SOURCE_EPOCH_RECOVERY_BUDGET_EXHAUSTED", 44),
    ("R06_SOURCE_EPOCH_AMBIGUOUS", 44),
    ("R06_DISPATCH_PIN_IDENTITY_INVALID", 44),
    ("R06_ENTRY_ATOMIC_CAUSAL_STATE_CAS_FAILED", 44),
    ("R06_PG_ONLY_DECISION_OWNER_ALREADY_RUNNING", 44),
    ("R06_FINANCIAL_OR_CROSS_PLAN_EFFECT_FORBIDDEN", 44),
    ("not a typed reason", 42),
])
def test_worker_failure_classification(reason, expected):
    assert mod._worker_exit_status(mod.R06PublishedEntryBlocked(reason)) == expected
    # Exception text alone cannot grant a restart or impersonate a proof.
    assert mod._worker_exit_status(RuntimeError(reason)) == 42


@pytest.mark.parametrize("error", [
    mod.psycopg.errors.SerializationFailure,
    mod.psycopg.errors.DeadlockDetected,
])
def test_database_restart_requires_confirmed_rollback(error):
    exc = error("private database detail")
    assert mod._worker_exit_status(exc) == 44
    assert mod._worker_exit_status(exc, rollback_proven=True) == 43


def test_database_connect_restart_only_before_owner():
    exc = mod.psycopg.errors.ConnectionFailure("private database detail")
    assert mod._worker_exit_status(exc, before_owner=True) == 43
    assert mod._worker_exit_status(exc, rollback_proven=True) == 44
    assert mod._worker_exit_status(mod.psycopg.OperationalError("unknown")) == 42


def test_worker_journal_retains_reason_without_raw_error_text(capsys):
    rows = []
    exc = mod.R06PublishedEntryBlocked("R06_DISPATCH_PIN_WAIT_EXPIRED:private detail")
    with pytest.raises(SystemExit) as result:
        mod._terminate_worker(
            exc, stage="PROCESS_PUBLICATION", write_status=lambda **s: rows.append(s),
        )
    assert result.value.code == 43
    output = capsys.readouterr().out
    assert "R06_WORKER_FAILURE " in output
    assert "R06_DISPATCH_PIN_WAIT_EXPIRED" in output
    assert "private detail" not in output
    assert rows[0]["sensor_status"]["recovery_disposition"] == "BOUNDED_RESTART"
    assert rows[0]["sensor_status"]["financial_ready"] is False


def test_status_write_failure_cannot_restart_unknown_owner_state(capsys):
    def refuse(**_state):
        raise PermissionError(13, "private path")

    with pytest.raises(SystemExit) as result:
        mod._terminate_worker(
            mod.R06PublishedEntryBlocked("R06_PUBLICATION_AGE_WAIT_EXPIRED"),
            stage="SOURCE_PIN", write_status=refuse,
        )
    assert result.value.code == 44
    output = capsys.readouterr().out
    assert "R06_WORKER_STATUS_WRITE_FAILED" in output
    assert "R06_PUBLICATION_AGE_WAIT_EXPIRED" in output
    assert "private path" not in output


def test_stale_locked_source_rolls_back_and_retries_new_pin_in_same_worker(monkeypatch):
    """Exercise the actual dispatch recovery loop, not a source-text predicate."""
    from contextlib import contextmanager

    loaded, producer, epoch = "d" * 40, "b" * 40, "a" * 32
    bundle = SimpleNamespace(card=SimpleNamespace(strategy_id=MAIN_ID))
    calls, statuses, commits, rollbacks, engines = [], [], [], [], []
    monotonic = [100.0]
    stopped = [False]

    class Clock(datetime):
        @classmethod
        def now(cls, _zone):
            return BASE

    class DB:
        @contextmanager
        def transaction(self):
            try:
                yield self
            except mod.DispatchSourceStale:
                rollbacks.append("both-scopes")
                raise

    writer, reader = DB(), DB()
    pins = iter((44, 45, 45, 46))

    def one_pin(*_args, **_kwargs):
        value = next(pins)
        return SimpleNamespace(publication_id=value, source_session_id=epoch,
                               producer_release_commit=producer), {}, frozenset()

    def new_engines(_bundles):
        result = object()
        engines.append(result)
        return result

    def process(db, *, pin, engines, **_kwargs):
        assert db is writer
        calls.append((pin.publication_id, engines))
        with db.transaction():
            if pin.publication_id == 45:
                raise mod.DispatchSourceStale({
                    "publication_id": 45, "source_session_id": epoch,
                    "age_seconds": 1.0, "source_age_seconds": 40.0,
                })
        commits.append(pin.publication_id)
        if pin.publication_id == 46:
            stopped[0] = True
        return 0, {}

    def sleep(_delay):
        monotonic[0] += 3.0

    monkeypatch.setattr(mod, "datetime", Clock)
    monkeypatch.setattr(mod.time, "monotonic", lambda: monotonic[0])
    monkeypatch.setattr(mod.time, "sleep", sleep)
    monkeypatch.setattr(mod, "_bundles", lambda *_args: (bundle,))
    monkeypatch.setattr(mod, "_exact_scope_identity", lambda _bundle: ("same",))
    monkeypatch.setattr(mod, "_engines", new_engines)
    monkeypatch.setattr(mod, "_has_durable_decision_checkpoint", lambda *_args: True)
    monkeypatch.setattr(mod, "_one_pin", one_pin)
    monkeypatch.setattr(
        mod, "_checkpoints", lambda *_args, **_kw: ((None, None, None, loaded),),
    )
    monkeypatch.setattr(mod, "_process_publication", process)
    monkeypatch.setattr(
        mod, "_require_no_exposure_or_requests",
        lambda *_args: pytest.fail("existing checkpoints must not bootstrap"),
    )
    assert mod._run_pg_only_cycle(
        writer, reader, loaded_commit=loaded, write_status=lambda **row: statuses.append(row),
        detached_at=BASE, should_stop=lambda: stopped[0],
        recovery_allowed=lambda: pytest.fail("must not replace source epoch"),
    ) is False
    assert commits == [44, 46]
    assert rollbacks == ["both-scopes"]
    assert [row[0] for row in calls] == [44, 45, 46]
    assert calls[0][1] is calls[1][1] and calls[2][1] is not calls[1][1]
    degraded = [
        row for row in statuses if row["reason"] == "R06_DISPATCH_SOURCE_TIMESTAMP_NOT_CURRENT"
    ]
    assert len(degraded) == 1
    assert degraded[0]["state"] == "R06_PG_NO_ORDER_DEGRADED"
    assert degraded[0]["sensor_status"]["last_accepted_publication_id"] == 44
    assert degraded[0]["sensor_status"]["financial_ready"] is False
    assert statuses[-1]["sensor_status"]["publication_id"] == 46
    assert statuses[-1]["state"] == "R06_PG_NO_ORDER_SOURCE_ONLY"
