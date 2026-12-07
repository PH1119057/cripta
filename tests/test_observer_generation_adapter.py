"""Integrated fresh-epoch adapter: real ledger/actuator logic, no host writes."""
from __future__ import annotations

import copy
import importlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
observer = importlib.import_module("component_release_observer")
host = importlib.import_module("component_release_host")
runtime = importlib.import_module("component_release_runtime")
gap = importlib.import_module("observer_gap_acceptance_865")
journal = importlib.import_module("test_component_generation_journal").journal
FakeGeneration = importlib.import_module("test_component_generation_selection").FakeGeneration
snapshots = importlib.import_module("test_observer_generation_fresh_baseline").snapshots
T = datetime(2026, 12, 5, 10, tzinfo=UTC)


class Scenario:
    def __init__(self, tmp_path, monkeypatch):
        self.now = T
        self.elapsed = 0.0
        self.ready = False
        self.fault = False
        self.freeze_after_first_stability = False
        self.bootstrapped = False
        self.pub = 10
        self.initial, self.old_db = snapshots()
        self.initial.update(owner_pids=[], boundaries={})
        self.old_db.update(owner_pids=[], boundaries={})
        self.raw = b"exact request"
        self.plan = {
            "payload": "candidate", "baseline": "previous", "producer": "producer",
            "source_session": "old", "schema_version": 3,
            "baseline_manifest_sha256": "1"*64,
        }
        self.root = tmp_path / "releases" / "candidate"
        self.root.mkdir(parents=True)
        self.prior = self.root.parent / self.plan["baseline"]
        self.prior.mkdir()
        self.fake = FakeGeneration()
        (self.prior / "pinned_observer.service").write_bytes(self.fake.old)
        (self.root / "COMPONENT_MANIFEST.json").write_bytes(b"verified artifact")
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.ledger = journal(self.state_root, monkeypatch)
        self.paths = observer._generation_history_paths(
            self.root, self.state_root, host._hash(self.raw),
        )
        for key in ("historical_journal", "consumed_journal"):
            self.paths[key].parent.mkdir(parents=True, exist_ok=True)
            self.paths[key].write_bytes(key.encode())
        self.plan["retained_journal_sha256"] = host._hash(
            self.paths["consumed_journal"].read_bytes(),
        )
        deferred = {
            "schema": "COMPONENT_ACTIVATION_DEFERRED_V2",
            "request_sha256": host._hash(self.raw), "package_commit": "candidate",
            "selected_commit": "previous",
            "package_manifest_sha256": host._hash(b"verified artifact"),
            "prior_unit_sha256": host._hash(self.fake.old),
            "rollback_journal_sha256": host._hash(
                self.paths["historical_journal"].read_bytes(),
            ),
            "retained_checkpoint_sha256": observer._generation_snapshot_hash(self.old_db),
        }
        self.paths["deferred_receipt"].write_bytes(host._json(deferred) + b"\n")
        self.original_history = {k: v.read_bytes() for k, v in self.paths.items()}
        self.session = "new"
        self.identity = {"pid": 123, "start_ticks": 456, "commit": "candidate"}
        self.restarts = 0
        self.invocation = "a"*32
        self.started_us = 1000
        self.restarted_at = T
        self.neighbors = {"protected": "unchanged"}
        self.status = tmp_path / "observer-status.json"
        self.status.write_text(json.dumps({"state": "R06_PG_NO_ORDER_SOURCE_ONLY"}))
        monkeypatch.setattr(observer, "_protected", lambda path, **kw: path.lstat())
        monkeypatch.setattr(observer, "_existing_stage_main", lambda *a: "stage")
        monkeypatch.setattr(observer, "_prepare_successor", lambda *a, **kw: self.fake.new)
        monkeypatch.setattr(observer, "_release_backup", lambda *a, **kw: {"immutable": True})
        monkeypatch.setattr(observer, "_protected_neighbors", lambda *a: self.neighbors)
        monkeypatch.setattr(observer, "_generation_boot_state", lambda: "enabled")
        monkeypatch.setattr(observer, "_read_probe", self.read_probe)
        monkeypatch.setattr(observer, "_five_cursors_ready", lambda *a: self.ready)
        monkeypatch.setattr(observer, "_db", self.db)
        monkeypatch.setattr(observer, "_identity", lambda root, **kw: dict(self.identity))
        monkeypatch.setattr(observer, "_generation_invocation", self.invocation_read)
        monkeypatch.setattr(observer, "_observer_socket_owners",
                            lambda pids: [dict(self.identity) for _ in pids])
        monkeypatch.setattr(observer.historical, "_STATUS", self.status)
        monkeypatch.setattr(observer.historical, "_status_for_startup",
                            lambda cutover: (True, {"state": "R06_PG_NO_ORDER_SOURCE_ONLY"}))
        monkeypatch.setattr(observer.historical, "_ready_status", lambda status: True)
        monkeypatch.setattr(observer.historical, "SOURCE_SESSION", "old")
        monkeypatch.setattr(observer.historical, "PAYLOAD", "candidate")
        monkeypatch.setattr(observer.historical, "_GAP", gap, raising=False)
        monkeypatch.setattr(observer, "subprocess", SimpleNamespace(
            run=lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr=""),
        ))
        monkeypatch.setattr(observer, "time", SimpleNamespace(
            monotonic=lambda: self.elapsed, sleep=self.sleep,
        ))
        scenario = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return scenario.now

        monkeypatch.setattr(observer, "datetime", Clock)
        monkeypatch.setattr(observer, "ObserverUnitBindings", self.binding)

    def invocation_read(self, root):
        if not self.fake.running:
            return None
        return {"identity": dict(self.identity), "restarts": self.restarts,
                "boot_id": "b"*32, "invocation_id": self.invocation,
                "started_us": self.started_us}

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)
        self.elapsed += seconds

    def read_probe(self, root, program):
        if program == observer._SOURCE_PROBE:
            return {"session": self.session, "state": "ACTIVE", "source_commit": "producer",
                    "advisory_owner_count": 1}
        return {"rows": [["old", "producer", "GAP", True],
                         [self.session, "producer", "ACTIVE", False]], "owners": 1}

    def binding(self, **kw):
        io = self.fake.io
        io._preflight = kw["preflight"]
        io._verify_generation_running = lambda unit, state: kw["generation_check"](state)
        io.verify_neighbors = kw["neighbor_check"]
        io.verify_scope = kw["scope_check"]
        io.verify_rollback_scope = kw["rollback_scope_check"]
        io.reconcile = lambda: True
        io.stop_owned = self.stop
        io.prove_stopped = lambda: None
        io.switch = self.switch
        io.start_owned = self.start
        io.verify = self.verify
        return io

    def switch(self, *, to_candidate):
        if to_candidate:
            self.fake.switch(to_candidate=True)
        else:
            assert not self.fake.running
            self.fake.calls.append("rollback")
            self.fake.disk = self.fake.old
            self.fake.reload_required = True

    def start(self, *, candidate):
        if candidate:
            self.fake.start(candidate=True)
            self.sleep(300)
            self.bootstrapped = True
            self.fence = self.now

    def stop(self):
        self.fake.calls.append("stop")
        self.fake.running = self.fake.failed = False

    def verify(self, *, candidate):
        if candidate:
            self.fake.verify(candidate=True)
        else:
            assert not self.fake.running
            assert self.fake.manager == self.fake.disk == self.fake.old

    def db(self, root, session, **kwargs):
        result = copy.deepcopy(self.initial)
        result["source"] = [session, "producer", "ACTIVE"]
        if not self.bootstrapped:
            return result
        if not self.freeze_after_first_stability or self.pub < 12:
            self.pub += 1
        result["owner_count"] = result["observer_locks"] = int(self.fake.running)
        result["owner_pids"] = [456] if self.fake.running else []
        result["boundaries"] = {
            str(tf): self.now.replace(minute=self.now.minute // tf * tf,
                                      second=0, microsecond=0).isoformat()
            for tf in (5, 15)
        }
        for p in result["prior"]:
            r = {k: p[k] for k in (
                "strategy_id", "strategy_version", "entry_plan_fingerprint",
                "exit_plan_fingerprint",
            )}
            r.update(
                source_session_id=session, producer_release_commit="producer",
                consumer_release_commit="candidate", bootstrap_publication_id=10,
                last_publication_id=self.pub, bootstrap_source_at=self.fence.isoformat(),
                checked_at=self.now.isoformat(), frame_number=self.pub, frame_index=0,
                last_exec_id="new", causal_state_sha256="new-hash",
            )
            result["rows"].append(r)
            result["transitions"].append({
                "strategy_id": p["strategy_id"], "strategy_version": p["strategy_version"],
                "previous_source_session_id": p["source_session_id"],
                "source_session_id": session,
                "previous_consumer_release": p["consumer_release_commit"],
                "consumer_release_commit": "candidate",
                "previous_frame_number": p["frame_number"],
                "previous_frame_index": p["frame_index"],
                "previous_last_exec_id": p["last_exec_id"],
                "previous_bootstrap_publication_id": p["bootstrap_publication_id"],
                "previous_last_publication_id": p["last_publication_id"],
                "previous_causal_state_sha256": p["causal_state_sha256"],
                "bootstrap_publication_id": 10, "bootstrap_source_at": self.fence.isoformat(),
                "recorded_at": self.fence.isoformat(),
                "transition_kind": "NO_ORDER_FRESH_EPOCH_AFTER_GAP",
            })
        if self.fault and self.fake.running:
            # A bad candidate sample, followed by an independently valid
            # stopped rollback probe. Never alter the retained baseline.
            self.fault = False
            result["history"]["checkpoints"] = "unexpected"
        return result

    def git(self, *args):
        if args[0] == "show":
            return self.raw
        assert args[0] == "merge-base"
        return b""

    def run(self, *, first=False):
        admission = None
        if first:
            admission = {
                "retained": self.old_db, "initial": self.initial,
                "neighbors": self.neighbors,
            }
        return observer._run_fresh_observer_generation(
            self.ledger, raw=self.raw, plan=self.plan, root=self.root,
            reviewed_main="reviewed-main", git_bytes=self.git,
            source_check=lambda: None, state_root=self.state_root, sub="sub",
            timing=observer.ReleaseTiming(startup_seconds=660, sample_seconds=30),
            admission=admission,
        )

    def phases(self):
        return [row["phase"] for row in self.ledger.read()[1]]

    def assert_history(self):
        assert {k: v.read_bytes() for k, v in self.paths.items()} == self.original_history


