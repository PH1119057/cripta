from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "operations" / "infrastructure"))

import component_contract_endpoint_rehearsal_865 as rehearsal  # noqa: E402


def _subject():
    contracts = []
    lanes = (
        ("r06-checkpoint", "p90.r06.checkpoint-observation", "ENTRY_OBSERVER"),
        ("entry-main-baseline", "p90.entry.disarmed-baseline", "ENTRY_MAIN"),
        ("entry-sub-baseline", "p90.entry.disarmed-baseline", "ENTRY_SUB"),
        ("private-proof", "p90.private.signed-proof", "PRIVATE_RUNTIME"),
        ("private-account", "p90.private.account-generation", "PRIVATE_RUNTIME"),
        ("exit-status", "p90.exit.owner-status", "EXIT"),
        ("entry-main-health", "p90.entry.account-health", "ENTRY_MAIN"),
        ("entry-sub-health", "p90.entry.account-health", "ENTRY_SUB"),
    )
    for lane, contract, provider in lanes:
        contracts.append([
            "GATEWAY", "gateway-release", lane, "REQUIRES", contract, None,
            "1.0.0", "1.1.0", provider, "a" * 64, False,
        ])
    resolutions = [
        ["GATEWAY", "gateway-release", lane, provider, provider.lower() + "-release",
         "provide:" + "b" * 64, "COMPATIBLE", "CONTRACT_MATCH"]
        for lane, _contract, provider in lanes
    ]
    return {
        "schema": 1, "request_sha256": "c" * 64,
        "prior_index_sha256": "d" * 64,
        "prepared_receipt_sha256": "e" * 64,
        "candidate_release": {
            "component_id": "GATEWAY", "release_id": "gateway-release",
            "source_commit": "f" * 40, "artifact_digest": "1" * 64,
            "dependency_closure_digest": "2" * 64,
        },
        "contracts": contracts, "affected_resolutions": resolutions,
    }


@unittest.skipUnless(hasattr(os, "geteuid"), "Linux candidate runner only")
class CandidateEndpointRehearsalTests(unittest.TestCase):
    def test_runs_every_contract_and_resolution_against_candidate_sources(self):
        subject = _subject()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "subject.json"
            path.write_bytes(json.dumps(
                subject, sort_keys=True, separators=(",", ":"),
            ).encode("ascii"))
            path.chmod(0o600)
            with patch.object(rehearsal.os, "geteuid", lambda: path.stat().st_uid,
                              create=True):
                proof = rehearsal.run(path, candidate_root=ROOT.resolve())
        self.assertEqual(len(proof["cases"]), 16)
        self.assertEqual({case["result"] for case in proof["cases"]}, {"PASS"})
        self.assertTrue(all(case["evidence"]["endpoint"]["source_sha256"]
                            for case in proof["cases"]))

    def test_subject_is_canonical_and_private(self):
        subject = _subject()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "subject.json"
            path.write_bytes(json.dumps(subject).encode("ascii"))
            path.chmod(0o600)
            with (patch.object(rehearsal.os, "geteuid", lambda: path.stat().st_uid,
                               create=True),
                  self.assertRaises(rehearsal.EndpointRehearsalBlocked)):
                rehearsal.run(path, candidate_root=ROOT.resolve())


if __name__ == "__main__":
    unittest.main()
