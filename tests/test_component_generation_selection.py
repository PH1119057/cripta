"""Independent installed/loaded generation mechanics; no live service calls."""
from __future__ import annotations

import importlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
runtime = importlib.import_module("component_release_runtime")


class FakeGeneration:
    def __init__(self):
        self.io = object.__new__(runtime.FullUnitComponentBindings)
        self.unit = "cripta-universal-entry-observer.service"
        self.path = Path("/etc/systemd/system") / self.unit
        self.old = self.unit_bytes("a")
        self.new = self.unit_bytes("b")
        self.disk = self.manager = self.old
        self.running = False
        self.failed = False
        self.reload_required = False
        self.boot_state = "enabled"
        self.job = ""
        self.pid = "123"
        self.restarts = "0"
        self.calls = []
        self.events = []
        self.io.bindings = (runtime.UnitBinding(self.unit, self.old, self.new),)
        self.io._previous_running = {self.unit: False}
        self.io.restart_dependents = ()
        self.io._preflight = lambda: "neighbors"
        self.io._verify_stop_scope = lambda: None
        self.io._path = lambda unit: self.path
        self.io._read = lambda path: self.disk
        self.io._ctl = self.ctl
        self.io._state = lambda unit: {"MainPID": self.pid if self.running else "0"}
        self.io._loaded_check = self.loaded
        self.io.verify_neighbors = self.neighbors
        self.io.switch = self.switch
        self.io.reload = self.reload
        self.io.start_owned = self.start
        self.io.verify = self.verify

    @staticmethod
    def unit_bytes(name):
        root = "/srv/component/" + name
        return (f"[Service]\nWorkingDirectory={root}\n"
                f"ExecStart={root}/python -B {root}/worker.py\n").encode()

    def ctl(self, *args):
        if args == ("reset-failed", self.unit):
            assert not self.running and self.failed
            self.calls.append("reset-failed")
            self.failed = False
            return ""
        assert args[:2] == ("show", self.unit)
        root = self.manager.decode().split("WorkingDirectory=")[1].splitlines()[0]
        cmd = self.manager.decode().split("ExecStart=")[1].strip()
        state = {
            "Id": self.unit, "LoadState": "loaded",
            "ActiveState": "active" if self.running else "failed" if self.failed else "inactive",
            "SubState": "running" if self.running else "failed" if self.failed else "dead",
            "MainPID": self.pid if self.running else "0", "NRestarts": self.restarts,
            "WorkingDirectory": root,
            "ExecStart": "{ path=" + cmd.split()[0] + " ; argv[]=" + cmd
                         + " ; ignore_errors=no ; start_time=[n/a] }",
            "FragmentPath": str(self.path), "DropInPaths": "",
            "NeedDaemonReload": "yes" if self.reload_required else "no",
            "UnitFileState": self.boot_state, "Job": self.job,
        }
        return "\n".join(f"{k}={v}" for k, v in state.items())

    def loaded(self, unit, candidate):
        assert unit == self.unit and candidate and self.running and self.manager == self.new

    @staticmethod
    def neighbors(prior):
        assert prior == "neighbors"

    def switch(self, *, to_candidate):
        assert to_candidate and not self.running
        self.calls.append("switch")
        self.disk = self.new
        self.reload_required = True

    def reload(self):
        assert not self.running
        self.calls.append("reload")
        self.manager = self.disk
        self.reload_required = False

    def start(self, *, candidate):
        assert candidate and not self.running and self.disk == self.manager == self.new
        self.calls.append("start")
        self.running = True

    def verify(self, *, candidate):
        self.loaded(self.unit, candidate)

    def select(self, *, intent=False, committed=False, record=None):
        return runtime.select_component_generation(
            self.io, boot_state="enabled", record=record or self.events.append,
            intent_exists=intent, selected_committed=committed,
        )

    def activate(self, admit=lambda: None, *, started=False):
        return runtime.activate_component_generation(
            self.io, boot_state="enabled", record=self.events.append,
            admit=admit, start_intent_exists=started,
        )


