"""Exact automatic restart and terminal epoch lineage evidence."""
from __future__ import annotations

import copy
import importlib
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
runtime = importlib.import_module("component_release_runtime")
gap = importlib.import_module("observer_gap_acceptance_865")
snapshots = importlib.import_module("test_observer_generation_fresh_baseline").snapshots

UNIT = "cripta-universal-entry-observer.service"
BOOT = "a" * 32
OLD = "b" * 32
NEW = "c" * 32


def restart_evidence():
    prior = {
        "identity": {"pid": 123, "start_ticks": 100, "commit": "candidate"},
        "restarts": 0, "boot_id": BOOT, "invocation_id": OLD, "started_us": 1000,
    }
    current = {
        "identity": {"pid": 456, "start_ticks": 200, "commit": "candidate"},
        "restarts": 1, "boot_id": BOOT, "invocation_id": NEW, "started_us": 4000,
    }
    common = {"_PID": "1", "UNIT": UNIT, "_BOOT_ID": BOOT}
    rows = [
        {**common, "INVOCATION_ID": OLD,
         "MESSAGE_ID": "98e322203f7a4ed290d09fe03c09fe15",
         "EXIT_CODE": "exited", "EXIT_STATUS": "43",
         "__REALTIME_TIMESTAMP": "20000", "__MONOTONIC_TIMESTAMP": "2000"},
        {**common, "INVOCATION_ID": OLD,
         "MESSAGE_ID": "5eb03494b6584870a536b337290809b3", "N_RESTARTS": "1",
         "__REALTIME_TIMESTAMP": "30000", "__MONOTONIC_TIMESTAMP": "3000"},
        {**common, "INVOCATION_ID": NEW,
         "MESSAGE_ID": "39f53479d3a045ac8e11786248231fbf",
         "__REALTIME_TIMESTAMP": "40001", "__MONOTONIC_TIMESTAMP": "4001"},
    ]
    return prior, current, rows


def verify_restart(prior, current, rows):
    return runtime.prove_automatic_restart(
        unit=UNIT, prior=prior, current=current, observed_us=10000,
        records=rows, allowed_exit=43,
    )


def add_rows(snapshot, session, fence, checked, publication):
    for prior in snapshot["prior"]:
        row = {k: prior[k] for k in (
            "strategy_id", "strategy_version", "entry_plan_fingerprint",
            "exit_plan_fingerprint",
        )}
        row.update(
            source_session_id=session, producer_release_commit="producer",
            consumer_release_commit="candidate", bootstrap_publication_id=publication-1,
            last_publication_id=publication, bootstrap_source_at=fence,
            checked_at=checked, frame_number=publication, frame_index=0,
            last_exec_id="new", causal_state_sha256="hash",
        )
        snapshot["rows"].append(row)
        snapshot["transitions"].append({
            "strategy_id": prior["strategy_id"],
            "strategy_version": prior["strategy_version"],
            "previous_source_session_id": prior["source_session_id"],
            "source_session_id": session, "previous_consumer_release": "candidate",
            "consumer_release_commit": "candidate",
            "previous_frame_number": prior["frame_number"],
            "previous_frame_index": prior["frame_index"],
            "previous_last_exec_id": prior["last_exec_id"],
            "previous_bootstrap_publication_id": prior["bootstrap_publication_id"],
            "previous_last_publication_id": prior["last_publication_id"],
            "previous_causal_state_sha256": prior["causal_state_sha256"],
            "bootstrap_publication_id": publication-1, "bootstrap_source_at": fence,
            "recorded_at": fence, "transition_kind": "NO_ORDER_FRESH_EPOCH_AFTER_GAP",
        })


def epoch_evidence():
    initial, _ = snapshots()
    previous = copy.deepcopy(initial)
    add_rows(previous, "new", "2026-12-05T10:05:00+00:00",
             "2026-12-05T10:06:00+00:00", 10)
    previous.update(owner_count=1, observer_locks=1)
    old = {
        "source": ["new", "producer", "GAP"],
        "ended_at": "2026-12-05T10:07:00+00:00",
        "history": copy.deepcopy(initial["history"]),
        "rows": copy.deepcopy(previous["rows"]),
        "transitions": copy.deepcopy(previous["transitions"]),
    }
    current = copy.deepcopy(initial)
    current.update(
        source=["next", "producer", "ACTIVE"], owner_count=1, observer_locks=1,
        recovery=old, rows=[], transitions=[],
        prior=[{**row, "source_state": "GAP", "ended_at": old["ended_at"]}
               for row in old["rows"]],
    )
    current["history"]["checkpoints"] = "includes-terminal"
    current["history"]["transitions"] = "includes-terminal"
    add_rows(current, "next", "2026-12-05T10:10:00+00:00",
             "2026-12-05T10:11:00+00:00", 20)
    return initial, previous, current