def test_selected_generation_resume_uses_fresh_epoch_and_full_window(tmp_path, monkeypatch):
    s = Scenario(tmp_path, monkeypatch)
    assert s.run(first=True) == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    assert s.fake.calls == ["switch", "reload"]
    assert s.phases()[-1] == "GENERATION_ACTIVATION_DEFERRED:UPSTREAM_CURSORS_NOT_READY"
    s.assert_history()
    s.ready = True
    assert s.run() == "COMPONENT_RUNTIME_ACCEPTED"
    assert s.fake.calls == ["switch", "reload", "start"]
    receipt = s.ledger.read()[1][-1]["evidence"]["receipt"]
    assert receipt["source_session"] == "new" and receipt["historical_session"] == "old"
    assert receipt["stability_seconds"] >= 1800
    assert receipt["exchange_readiness"] == "NOT_CHECKED"
    assert len(receipt["last_checkpoints"]) == 2
    assert s.run() == "COMPONENT_ALREADY_ACCEPTED"
    assert s.fake.calls == ["switch", "reload", "start"]
    s.assert_history()


def test_repin_before_start_does_not_repeat_binding(tmp_path, monkeypatch):
    s = Scenario(tmp_path, monkeypatch)
    assert s.run(first=True) == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    s.session = "next"
    assert s.run() == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    assert s.fake.calls == ["switch", "reload"]
    assert s.phases().count("GENERATION_EPOCH_REPINNED") == 1
    s.ready = True
    assert s.run() == "COMPONENT_RUNTIME_ACCEPTED"
    assert s.ledger.read()[1][-1]["evidence"]["receipt"]["source_session"] == "next"
    s.assert_history()