class GenerationTests(unittest.TestCase):
    def test_selection_is_not_activation_or_readiness(self):
        f = FakeGeneration()
        state = f.select()
        self.assertEqual(state, runtime.GenerationReadback("CANDIDATE", "CANDIDATE", False, False))
        self.assertEqual(f.calls, ["switch", "reload"])
        self.assertEqual(f.events, ["GENERATION_SELECTION_INTENT", "GENERATION_BINDING_INTENT",
                                    "GENERATION_RELOAD_INTENT", "GENERATION_SELECTED"])
        self.assertEqual(f.activate(lambda: "UPSTREAM_NOT_READY"),
                         "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED")
        self.assertEqual(f.calls, ["switch", "reload"])
        self.assertTrue(f.disk == f.new and not f.running)
        self.assertEqual(f.select(intent=True, committed=True), state)
        self.assertEqual(f.activate(), "COMPONENT_GENERATION_LOADED")
        self.assertEqual(f.calls, ["switch", "reload", "start"])

    def test_reconcile_candidate_disk_before_reload_without_repeat_switch(self):
        f = FakeGeneration()
        f.disk = f.new
        f.reload_required = True
        state = f.select(intent=True)
        self.assertFalse(state.running)
        self.assertEqual(f.calls, ["reload"])
        self.assertEqual(f.events, ["GENERATION_RELOAD_INTENT", "GENERATION_SELECTED"])

    def test_resume_already_loaded_does_not_repeat_start_or_readiness(self):
        f = FakeGeneration()
        f.disk = f.manager = f.new
        f.running = True
        self.assertTrue(f.select(intent=True, committed=True).running)

        def reject():
            raise AssertionError("readiness must not be used to invent loaded identity")

        self.assertEqual(f.activate(reject, started=True), "COMPONENT_GENERATION_LOADED")
        self.assertEqual(f.calls, [])

    def test_unknown_previous_start_cannot_be_repeated(self):
        f = FakeGeneration()
        f.disk = f.manager = f.new
        with self.assertRaisesRegex(runtime.ComponentTransitionBlocked, "START_OUTCOME_UNKNOWN"):
            f.activate(started=True)
        self.assertEqual(f.calls, [])

    def test_ambiguous_or_changed_selection_never_mutates(self):
        for condition in ("no_intent", "wrong_boot", "wrong_manager", "active_prior",
                          "receipt_drift"):
            with self.subTest(condition=condition):
                f = FakeGeneration()
                intent = committed = False
                if condition == "no_intent":
                    f.disk = f.manager = f.new
                elif condition == "wrong_boot":
                    f.boot_state = "disabled"
                elif condition == "wrong_manager":
                    f.disk = f.new
                    intent = True
                elif condition == "active_prior":
                    f.running = True
                else:
                    intent = committed = True
                with self.assertRaises(runtime.ComponentTransitionBlocked):
                    f.select(intent=intent, committed=committed)
                self.assertEqual(f.calls, [])

    def test_durable_intent_before_any_side_effect(self):
        f = FakeGeneration()

        def deny(phase):
            raise OSError("journal unavailable")

        with self.assertRaisesRegex(runtime.ComponentTransitionBlocked, "JOURNAL_UNVERIFIED"):
            f.select(record=deny)
        self.assertEqual(f.calls, [])

    def test_failed_boot_cannot_be_repeated_as_an_unattempted_start(self):
        f = FakeGeneration()
        f.disk = f.manager = f.new
        f.failed = True
        with self.assertRaisesRegex(runtime.ComponentTransitionBlocked, "START_OUTCOME_UNKNOWN"):
            f.activate()
        self.assertEqual(f.calls, [])

    def test_boot_during_deferral_is_observed_not_reported_stopped(self):
        f = FakeGeneration()
        f.disk = f.manager = f.new

        def admit():
            f.running = True
            return "UPSTREAM_NOT_READY"

        self.assertEqual(f.activate(admit), "COMPONENT_GENERATION_LOADED")
        self.assertEqual(f.calls, [])

    def test_journal_phases_are_not_interchangeable(self):
        prefix = ["GENERATION_SELECTION_INTENT", "GENERATION_BINDING_INTENT"]
        selected = prefix + ["GENERATION_RELOAD_INTENT", "GENERATION_SELECTED"]
        self.assertEqual(runtime.generation_progress([]), runtime.GenerationProgress())
        self.assertFalse(runtime.generation_progress(prefix).selected_committed)
        self.assertEqual(runtime.generation_progress(selected),
                         runtime.GenerationProgress(True, True, False, False, False))
        running = selected + ["GENERATION_START_INTENT", "GENERATION_LOADED"]
        self.assertEqual(runtime.generation_progress(running + ["GENERATION_RUNTIME_ACCEPTED"]),
                         runtime.GenerationProgress(True, True, True, True, True))
        self.assertTrue(
            runtime.generation_progress(selected + ["GENERATION_LOADED"]).loaded_observed,
        )
        for phases in (
            ["GENERATION_SELECTED"],
            ["GENERATION_SELECTION_INTENT", "GENERATION_SELECTED"],
            prefix + ["GENERATION_START_INTENT"],
            selected + ["GENERATION_START_INTENT", "GENERATION_START_INTENT"],
            selected + ["GENERATION_START_INTENT",
                        "GENERATION_ACTIVATION_DEFERRED:UPSTREAM_NOT_READY"],
            selected + ["GENERATION_RUNTIME_ACCEPTED"],
            running + ["GENERATION_RUNTIME_ACCEPTED", "GENERATION_LOADED"],
        ):
            with self.subTest(phases=phases), self.assertRaises(runtime.ComponentTransitionBlocked):
                runtime.generation_progress(phases)