def verify_epoch(initial, previous, current):
    return gap.validate_epoch_recovery(
        current, initial, previous, producer="producer", payload="candidate",
        cutover=datetime.fromisoformat("2026-12-05T10:00:00+00:00"),
        restarted_at=datetime.fromisoformat("2026-12-05T10:07:05+00:00"),
    )


class RecoveryEvidenceTests(unittest.TestCase):
    def test_exact_restart_chain_and_legacy_pid(self):
        prior, current, rows = restart_evidence()
        self.assertEqual(verify_restart(prior, current, list(reversed(rows)))["restarts"], 1)
        for key in ("invocation_id", "boot_id", "started_us"):
            prior.pop(key)
        with self.assertRaisesRegex(runtime.ComponentTransitionBlocked, "LEGACY_PID_UNVERIFIED"):
            verify_restart(prior, current, rows)
        rows.append({"_PID": "123", "_SYSTEMD_INVOCATION_ID": OLD, "_BOOT_ID": BOOT,
                     "__REALTIME_TIMESTAMP": "19000", "__MONOTONIC_TIMESTAMP": "1900"})
        self.assertEqual(verify_restart(prior, current, rows)["prior_invocation_id"], OLD)

    def test_restart_rejects_unknown_or_foreign_outcome(self):
        for fault in ("exit42", "manual", "counter", "boot", "wrong_pid", "wrong_commit",
                      "invocation", "clock", "missing"):
            with self.subTest(fault=fault):
                prior, current, rows = restart_evidence()
                if fault == "exit42":
                    rows[0]["EXIT_STATUS"] = "42"
                elif fault == "manual":
                    rows.append({**rows[0], "MESSAGE_ID": "manual-stop"})
                elif fault == "counter":
                    current["restarts"] = 2
                elif fault == "boot":
                    current["boot_id"] = "d" * 32
                elif fault == "wrong_pid":
                    current["identity"]["pid"] = prior["identity"]["pid"]
                elif fault == "wrong_commit":
                    current["identity"]["commit"] = "foreign"
                elif fault == "invocation":
                    rows[1]["INVOCATION_ID"] = "d" * 32
                elif fault == "clock":
                    rows[2]["__MONOTONIC_TIMESTAMP"] = "1"
                else:
                    rows.pop(1)
                with self.assertRaises(runtime.ComponentTransitionBlocked):
                    verify_restart(prior, current, rows)

    def test_epoch_recovery_preserves_both_scopes(self):
        initial, previous, current = epoch_evidence()
        before = copy.deepcopy((initial, previous, current))
        self.assertEqual(verify_epoch(initial, previous, current).isoformat(),
                         "2026-12-05T10:07:05+00:00")
        self.assertEqual((initial, previous, current), before)

    def test_epoch_recovery_rejects_lineage_drift(self):
        for fault in ("history", "not_gap", "late_checkpoint", "prior", "owner",
                      "transition", "fence", "no_progress", "old_regression", "bridge"):
            with self.subTest(fault=fault):
                initial, previous, current = epoch_evidence()
                if fault == "history":
                    current["recovery"]["history"]["checkpoints"] = "foreign"
                elif fault == "not_gap":
                    current["recovery"]["source"][2] = "ACTIVE"
                elif fault == "late_checkpoint":
                    current["recovery"]["rows"][0]["checked_at"] = "2026-12-05T10:08:00+00:00"
                elif fault == "prior":
                    current["prior"][0]["last_publication_id"] += 1
                elif fault == "owner":
                    current["owner_count"] = 0
                elif fault == "transition":
                    current["transitions"][0]["previous_source_session_id"] = "foreign"
                elif fault == "fence":
                    current["rows"][0]["bootstrap_source_at"] = "2026-12-05T10:07:00+00:00"
                elif fault == "no_progress":
                    current["rows"][0]["last_publication_id"] = current["rows"][0][
                        "bootstrap_publication_id"
                    ]
                elif fault == "old_regression":
                    current["recovery"]["rows"][0]["last_publication_id"] = 8
                else:
                    current["bridge_rows"].append({"foreign": True})
                with self.assertRaises(gap.GapEvidenceBlocked):
                    verify_epoch(initial, previous, current)