def test_proven_technical_sample_failure_rolls_back_exact_prior(tmp_path, monkeypatch):
    s = Scenario(tmp_path, monkeypatch)
    s.ready = True
    s.fault = True
    assert s.run(first=True) == "COMPONENT_GENERATION_ROLLED_BACK"
    assert s.fake.calls == ["switch", "reload", "start", "stop", "rollback", "reload"]
    assert s.phases()[-1] == "GENERATION_ROLLBACK_VERIFIED"
    assert s.run() == "COMPONENT_GENERATION_ROLLED_BACK"
    s.assert_history()


def test_history_tamper_never_repeats_physical_switch(tmp_path, monkeypatch):
    s = Scenario(tmp_path, monkeypatch)
    assert s.run(first=True) == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    s.paths["historical_journal"].write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="HISTORICAL_RECEIPT"):
        s.run()
    assert s.fake.calls == ["switch", "reload"]


def test_existing_generation_journal_dispatches_before_retained_replay(tmp_path, monkeypatch):
    s = Scenario(tmp_path, monkeypatch)
    assert s.run(first=True) == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    monkeypatch.setattr(observer, "parse_observer_request", lambda raw: s.plan)
    monkeypatch.setattr(observer, "component_release_root", lambda *a: s.root)
    calls = []
    monkeypatch.setattr(observer, "_run_fresh_observer_generation",
                        lambda ledger, **kw: calls.append(ledger.path) or "RESUME")
    result = observer.run_observer_release(
        s.raw, reviewed_main="reviewed-main", git_bytes=s.git, source_check=lambda: None,
        state_root=s.state_root, backup_root=tmp_path, sub="sub",
    )
    assert result == "RESUME"
    assert calls == [s.ledger.path]


