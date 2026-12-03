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
    actor.start_owned(candidate=True)
    assert calls == [("start", unit)]
