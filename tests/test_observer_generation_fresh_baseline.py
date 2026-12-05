"""Fresh generation evidence must preserve the old terminal lineage."""
from __future__ import annotations

import copy
import importlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
gap = importlib.import_module("observer_gap_acceptance_865")


def snapshots():
    rows = []
    for scope in sorted(gap.SCOPES):
        rows.append({
            "strategy_id": scope, "strategy_version": "v",
            "entry_plan_fingerprint": "entry", "exit_plan_fingerprint": "exit",
            "source_session_id": "old", "producer_release_commit": "producer",
            "consumer_release_commit": "candidate", "frame_number": 99,
            "frame_index": 0, "last_exec_id": "last",
            "bootstrap_publication_id": 1, "last_publication_id": 5,
            "causal_state_sha256": "hash",
            "checked_at": "2026-12-05T09:00:00+00:00",
        })
    old = {
        "source": ["old", "producer", "GAP"], "rows": rows,
        "owner_count": 0, "observer_locks": 0,
        "registrations": ["old", "candidate"], "bridge_rows": [{"bridge": 1}],
        "history": {"checkpoints": "other", "transitions": "other", "bridges": "same"},
        "financial": dict.fromkeys(gap.FINANCIAL, 0),
        "counts": dict.fromkeys(gap.COUNTS, 12),
    }
    current = copy.deepcopy(old)
    current.update(source=["new", "producer", "ACTIVE"], rows=[], transitions=[])
    current["prior"] = [
        {**row, "source_state": "GAP", "ended_at": "2026-12-05T09:01:00+00:00"}
        for row in rows
    ]
    current["history"]["checkpoints"] = "all-old"
    current["history"]["transitions"] = "all-old"
    return current, old


def verify(current, old):
    gap.validate_fresh_generation_baseline(
        current, old, session="new", previous_session="old",
        producer="producer", payload="candidate",
    )


class FreshBaselineTests(unittest.TestCase):
    def test_technical_baseline_does_not_require_flat_or_modify_financial_facts(self):
        current, old = snapshots()
        current["financial"]["arms"] = 1
        current["financial"]["queued"] = 2
        current["counts"][gap.COUNTS[0]] += 1
        before = copy.deepcopy((current, old))
        verify(current, old)
        self.assertEqual((current, old), before)
        # Legacy functional admission remains unchanged.
        with self.assertRaisesRegex(gap.GapEvidenceBlocked, "FINANCIAL_GATE_DRIFT"):
            gap.validate_baseline(current, session="new", producer="producer",
                                  previous_release="candidate")

    def test_checkpoint_identity_and_bridge_preservation(self):
        for change in ("cursor", "session", "bridge", "owner", "after_gap",
                       "registration", "current_rows", "old_state"):
            with self.subTest(change=change):
                current, old = snapshots()
                if change == "cursor":
                    current["prior"][0]["last_publication_id"] += 1
                elif change == "session":
                    current["prior"][0]["source_session_id"] = "foreign"
                elif change == "bridge":
                    current["bridge_rows"].append({"bridge": 2})
                elif change == "owner":
                    current["observer_locks"] = 1
                elif change == "after_gap":
                    current["prior"][0]["ended_at"] = "2026-12-05T08:59:00+00:00"
                elif change == "registration":
                    current["registrations"].append("foreign")
                elif change == "current_rows":
                    current["rows"] = [dict(current["prior"][0])]
                else:
                    old["source"][2] = "ACTIVE"
                with self.assertRaises(gap.GapEvidenceBlocked):
                    verify(current, old)