def test_checkpoint_progress_must_occur_inside_accepted_window(tmp_path, monkeypatch):
    s = Scenario(tmp_path, monkeypatch)
    s.ready = True
    s.freeze_after_first_stability = True
    assert s.run(first=True) == "COMPONENT_GENERATION_ROLLED_BACK"
    assert "GENERATION_ROLLBACK_CAUSE:ENTRY_OBSERVER_865_GAP_GENERATION_NO_WINDOW_PROGRESS" \
        in s.phases()
    assert s.fake.calls == ["switch", "reload", "start", "stop", "rollback", "reload"]
    s.assert_history()


def test_worker_deferral_requires_exact_terminal_invocation(tmp_path, monkeypatch):
    status = tmp_path / "status.json"
    status.write_text(json.dumps({
        "source_commit": "candidate", "state": "BLOCKED", "observer_ready": False,
        "trading_effect": "NONE", "updated_at": T.isoformat(),
        "reason": "R06_PG_ONLY_BLOCKED:R06FreshCutoverBlocked:"
                  "R06_OPEN_OR_PENDING_OR_ARMED_CANNOT_CUTOVER",
    }))
    monkeypatch.setattr(observer.historical, "_STATUS", status)
    state = {
        "Id": observer._UNIT, "MainPID": "0", "ActiveState": "failed", "SubState": "failed",
        "ExecMainCode": "1", "ExecMainStatus": "42", "ExecMainPID": "123",
        "ExecMainStartTimestampMonotonic": "100", "ExecMainExitTimestampMonotonic": "200",
        "InvocationID": "a"*32,
    }
    monkeypatch.setattr(observer.ObserverUnitBindings, "_ctl",
                        lambda *a: "\n".join(f"{k}={v}" for k, v in state.items()))
    root = tmp_path / "candidate"
    first = observer._generation_failure_deferral(root, T - timedelta(seconds=1))
    assert first == ("R06_OPEN_OR_PENDING_OR_ARMED_CANNOT_CUTOVER", state)
    assert observer._generation_failure_deferral(root, T + timedelta(seconds=1)) is None
    state["InvocationID"] = "b"*32
    assert observer._generation_failure_deferral(root, T - timedelta(seconds=1)) != first
    state["ExecMainExitTimestampMonotonic"] = "99"
    assert observer._generation_failure_deferral(root, T - timedelta(seconds=1)) is None


class RollbackInterrupted(BaseException):
    """Simulated process loss, not a candidate runtime error."""


@pytest.mark.parametrize("edge", ["stop", "binding", "reload"])
def test_resume_rollback_after_physical_side_effect(tmp_path, monkeypatch, edge):
    s = Scenario(tmp_path, monkeypatch)
    s.ready = s.fault = True
    original_stop, original_switch, original_reload = s.stop, s.switch, s.fake.io.reload

    def stop():
        original_stop()
        if edge == "stop":
            raise RollbackInterrupted

    def switch(*, to_candidate):
        original_switch(to_candidate=to_candidate)
        if edge == "binding" and not to_candidate:
            raise RollbackInterrupted

    def reload():
        original_reload()
        if edge == "reload" and s.fake.manager == s.fake.old:
            raise RollbackInterrupted

    monkeypatch.setattr(s, "stop", stop)
    monkeypatch.setattr(s, "switch", switch)
    monkeypatch.setattr(s.fake.io, "reload", reload)
    with pytest.raises(RollbackInterrupted):
        s.run(first=True)
    assert runtime.generation_progress(s.phases()).rollback_started
    assert not runtime.generation_progress(s.phases()).rolled_back
    assert s.run() == "COMPONENT_GENERATION_ROLLED_BACK"
    assert s.fake.calls == ["switch", "reload", "start", "stop", "rollback", "reload"]
    assert s.phases()[-1] == "GENERATION_ROLLBACK_VERIFIED"
    before = s.ledger.path.read_bytes()
    assert s.run() == "COMPONENT_GENERATION_ROLLED_BACK"
    assert s.ledger.path.read_bytes() == before
    s.assert_history()