class MultiRestartEvidenceTests(unittest.TestCase):
    @staticmethod
    def chain(count=3):
        prior, current, rows = restart_evidence()
        previous = NEW
        for hop in range(2, count + 1):
            next_id = f"{hop+12:032x}"
            extra = copy.deepcopy(rows[:3])
            extra[0]["INVOCATION_ID"] = extra[1]["INVOCATION_ID"] = previous
            extra[1]["N_RESTARTS"] = str(hop)
            extra[2]["INVOCATION_ID"] = next_id
            for row in extra:
                row["__MONOTONIC_TIMESTAMP"] = str(
                    int(row["__MONOTONIC_TIMESTAMP"]) + (hop-1)*3000
                )
                row["__REALTIME_TIMESTAMP"] = str(
                    int(row["__REALTIME_TIMESTAMP"]) + (hop-1)*30000
                )
            rows.extend(extra)
            previous = next_id
        current.update(restarts=count, invocation_id=previous,
                       started_us=4000+(count-1)*3000)
        return prior, current, rows

    def test_complete_chain_from_exact_and_legacy_anchor(self):
        for count in (1, 2, 3, 42):
            with self.subTest(count=count):
                prior, current, rows = self.chain(count)
                proof = verify_restart(prior, current, list(reversed(rows)))
                self.assertEqual(len(proof["chain"]), count)
                self.assertEqual(proof["chain"][-1]["current_invocation_id"],
                                 current["invocation_id"])
                self.assertEqual(proof["restarts"], count)
                for key in ("invocation_id", "boot_id", "started_us"):
                    prior.pop(key)
                rows.append({"_PID": "123", "_SYSTEMD_INVOCATION_ID": OLD,
                             "_BOOT_ID": BOOT, "__REALTIME_TIMESTAMP": "19000",
                             "__MONOTONIC_TIMESTAMP": "1900"})
                self.assertEqual(verify_restart(prior, current, rows), proof)

    def test_chain_from_nonzero_durable_counter(self):
        prior, current, rows = self.chain()
        prior.update(restarts=4)
        current.update(restarts=7)
        for hop in range(3):
            rows[3*hop+1]["N_RESTARTS"] = str(hop+5)
        proof = verify_restart(prior, current, rows)
        self.assertEqual([row["restarts"] for row in proof["chain"]], [5, 6, 7])

    def test_incomplete_or_foreign_chain_is_never_accepted(self):
        for fault in ("missing", "counter_gap", "manual", "exit42", "reuse",
                      "wrong_link", "boot", "clock", "final", "overflow"):
            with self.subTest(fault=fault):
                prior, current, rows = self.chain()
                if fault == "missing":
                    rows.pop(4)
                elif fault == "counter_gap":
                    rows[4]["N_RESTARTS"] = "3"
                elif fault == "manual":
                    rows[4]["MESSAGE_ID"] = "manual-stop"
                elif fault == "exit42":
                    rows[3]["EXIT_STATUS"] = "42"
                elif fault == "reuse":
                    rows[5]["INVOCATION_ID"] = OLD
                    rows[6]["INVOCATION_ID"] = rows[7]["INVOCATION_ID"] = OLD
                elif fault == "wrong_link":
                    rows[3]["INVOCATION_ID"] = "f"*32
                elif fault == "boot":
                    rows[4]["_BOOT_ID"] = "f"*32
                elif fault == "clock":
                    rows[3]["__REALTIME_TIMESTAMP"] = "35000"
                elif fault == "final":
                    current["invocation_id"] = "f"*32
                else:
                    prior, current, rows = self.chain(43)
                with self.assertRaises(runtime.ComponentTransitionBlocked):
                    verify_restart(prior, current, rows)

