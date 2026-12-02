"""Observer dispatch-expiry rail: exact scope, lineage, rollback and gate tests."""
from __future__ import annotations

import copy
import importlib
import json
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

if sys.platform != "linux":
    pytest.skip("Linux systemd component", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
old_controller = importlib.import_module("component_release_observer_865")
closed_ref = importlib.import_module("component_release_observer_closed_ref_recovery_865")
controller = importlib.import_module("component_release_observer_dispatch_expiry_865")


def old_unit() -> bytes:
    return closed_ref.build_unit(old_controller.build_unit(
        (ROOT / "operations/systemd/cripta-universal-entry-observer.service").read_bytes(),
    ))


def test_exact_unit_replaces_only_previous_immutable_root() -> None:
    old = old_unit()
    assert controller._hash(old) == controller.OLD_UNIT_SHA
    new = controller.build_unit(old)
    assert new == old.replace(controller.PREVIOUS.encode(), controller.PAYLOAD.encode())
    assert b"runtime/current" not in new
    assert b"EnvironmentFile=" not in new
    assert b"RestartPreventExitStatus=42" in new
    assert b"NoNewPrivileges=true" in new
    with pytest.raises(RuntimeError, match="UNIT_TEMPLATE_DRIFT"):
        controller.build_unit(old + b"\n")
    with pytest.raises(RuntimeError, match="UNIT_TEMPLATE_DRIFT"):
        controller.build_unit(old, root=Path("/tmp/untrusted"))


def previous_db() -> dict:
    return {
        "rows": [[name, controller.SOURCE_SESSION, controller.PRODUCER,
                  controller.PREVIOUS, 908633, controller.PREVIOUS_LAST_PUBLICATION,
                  "2026-11-30T10:45:00+00:00", "2026-11-30T16:50:16+00:00",
                  283765 if "main" in name else 283767,
                  5 if "main" in name else 1, "exec-old",
                  ("c75dccbf68c44e9debc0c7f9caa1b496cb0c7788c15463ee728ed497dff55653"
                   if "main" in name else
                   "4dcc73146fdfc1fc17f7b6b1c7468c20d017b3e560a18fd5870ec2bbf06c059d")]
                 for name in sorted(controller._STRATEGIES)],
        "counts": {"strategy_entry.execution_requests": 199, "runtime.trade_commands": 2890},
        "observer_locks": 0, "pending_commands": 0, "bridges": [],
        "boundaries": {"5": "2026-11-30T16:45:00+00:00",
                       "15": "2026-11-30T16:45:00+00:00"},
    }


def adopted(initial: dict, cutover: datetime, offset: int) -> dict:
    db = copy.deepcopy(initial)
    db["observer_locks"] = 1
    for row in db["rows"]:
        row[3] = controller.PAYLOAD
        row[5] += offset
        row[7] = (cutover + timedelta(seconds=1)).isoformat()
        row[8] += offset
    db["bridges"] = [
        [old[0], controller.PREVIOUS, controller.PAYLOAD,
         *old[8:11], old[4], old[5], old[11], cutover.isoformat()]
        for old in initial["rows"]
    ]
    return db


def test_dual_bridge_preserves_bootstrap_and_exact_old_causal_state() -> None:
    initial = previous_db()
    controller._baseline(initial)
    cutover = datetime.now(UTC)
    active = copy.deepcopy(initial)
    active["observer_locks"] = 1
    assert not controller._checked_rows(active, initial, cutover)
    ready = adopted(initial, cutover, 1)
    assert controller._checked_rows(ready, initial, cutover)
    for changed in ("bootstrap", "bridge", "financial", "epoch"):
        broken = copy.deepcopy(ready)
        if changed == "bootstrap":
            broken["rows"][0][4] += 1
        elif changed == "bridge":
            broken["bridges"][0][8] = "tampered"
        elif changed == "financial":
            broken["counts"]["runtime.trade_commands"] += 1
        else:
            broken["rows"][0][1] = "bad"
        with pytest.raises(RuntimeError, match="DRIFT"):
            controller._checked_rows(broken, initial, cutover)


def status(ready: bool = True) -> dict:
    return {
        "source_commit": controller.PAYLOAD, "observer_epoch_id": controller.SOURCE_SESSION,
        "updated_at": datetime.now(UTC).isoformat(), "active_strategies": 2,
        "symbols": sorted(controller._SYMBOLS), "trading_effect": "NONE",
        "state": "R06_PG_NO_ORDER_SOURCE_ONLY" if ready else "DEGRADED_WAITING_CLOSED_REF",
        "observer_ready": ready,
        "sensor_status": {"financial_ready": False, "closed_ref_wait": {
            "source_session_id": controller.SOURCE_SESSION, "coverage_status": "STALE",
            "predicate": "confirmed_closed_ref_stale", "wait_elapsed_seconds": 14,
            "first_publication_id": 20, "publication_id": 21,
        }},
    }


def test_only_typed_degraded_state_allowed_during_stability() -> None:
    assert controller._ready_status(status())
    assert not controller._ready_status(status(False))
    bad = status(False)
    bad["sensor_status"]["closed_ref_wait"]["wait_elapsed_seconds"] = 30
    with pytest.raises(RuntimeError, match="DEGRADED_EVIDENCE_INVALID"):
        controller._ready_status(bad)
    bad = status(False)
    bad["observer_ready"] = True
    with pytest.raises(RuntimeError, match="TERMINAL_OR_UNKNOWN"):
        controller._ready_status(bad)


def test_actual_recovery_journal_requires_matched_epoch_and_deadline() -> None:
    common = {"source_session_id": controller.SOURCE_SESSION,
              "first_publication_id": 20, "publication_id": 21}
    start = "R06_CLOSED_REF_EVENT " + json.dumps({**common, "event": "WAIT_STARTED"})
    recovery = "R06_CLOSED_REF_EVENT " + json.dumps({
        **common, "event": "WAIT_RECOVERED", "wait_elapsed_seconds": 14,
        "recovery_publication_id": 22,
    })
    result = controller._closed_ref_events(start + "\n" + recovery)
    assert result["natural_recovery_path"] == "PASS"
    assert len(result["natural_recoveries"]) == 1
    assert controller._closed_ref_events("")["natural_recovery_path"] == "NOT_EXERCISED"
    with pytest.raises(RuntimeError, match="STILL_PENDING"):
        controller._closed_ref_events(start)
    with pytest.raises(RuntimeError, match="RECOVERY_EVENT_INVALID"):
        controller._closed_ref_events(recovery)


def mock_run(monkeypatch, tmp_path):
    unit = tmp_path / "observer.service"
    old = old_unit()
    new = controller.build_unit(old)
    unit.write_bytes(old)
    root = tmp_path / "candidate"
    root.mkdir()
    (root / "pinned_observer.service").write_bytes(new)
    state_file = tmp_path / "status.json"
    for name, value in (("_UNIT_PATH", unit), ("_ROOT", root), ("_STATUS", state_file),
                        ("_ROLLBACK", tmp_path / "rollback"),
                        ("_JOURNAL", tmp_path / "journal"), ("_LOADED", tmp_path / "loaded")):
        monkeypatch.setattr(controller, name, value)
    state = {"active": "failed", "sub": "failed", "pid": 0, "restarts": 0}
    calls = []
    previous = previous_db()
    initial = adopted(previous, datetime.now(UTC)-timedelta(minutes=5), 13574)
    initial["observer_locks"] = 0
    initial["owner_pids"] = []
    initial["financial"] = startup_sample()["financial"]
    digest = "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"
    initial["registrations"] = sorted([[controller.PREVIOUS,digest],[controller.PAYLOAD,digest]])
    initial["rows"][0][8:10] = [284334,1]
    initial["rows"][1][8:10] = [284199,0]
    durable = copy.deepcopy(initial)
    tick = 0.0
    cutover = datetime.now(UTC)
    n = 0
    signed = {"account_position_counts": {"MAIN": 0, "SUB": 0},
              "account_position_identity_and_protection_sha256": {
                  "MAIN": "a" * 64, "SUB": "b" * 64,
              }}

    def command(*args, timeout=30):
        nonlocal cutover
        if args[0] == "/usr/bin/journalctl":
            return ""
        assert args[0] == "/usr/bin/systemctl"
        calls.append("systemctl:" + args[1])
        if args[1] in ("start", "stop"):
            assert args[2] == controller._UNIT
        if args[1] == "start":
            state.update(active="active", sub="running", pid=100)
            cutover = datetime.now(UTC)
        elif args[1] == "stop":
            state.update(active="inactive", sub="dead", pid=0)
        return ""

    def probe(_rail, program, **_kw):
        assert program == controller._DB_PROBE
        d = copy.deepcopy(durable)
        d["observer_locks"] = 1 if state["pid"] else 0
        d["owner_pids"] = [900] if state["pid"] else []
        return d

    def sample(_rail, identity, stamp, *, startup):
        nonlocal n
        assert state["pid"] == identity[0]
        n += 1
        d = copy.deepcopy(durable)
        d["observer_locks"] = 1
        d["owner_pids"] = [900]
        for row in d["rows"]:
            row[5] += 1
            row[7] = (stamp+timedelta(seconds=n)).isoformat()
            row[8] += 1
        base = datetime(2026, 11, 30, 17, 0, tzinfo=UTC)
        d["boundaries"] = {
            "5": (base + timedelta(minutes=5 * int(tick // 300))).isoformat(),
            "15": (base + timedelta(minutes=15 * int(tick // 900))).isoformat(),
        }
        durable.update(copy.deepcopy(d))
        state_file.write_text(json.dumps(status()), encoding="utf-8")
        return startup_sample(), d

    def sleep(seconds):
        nonlocal tick
        # Six actual boundary changes, not just elapsed clock time.
        tick += max(300, seconds)

    def write(path, raw, _mode):
        assert not path.exists()
        path.write_bytes(raw)

    rail = SimpleNamespace(_exclusive_root_lock=nullcontext,
                           _systemd_state=lambda _u: dict(state),
                           _command=command, _write_file_exact=write,
                           _verify_fresh_backup=lambda: calls.append("backup"))
    monkeypatch.setattr(controller, "_context", lambda: (None, rail, None, {}))
    monkeypatch.setattr(controller, "_stage", lambda *_a: pytest.fail("staging forbidden"))
    monkeypatch.setattr(controller, "_prior_evidence",
                        lambda: {"previous_checkpoints":previous["rows"]})
    monkeypatch.setattr(controller, "_retained_candidate", lambda *_a: {})
    monkeypatch.setattr(controller, "_signed_flat", lambda: startup_sample()["signed"])
    monkeypatch.setattr(controller, "_sample", sample)
    monkeypatch.setattr(controller, "_previous", lambda *_a: {})
    monkeypatch.setattr(controller, "_candidate_ready", lambda *_a: {
        "source_commit": controller.PAYLOAD, "producer": controller.PRODUCER,
        "session": controller.SOURCE_SESSION, "bundles": 2,
        "symbols": sorted(controller._SYMBOLS),
    })
    monkeypatch.setattr(controller, "_source", lambda *_a: {})
    monkeypatch.setattr(controller, "_probe", probe)
    monkeypatch.setattr(controller, "_regular", lambda p, *_a: p.read_bytes())
    monkeypatch.setattr(controller, "_global", lambda: {"legacy": "unchanged"})
    monkeypatch.setattr(controller, "_neighbors", lambda *_a: {"Exit": 774})
    monkeypatch.setattr(controller, "_signed", lambda *_a: signed)
    monkeypatch.setattr(controller, "_event", lambda phase, **_kw: calls.append("journal:" + phase))
    monkeypatch.setattr(controller, "_register",
                        lambda: pytest.fail("repeat registration forbidden"))
    monkeypatch.setattr(controller, "_replace_unit", lambda raw: unit.write_bytes(raw))
    monkeypatch.setattr(controller, "_converge", lambda *_a: (state["pid"], 123, None))
    monkeypatch.setattr(controller, "_loaded", lambda *_a: state["pid"])
    monkeypatch.setattr(controller.time, "monotonic", lambda: tick)
    monkeypatch.setattr(controller.time, "sleep", sleep)
    return rail, unit, old, calls


def test_cutover_accepts_only_exact_observer_with_six_and_two_boundaries(monkeypatch, tmp_path):
    _, unit, old, calls = mock_run(monkeypatch, tmp_path)
    result = controller.run_once()
    assert result["state"] == "OBSERVER_DISPATCH_EXPIRY_RECOVERY_PASS"
    assert result["process_start_ticks"] == 123
    assert result["stability_seconds"] >= 1800
    assert len(result["boundaries"]["5"]) >= 7
    assert len(result["boundaries"]["15"]) >= 3
    assert result["financial_mutation"] is False
    assert unit.read_bytes() != old
    assert calls.index("backup") < calls.index("journal:PREPARED")
    assert not any("REGISTRATION_REQUESTED" in call for call in calls)
    assert result["first_checkpoints"][0][8] > 284334
    assert result["first_checkpoints"][1][8] > 284199
    assert [x for x in calls if x.startswith("systemctl:")] == [
        "systemctl:daemon-reload", "systemctl:start",
    ]


def test_known_failure_restores_exact_previous_failed_unit_inactive(monkeypatch, tmp_path):
    rail, unit, old, calls = mock_run(monkeypatch, tmp_path)

    def fail(*_args, **_kwargs):
        raise RuntimeError("ENTRY_OBSERVER_865_TEST_PROCESS_FAULT")

    monkeypatch.setattr(controller, "_sample", fail)
    with pytest.raises(RuntimeError, match="FAILED_ROLLED_BACK_INACTIVE"):
        controller.run_once()
    assert rail._systemd_state(controller._UNIT)["pid"] == 0
    assert unit.read_bytes() == old
    assert [x for x in calls if x.startswith("systemctl:")] == [
        "systemctl:daemon-reload", "systemctl:start", "systemctl:stop", "systemctl:daemon-reload",
    ]


def test_prior_journal_rejection_blocks_any_unit_mutation(monkeypatch, tmp_path):
    _, unit, old, calls = mock_run(monkeypatch, tmp_path)

    def invalid():
        raise RuntimeError("PRIOR_ACCEPTANCE_OUTCOME_UNVERIFIED")

    monkeypatch.setattr(controller, "_prior_evidence", invalid)
    with pytest.raises(RuntimeError, match="PRIOR_ACCEPTANCE_OUTCOME_UNVERIFIED"):
        controller.run_once()
    assert unit.read_bytes() == old
    assert not [x for x in calls if x.startswith("systemctl:")]


def test_expiry_degraded_state_has_exact_identity_and_age():
    row = status(False)
    now = datetime.now(UTC)
    row["state"] = "R06_PG_NO_ORDER_DEGRADED"
    row["reason"] = "R06_DISPATCH_PIN_EXPIRED"
    row["sensor_status"] = {"financial_ready": False, "expired_pin": {
        "source_session_id": controller.SOURCE_SESSION,
        "producer_release_commit": controller.PRODUCER,
        "publication_id": 1021229, "max_age_seconds": 5, "age_seconds": 5.001,
        "observed_at": now.isoformat(),
        "as_of_second": (now-timedelta(seconds=5.001)).isoformat(),
    }}
    assert not controller._ready_status(row)
    for field, wrong in (("source_session_id", "wrong"), ("producer_release_commit", "wrong"),
                         ("max_age_seconds", 6), ("age_seconds", 4)):
        bad = copy.deepcopy(row)
        bad["sensor_status"]["expired_pin"][field] = wrong
        with pytest.raises(RuntimeError, match="DISPATCH_PIN_DEGRADED"):
            controller._ready_status(bad)


class DeltaStage:
    def __init__(self):
        self.changed = controller._R06_POLICY_PATHS | controller._GATEWAY_PATHS
        self.overrides = {}

    def _git_read(self, op, *args):
        if op == "diff":
            return "\n".join(sorted(self.changed)).encode()
        if op == "ls-tree":
            commit, _, path = args
            assert path in controller._GATEWAY_PATHS
            # Six newly introduced modules were absent in the old payload.
            retained = path.endswith(("p90l90_real_prearm_evidence.py",
                                      "source_live_identity.py"))
            if commit in (controller.PAYLOAD, controller.PREVIOUS):
                default = b"old blob" if retained else b""
            else:
                default = b"reviewed gateway blob"
        else:
            assert op == "show"
            commit, path = args[0].split(":", 1)
            assert path in controller._R06_POLICY_PATHS
            default = (b"retained-observer" if commit in
                       (controller.PAYLOAD, controller.PREVIOUS) else b"reviewed-policy")
        return self.overrides.get((commit, path), default)


def test_payload_delta_exact_independent_components():
    controller.verify_payload_delta(DeltaStage(), "head")


@pytest.mark.parametrize("path", sorted(controller._R06_POLICY_PATHS))
def test_payload_delta_policy_tamper(path):
    stage = DeltaStage()
    stage.overrides["head", path] = b"wrong"
    with pytest.raises(RuntimeError, match="R06_POLICY_INDEPENDENT_BYTE_DRIFT"):
        controller.verify_payload_delta(stage, "head")


@pytest.mark.parametrize("path", sorted(controller._GATEWAY_PATHS))
@pytest.mark.parametrize("commit", ["head", controller.PAYLOAD, controller._GATEWAY_SOURCE])
def test_payload_delta_gateway_tamper(path, commit):
    stage = DeltaStage()
    stage.overrides[commit, path] = b"wrong"
    with pytest.raises(RuntimeError, match="GATEWAY_INDEPENDENT_BYTE_DRIFT"):
        controller.verify_payload_delta(stage, "head")


@pytest.mark.parametrize("missing", [False, True])
def test_payload_delta_exact_path_set(missing):
    stage = DeltaStage()
    if missing:
        stage.changed.remove(sorted(controller._GATEWAY_PATHS)[0])
    else:
        stage.changed.add("src/bybit_workbench/other.py")
    with pytest.raises(RuntimeError, match="UNREVIEWED_OBSERVER_CLOSURE_DELTA"):
        controller.verify_payload_delta(stage, "head")


def test_gateway_installed_bytes_exact(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    monkeypatch.setattr(controller, "_GATEWAY_ROOT", tmp_path)
    monkeypatch.setattr(controller.grp, "getgrnam", lambda _: SimpleNamespace(gr_gid=107))
    monkeypatch.setattr(controller, "_directory", lambda *_: None)
    manifest = {
        "schema": "CRIPTA_GATEWAY_COMPONENT_V1",
        "source_commit": controller._GATEWAY_SOURCE,
        "global_cohort": controller.LEGACY,
        "source_files": {},
    }
    files = {}
    for path in controller._GATEWAY_PATHS:
        data = path.encode()
        manifest["source_files"][path] = controller._hash(data)
        files[tmp_path / path] = data
    marker = tmp_path / "GATEWAY_COMPONENT_MANIFEST.json"
    files[marker] = json.dumps(manifest).encode()
    monkeypatch.setattr(controller, "_GATEWAY_MANIFEST_SHA", controller._hash(files[marker]))
    monkeypatch.setattr(controller, "_regular", lambda path, *_: files[path])

    class Git:
        def _git_read(self, op, spec):
            assert op == "show"
            commit, path = spec.split(":", 1)
            assert commit == controller._GATEWAY_SOURCE
            return path.encode()

    controller.verify_gateway_independent_bytes(Git())
    for path in controller._GATEWAY_PATHS:
        key = tmp_path / path
        old = files[key]
        files[key] = b"tampered"
        with pytest.raises(RuntimeError, match="GATEWAY_INDEPENDENT_INSTALLED_BYTES_DRIFT"):
            controller.verify_gateway_independent_bytes(Git())
        files[key] = old
    files[marker] += b" "
    with pytest.raises(RuntimeError, match="GATEWAY_INDEPENDENT_MANIFEST_DRIFT"):
        controller.verify_gateway_independent_bytes(Git())


def startup_sample(owners=1, ready=True, *, pid=100, ticks=123):
    return {
        "monotonic_ns": 100,
        "identity": {"pid": pid, "start_ticks": ticks, "commit": controller.PAYLOAD},
        "owner_count": owners,
        "owners": [{"backend_pid": 900+i, "pid": pid+i,
                    "start_ticks": ticks+i, "commit": controller.PAYLOAD}
                   for i in range(owners)],
        "observer_ready": ready,
        "financial": {"mainnet": False, "permissions": 0, "arms": 0,
                      "account_arms": 0, "queued": 0, "running": 0},
        "signed": {name: {"state": "FLAT", "positions": 0, "orders": 0, "commands": 0}
                   for name in ("MAIN", "SUB")},
    }


@pytest.mark.parametrize("sequence", [
    [(0, False), (1, False), (1, True)],
    [(1, False), (1, True)],
    [(0, True), (1, True)],
])
def test_startup_handshake_waits_for_both_conditions(monkeypatch, sequence):
    tick = [0.0]
    samples = iter(startup_sample(*args) for args in sequence)
    events = []
    monkeypatch.setattr(controller.time, "monotonic", lambda: tick[0])
    monkeypatch.setattr(controller.time, "sleep",
                        lambda seconds: tick.__setitem__(0, tick[0]+seconds))
    monkeypatch.setattr(controller, "_event", lambda phase, **data: events.append((phase, data)))
    result = controller._wait_startup(lambda: (next(samples), True), (100, 123, None), 30)
    assert result["observer_ready"] is True
    assert len(events) == len(sequence)
    assert events[-1][1]["predicate"] == "STARTUP_READY"
    assert all(event[1]["sample"]["financial"]["mainnet"] is False for event in events)


@pytest.mark.parametrize("fault,reason", [
    ("dual", "ADVISORY_MULTIPLE_OWNERS"),
    ("foreign", "ADVISORY_OWNER_IDENTITY_MISMATCH"),
    ("financial", "FINANCIAL_MAINNET"),
    ("orders", "SIGNED_MAIN_ORDERS_NONZERO"),
    ("ticks", "STARTUP_PROCESS_IDENTITY_DRIFT"),
])
def test_startup_handshake_immediate_failures(monkeypatch, fault, reason):
    sample = startup_sample(2 if fault == "dual" else 1)
    if fault == "foreign":
        sample["owners"][0]["pid"] = 101
    elif fault == "financial":
        sample["financial"]["mainnet"] = True
    elif fault == "orders":
        sample["signed"]["MAIN"]["orders"] = 1
    elif fault == "ticks":
        sample["identity"]["start_ticks"] = 124
    events = []
    monkeypatch.setattr(controller, "_event", lambda phase, **data: events.append((phase, data)))
    monkeypatch.setattr(controller.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(controller.time, "sleep",
                        lambda _: pytest.fail("fatal predicate must not wait"))
    with pytest.raises(RuntimeError, match=reason):
        controller._wait_startup(lambda: (sample, True), (100, 123, None), 30)
    assert events[-1][1]["predicate"] == reason
    assert events[-1][1]["sample"] == sample


def test_startup_handshake_zero_owners_times_out(monkeypatch):
    tick = [0.0]
    events = []
    monkeypatch.setattr(controller.time, "monotonic", lambda: tick[0])
    monkeypatch.setattr(controller.time, "sleep",
                        lambda seconds: tick.__setitem__(0, tick[0]+seconds))
    monkeypatch.setattr(controller, "_event", lambda phase, **data: events.append((phase, data)))
    with pytest.raises(RuntimeError, match="STARTUP_TIMEOUT_ADVISORY_OWNER"):
        controller._wait_startup(lambda: (startup_sample(0, False), True), (100, 123, None), 2)
    assert events[-1][1]["predicate"] == "STARTUP_TIMEOUT_ADVISORY_OWNER"
    assert events[-1][1]["sample"]["owners"] == []


def test_retained_bridge_and_checkpoint_floor():
    old = previous_db()
    db = adopted(old, datetime.now(UTC), 13574)
    db["observer_locks"] = 0
    db["owner_pids"] = []
    db["financial"] = startup_sample()["financial"]
    digest = "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"
    db["registrations"] = sorted([[controller.PREVIOUS,digest],[controller.PAYLOAD,digest]])
    db["rows"][0][8:10] = [284334,1]
    db["rows"][1][8:10] = [284199,0]
    controller._resume_baseline(db, {"previous_checkpoints":old["rows"]})
    for field in ("bridge","floor","registration"):
        bad = copy.deepcopy(db)
        if field == "bridge":
            bad["bridges"].pop()
        elif field == "floor":
            bad["rows"][0][8] = 283765
        else:
            bad["registrations"].pop()
        with pytest.raises(RuntimeError, match="DRIFT"):
            controller._resume_baseline(bad, {"previous_checkpoints":old["rows"]})


def test_socket_owner_resolution_uses_exact_backend_peer(monkeypatch):
    output = ('u_str ESTAB 0 0 /var/run/postgresql/.s.PGSQL.5432 6185 * 5420 '
              'users:(("postgres",pid=746,fd=10))\n'
              'u_str ESTAB 0 0 * 5420 * 6185 users:(("python",pid=100,fd=3))\n'
              'u_str ESTAB 0 0 /var/run/postgresql/.s.PGSQL.5432 6738 * 6045 '
              'users:(("postgres",pid=880,fd=10))\n'
              'u_str ESTAB 0 0 * 6045 * 6738 users:(("python",pid=771,fd=3))\n')
    monkeypatch.setattr(controller.subprocess, "check_output", lambda *_a, **_kw: output)
    monkeypatch.setattr(controller, "_advisory_process_identity", lambda pid: {
        "pid":pid,"start_ticks":pid+23,"commit":controller.PAYLOAD})
    assert controller._socket_owners([746]) == [{
        "backend_pid":746,"pid":100,"start_ticks":123,"commit":controller.PAYLOAD}]
    assert controller._socket_owners([880])[0]["pid"] == 771
    assert controller._socket_owners([999])[0]["pid"] is None


def test_startup_owner_disappears_after_acquisition(monkeypatch):
    samples = iter([startup_sample(1, False), startup_sample(0, False)])
    monkeypatch.setattr(controller.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(controller.time, "sleep", lambda _: None)
    monkeypatch.setattr(controller, "_event", lambda *_a, **_kw: None)
    with pytest.raises(RuntimeError, match="STARTUP_ADVISORY_OWNER_LOST"):
        controller._wait_startup(lambda: (next(samples), False), (100,123,None), 30)


def test_rollback_after_progress_preserves_bridge(monkeypatch, tmp_path):
    rail, unit, old, calls = mock_run(monkeypatch, tmp_path)
    sample = controller._sample
    probe = controller._probe
    before = probe(rail, controller._DB_PROBE)

    def fail_after_progress(*args, **kwargs):
        evidence, db = sample(*args, **kwargs)
        evidence["financial"]["permissions"] = 1
        return evidence, db

    monkeypatch.setattr(controller, "_sample", fail_after_progress)
    with pytest.raises(RuntimeError, match="FINANCIAL_PERMISSIONS"):
        controller.run_once()
    after = probe(rail, controller._DB_PROBE)
    assert after["bridges"] == before["bridges"]
    assert after["registrations"] == before["registrations"]
    assert all(a[5] > b[5] for a,b in zip(after["rows"],before["rows"],strict=True))
    assert all(a[8] > b[8] for a,b in zip(after["rows"],before["rows"],strict=True))
    assert unit.read_bytes() == old
    assert rail._systemd_state(controller._UNIT)["pid"] == 0
    assert calls.count("systemctl:start") == 1
    assert "journal:ROLLED_BACK_INACTIVE" in calls


def test_idle_publication_preserves_native_cursor_without_freezing_projection():
    before = {"rows":previous_db()["rows"],"counts":{},"bridges":[],"registrations":[]}
    after = copy.deepcopy(before)
    for row in after["rows"]:
        row[5] += 1
        row[11] = "updated-publication-projection"
    controller._resume_rows(after,before,before)
    after["rows"][0][10] = "unproven-new-exec"
    with pytest.raises(RuntimeError,match="DURABLE_CHECKPOINT_LINEAGE_DRIFT"):
        controller._resume_rows(after,before,before)