@pytest.mark.parametrize("edge", [
    "GENERATION_ROLLBACK_CAUSE:ENTRY_OBSERVER_865_GAP_HISTORICAL_ROWS_DRIFT",
    "GENERATION_ROLLBACK_STOP_INTENT",
    "GENERATION_ROLLBACK_BINDING_INTENT",
    "GENERATION_ROLLBACK_RELOAD_INTENT",
    "GENERATION_ROLLBACK_START_INTENT",
    "GENERATION_ROLLBACK_IDENTITY_VERIFIED",
    "GENERATION_ROLLBACK_SCOPE_VERIFIED",
    "GENERATION_ROLLBACK_VERIFIED",
])
def test_resume_rollback_after_durable_intent(tmp_path, monkeypatch, edge):
    s = Scenario(tmp_path, monkeypatch)
    s.ready = s.fault = True
    record = s.ledger.record

    def interrupted(phase, **evidence):
        record(phase, **evidence)
        if phase == edge:
            raise RollbackInterrupted

    monkeypatch.setattr(s.ledger, "record", interrupted)
    with pytest.raises(RollbackInterrupted):
        s.run(first=True)
    monkeypatch.setattr(s.ledger, "record", record)
    assert s.run() == "COMPONENT_GENERATION_ROLLED_BACK"
    assert s.fake.calls == ["switch", "reload", "start", "stop", "rollback", "reload"]
    assert s.phases().count(edge) == 1
    s.assert_history()


def test_rollback_resume_rejects_pending_job_and_unexpected_binding(tmp_path, monkeypatch):
    s = Scenario(tmp_path, monkeypatch)
    s.ready = s.fault = True
    original_stop = s.stop

    def stop():
        original_stop()
        raise RollbackInterrupted

    monkeypatch.setattr(s, "stop", stop)
    with pytest.raises(RollbackInterrupted):
        s.run(first=True)
    before = s.ledger.path.read_bytes()
    calls = list(s.fake.calls)
    s.fake.job = "99"
    with pytest.raises(runtime.ComponentTransitionBlocked, match="MANAGER_SCOPE"):
        s.run()
    s.fake.job = ""
    s.fake.disk = b"unknown unit"
    with pytest.raises(runtime.ComponentTransitionBlocked, match="BINDING_UNKNOWN"):
        s.run()
    assert s.fake.calls == calls
    assert s.ledger.path.read_bytes() == before
    s.fake.disk = s.fake.new
    assert s.run() == "COMPONENT_GENERATION_ROLLED_BACK"
    s.assert_history()


def test_recovered_accepted_process_does_not_rewrite_history(tmp_path, monkeypatch):
    s = Scenario(tmp_path, monkeypatch)
    s.ready = True
    assert s.run(first=True) == "COMPONENT_RUNTIME_ACCEPTED"
    original = s.ledger.path.read_bytes()
    old = dict(s.identity)
    s.identity = {"pid": 789, "start_ticks": 999, "commit": "candidate"}
    s.fake.pid, s.fake.restarts = "789", "1"
    s.restarts, s.invocation, s.started_us = 1, "c"*32, 2000
    def proof(prior, current, at):
        assert prior["identity"] == old and current["identity"] == s.identity
        return {"started_us": int(s.now.timestamp()*1_000_000)}
    monkeypatch.setattr(observer, "_generation_restart_proof", proof)
    assert s.run() == "COMPONENT_ALREADY_ACCEPTED"
    assert s.ledger.path.read_bytes() == original
    assert s.fake.calls == ["switch", "reload", "start"]
    s.assert_history()


def test_pending_recovery_restarts_full_stability_window(tmp_path, monkeypatch):
    s = Scenario(tmp_path, monkeypatch)
    s.ready = True
    record = s.ledger.record
    def interrupted(phase, **evidence):
        record(phase, **evidence)
        if phase == "GENERATION_STABILITY_SAMPLE":
            raise RollbackInterrupted
    monkeypatch.setattr(s.ledger, "record", interrupted)
    with pytest.raises(RollbackInterrupted):
        s.run(first=True)
    monkeypatch.setattr(s.ledger, "record", record)
    old = dict(s.identity)
    s.identity = {"pid": 789, "start_ticks": 999, "commit": "candidate"}
    s.fake.pid, s.fake.restarts = "789", "1"
    s.restarts, s.invocation, s.started_us = 1, "c"*32, 2000
    def proof(prior, current, at):
        assert prior["identity"] == old and current["identity"] == s.identity
        return {"started_us": int(s.now.timestamp()*1_000_000)}
    monkeypatch.setattr(observer, "_generation_restart_proof", proof)
    started = s.elapsed
    assert s.run() == "COMPONENT_RUNTIME_ACCEPTED"
    assert s.elapsed - started >= 1800
    assert s.phases().count("GENERATION_RECOVERY_VERIFIED") == 1
    assert s.ledger.read()[1][-1]["evidence"]["receipt"]["identity"] == s.identity
    assert s.fake.calls == ["switch", "reload", "start"]
    s.assert_history()