class FailedPriorSelectionTests(unittest.TestCase):
    def test_failed_prior_needs_exact_proof_and_durable_stop_intent(self):
        f = FakeGeneration()
        f.failed = True
        with self.assertRaisesRegex(runtime.ComponentTransitionBlocked, "INTENT_REQUIRED"):
            f.select()
        self.assertEqual(f.calls, [])
        self.assertEqual(f.events, [])

        def stop():
            self.assertEqual(f.events[-1], "GENERATION_FAILED_PRIOR_STOP_INTENT")
            f.calls.append("stop")
            f.failed = False

        f.io.stop_owned = stop
        f.io.prove_stopped = lambda: self.assertFalse(f.failed)
        state = runtime.select_component_generation(
            f.io, boot_state="enabled", record=f.events.append,
            intent_exists=False, selected_committed=False,
            verify_failed_prior=lambda: self.assertTrue(f.failed),
        )
        self.assertFalse(state.running)
        self.assertEqual(f.calls, ["stop", "switch", "reload"])
        self.assertTrue(runtime.generation_progress(f.events).selected_committed)

    def test_failed_prior_denied_proof_prevents_all_physical_calls(self):
        f = FakeGeneration()
        f.failed = True

        def refuse():
            raise RuntimeError("FAILED_PRIOR_IDENTITY_DRIFT")

        with self.assertRaisesRegex(RuntimeError, "FAILED_PRIOR_IDENTITY_DRIFT"):
            runtime.select_component_generation(
                f.io, boot_state="enabled", record=f.events.append,
                intent_exists=False, selected_committed=False, verify_failed_prior=refuse,
            )
        self.assertEqual(f.calls, [])
        self.assertEqual(f.events, ["GENERATION_SELECTION_INTENT"])


    def test_resume_failed_prior_stop_that_did_not_clear_systemd_failure(self):
        f = FakeGeneration()
        f.failed = True
        f.events = ["GENERATION_SELECTION_INTENT", "GENERATION_FAILED_PRIOR_STOP_INTENT"]

        def forbidden():
            self.fail("recorded stop must not be replayed")

        f.io.stop_owned = forbidden
        f.io.prove_stopped = lambda: self.assertFalse(f.running)
        state = runtime.select_component_generation(
            f.io, boot_state="enabled", record=f.events.append,
            intent_exists=True, selected_committed=False, prior_stop_intent_exists=True,
            verify_failed_prior=lambda: self.assertTrue(f.failed),
        )
        self.assertEqual(state, runtime.GenerationReadback("CANDIDATE", "CANDIDATE", False, False))
        self.assertEqual(f.calls, ["reset-failed", "switch", "reload"])
        progress = runtime.generation_progress(f.events)
        self.assertTrue(progress.prior_stop_intent_exists and progress.prior_reset_intent_exists)

    def test_unknown_reset_is_not_repeated(self):
        f = FakeGeneration()
        f.failed = True
        f.events = ["GENERATION_SELECTION_INTENT", "GENERATION_FAILED_PRIOR_STOP_INTENT",
                    "GENERATION_FAILED_PRIOR_RESET_INTENT"]
        f.io.prove_stopped = lambda: self.assertFalse(f.running)
        with self.assertRaisesRegex(
            runtime.ComponentTransitionBlocked, "PRIOR_RESET_OUTCOME_UNKNOWN",
        ):
            runtime.select_component_generation(
                f.io, boot_state="enabled", record=f.events.append,
                intent_exists=True, selected_committed=False,
                prior_stop_intent_exists=True, prior_reset_intent_exists=True,
                verify_failed_prior=lambda: self.assertTrue(f.failed),
            )
        self.assertEqual(f.calls, [])
        # Successful reset before lost acknowledgement is independently
        # proved by inactive/dead and unchanged prior disk/manager binding.
        f.failed = False
        runtime.select_component_generation(
            f.io, boot_state="enabled", record=f.events.append,
            intent_exists=True, selected_committed=False,
            prior_stop_intent_exists=True, prior_reset_intent_exists=True,
            verify_failed_prior=lambda: self.fail("no failed process"),
        )
        self.assertEqual(f.calls, ["switch", "reload"])

    def test_reset_journal_must_be_unique_and_follow_stop(self):
        start = ["GENERATION_SELECTION_INTENT"]
        stop = "GENERATION_FAILED_PRIOR_STOP_INTENT"
        reset = "GENERATION_FAILED_PRIOR_RESET_INTENT"
        for phases in ([reset], [stop, stop], [stop, reset, reset],
                       ["GENERATION_BINDING_INTENT", stop]):
            with self.subTest(phases=phases), self.assertRaises(runtime.ComponentTransitionBlocked):
                runtime.generation_progress(start + phases)


    def test_successful_stop_leaves_failed_state_then_exact_reset(self):
        f = FakeGeneration()
        f.failed = True
        proofs = []

        def stop():
            self.assertEqual(f.events[-1], "GENERATION_FAILED_PRIOR_STOP_INTENT")
            f.calls.append("stop")
            # Real systemd semantics: success does not clear the failed state.

        def prove():
            self.assertFalse(f.running)
            self.assertTrue(f.failed)
            proofs.append(tuple(f.calls))

        f.io.stop_owned = stop
        f.io.prove_stopped = lambda: self.assertFalse(f.running)
        state = runtime.select_component_generation(
            f.io, boot_state="enabled", record=f.events.append,
            intent_exists=False, selected_committed=False, verify_failed_prior=prove,
        )
        self.assertEqual(proofs, [(), ("stop",)])
        self.assertEqual(f.calls, ["stop", "reset-failed", "switch", "reload"])
        self.assertEqual(state, runtime.GenerationReadback("CANDIDATE", "CANDIDATE", False, False))
        self.assertEqual(f.events, [
            "GENERATION_SELECTION_INTENT", "GENERATION_FAILED_PRIOR_STOP_INTENT",
            "GENERATION_FAILED_PRIOR_RESET_INTENT", "GENERATION_BINDING_INTENT",
            "GENERATION_RELOAD_INTENT", "GENERATION_SELECTED",
        ])

    def test_failed_identity_changed_after_stop_blocks_reset(self):
        f = FakeGeneration()
        f.failed = True

        def stop():
            f.calls.append("stop")

        def prove():
            if f.calls:
                raise RuntimeError("FAILED_PRIOR_IDENTITY_DRIFT")

        f.io.stop_owned = stop
        f.io.prove_stopped = lambda: self.assertFalse(f.running)
        with self.assertRaisesRegex(RuntimeError, "FAILED_PRIOR_IDENTITY_DRIFT"):
            runtime.select_component_generation(
                f.io, boot_state="enabled", record=f.events.append,
                intent_exists=False, selected_committed=False, verify_failed_prior=prove,
            )
        self.assertEqual(f.calls, ["stop"])
        self.assertEqual(f.disk, f.old)
        self.assertEqual(f.events, [
            "GENERATION_SELECTION_INTENT", "GENERATION_FAILED_PRIOR_STOP_INTENT",
        ])

    def test_reset_success_without_state_transition_blocks_binding(self):
        f = FakeGeneration()
        f.failed = True
        f.events = ["GENERATION_SELECTION_INTENT", "GENERATION_FAILED_PRIOR_STOP_INTENT"]
        ctl = f.io._ctl

        def unchanged(*args):
            if args == ("reset-failed", f.unit):
                f.calls.append("reset-failed")
                return ""
            return ctl(*args)

        f.io._ctl = unchanged
        f.io.prove_stopped = lambda: self.assertFalse(f.running)
        with self.assertRaisesRegex(
            runtime.ComponentTransitionBlocked, "PRIOR_RESET_OUTCOME_UNKNOWN",
        ):
            runtime.select_component_generation(
                f.io, boot_state="enabled", record=f.events.append,
                intent_exists=True, selected_committed=False, prior_stop_intent_exists=True,
                verify_failed_prior=lambda: self.assertTrue(f.failed),
            )
        self.assertEqual(f.calls, ["reset-failed"])
        self.assertEqual(f.disk, f.old)
        self.assertEqual(f.events[-1], "GENERATION_FAILED_PRIOR_RESET_INTENT")
