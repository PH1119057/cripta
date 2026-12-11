"""Generic mechanical component cutover and rollback; synthetic actuator only."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
runtime = importlib.import_module("component_release_runtime")
UNITS = ("cripta-private-runtime.service", "cripta-private-runtime@ta-" + "a" * 32 + ".service")


class Actuator:
    def __init__(self, fail=False, known=True, prior_running=True):
        self.prior_running = prior_running
        self.running = prior_running
        self.candidate = False
        self.calls = []
        self.fail = fail
        self.known = known

    def before(self):
        self.calls.append("before")
        return {"untouched": 17}

    def reconcile(self):
        self.calls.append("reconcile")
        return self.known

    def stop_owned(self):
        self.calls.append("stop")
        self.running = False

    def prove_stopped(self):
        assert not self.running

    def switch(self, *, to_candidate):
        assert not self.running
        self.calls.append(("switch", to_candidate))
        self.candidate = to_candidate

    def reload(self):
        assert not self.running

    def start_owned(self, *, candidate):
        self.running = candidate or self.prior_running

    def verify(self, *, candidate):
        assert self.running == (candidate or self.prior_running)
        assert self.candidate is candidate
        if candidate and self.fail:
            self.fail = False
            raise RuntimeError("candidate failed")

    def verify_signed(self):
        assert self.running == (self.candidate or self.prior_running)

    def verify_neighbors(self, prior):
        assert prior == {"untouched": 17}


def test_component_transition_exercises_rollback_before_acceptance():
    actor = Actuator()
    journal = []
    result = runtime.transition_component(actor, record=journal.append)
    assert result == "COMPONENT_RUNTIME_ACCEPTANCE_PENDING"
    assert actor.candidate is True and actor.running
    assert [v for v in actor.calls if isinstance(v, tuple)] == [
        ("switch", True), ("switch", False), ("switch", True),
    ]
    assert "COMPONENT_ROLLBACK_EXERCISED" in journal
    assert journal[-1] == "COMPONENT_RUNTIME_ACCEPTANCE_PENDING"


def test_component_failure_reconciles_and_restores_only_exact_owner():
    actor = Actuator(fail=True)
    journal = []
    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPLOY_FAILED_ROLLBACK_VERIFIED"):
        runtime.transition_component(actor, record=journal.append)
    assert actor.running and actor.candidate is False
    assert actor.calls.count("reconcile") == 1
    assert journal[-1] == "COMPONENT_ROLLBACK_VERIFIED"


def test_unknown_outcome_never_repeats_mutation():
    actor = Actuator(fail=True, known=False)
    with pytest.raises(runtime.ComponentTransitionBlocked, match="OUTCOME_UNKNOWN"):
        runtime.transition_component(actor, record=lambda _phase: None)
    assert actor.calls.count("stop") == 1


def test_private_binding_only_pins_owned_exec_and_keeps_financial_contract():
    assert runtime.component_units("PRIVATE_RUNTIME", UNITS) == UNITS
    for unit in UNITS:
        raw = runtime.pinned_binding("PRIVATE_RUNTIME", unit, "b" * 40).decode()
        assert "/srv/cripta/components/private_runtime/releases/" + "b" * 40 in raw
        assert "/runtime/current" not in raw
        assert "ExecStart=\n" in raw
        assert "LoadCredential" not in raw and "User=" not in raw
    assert "--sub-account=ta-" + "a" * 32 in runtime.pinned_binding(
        "PRIVATE_RUNTIME", UNITS[1], "b" * 40
    ).decode()
    with pytest.raises(runtime.ComponentTransitionBlocked):
        runtime.component_units("PRIVATE_RUNTIME", (UNITS[0], "postgresql.service"))


def test_journal_failure_before_first_stop_never_restarts_component():
    actor = Actuator()

    def record(phase):
        if phase == "DEPLOY_STOP_INTENT":
            raise OSError("journal failed")

    with pytest.raises(runtime.ComponentTransitionBlocked, match="JOURNAL_UNVERIFIED"):
        runtime.transition_component(actor, record=record)
    assert actor.calls == ["before"]
    assert actor.running and not actor.candidate


def test_inactive_observer_rollback_preserves_inactive_prior():
    actor = Actuator(fail=True, prior_running=False)
    journal = []
    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPLOY_FAILED_ROLLBACK_VERIFIED"):
        runtime.transition_component(actor, record=journal.append)
    assert not actor.running and not actor.candidate
    assert journal[-1] == "COMPONENT_ROLLBACK_VERIFIED"


def test_systemd_inactive_observer_never_starts_prior_binding(monkeypatch):
    unit = "cripta-universal-entry-observer.service"
    actor = object.__new__(runtime.SystemdComponentBindings)
    actor.units = (unit,)
    actor._previous_running = {unit: False}
    calls = []
    monkeypatch.setattr(actor, "_ctl", lambda *args: calls.append(args))
    actor._loaded_check = lambda *args: pytest.fail("inactive owner has no loaded PID")
    actor.start_owned(candidate=False)
    assert calls == []
    actor._verify_service_state(
        unit, {"ActiveState": "inactive", "SubState": "dead",
               "MainPID": "0", "NRestarts": "0"}, candidate=False,
    )
    with pytest.raises(runtime.ComponentTransitionBlocked, match="PRIOR_INACTIVE_STATE_DRIFT"):
        actor._verify_service_state(
            unit, {"ActiveState": "active", "SubState": "running",
                   "MainPID": "12", "NRestarts": "0"}, candidate=False,
        )
    actor._loaded_check = lambda *_args: None
    actor._state = lambda _unit: {
        "ActiveState": "active", "SubState": "running", "MainPID": "12", "NRestarts": "0",
    }
    actor.start_owned(candidate=True)
    assert calls == [("start", unit)]


def test_private_sub_bound_consumer_blocks_before_any_stop(monkeypatch):
    actor = object.__new__(runtime.SystemdComponentBindings)
    actor.units = UNITS
    consumer = "cripta-universal-entry-consumer@ta-" + "a" * 32 + ".service"
    calls = []

    def ctl(*args):
        calls.append(args)
        assert args[0] == "show"
        unit = args[1]
        bound = consumer if unit == UNITS[1] else ""
        return (f"Id={unit}\nBoundBy={bound}\nRequiredBy=\n"
                "ConsistsOf=\nPropagatesStopTo=\n")

    monkeypatch.setattr(actor, "_ctl", ctl)
    monkeypatch.setattr(actor, "_state", lambda _unit: {
        "ActiveState": "active", "MainPID": "1691893",
    })
    actor._preflight = lambda: pytest.fail("preflight must not enter a forbidden stop scope")
    with pytest.raises(runtime.ComponentTransitionBlocked, match="STOP_DEPENDENCY_OUTSIDE_SCOPE"):
        actor.before()
    with pytest.raises(runtime.ComponentTransitionBlocked, match="STOP_DEPENDENCY_OUTSIDE_SCOPE"):
        actor.stop_owned()
    assert all(call[0] == "show" for call in calls)


def test_stop_scope_rejects_unavailable_dependency_graph(monkeypatch):
    actor = object.__new__(runtime.SystemdComponentBindings)
    actor.units = UNITS
    monkeypatch.setattr(actor, "_ctl", lambda *args: "Id=" + args[1])
    with pytest.raises(
        runtime.ComponentTransitionBlocked, match="STOP_DEPENDENCY_GRAPH_UNVERIFIED"
    ):
        actor.stop_owned()


def test_no_active_foreign_dependents_allows_exact_owned_stop(monkeypatch):
    actor = object.__new__(runtime.SystemdComponentBindings)
    actor.units = UNITS
    calls = []

    def ctl(*args):
        calls.append(args)
        if args[0] == "show":
            return (f"Id={args[1]}\nBoundBy=\nRequiredBy=\n"
                    "ConsistsOf=\nPropagatesStopTo=\n")
        assert args[0] == "stop" and args[1] in UNITS
        return ""

    monkeypatch.setattr(actor, "_ctl", ctl)
    actor.stop_owned()
    assert [call for call in calls if call[0] == "stop"] == [
        ("stop", unit) for unit in UNITS
    ]


def test_coordinated_restart_exact_same_sub_only():
    dependent = "cripta-universal-entry-consumer@ta-" + "a" * 32 + ".service"
    assert runtime.coordinated_restart_units("PRIVATE_RUNTIME", UNITS, (dependent,)) == (
        dependent,
    )
    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPENDENT_RESTART_SCOPE"):
        runtime.coordinated_restart_units(
            "PRIVATE_RUNTIME", UNITS, ("cripta-universal-entry-consumer.service",),
        )


def test_reviewed_dependent_restarts_with_unchanged_identity(monkeypatch):
    actor = object.__new__(runtime.SystemdComponentBindings)
    actor.units = UNITS
    dependent = "cripta-universal-entry-consumer@ta-" + "a" * 32 + ".service"
    actor.restart_dependents = (dependent,)
    actor._previous_running = dict.fromkeys(UNITS, True)
    actor._dependent_baseline = {}
    identity = "c" * 64
    actor._dependent_identity = lambda _unit: identity
    actor._loaded_check = lambda *_args: None
    states = dict.fromkeys((*UNITS, dependent), True)
    calls = []

    def ctl(*args):
        calls.append(args)
        unit = args[1]
        if args[0] == "show":
            bound = dependent if unit == UNITS[1] else ""
            return (f"Id={unit}\nBoundBy={bound}\nRequiredBy=\n"
                    "ConsistsOf=\nPropagatesStopTo=\n")
        states[unit] = args[0] == "start"
        return ""

    def state(unit):
        return {"ActiveState": "active" if states[unit] else "inactive",
                "SubState": "running" if states[unit] else "dead",
                "MainPID": "12" if states[unit] else "0", "NRestarts": "0"}

    monkeypatch.setattr(actor, "_ctl", ctl)
    monkeypatch.setattr(actor, "_state", state)
    actor._verify_stop_scope()
    actor._check_dependent(dependent, capture=True)
    actor.stop_owned()
    actor.prove_stopped()
    actor.start_owned(candidate=True)
    assert [call for call in calls if call[0] != "show"] == [
        ("stop", dependent), ("stop", UNITS[0]), ("stop", UNITS[1]),
        ("start", UNITS[0]), ("start", UNITS[1]), ("start", dependent),
    ]
    actor._dependent_identity = lambda _unit: "d" * 64
    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPENDENT_IDENTITY_DRIFT"):
        actor.stop_owned()
    assert all(states.values())


def test_declared_dependent_not_in_actual_graph_is_rejected(monkeypatch):
    actor = object.__new__(runtime.SystemdComponentBindings)
    actor.units = UNITS
    actor.restart_dependents = (
        "cripta-universal-entry-consumer@ta-" + "a" * 32 + ".service",
    )
    monkeypatch.setattr(actor, "_ctl", lambda *args: (
        f"Id={args[1]}\nBoundBy=\nRequiredBy=\nConsistsOf=\nPropagatesStopTo=\n"
    ))
    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPENDENT_GRAPH_DRIFT"):
        actor.stop_owned()


def test_acceptance_is_inside_cutover_and_rolls_back_on_behavior_failure():
    actor = Actuator()
    journal = []

    def reject():
        assert actor.candidate and actor.running
        assert journal[-1] == "COMPONENT_RUNTIME_ACCEPTANCE_PENDING"
        raise RuntimeError("behavior failed after start")

    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPLOY_FAILED_ROLLBACK_VERIFIED"):
        runtime.transition_component(actor, record=journal.append, accept=reject)
    assert actor.running and not actor.candidate
    assert journal[-1] == "COMPONENT_ROLLBACK_VERIFIED"
    assert "COMPONENT_RUNTIME_ACCEPTED" not in journal


def test_success_requires_behavior_receipt_and_final_checks():
    actor = Actuator()
    journal = []

    def accept():
        assert actor.candidate and actor.running
        journal.append("BEHAVIOR_PROVEN")

    result = runtime.transition_component(actor, record=journal.append, accept=accept)
    assert result == "COMPONENT_RUNTIME_ACCEPTED"
    assert journal[-2:] == ["BEHAVIOR_PROVEN", "COMPONENT_RUNTIME_ACCEPTED"]


def test_simple_service_waits_for_exec_without_restarting(monkeypatch):
    actor = object.__new__(runtime.SystemdComponentBindings)
    actor.units = UNITS
    actor._previous_running = dict.fromkeys(UNITS, True)
    calls = []
    attempts = dict.fromkeys(UNITS, 0)
    actor._ctl = lambda *args: calls.append(args)
    actor._state = lambda _unit: {
        "ActiveState": "active", "SubState": "running", "MainPID": "12", "NRestarts": "0",
    }

    def loaded(unit, candidate):
        assert candidate
        attempts[unit] += 1
        if attempts[unit] == 1:
            raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT")

    actor._loaded_check = loaded
    monkeypatch.setattr(runtime.time, "sleep", lambda _seconds: None)
    actor.start_owned(candidate=True)
    assert calls == [("start", unit) for unit in UNITS]
    assert all(n == 2 for n in attempts.values())


def test_startup_wait_rejects_new_pid(monkeypatch):
    actor = object.__new__(runtime.SystemdComponentBindings)
    pids = iter(("12", "12", "13"))
    actor._state = lambda _unit: {
        "ActiveState": "active", "MainPID": next(pids), "NRestarts": "0",
    }
    with pytest.raises(runtime.ComponentTransitionBlocked, match="START_PROCESS_CHANGED"):
        actor._await_started(UNITS[0], lambda: None)


def test_primary_and_rollback_cause_are_not_lost():
    actor = Actuator()
    journal = []

    def bad_start(*, candidate):
        raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT" if candidate
                           else "COMPONENT_HOST_PROCESS_RELEASE_COMMIT")

    actor.start_owned = bad_start
    with pytest.raises(runtime.ComponentTransitionBlocked, match="ROLLBACK_NOT_VERIFIED"):
        runtime.transition_component(actor, record=journal.append)
    assert "COMPONENT_FAILURE_CAUSE:COMPONENT_HOST_PROCESS_ENTRYPOINT" in journal
    assert "COMPONENT_ROLLBACK_CAUSE:COMPONENT_HOST_PROCESS_RELEASE_COMMIT" in journal


def test_signed_guard_error_keeps_safe_machine_code():
    assert runtime._failure_code(RuntimeError("ENTRY_OBSERVER_865_SIGNED_MAIN_UNVERIFIED")) == (
        "ENTRY_OBSERVER_865_SIGNED_MAIN_UNVERIFIED"
    )
    assert runtime._failure_code(RuntimeError("ENTRY_OBSERVER_865 secret text")) == "RuntimeError"


def test_identity_and_signed_read_are_distinct_durable_phases():
    actor = Actuator()
    journal = []
    runtime.transition_component(actor, record=journal.append)
    assert journal.index("DEPLOY_IDENTITY_VERIFIED") < journal.index("DEPLOY_SIGNED_VERIFIED")


def test_scoped_observer_transition_records_no_signed_pass():
    class ScopedActuator(Actuator, runtime.SystemdComponentBindings):
        units = ("cripta-universal-entry-observer.service",)
        _scope_check = staticmethod(lambda: None)
        _signed_check = None

        def verify_signed(self):
            pytest.fail("no-order retained observer must not request signed proof")

        def verify_scope(self):
            self.calls.append("scoped")

    actor = ScopedActuator(prior_running=False)
    journal = []
    assert runtime.transition_component(
        actor, record=journal.append, exercise_rollback=False,
        accept=lambda: None, scope_only=True,
    ) == "COMPONENT_RUNTIME_ACCEPTED"
    assert "DEPLOY_SCOPE_VERIFIED" in journal
    assert not any("SIGNED_VERIFIED" in phase for phase in journal)
    assert actor.calls.count("scoped") == 2
    with pytest.raises(RuntimeError, match="SCOPE_VERIFICATION_OWNER"):
        runtime.transition_component(
            Actuator(), record=lambda _phase: None, scope_only=True,
        )


@pytest.mark.parametrize("cause, proof, retry", [
    ("COMPONENT_HOST_OBSERVER_DB_READ_TIMEOUT", "ROLLBACK_SCOPE_VERIFIED", True),
    ("COMPONENT_HOST_SIGNED_WAIT_EXPIRED", "ROLLBACK_SIGNED_VERIFIED", True),
    ("COMPONENT_HOST_PROCESS_CWD", "ROLLBACK_SCOPE_VERIFIED", False),
    ("COMPONENT_HOST_SIGNED_WAIT_EXPIRED", "ROLLBACK_START_INTENT", False),
])
def test_same_candidate_retry_requires_typed_read_failure_and_complete_rollback(
    cause, proof, retry,
):
    phases = [
        "ADMISSION", "DEPLOY_IDENTITY_VERIFIED", "COMPONENT_FAILURE_CAUSE:" + cause,
        "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT", "ROLLBACK_BINDING_INTENT",
        "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT", "ROLLBACK_IDENTITY_VERIFIED",
        proof, "COMPONENT_ROLLBACK_VERIFIED",
    ]
    assert runtime.retryable_verified_rollback(phases) is retry
    assert not runtime.retryable_verified_rollback(phases[:-1])


def test_private_scope_transition_does_not_invoke_exchange_proof():
    class ScopedPrivate(Actuator, runtime.SystemdComponentBindings):
        units = UNITS
        _scope_check = staticmethod(lambda: None)
        _signed_check = None

        def verify_signed(self):
            pytest.fail("technical private cutover cannot require signed FLAT")

        def verify_scope(self):
            self.calls.append("technical")

    actor = ScopedPrivate()
    journal = []
    assert runtime.transition_component(
        actor, record=journal.append, exercise_rollback=True,
        accept=lambda: None, scope_only=True,
    ) == "COMPONENT_RUNTIME_ACCEPTED"
    assert "COMPONENT_ROLLBACK_EXERCISED" in journal
    assert "ROLLBACK_SCOPE_VERIFIED" in journal
    assert not any("SIGNED_VERIFIED" in phase for phase in journal)



def _market_source_unit(commit):
    root = str(runtime.component_release_root("MARKET_SOURCE", commit))
    return (
        "[Service]\nUser=cripta\nGroup=cripta\n"
        "EnvironmentFile=/etc/cripta/release.env\n"
        f"Environment=PYTHONPATH={root}/src:{root}\n"
        f"WorkingDirectory={root}\n"
        f"ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT={commit} "
        f"{root}/.venv/bin/python {root}/operations/monitoring/native_public_trade_source.py\n"
        f"ReadOnlyPaths={root}\n"
        "ReadWritePaths=/var/lib/cripta/native_public_trade_source\n"
    ).encode()


def test_market_source_whole_unit_successor_preserves_all_other_bytes():
    old, new = "a"*40, "b"*40
    unit = runtime._FULL_UNIT_OWNERS["MARKET_SOURCE"]
    assert runtime.component_units("MARKET_SOURCE", (unit,)) == (unit,)
    assert runtime.full_unit_successor("MARKET_SOURCE", _market_source_unit(old), old, new) == (
        _market_source_unit(new)
    )
    with pytest.raises(runtime.ComponentTransitionBlocked, match="FULL_UNIT_BINDING_REQUIRED"):
        runtime.pinned_binding("MARKET_SOURCE", unit, new)
    with pytest.raises(runtime.ComponentTransitionBlocked, match="UNIT_SCOPE"):
        runtime.component_units("MARKET_SOURCE", ("postgresql.service",))
    with pytest.raises(runtime.ComponentTransitionBlocked, match="FULL_UNIT_PRIOR_BYTES"):
        runtime.full_unit_successor(
            "MARKET_SOURCE", _market_source_unit(old) + old.encode(), old, new,
        )


def test_market_source_dependency_binding_preserves_source_and_all_non_exec_bytes():
    commit, digest = "a" * 40, "d" * 64
    root = runtime.component_release_root("MARKET_SOURCE", commit)
    bundle = root.parents[2] / "dependencies" / digest
    old = _market_source_unit(commit)
    candidate = runtime.market_source_dependency_binding(old, commit, digest)
    old_exec = next(line for line in old.splitlines() if line.startswith(b"ExecStart="))
    new_exec = (
        f"ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT={commit} "
        f"PYTHONPATH={root}/src:{root}:{bundle / 'usr/lib/python3.12/site-packages'} "
        f"{bundle / 'usr/bin/python'} -B -S -P "
        f"{root}/operations/monitoring/native_public_trade_source.py"
    ).encode()
    assert candidate == old.replace(old_exec, new_exec)
    assert b".venv/bin/python" not in candidate


@pytest.mark.parametrize("fault", ["digest", "source", "second_exec", "path", "cwd"])
def test_market_source_dependency_binding_rejects_ambiguous_prior(fault):
    commit, digest = "a" * 40, "d" * 64
    old = _market_source_unit(commit)
    if fault == "digest":
        digest = "../unsafe"
    elif fault == "source":
        commit = "b" * 40
    elif fault == "second_exec":
        old += b"ExecStart=/bin/false\n"
    elif fault == "path":
        old = old.replace(b"Environment=PYTHONPATH=", b"Environment=FOREIGN_PATH=")
    else:
        old = old.replace(b"WorkingDirectory=", b"ReadWritePaths=")
    with pytest.raises(runtime.ComponentTransitionBlocked, match="NATIVE_DEPENDENCY"):
        runtime.market_source_dependency_binding(old, commit, digest)


def test_native_dependency_full_unit_reuses_exact_stop_scope(monkeypatch):
    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    commit, digest = "a" * 40, "d" * 64
    old = _market_source_unit(commit)
    candidate = runtime.market_source_dependency_binding(old, commit, digest)
    stopped = []
    args = dict(
        component="MARKET_SOURCE", commit=commit, prior_commit=commit,
        old=old, new=candidate, previous_running=True, dependency_digest=digest,
        preflight=lambda: {}, loaded_check=lambda *_: None, signed_check=None,
        neighbor_check=lambda _: None, scope_check=lambda: None,
        stopped_check=lambda: stopped.append(True),
        before_stop_check=lambda: stopped.append("captured"),
    )
    actor = runtime.FullUnitComponentBindings(**args)
    assert len(actor.bindings) == 1
    assert actor.bindings[0].candidate == candidate
    assert actor.bindings[0].prior == old
    actor._state = lambda _: {"ActiveState": "inactive", "MainPID": "0"}
    actor.prove_stopped()
    assert stopped == [True]
    stopped.clear()
    monkeypatch.setattr(actor, "_verify_stop_scope", lambda: None)
    monkeypatch.setattr(actor, "_ctl", lambda *_: stopped.append("stop"))
    actor.stop_owned()
    assert stopped == ["captured", "stop"]
    with pytest.raises(runtime.ComponentTransitionBlocked, match="NATIVE_DEPENDENCY_PRESTOP_PROOF"):
        runtime.FullUnitComponentBindings(**{**args, "before_stop_check": None})
    with pytest.raises(runtime.ComponentTransitionBlocked, match="NATIVE_DEPENDENCY_UNIT_DELTA"):
        runtime.FullUnitComponentBindings(**{**args, "new": candidate + b"Restart=no\n"})
    with pytest.raises(runtime.ComponentTransitionBlocked, match="NATIVE_DEPENDENCY_SCOPE"):
        runtime.FullUnitComponentBindings(**{**args, "prior_commit": "b" * 40})
    with pytest.raises(runtime.ComponentTransitionBlocked, match="NATIVE_SOURCE_PROOF_REQUIRED"):
        runtime.FullUnitComponentBindings(**{**args, "stopped_check": None})


def test_native_sealed_successor_preserves_bundle_policy_and_epoch_gate(monkeypatch):
    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    baseline, commit, digest = "a" * 40, "b" * 40, "d" * 64
    old = runtime.market_source_dependency_binding(_market_source_unit(baseline), baseline, digest)
    new = runtime.market_source_sealed_successor_binding(old, baseline, commit, digest)
    assert new == runtime.market_source_dependency_binding(
        _market_source_unit(commit), commit, digest,
    )
    assert runtime.market_source_sealed_successor_binding(new, commit, baseline, digest) == old
    args = dict(
        component="MARKET_SOURCE", commit=commit, prior_commit=baseline,
        old=old, new=new, previous_running=True, dependency_digest=digest,
        preflight=lambda: {}, loaded_check=lambda *_: None, signed_check=None,
        neighbor_check=lambda _: None, scope_check=lambda: None,
        stopped_check=lambda: None, before_stop_check=lambda: None,
        sealed_successor=True,
    )
    actor = runtime.FullUnitComponentBindings(**args)
    assert actor.bindings == (runtime.UnitBinding(runtime._FULL_UNIT_OWNERS["MARKET_SOURCE"],
                                                  old, new),)
    for fault, reason in (
        ({"stopped_check": None}, "NATIVE_SOURCE_PROOF_REQUIRED"),
        ({"before_stop_check": None}, "SEALED_FULL_UNIT_PROOF_REQUIRED"),
        ({"signed_check": lambda: None}, "NATIVE_SOURCE_PROOF_REQUIRED"),
        ({"new": new + b"Restart=no\n"}, "SEALED_FULL_UNIT_DELTA"),
    ):
        with pytest.raises(runtime.ComponentTransitionBlocked, match=reason):
            runtime.FullUnitComponentBindings(**{**args, **fault})
    with pytest.raises(runtime.ComponentTransitionBlocked, match="NATIVE_SEALED_PRIOR_COMMAND"):
        runtime.market_source_sealed_successor_binding(old, baseline, commit, "e" * 64)


def test_native_dependency_capture_failure_prevents_physical_stop(monkeypatch):
    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    commit, digest = "a" * 40, "d" * 64
    old = _market_source_unit(commit)
    calls = []

    def capture():
        calls.append("capture")
        raise RuntimeError("EPOCH_JOURNAL_UNVERIFIED")

    actor = runtime.FullUnitComponentBindings(
        component="MARKET_SOURCE", commit=commit, prior_commit=commit,
        old=old, new=runtime.market_source_dependency_binding(old, commit, digest),
        previous_running=True, dependency_digest=digest,
        preflight=lambda: {}, loaded_check=lambda *_: None, signed_check=None,
        neighbor_check=lambda _: None, scope_check=lambda: None,
        stopped_check=lambda: None, before_stop_check=capture,
    )
    monkeypatch.setattr(actor, "_verify_stop_scope", lambda: None)
    monkeypatch.setattr(actor, "_ctl", lambda *_: calls.append("stop"))
    with pytest.raises(RuntimeError, match="EPOCH_JOURNAL_UNVERIFIED"):
        actor.stop_owned()
    assert calls == ["capture"]


@pytest.fixture
def native_full_unit(monkeypatch):
    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    old, new = "a"*40, "b"*40
    stopped_proofs = []
    actor = runtime.FullUnitComponentBindings(
        component="MARKET_SOURCE", prior_commit=old, commit=new,
        old=_market_source_unit(old), new=_market_source_unit(new), previous_running=True,
        preflight=lambda: {"neighbor": "unchanged"}, loaded_check=lambda *_: None,
        signed_check=None, scope_check=lambda: None, neighbor_check=lambda _: None,
        stopped_check=lambda: stopped_proofs.append("terminal-owner-proof"),
    )
    return actor, stopped_proofs


def test_native_full_unit_cannot_select_unrelated_unit_or_skip_writer_proof(native_full_unit):
    actor, stopped_proofs = native_full_unit
    unit = actor.units[0]
    assert actor._path(unit) == Path("/etc/systemd/system") / unit
    with pytest.raises(runtime.ComponentTransitionBlocked, match="FULL_UNIT_SCOPE"):
        actor._path("cripta-universal-entry-observer.service")
    actor._state = lambda _: {"ActiveState": "inactive", "MainPID": "0"}
    actor.prove_stopped()
    assert stopped_proofs == ["terminal-owner-proof"]
    actor._state = lambda _: {"ActiveState": "active", "MainPID": "42"}
    with pytest.raises(runtime.ComponentTransitionBlocked, match="UNIT_STOP_UNKNOWN"):
        actor.prove_stopped()
    assert stopped_proofs == ["terminal-owner-proof"]


def test_native_full_unit_requires_own_epoch_not_financial_snapshot(monkeypatch):
    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    old, new = "a"*40, "b"*40
    args = dict(component="MARKET_SOURCE", prior_commit=old, commit=new,
                old=_market_source_unit(old), new=_market_source_unit(new),
                previous_running=True, preflight=lambda: {}, loaded_check=lambda *_: None,
                signed_check=None, scope_check=lambda: None, neighbor_check=lambda _: None)
    with pytest.raises(runtime.ComponentTransitionBlocked, match="NATIVE_SOURCE_PROOF_REQUIRED"):
        runtime.FullUnitComponentBindings(**args)
    with pytest.raises(runtime.ComponentTransitionBlocked, match="NATIVE_SOURCE_PROOF_REQUIRED"):
        runtime.FullUnitComponentBindings(
            **{**args, "signed_check": lambda: None, "scope_check": None},
            stopped_check=lambda: None,
        )


def test_native_writer_proof_rejects_switch_before_any_binding_write(native_full_unit, monkeypatch):
    actor, _ = native_full_unit
    actor._state = lambda _: {"ActiveState": "inactive", "MainPID": "0"}

    def reject():
        raise RuntimeError("NATIVE_SOURCE_OLD_EPOCH_NOT_TERMINAL")

    actor._stopped_check = reject
    monkeypatch.setattr(actor, "_read", lambda _: pytest.fail("must prove no writer before switch"))
    with pytest.raises(RuntimeError, match="NATIVE_SOURCE_OLD_EPOCH_NOT_TERMINAL"):
        actor.switch(to_candidate=True)
    with pytest.raises(RuntimeError, match="NATIVE_SOURCE_OLD_EPOCH_NOT_TERMINAL"):
        actor.start_owned(candidate=True)



@pytest.mark.parametrize("fail", [False, True])
def test_native_full_unit_generic_transition_preserves_neighbors_and_rollback(
    native_full_unit, tmp_path, monkeypatch, fail,
):
    from types import SimpleNamespace

    actor, proofs = native_full_unit
    unit = actor.units[0]
    path = tmp_path / unit
    old = _market_source_unit("a"*40)
    new = _market_source_unit("b"*40)
    path.write_bytes(old)
    running = True
    calls = []
    journal = []

    def state(name):
        assert name == unit
        return {"ActiveState": "active" if running else "inactive",
                "SubState": "running" if running else "dead",
                "MainPID": "42" if running else "0", "NRestarts": "0"}

    def ctl(*args):
        nonlocal running
        calls.append(args)
        if args[0] == "show":
            assert args[1] == unit
            return f"Id={unit}\nBoundBy=\nRequiredBy=\nConsistsOf=\nPropagatesStopTo=\n"
        if args[0] == "daemon-reload":
            assert not running
        else:
            assert args[1:] == (unit,)
            assert args[0] in ("start", "stop")
            running = args[0] == "start"
        return ""

    def stopped():
        assert not running
        proofs.append("terminal-owner-proof")

    lstat = Path.lstat

    def root_parent(target):
        info = lstat(target)
        if target == tmp_path:
            return SimpleNamespace(st_mode=info.st_mode & ~0o022, st_uid=0)
        return info

    monkeypatch.setattr(Path, "lstat", root_parent)
    actor._path = lambda _: path
    actor._read = lambda target: target.read_bytes()
    actor._state = state
    actor._ctl = ctl
    actor._stopped_check = stopped
    actor._scope_check = lambda: None
    actor._loaded_check = lambda _unit, candidate: (
        pytest.fail("wrong loaded binding") if path.read_bytes() != (new if candidate else old)
        else None
    )
    actor._neighbor_check = lambda prior: (
        pytest.fail("neighbor changed") if prior != {"neighbor": "unchanged"} else None
    )

    def accept():
        if fail:
            raise RuntimeError("candidate own function failed")

    if fail:
        with pytest.raises(runtime.ComponentTransitionBlocked, match="ROLLBACK_VERIFIED"):
            runtime.transition_component(
                actor, record=journal.append, exercise_rollback=False,
                scope_only=True, accept=accept,
            )
        assert path.read_bytes() == old and running
        assert journal[-1] == "COMPONENT_ROLLBACK_VERIFIED"
    else:
        assert runtime.transition_component(
            actor, record=journal.append, exercise_rollback=False,
            scope_only=True, accept=accept,
        ) == "COMPONENT_RUNTIME_ACCEPTED"
        assert path.read_bytes() == new and running
    changes = [call for call in calls if call[0] in ("stop", "start")]
    assert changes == [("stop", unit), ("start", unit)] * (2 if fail else 1)
    assert len(proofs) >= (6 if fail else 3)



def test_scoped_rollback_is_distinct_from_unavailable_candidate_function():
    class ScopedActuator(Actuator, runtime.SystemdComponentBindings):
        units = ("cripta-universal-entry-observer.service",)
        _scope_check = staticmethod(lambda: None)
        _signed_check = None

        def verify_scope(self):
            self.calls.append("candidate-scope")

        def verify_rollback_scope(self):
            assert not self.running and not self.candidate
            self.calls.append("stopped-history")

    actor = ScopedActuator(prior_running=False)
    journal = []

    def fail():
        raise RuntimeError("COMPONENT_HOST_OBSERVER_MARKETSOURCE_DRIFT")

    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPLOY_FAILED_ROLLBACK_VERIFIED"):
        runtime.transition_component(
            actor, record=journal.append, exercise_rollback=False,
            accept=fail, scope_only=True,
        )
    assert actor.calls.count("candidate-scope") == 1
    assert actor.calls.count("stopped-history") == 1
    assert journal[-2:] == ["ROLLBACK_SCOPE_VERIFIED", "COMPONENT_ROLLBACK_VERIFIED"]
    assert runtime.verified_rollback_receipt(journal)
    assert not runtime.retryable_verified_rollback(journal)

class RegistryFixture:
    def __init__(self, actor, events, *, fail_commit=False, fail_begin=False,
                 fail_rollback=False):
        self.actor = actor
        self.events = events
        self.fail_commit = fail_commit
        self.fail_begin = fail_begin
        self.fail_rollback = fail_rollback

    def begin(self):
        assert not self.actor.candidate and not self.actor.calls.count("stop")
        self.events.append("registry_begin")
        if self.fail_begin:
            raise RuntimeError("fence failed")

    def commit(self):
        assert self.actor.candidate and self.actor.running
        self.events.append("registry_commit")
        if self.fail_commit:
            raise RuntimeError("commit outcome unknown")

    def rollback(self):
        assert not self.actor.candidate and self.actor.running
        self.events.append("registry_rollback")
        if self.fail_rollback:
            raise RuntimeError("rollback outcome unknown")


def test_registry_transaction_order():
    events = []
    actor = Actuator()
    actor.calls = events
    result = runtime.transition_component(
        actor, record=events.append, registry=RegistryFixture(actor, events),
        accept=lambda: events.append("accept"),
    )
    assert result == "COMPONENT_RUNTIME_ACCEPTED"
    assert events.index("registry_begin") < events.index("stop")
    assert events.index("accept") < events.index("registry_commit")
    assert events.index("registry_commit") < events.index("COMPONENT_RUNTIME_ACCEPTED")
    assert [x for x in events if isinstance(x, tuple)] == [
        ("switch", True), ("switch", False), ("switch", True),
    ]


def test_registry_commit_unknown_no_service_rollback():
    events = []
    actor = Actuator()
    with pytest.raises(runtime.ComponentTransitionBlocked,
                       match="REGISTRY_ACTIVATION_OUTCOME_UNKNOWN"):
        runtime.transition_component(
            actor, record=events.append, registry=RegistryFixture(actor, events, fail_commit=True),
            accept=lambda: None, exercise_rollback=False,
        )
    assert actor.candidate and actor.running
    assert actor.calls.count("stop") == 1
    assert "registry_rollback" not in events
    assert "COMPONENT_RUNTIME_ACCEPTED" not in events


def test_registry_failure_rollback():
    events = []
    actor = Actuator(fail=True)
    actor.calls = events
    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPLOY_FAILED_ROLLBACK_VERIFIED"):
        runtime.transition_component(
            actor, record=events.append, registry=RegistryFixture(actor, events),
            accept=lambda: None,
        )
    assert not actor.candidate and actor.running
    assert events.index(("switch", False)) < events.index("registry_rollback")
    assert events[-1] == "COMPONENT_ROLLBACK_VERIFIED"
    assert "registry_commit" not in events


def test_registry_unknown_physical_no_replay():
    events = []
    actor = Actuator(fail=True, known=False)
    with pytest.raises(runtime.ComponentTransitionBlocked, match="OUTCOME_UNKNOWN"):
        runtime.transition_component(
            actor, record=events.append, registry=RegistryFixture(actor, events),
            accept=lambda: None,
        )
    assert actor.calls.count("stop") == 1 and "registry_rollback" not in events


def test_registry_requires_acceptance_before_mutation():
    events = []
    actor = Actuator()
    with pytest.raises(runtime.ComponentTransitionBlocked, match="REGISTRY_ACCEPTANCE_REQUIRED"):
        runtime.transition_component(
            actor, record=events.append, registry=RegistryFixture(actor, events),
        )
    assert not events and not actor.calls


def test_failed_registry_fence_no_service_change():
    events = []
    actor = Actuator()
    with pytest.raises(RuntimeError, match="fence failed"):
        runtime.transition_component(
            actor, record=events.append, registry=RegistryFixture(actor, events, fail_begin=True),
            accept=lambda: None,
        )
    assert "stop" not in actor.calls


def test_failed_registry_rollback_not_reported_as_verified():
    events = []
    actor = Actuator(fail=True)
    with pytest.raises(runtime.ComponentTransitionBlocked, match="ROLLBACK_NOT_VERIFIED"):
        runtime.transition_component(
            actor, record=events.append,
            registry=RegistryFixture(actor, events, fail_rollback=True), accept=lambda: None,
        )
    assert "COMPONENT_ROLLBACK_VERIFIED" not in events


@pytest.mark.parametrize(("component", "unit"), [
    ("PRIVATE_RUNTIME", UNITS[0]),
    ("PRIVATE_RUNTIME", UNITS[1]),
    ("EXIT", "cripta-universal-exit-consumer.service"),
    ("ENTRY_OBSERVER", "cripta-universal-entry-observer.service"),
])
def test_sealed_binding_uses_fixed_launcher_and_explicit_import_path(component, unit):
    digest = "c" * 64
    root = f"/srv/cripta/components/dependencies/{digest}"
    raw = runtime.pinned_binding(component, unit, "b" * 40, dependency_digest=digest).decode()
    assert ".venv" not in raw
    assert f"{root}/usr/bin/python -B -S -P " in raw
    command = next(line for line in raw.splitlines() if line.startswith("ExecStart=/"))
    assert command.startswith("ExecStart=/usr/bin/env PYTHONPATH=")
    assert f"{root}/usr/lib/python3.12/site-packages " in command
    assert "LoadCredential" not in raw and "User=" not in raw
    if unit == UNITS[1]:
        assert command.endswith(" --sub-account=ta-" + "a" * 32)
    legacy = runtime.pinned_binding(component, unit, "b" * 40)
    assert legacy == runtime.pinned_binding(component, unit, "b" * 40, dependency_digest=None)
    assert b".venv/bin/python" in legacy


@pytest.mark.parametrize("invalid", ["../x", "a" * 63, "A" * 64, "a" * 64 + "\n"])
def test_sealed_binding_rejects_invalid_digest(invalid):
    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPENDENCY_DIGEST"):
        runtime.pinned_binding("PRIVATE_RUNTIME", UNITS[0], "b" * 40,
                               dependency_digest=invalid)


def test_sealed_binding_keeps_whole_unit_owner_boundary():
    with pytest.raises(runtime.ComponentTransitionBlocked, match="FULL_UNIT_BINDING_REQUIRED"):
        runtime.pinned_binding("MARKET_SOURCE", "cripta-native-public-trade-source.service",
                               "b" * 40, dependency_digest="c" * 64)


@pytest.fixture
def sealed_actor(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    unit = "cripta-universal-exit-consumer.service"
    proof = runtime.SealedDependencyProof(
        "c" * 64, runtime.dependency_bundle_root("c" * 64), Mock(), Mock(),
    )
    check_code = Mock()
    actor = runtime.SystemdComponentBindings(
        component="EXIT", units=(unit,), commit="b" * 40,
        previous={unit: b"old"}, previous_running={unit: True},
        preflight=lambda: {"neighbor": 17}, loaded_check=check_code,
        signed_check=lambda: None, neighbor_check=lambda _: None,
        sealed_dependency=proof,
    )
    state = {"Id": unit, "MainPID": "42", "NRestarts": "0",
             "ActiveState": "active", "SubState": "running"}
    monkeypatch.setattr(actor, "_verify_stop_scope", lambda: None)
    monkeypatch.setattr(actor, "_read", lambda _: b"old")
    monkeypatch.setattr(actor, "_state", lambda _: dict(state))
    monkeypatch.setattr(actor, "_ctl", lambda *a: pytest.fail("unexpected systemd mutation"))
    monkeypatch.setattr(actor, "prove_stopped", lambda: None)
    return actor, proof, check_code, state


def test_sealed_actuator_independently_verifies_candidate_loaded_pid(sealed_actor):
    actor, proof, code, state = sealed_actor
    unit = state["Id"]
    assert proof.root.as_posix().encode() in actor.bindings[0].candidate
    assert actor.before() == {"neighbor": 17}
    proof.verify_artifact.assert_called_once_with()
    proof.verify_process.assert_not_called()
    code.assert_called_once_with(unit, False)
    actor._loaded_check(unit, True)
    code.assert_called_with(unit, True)
    proof.verify_process.assert_called_once_with(42)


def test_sealed_actuator_rejects_process_drift(sealed_actor):
    actor, proof, _, state = sealed_actor
    proof.verify_process.side_effect = lambda _: state.update(MainPID="43")
    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPENDENCY_PROCESS_DRIFT"):
        actor._loaded_check(state["Id"], True)


@pytest.mark.parametrize("phase", ["before", "switch", "start"])
def test_sealed_actuator_checks_artifact_before_mutation(sealed_actor, phase):
    actor, proof, _, _ = sealed_actor
    proof.verify_artifact.side_effect = RuntimeError("fixture seal mismatch")
    with pytest.raises(RuntimeError, match="fixture seal mismatch"):
        if phase == "before":
            actor.before()
        elif phase == "switch":
            actor.switch(to_candidate=True)
        else:
            actor.start_owned(candidate=True)
    proof.verify_artifact.assert_called_once_with()


def test_sealed_actuator_proof_has_fixed_root_and_verifiers():
    with pytest.raises(runtime.ComponentTransitionBlocked, match="DEPENDENCY_PROOF"):
        runtime.SealedDependencyProof("c" * 64, Path("/tmp/foreign"),
                                      lambda: None, lambda _: None)

def _observer_recovery_prior_unit(baseline, digest):
    # Reuse the exact historical template and first-adoption transformation.
    import importlib
    from pathlib import Path

    first = importlib.import_module("component_release_observer_865")
    fixture = Path(__file__).parent / "fixtures/observer_legacy_unit_865.service"
    pinned = first.build_unit(fixture.read_bytes())
    pinned = runtime.full_unit_successor("ENTRY_OBSERVER", pinned, first.PAYLOAD, baseline)
    return runtime.observer_dependency_binding(pinned, baseline, digest)


def test_observer_recovery_successor_changes_source_and_policy_together():
    baseline, target, digest = "a"*40, "b"*40, "c"*64
    prior = _observer_recovery_prior_unit(baseline, digest)
    new = runtime.observer_recovery_successor_binding(prior, baseline, target, digest)
    assert baseline.encode() not in new
    assert new.count(digest.encode()) == prior.count(digest.encode()) == 2
    assert b"RestartPreventExitStatus=42 44\n" in new
    assert b"RestartSec=5\n" in new and b"StartLimitBurst=3\n" in new
    assert b".venv/bin/python" not in new
    assert new.replace(target.encode(), baseline.encode()).replace(
        b"RestartPreventExitStatus=42 44\n", b"RestartPreventExitStatus=42\n",
    ).replace(
        b"# window. Unknown 42 and known non-recoverable 44 are non-restartable.",
        b"# window. Terminal fail-closed exit 42 remains explicitly non-restartable.",
    ) == prior


@pytest.mark.parametrize("mutation", [
    lambda raw: raw.replace(b"RestartSec=5", b"RestartSec=0"),
    lambda raw: raw.replace(b"StartLimitBurst=3", b"StartLimitBurst=999"),
    lambda raw: raw.replace(b"RestartPreventExitStatus=42\n", b"RestartPreventExitStatus=42 44\n"),
    lambda raw: raw + b"RestartPreventExitStatus=0\n",
    lambda raw: raw.replace(b" -B -S -P ", b" -B "),
])
def test_observer_recovery_rejects_unreviewed_prior_policy(mutation):
    baseline, target, digest = "a"*40, "b"*40, "c"*64
    with pytest.raises(runtime.ComponentTransitionBlocked, match="OBSERVER_RECOVERY"):
        runtime.observer_recovery_successor_binding(
            mutation(_observer_recovery_prior_unit(baseline, digest)), baseline, target, digest,
        )

def test_observer_recovery_manager_requires_atomic_policy_readback():
    baseline, target, digest = "a"*40, "b"*40, "c"*64
    old = _observer_recovery_prior_unit(baseline, digest)
    new = runtime.observer_recovery_successor_binding(old, baseline, target, digest)
    fields = {
        "RestartPreventExitStatus": "42 44", "Restart": "on-failure",
        "RestartUSec": "5s", "StartLimitIntervalUSec": "5min", "StartLimitBurst": "3",
        "NeedDaemonReload": "no", "DropInPaths": "",
    }
    for line in new.decode().splitlines():
        if line.startswith("WorkingDirectory="):
            fields["WorkingDirectory"] = line.split("=", 1)[1]
        if line.startswith("ExecStart="):
            cmd = line.split("=", 1)[1]
            fields["ExecStart"] = (
                "{ path=" + cmd.split(" ", 1)[0] + " ; argv[]=" + cmd
                + " ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0"
                + " ; code=(null) ; status=0/0 }"
            )
    assert runtime.observer_recovery_manager_matches(fields, new)
    assert not runtime.observer_recovery_manager_matches(fields, old)
    for key, value in (
        ("RestartPreventExitStatus", "42"), ("Restart", "always"),
        ("StartLimitBurst", "999"), ("StartLimitIntervalUSec", "0"),
        ("NeedDaemonReload", "yes"), ("DropInPaths", "/unreviewed.conf"),
        ("RestartUSec", "0"), ("WorkingDirectory", "/wrong"),
    ):
        assert not runtime.observer_recovery_manager_matches({**fields, key: value}, new)


@pytest.mark.parametrize("recovered", [False, True])
def test_running_observer_sealed_successor_preserves_policy_and_dependency(monkeypatch, recovered):
    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    baseline, target, digest = "a" * 40, "b" * 40, "c" * 64
    old = _observer_recovery_prior_unit(baseline, digest)
    if recovered:
        old = runtime.observer_recovery_successor_binding(
            _observer_recovery_prior_unit("d" * 40, digest), "d" * 40, baseline, digest,
        )
    new = runtime.observer_sealed_successor_binding(old, baseline, target, digest)
    assert new == old.replace(baseline.encode(), target.encode())
    assert runtime.observer_sealed_successor_binding(new, target, baseline, digest) == old
    assert old.count(digest.encode()) == new.count(digest.encode()) == 2
    assert b".venv/bin/python" not in new
    calls = []
    args = dict(
        component="ENTRY_OBSERVER", commit=target, prior_commit=baseline,
        old=old, new=new, previous_running=True, dependency_digest=digest,
        preflight=lambda: {}, loaded_check=lambda *_: None, signed_check=None,
        neighbor_check=lambda _: None, scope_check=lambda: None,
        stopped_check=lambda: calls.append("stopped"),
        before_stop_check=lambda: calls.append("captured"),
        sealed_successor=True,
    )
    actor = runtime.FullUnitComponentBindings(**args)
    assert actor.bindings == (runtime.UnitBinding(runtime._FULL_UNIT_OWNERS["ENTRY_OBSERVER"],
                                                  old, new),)
    monkeypatch.setattr(actor, "_verify_stop_scope", lambda: None)
    monkeypatch.setattr(actor, "_ctl", lambda *_: calls.append("stop"))
    actor.stop_owned()
    assert calls == ["captured", "stop"]
    actor._state = lambda _: {"ActiveState": "inactive", "MainPID": "0"}
    actor.prove_stopped()
    assert calls[-1] == "stopped"
    for fault, reason in (
        ({"before_stop_check": None}, "SEALED_FULL_UNIT_PROOF_REQUIRED"),
        ({"stopped_check": None}, "SEALED_FULL_UNIT_PROOF_REQUIRED"),
        ({"previous_running": False}, "SEALED_FULL_UNIT_PROOF_REQUIRED"),
        ({"scope_check": None}, "SEALED_FULL_UNIT_PROOF_REQUIRED"),
        ({"signed_check": lambda: None}, "SEALED_FULL_UNIT_PROOF_REQUIRED"),
        ({"observer_recovery": True}, "SEALED_FULL_UNIT_PROOF_REQUIRED"),
        ({"new": new + b"Restart=no\n"}, "SEALED_FULL_UNIT_DELTA"),
    ):
        with pytest.raises(runtime.ComponentTransitionBlocked, match=reason):
            runtime.FullUnitComponentBindings(**{**args, **fault})


@pytest.mark.parametrize("mutation", [
    lambda raw: raw.replace(b"RestartSec=5", b"RestartSec=0"),
    lambda raw: raw.replace(b"RestartPreventExitStatus=42\n", b"RestartPreventExitStatus=0\n"),
    lambda raw: raw + b"RestartPreventExitStatus=42\n",
    lambda raw: raw.replace(b" -B -S -P ", b" -B "),
    lambda raw: raw + b"ExecStart=/bin/false\n",
])
def test_running_observer_successor_refuses_unreviewed_unit(mutation):
    baseline, target, digest = "a" * 40, "b" * 40, "c" * 64
    with pytest.raises(runtime.ComponentTransitionBlocked):
        runtime.observer_sealed_successor_binding(
            mutation(_observer_recovery_prior_unit(baseline, digest)), baseline, target, digest,
        )