def test_epoch_change_after_load_and_durable_recovery_resume(tmp_path, monkeypatch):
    s = Scenario(tmp_path, monkeypatch)
    s.ready = True
    record = s.ledger.record

    def interrupted(phase, **evidence):
        record(phase, **evidence)
        if phase == "GENERATION_STABILITY_SAMPLE":
            raise RollbackInterrupted

    monkeypatch.setattr(s.ledger, "record", interrupted)
    with pytest.raises(RollbackInterrupted):
        s.run(first=True)
    monkeypatch.setattr(s.ledger, "record", record)
    _, events = s.ledger.read()
    last = events[-1]["evidence"]["checkpoint"]
    terminal = {
        "source": ["new", "producer", "GAP"], "ended_at": s.now.isoformat(),
        "history": copy.deepcopy(s.initial["history"]),
        "rows": copy.deepcopy(last["rows"]), "transitions": copy.deepcopy(last["transitions"]),
    }
    original_identity = dict(s.identity)
    s.sleep(5)
    restarted_at = s.now
    s.session = "next"
    s.identity = {"pid": 789, "start_ticks": 999, "commit": "candidate"}
    s.fake.pid, s.fake.restarts = "789", "1"
    s.restarts, s.invocation, s.started_us = 1, "c"*32, 2000

    def proof(prior, current, at):
        assert prior["identity"] == original_identity and current["identity"] == s.identity
        return {"started_us": int(restarted_at.timestamp()*1_000_000)}

    monkeypatch.setattr(observer, "_generation_restart_proof", proof)
    s.initial["source"] = ["next", "producer", "ACTIVE"]
    s.initial["prior"] = [
        {**row, "source_state": "GAP", "ended_at": terminal["ended_at"]}
        for row in terminal["rows"]
    ]
    s.initial["history"]["checkpoints"] = "includes-new-terminal"
    s.initial["history"]["transitions"] = "includes-new-terminal"

    def recovery_db(root, session, old_session):
        assert session == "next" and old_session == "new"
        return {**s.db(root, session), "recovery": copy.deepcopy(terminal)}

    monkeypatch.setattr(observer, "_generation_recovery_db", recovery_db)
    s.bootstrapped = False
    # A restarted worker still waiting for its future closed boundary must
    # not trigger a new start, rollback or false acceptance.
    assert s.run() == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    assert "GENERATION_RECOVERY_VERIFIED" not in s.phases()
    s.sleep(300)
    s.fence = s.now
    s.bootstrapped = True

    def recovery_interrupted(phase, **evidence):
        record(phase, **evidence)
        if phase == "GENERATION_RECOVERY_VERIFIED":
            raise RollbackInterrupted

    monkeypatch.setattr(s.ledger, "record", recovery_interrupted)
    with pytest.raises(RollbackInterrupted):
        s.run()
    monkeypatch.setattr(s.ledger, "record", record)
    started = s.elapsed
    assert s.run() == "COMPONENT_RUNTIME_ACCEPTED"
    assert s.elapsed - started >= 1800
    assert s.phases().count("GENERATION_RECOVERY_VERIFIED") == 1
    receipt = s.ledger.read()[1][-1]["evidence"]["receipt"]
    assert receipt["source_session"] == "next" and receipt["identity"] == s.identity
    assert s.fake.calls == ["switch", "reload", "start"]
    s.assert_history()


