from __future__ import annotations

import ast
import importlib
import inspect
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "operations" / "infrastructure"))

import component_contract_endpoint_rehearsal_865 as rehearsal  # noqa: E402
from component_registry_writer import build_plan  # noqa: E402

from bybit_workbench import p90_component_contracts as catalogue  # noqa: E402
from bybit_workbench.component_compatibility_registry import (  # noqa: E402
    ActiveSelection,
    ComponentRelease,
)

if hasattr(os, "geteuid"):
    import component_registry_backfill as backfill  # noqa: E402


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


def _member(component: str, pid: int) -> backfill.PhysicalMember:
    return backfill.PhysicalMember(
        component=component, source_commit="b" * 40,
        artifact_digest=(hex(pid)[2:] * 64)[:64], dependency_digest="c" * 64,
        accepted_at=datetime(2026, 12, 11, tzinfo=UTC), request_digest="d" * 64,
        processes=(backfill.ProcessIdentity(f"fixture-{component}.service", pid, "1000"),),
    )


def _protected_inputs():
    components = {component for component, _ in catalogue.declared_lane_scope()} | {
        "MARKET_SOURCE",
    }
    releases = tuple(_member(component, i + 100).release()
                     for i, component in enumerate(sorted(components)))
    generation = "prior"
    selected = build_plan(
        generation_id=generation, previous_generation=None,
        selected=tuple(ActiveSelection(generation, release, generation, release)
                       for release in releases),
        provided=tuple(contract for release in releases
                       for contract in catalogue.declared_provisions(release)),
        required=tuple(contract for release in releases
                       for contract in catalogue.declared_requirements(release)),
        installed_at={release.component_id: datetime(2026, 12, 11, tzinfo=UTC)
                      for release in releases},
    )
    # Preserve the immutable historical candidate identity under review.
    candidate = backfill.PreparedRegistryArtifact(
        ComponentRelease(
            "GATEWAY", "gateway-historical-9a4ab718",
            "9a4ab718ef4e94ca3df5cb3554744085d88c2122", "1" * 64, "2" * 64,
        ), "a" * 64, (999,), "e" * 64,
    )
    subject, _provided, _required = backfill.candidate_contract_subject(
        selected, candidate, catalogue, "f" * 64,
    )
    return selected, candidate, subject


def _protected_subject() -> dict:
    return _protected_inputs()[2]


class CandidateEndpointRehearsalTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "geteuid"), "Linux candidate runner only")
    def test_all_endpoint_bindings_resolve_to_reviewed_source(self):
        for contract_id, (module_name, dotted) in rehearsal._ENDPOINTS.items():
            target = importlib.import_module(module_name)
            for part in dotted.split("."):
                target = getattr(target, part)
            source = inspect.getsourcefile(target)
            self.assertIsNotNone(source, contract_id)
            self.assertTrue(Path(source).resolve().is_relative_to(ROOT.resolve()), contract_id)

    @unittest.skipUnless(hasattr(os, "geteuid"), "Linux candidate runner only")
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

    @unittest.skipUnless(hasattr(os, "geteuid"), "Linux candidate runner only")
    def test_full_chain_uses_protected_subject_actual_runner_and_production_verifier(self):
        selected, artifact, subject = _protected_inputs()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "subject.json"
            path.write_bytes(json.dumps(subject, sort_keys=True, separators=(",", ":"))
                            .encode("ascii"))
            path.chmod(0o600)
            proof = rehearsal.run(path, candidate_root=ROOT.resolve())
            run_id = "20261217T010203Z_abcdef1234"
            run_path = root / "runs" / (run_id + ".json")
            log = b"\n".join((
                b"C0_CANDIDATE_GRAPH=PASS", b"C1_CAUSAL_SIMULATED=PASS",
                b"C2_PG16_SOURCE_LOCK_ROLE=PASS",
                b"C2_REAL_AF_UNIX_SYNTHETIC_PRIVATE_IPC=PASS",
                b"C2_FULL_SCHEMA_CI_67=PASS", b"C3_SIGNED_REAL_EXCHANGE=NOT_EXERCISED",
                b"P90_CANDIDATE_PREFLIGHT=PASS_OFFLINE_ARCHIVE_C0_C1_C2_SQL",
                b"P90_REVIEWED_REHEARSAL_TOOLING=PASS commit=" +
                subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT).strip(),
                b"P90_DIRECTED_CONTRACT_ATTESTATION=" + backfill._canonical(proof),
            ))
            receipt = backfill._canonical({
                "id": run_id, "expected_commit": subject["candidate_release"]["source_commit"],
                "candidate_root": str(root / subject["candidate_release"]["source_commit"]),
                "state": "PASS", "test_cluster_stopped": True,
                "mode": "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL",
                "reviewed_main": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=ROOT,
                ).decode("ascii").strip(),
                "github_tree_inventory_sha256": "2" * 64,
                "preflight_log": str(run_path.with_suffix(".preflight.log")),
                "preflight_log_sha256": backfill.digest(log),
                "prod_db_changed": False, "prod_services_changed": False,
                "prod_symlink_changed": False, "exchange_mutation": False,
            })
            run_path.parent.mkdir()
            run_path.write_bytes(receipt)
            run_path.with_suffix(".preflight.log").write_bytes(log)
            reference = {"run_id": run_id, "receipt_sha256": backfill.digest(receipt),
                         "log_sha256": backfill.digest(log)}
            backfill.verify_candidate_contract_rehearsal(
                subject, reference, receipt, log, receipt_path=run_path,
            )
            reviewed_attestation = backfill._canonical({
                "subject": subject, "rehearsal": reference,
            })

            def read_evidence(path, _maximum):
                return receipt if path.name == run_id + ".json" else log

            with patch.object(backfill, "_rehearsal_evidence_file", side_effect=read_evidence):
                consumed = backfill.attest_reviewed_candidate(
                    selected, artifact, catalogue, request_sha256=subject["request_sha256"],
                    reviewed_main=subprocess.check_output(
                        ["git", "rev-parse", "HEAD"], cwd=ROOT,
                    ).decode("ascii").strip(),
                    git_bytes=lambda *_args: reviewed_attestation,
                )
            self.assertEqual(consumed[0], artifact.release)

            def verify_variant(value, *, missing=False, duplicate=False):
                variant = log.split(b"\nP90_DIRECTED_CONTRACT_ATTESTATION=", 1)[0]
                if not missing:
                    line = b"\nP90_DIRECTED_CONTRACT_ATTESTATION=" + backfill._canonical(value)
                    variant += line + (line if duplicate else b"")
                variant_receipt = backfill._canonical({
                    **json.loads(receipt),
                    "preflight_log_sha256": backfill.digest(variant),
                })
                with self.assertRaises(backfill.BackfillBlocked):
                    backfill.verify_candidate_contract_rehearsal(
                        subject, {"run_id": run_id,
                                  "receipt_sha256": backfill.digest(variant_receipt),
                                  "log_sha256": backfill.digest(variant)},
                        variant_receipt, variant, receipt_path=run_path,
                    )

            verify_variant(proof, missing=True)
            verify_variant(proof, duplicate=True)
            corrupt = json.loads(backfill._canonical(proof))
            corrupt["cases"][0]["result"] = "FAIL"
            verify_variant(corrupt)
            foreign = {**proof, "subject": {**subject, "request_sha256": "0" * 64}}
            verify_variant(foreign)

    def test_historical_archive_keeps_candidate_tree_separate_from_reviewed_runner(self):
        commit = "9a4ab718ef4e94ca3df5cb3554744085d88c2122"
        available = subprocess.run(
            ["git", "cat-file", "-e", commit + "^{commit}"], cwd=ROOT,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode == 0
        if not available:
            self.skipTest("historical Git object unavailable in shallow checkout")
        raw = subprocess.check_output(
            ["git", "archive", commit], cwd=ROOT,
        )
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            names = set(archive.getnames())
            preflight = archive.extractfile(
                "operations/infrastructure/p90_causal_release_preflight.py",
            ).read()
        self.assertNotIn("operations/infrastructure/component_contract_endpoint_rehearsal_865.py",
                         names)
        self.assertNotIn("tests/test_component_contract_endpoint_rehearsal_865.py", names)
        self.assertNotIn(b"--directed-subject", preflight)
        source = (ROOT / "operations/infrastructure/p90_causal_candidate_archive_865.py").read_text(
            encoding="utf-8",
        )
        tree = ast.parse(source)
        files = next(node.value for node in tree.body
                     if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == "_FILES"
                             for target in node.targets))
        manifest = ast.literal_eval(files)
        self.assertNotIn("operations/infrastructure/component_contract_endpoint_rehearsal_865.py",
                         manifest)
        self.assertNotIn("tests/test_component_contract_endpoint_rehearsal_865.py",
                         manifest)

    @unittest.skipUnless(hasattr(os, "geteuid"), "Linux candidate runner only")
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
