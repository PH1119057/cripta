"""#865 controller-only recovery of the already bridged immutable payload."""
from __future__ import annotations

import copy
import importlib
import json
import os
import subprocess
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

if sys.platform != "linux":
    pytest.skip("Linux systemd/procfs controller", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
v1 = importlib.import_module("component_release_observer_865")
v2 = importlib.import_module("component_release_observer_closed_ref_recovery_865")
v3 = importlib.import_module("component_release_observer_resume_v3_865")


def old_unit() -> bytes:
    return v1.build_unit(
        (ROOT / "operations/systemd/cripta-universal-entry-observer.service").read_bytes(),
    )


def test_same_immutable_payload_and_unit() -> None:
    assert v3.PAYLOAD == v2.PAYLOAD
    assert v3.build_unit(old_unit()) == v2.build_unit(old_unit())
    assert v3._hash(v3.build_unit(old_unit())) == v3._TARGET_UNIT_SHA
    assert not hasattr(v3, "_register")
    assert not hasattr(v3, "_stage")


def test_real_pre_exec_same_pid_converges_without_rollback(monkeypatch, tmp_path):
    root = tmp_path / "candidate"
    script = root / v3._ENTRY
    script.parent.mkdir(parents=True)
    script.write_text("import time; time.sleep(20)\n", encoding="utf-8")
    python = root / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(Path(sys.executable).resolve())
    go = tmp_path / "go"
    env = {**os.environ, "CRIPTA_RELEASE_COMMIT": v3.PAYLOAD,
           "CRIPTA_R06_PG_ONLY": "ENABLED",
           "CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT": str(root),
           "TEST_SECRET_DO_NOT_LOG": "secret-not-for-diagnostics"}
    child_program = (
        "import os,time,pathlib;"
        f"p=pathlib.Path({str(go)!r});"
        "exec('while not p.exists(): time.sleep(0.01)');"
        f"os.chdir({str(root)!r});"
        f"os.execv({str(python)!r},[{str(python)!r},'-B',{str(script)!r}])"
    )
    child = subprocess.Popen([sys.executable, "-c", child_program], env=env)
    events = []
    fd = None
    try:
        rail = SimpleNamespace(_systemd_state=lambda _u: {
            "pid": child.pid, "active": "active", "sub": "running", "restarts": 0,
        }, _command=lambda *_a, **_kw: (
            f"MainPID={child.pid}\\nNRestarts=0\\nActiveState=active\\nSubState=running"
        ).replace("\\n","\n"))
        monkeypatch.setattr(v2, "_ROOT", root)
        monkeypatch.setattr(v3, "_ROOT", root)
        # Reproduce v2's actual single immediate check while the child has
        # its pre-exec argv/cwd. This is not a synthetic PID change.
        with pytest.raises(RuntimeError, match="OBSERVER_LOADED_PATH_DRIFT"):
            v2._loaded(rail)
        original_ticks = v3._process_ticks(child.pid)

        def event(phase, **data):
            events.append((phase, data))
            if phase == "WAITING_FOR_EXEC_IDENTITY":
                go.touch()

        monkeypatch.setattr(v3, "_event", event)
        pid, ticks, fd = v3._converge(rail)
        assert pid == child.pid
        assert ticks == original_ticks
        assert events[0][0] == "WAITING_FOR_EXEC_IDENTITY"
        assert events[-1][0] == "EXEC_IDENTITY_VERIFIED"
        assert events[-1][1]["argv_match"] is True
        assert v3._loaded(rail, (pid, ticks, fd)) == pid
        assert "secret-not-for-diagnostics" not in json.dumps(events)
        assert "TEST_SECRET_DO_NOT_LOG" not in json.dumps(events)
    finally:
        if fd is not None:
            os.close(fd)
        child.terminate()
        child.wait(timeout=10)


def fake_process(monkeypatch):
    clock = [0.0]
    events = []
    state = {"pid": 100, "active": "active", "sub": "running", "restarts": 0}
    ticks = [1234]
    samples = []
    def command(*_args, timeout):
        assert 0 < timeout <= 10
        return (f"MainPID={state['pid']}\nNRestarts={state['restarts']}\n"
                f"ActiveState={state['active']}\nSubState={state['sub']}")
    rail = SimpleNamespace(_systemd_state=lambda _u: dict(state), _command=command)
    monkeypatch.setattr(v3, "_event", lambda phase, **data: events.append((phase, data)))
    monkeypatch.setattr(v3, "_process_ticks", lambda _p: ticks[0])
    monkeypatch.setattr(v3, "_pidfd", lambda _p: None)
    monkeypatch.setattr(v3.time, "monotonic", lambda: clock[0])

    def sleep(value):
        clock[0] += value

    monkeypatch.setattr(v3.time, "sleep", sleep)

    def sample(pid, start_ticks, elapsed):
        samples.append(elapsed)
        return {"pid": pid, "start_ticks": start_ticks, "elapsed_ms": elapsed*1000,
                "cwd": "/", "exe": "/usr/lib/systemd/systemd",
                "cmdline_sha256": "a"*64, "argv_match": False,
                "argv_elements_present": [False, False, False],
                "expected_environment": {"CRIPTA_RELEASE_COMMIT": False},
                "verified": False}

    monkeypatch.setattr(v3, "_identity_sample", sample)
    return rail, clock, events, state, ticks, samples


def test_persistent_identity_mismatch_times_out_with_safe_diagnostics(monkeypatch):
    rail, clock, events, _, _, samples = fake_process(monkeypatch)
    with pytest.raises(RuntimeError, match="OBSERVER_EXEC_IDENTITY_TIMEOUT"):
        v3._converge(rail)
    assert 10 <= clock[0] <= 10.1
    assert len(samples) > 100
    phase, last = events[-1]
    assert phase == "EXEC_IDENTITY_TIMEOUT"
    assert last["pid"] == 100 and last["start_ticks"] == 1234
    assert last["cwd"] == "/" and last["cmdline_sha256"] == "a"*64
    assert last["elapsed_ms"] >= 10000
    assert last["argv_elements_present"] == [False, False, False]


@pytest.mark.parametrize("fault", ["pid", "restart", "exit", "ticks"])
def test_process_replacement_or_exit_is_not_a_retry(monkeypatch, fault):
    rail, clock, events, state, ticks, _ = fake_process(monkeypatch)

    def sleep(value):
        clock[0] += value
        if fault == "pid":
            state["pid"] = 101
        elif fault == "restart":
            state["restarts"] = 1
        elif fault == "exit":
            state.update(pid=0, active="inactive", sub="dead")
        else:
            ticks[0] += 1

    monkeypatch.setattr(v3.time, "sleep", sleep)
    with pytest.raises(RuntimeError, match="PID_CHANGED|PROCESS_NOT_STABLE|START_TICKS_CHANGED"):
        v3._converge(rail)
    assert clock[0] < 1
    assert events[-1][0] == "EXEC_HANDSHAKE_FAILED"
    assert events[-1][1]["start_ticks"] == 1234


def test_systemd_query_timeout_is_bounded_by_same_deadline(monkeypatch):
    rail, clock, events, _, _, _ = fake_process(monkeypatch)

    def timeout(*args, timeout):
        clock[0] += timeout
        raise subprocess.TimeoutExpired(args, timeout)

    rail._command = timeout
    with pytest.raises(RuntimeError, match="OBSERVER_EXEC_IDENTITY_TIMEOUT"):
        v3._converge(rail)
    assert clock[0] == 10
    assert events[-1][0] == "EXEC_IDENTITY_TIMEOUT"
    assert events[-1][1]["elapsed_ms"] == 10000


def test_two_consecutive_successes_required(monkeypatch):
    rail, _, events, _, _, _ = fake_process(monkeypatch)
    sequence = iter([False, True, False, True, True])
    observed = []

    def sample(pid, ticks, elapsed):
        value = next(sequence)
        observed.append(value)
        return {"pid": pid, "start_ticks": ticks, "verified": value}

    monkeypatch.setattr(v3, "_identity_sample", sample)
    assert v3._converge(rail)[:2] == (100, 1234)
    assert observed == [False, True, False, True, True]
    assert events[-1][0] == "EXEC_IDENTITY_VERIFIED"


def prior_rows():
    return [[name, v3.SOURCE_SESSION, v3.PRODUCER, v3.PREVIOUS,
             908633, 930482, "2026-11-30T10:45:00+00:00",
             "2026-11-30T16:50:16+00:00", 33, 1, "exec-old", "a"*64]
            for name in sorted(v3._STRATEGIES)]


def reconciled_db():
    previous = prior_rows()
    return {
        "rows": [[*r[:3], v3.PAYLOAD, r[4], v3._RESUME_PUBLICATION, r[6],
                  *v3._RESUME_TAILS[r[0]]] for r in previous],
        "bridges": [[r[0], v3.PREVIOUS, v3.PAYLOAD, *r[8:11], r[4], r[5], r[11],
                     v3._BRIDGE_TIMES[i]] for i, r in enumerate(previous)],
        "counts": dict(v3._EXPECTED_COUNTS), "observer_locks": 0,
        "pending_commands": 0,
        "boundaries": {"5": "2026-11-30T18:50:00+00:00",
                       "15": "2026-11-30T18:45:00+00:00"},
    }


def progressed(initial, cutover, n):
    db = copy.deepcopy(initial)
    db["observer_locks"] = 1
    for r in db["rows"]:
        r[5] += n
        r[7] = (cutover + timedelta(seconds=1)).isoformat()
        r[8] += n
    return db


def test_exact_reconciliation_and_first_checkpoint_strictly_advances():
    initial = reconciled_db()
    v3._baseline(initial, prior_rows())
    cutover = datetime.now(UTC)
    assert not v3._checked_rows(initial, initial, cutover)
    assert v3._checked_rows(progressed(initial, cutover, 1), initial, cutover)
    for fault in ("old_checkpoint", "extra_bridge", "new_request", "second_owner"):
        db = copy.deepcopy(initial)
        if fault == "old_checkpoint":
            db["rows"][0][5] = 930482
        elif fault == "extra_bridge":
            db["bridges"].append(db["bridges"][0])
        elif fault == "new_request":
            db["counts"]["strategy_entry.execution_requests"] += 1
        else:
            db["observer_locks"] = 1
        with pytest.raises(RuntimeError, match="POST_BRIDGE_RESUME_BASELINE_DRIFT"):
            v3._baseline(db, prior_rows())
    db = progressed(initial, cutover, 1)
    db["bridges"][0][9] = cutover.isoformat()
    with pytest.raises(RuntimeError, match="DUAL_OWNER_BRIDGE_OR_FINANCIAL_DRIFT"):
        v3._checked_rows(db, initial, cutover)


def test_resume_controller_does_not_register_or_rebridge(monkeypatch, tmp_path):
    initial = reconciled_db()
    old = old_unit()
    unit = tmp_path / "observer.service"
    unit.write_bytes(old)
    root = tmp_path / "candidate"
    root.mkdir()
    new = v3.build_unit(old)
    (root / "pinned_observer.service").write_bytes(new)
    status_file = tmp_path / "status.json"
    previous_journal = tmp_path / "prior.jsonl"
    previous_journal.write_bytes(b"immutable prior journal")
    rollback = tmp_path / "rollback"
    rollback.write_bytes(old)
    for name, value in (("_UNIT_PATH", unit), ("_ROOT", root), ("_STATUS", status_file),
                        ("_ROLLBACK", rollback), ("_PRIOR_JOURNAL", previous_journal),
                        ("_JOURNAL", tmp_path/"journal"), ("_LOADED", tmp_path/"loaded")):
        monkeypatch.setattr(v3, name, value)
    monkeypatch.setattr(v3, "_PRIOR_JOURNAL_SHA", v3._hash(previous_journal.read_bytes()))
    state = {"active": "inactive", "sub": "dead", "pid": 0, "restarts": 0}
    calls = []
    clock = [0.0]
    n = 0
    cutover = datetime.now(UTC)
    signed = {"account_position_counts": {"MAIN": 0, "SUB": 0},
              "account_position_identity_and_protection_sha256": {"MAIN": "a", "SUB": "b"}}

    def command(*args, timeout=30):
        nonlocal cutover
        if args[0] == "/usr/bin/journalctl":
            return ""
        assert args[0] == "/usr/bin/systemctl"
        calls.append(args[1:])
        if args[1] == "start":
            assert args[2] == v3._UNIT
            state.update(active="active", sub="running", pid=100)
            cutover = datetime.now(UTC)
        else:
            assert args[1] == "daemon-reload"
        return ""

    def probe(_rail, program, **_kw):
        nonlocal n
        assert program == v3._DB_PROBE
        if state["pid"] == 0:
            return copy.deepcopy(initial)
        n += 1
        db = progressed(initial, cutover, n)
        base = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
        db["boundaries"] = {
            "5": (base + timedelta(minutes=5*int(clock[0]//300))).isoformat(),
            "15": (base + timedelta(minutes=15*int(clock[0]//900))).isoformat(),
        }
        status_file.write_text(json.dumps({
            "source_commit": v3.PAYLOAD, "observer_epoch_id": v3.SOURCE_SESSION,
            "updated_at": datetime.now(UTC).isoformat(), "active_strategies": 2,
            "symbols": sorted(v3._SYMBOLS), "trading_effect": "NONE",
            "state": "R06_PG_NO_ORDER_SOURCE_ONLY", "observer_ready": True,
        }), encoding="utf-8")
        return db

    def write(path, raw, _mode):
        assert not path.exists()
        path.write_bytes(raw)

    rail = SimpleNamespace(_exclusive_root_lock=nullcontext, _command=command,
        _systemd_state=lambda _u: dict(state), _write_file_exact=write,
        _verify_fresh_backup=lambda: calls.append(("backup",)))
    monkeypatch.setattr(v3, "_context", lambda: (None, rail, None, {}))
    monkeypatch.setattr(v3, "_prior_failure", prior_rows)
    monkeypatch.setattr(v3, "_verify_target", lambda *_a: {})
    monkeypatch.setattr(v3, "_candidate_ready", lambda *_a: {
        "source_commit": v3.PAYLOAD, "producer": v3.PRODUCER,
        "session": v3.SOURCE_SESSION, "bundles": 2, "symbols": sorted(v3._SYMBOLS),
    })
    monkeypatch.setattr(v3, "_existing_compatibility", lambda *_a: {"state": "verified"})
    monkeypatch.setattr(v3, "_probe", probe)
    monkeypatch.setattr(v3, "_regular", lambda p, *_a: p.read_bytes())
    monkeypatch.setattr(v3, "_source", lambda *_a: {})
    monkeypatch.setattr(v3, "_global", lambda: {"legacy": "unchanged"})
    monkeypatch.setattr(v3, "_neighbors", lambda *_a: {"Exit": 774})
    monkeypatch.setattr(v3, "_signed", lambda *_a: signed)
    monkeypatch.setattr(v3, "_event", lambda phase, **_kw: calls.append((phase,)))
    monkeypatch.setattr(v3, "_replace_unit", lambda raw: unit.write_bytes(raw))
    monkeypatch.setattr(v3, "_converge", lambda *_a: (100, 1234, None))
    monkeypatch.setattr(v3, "_loaded", lambda *_a: 100)
    monkeypatch.setattr(v3.time, "monotonic", lambda: clock[0])

    def sleep(seconds):
        clock[0] += max(300, seconds)

    monkeypatch.setattr(v3.time, "sleep", sleep)
    result = v3.run_once()
    assert result["state"] == "OBSERVER_F77943C3_RESUMED_AND_ACCEPTED_PASS"
    assert result["registration_repeated"] is False
    assert result["checkpoint_bridge"] == initial["bridges"]
    assert all(r[5] > 937938 for r in result["first_checkpoints"])
    assert result["stability_seconds"] >= 1800
    assert len(result["boundaries"]["5"]) >= 7 and len(result["boundaries"]["15"]) >= 3
    assert result["financial_counts_unchanged"] is True
    assert result["neighbors_unchanged"] is True
    assert unit.read_bytes() == new and rollback.read_bytes() == old
    assert previous_journal.read_bytes() == b"immutable prior journal"
    assert [x for x in calls if x[0] in ("start", "stop", "daemon-reload")] == [
        ("daemon-reload",), ("start", v3._UNIT),
    ]