class TerminalSuccessorScenario(Scenario):
    """Drive the existing generation rail from a failed, accepted predecessor."""

    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        self.plan.update(schema_version=5, prior_request_sha256="2"*64,
                         prior_request_main="3"*40)
        self.fake.failed = True
        for rows in (self.old_db["rows"], self.initial["prior"]):
            for row in rows:
                row["consumer_release_commit"] = self.plan["baseline"]
        self.exit_identity = {"ExecMainStatus": "42", "InvocationID": "d"*32}
        self.predecessor = {
            "baseline": self.plan["baseline"],
            "producer": self.plan["producer"],
            "source_session": self.plan["source_session"],
            "prior_request_sha256": self.plan["prior_request_sha256"],
            "manifest_sha256": self.plan["baseline_manifest_sha256"],
            "prior_journal_sha256": self.plan["retained_journal_sha256"],
            "snapshot": copy.deepcopy(self.old_db),
            "accepted_at": (T - timedelta(hours=1)).isoformat(),
            "terminal_exit": {"code": "R06_UNCLASSIFIED_RUNTIME_EXCEPTION",
                              "identity": self.exit_identity},
        }
        monkeypatch.setattr(observer, "_terminal_generation_prior_path",
                            lambda *_a, **_kw: self.paths["consumed_journal"])
        monkeypatch.setattr(observer, "_stopped_fault_identity", self.stopped_fault)
        # Schema 5 does not have a superseded candidate or deferral receipt.
        for key in ("historical_journal", "deferred_receipt"):
            self.paths[key].unlink()
        self.paths = {"consumed_journal": self.paths["consumed_journal"]}
        self.original_history = {k: v.read_bytes() for k, v in self.paths.items()}

    def stopped_fault(self, root, accepted_at):
        assert root == self.prior and accepted_at < self.now
        if not self.fake.failed:
            return None
        return "R06_UNCLASSIFIED_RUNTIME_EXCEPTION", self.exit_identity

    def db(self, root, session, **kwargs):
        if session == "old":
            assert root == self.prior and kwargs["terminal_history"] is True
            return copy.deepcopy(self.old_db)
        return super().db(root, session, **kwargs)

    def run(self, *, first=False):
        admission = None
        if first:
            admission = {"retained": self.old_db, "initial": self.initial,
                         "neighbors": self.neighbors, "predecessor": self.predecessor}
        return observer._run_fresh_observer_generation(
            self.ledger, raw=self.raw, plan=self.plan, root=self.root,
            reviewed_main="reviewed-main", git_bytes=self.git,
            source_check=lambda: None, state_root=self.state_root, sub="sub",
            timing=observer.ReleaseTiming(startup_seconds=660, sample_seconds=30),
            admission=admission,
        )


def test_terminal_successor_one_stop_then_fresh_epoch_no_adoption(tmp_path, monkeypatch):
    s = TerminalSuccessorScenario(tmp_path, monkeypatch)
    assert s.run(first=True) == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    assert s.fake.calls == ["stop", "switch", "reload"]
    assert s.phases().count("GENERATION_FAILED_PRIOR_STOP_INTENT") == 1
    assert "SUCCESSOR_ADOPTED" not in s.phases()
    s.ready = True
    assert s.run() == "COMPONENT_RUNTIME_ACCEPTED"
    assert s.fake.calls == ["stop", "switch", "reload", "start"]
    receipt = s.ledger.read()[1][-1]["evidence"]["receipt"]
    assert receipt["historical_session"] == "old" and receipt["source_session"] == "new"
    assert receipt["stability_seconds"] >= 1800
    assert {r["previous_consumer_release"] for r in receipt["transitions"]} == {"previous"}
    assert {r["consumer_release_commit"] for r in receipt["last_checkpoints"]} == {"candidate"}
    assert s.run() == "COMPONENT_ALREADY_ACCEPTED"
    s.assert_history()


def test_terminal_successor_rollback_does_not_restart_failed_predecessor(tmp_path, monkeypatch):
    s = TerminalSuccessorScenario(tmp_path, monkeypatch)
    s.ready = s.fault = True
    assert s.run(first=True) == "COMPONENT_GENERATION_ROLLED_BACK"
    assert s.fake.calls == ["stop", "switch", "reload", "start", "stop", "rollback", "reload"]
    assert s.fake.disk == s.fake.manager == s.fake.old and not s.fake.running
    assert s.run() == "COMPONENT_GENERATION_ROLLED_BACK"
    s.assert_history()


def test_terminal_successor_refuses_changed_failed_invocation(tmp_path, monkeypatch):
    s = TerminalSuccessorScenario(tmp_path, monkeypatch)
    s.exit_identity = {"ExecMainStatus": "42", "InvocationID": "e"*32}
    with pytest.raises(RuntimeError, match="TERMINAL_PREDECESSOR_EXIT_DRIFT"):
        s.run(first=True)
    assert s.fake.calls == []
    s.assert_history()


def test_terminal_successor_reconciles_new_epoch_without_process_restart(tmp_path, monkeypatch):
    s = TerminalSuccessorScenario(tmp_path, monkeypatch)
    s.ready = True
    record = s.ledger.record

    def interrupted(phase, **evidence):
        record(phase, **evidence)
        if phase == "GENERATION_STABILITY_SAMPLE":
            raise RollbackInterrupted

    monkeypatch.setattr(s.ledger, "record", interrupted)
    with pytest.raises(RollbackInterrupted):
        s.run(first=True)
    monkeypatch.setattr(s.ledger, "record", record)
    _, events = s.ledger.read()
    last = events[-1]["evidence"]["checkpoint"]
    terminal = {
        "source": ["new", "producer", "GAP"], "ended_at": s.now.isoformat(),
        "history": copy.deepcopy(s.initial["history"]),
        "rows": copy.deepcopy(last["rows"]), "transitions": copy.deepcopy(last["transitions"]),
    }
    identity = s.invocation_read(s.root)
    s.session = "next"
    s.initial["source"] = ["next", "producer", "ACTIVE"]
    s.initial["prior"] = [
        {**row, "source_state": "GAP", "ended_at": terminal["ended_at"]}
        for row in terminal["rows"]
    ]
    s.initial["history"]["checkpoints"] = "includes-new-terminal"
    s.initial["history"]["transitions"] = "includes-new-terminal"

    def recovery_db(root, session, old_session):
        assert session == "next" and old_session == "new"
        return {**s.db(root, session), "recovery": copy.deepcopy(terminal)}

    monkeypatch.setattr(observer, "_generation_recovery_db", recovery_db)
    monkeypatch.setattr(observer, "_generation_restart_proof",
                        lambda *_a: pytest.fail("same PID does not require a restart"))
    s.bootstrapped = False
    assert s.run() == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    assert s.invocation_read(s.root) == identity
    assert "GENERATION_RECOVERY_VERIFIED" not in s.phases()
    s.sleep(300)
    s.fence = s.now
    s.bootstrapped = True
    start = s.elapsed
    assert s.run() == "COMPONENT_RUNTIME_ACCEPTED"
    assert s.elapsed - start >= 1800
    assert s.invocation_read(s.root) == identity
    recovered = next(event["evidence"] for event in s.ledger.read()[1]
                     if event["phase"] == "GENERATION_RECOVERY_VERIFIED")
    assert recovered["recovery_kind"] == "SAME_PROCESS_EPOCH"
    assert recovered["restart"] is None
    assert s.fake.calls == ["stop", "switch", "reload", "start"]
    s.assert_history()


def test_terminal_successor_real_failed_stop_semantics_resume(tmp_path, monkeypatch):
    s = TerminalSuccessorScenario(tmp_path, monkeypatch)
    s.ready = True
    original_stop = s.stop

    def stop():
        if not s.fake.running and s.fake.failed:
            s.fake.calls.append("stop")
            # Observed on robot: stop returned zero but failed/failed remained.
            raise RollbackInterrupted
        original_stop()

    monkeypatch.setattr(s, "stop", stop)
    with pytest.raises(RollbackInterrupted):
        s.run(first=True)
    assert s.fake.failed
    assert s.phases() == ["GENERATION_SELECTION_INTENT", "GENERATION_FAILED_PRIOR_STOP_INTENT"]
    assert s.run() == "COMPONENT_RUNTIME_ACCEPTED"
    assert s.fake.calls == ["stop", "reset-failed", "switch", "reload", "start"]
    assert s.phases().count("GENERATION_FAILED_PRIOR_STOP_INTENT") == 1
    assert s.phases().count("GENERATION_FAILED_PRIOR_RESET_INTENT") == 1
    s.assert_history()


def test_terminal_successor_reset_intent_durable_before_side_effect(tmp_path, monkeypatch):
    s = TerminalSuccessorScenario(tmp_path, monkeypatch)

    def stop():
        s.fake.calls.append("stop")
        assert s.fake.failed

    monkeypatch.setattr(s, "stop", stop)
    record = s.ledger.record

    def reject(phase, **evidence):
        if phase == "GENERATION_FAILED_PRIOR_RESET_INTENT":
            raise OSError("journal unavailable")
        record(phase, **evidence)

    monkeypatch.setattr(s.ledger, "record", reject)
    with pytest.raises(runtime.ComponentTransitionBlocked, match="JOURNAL_UNVERIFIED"):
        s.run(first=True)
    assert s.fake.calls == ["stop"]
    assert s.fake.failed
    monkeypatch.setattr(s.ledger, "record", record)
    assert s.run() == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    assert s.fake.calls == ["stop", "reset-failed", "switch", "reload"]
    s.assert_history()
