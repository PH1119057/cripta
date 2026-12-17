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
_HISTORICAL_SHA = "9a4ab718ef4e94ca3df5cb3554744085d88c2122"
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
    import p90_causal_candidate_archive_865 as archive  # noqa: E402


def _subject():
    candidate = ComponentRelease(
        "GATEWAY", "gateway-release", "f" * 40, "1" * 64, "2" * 64,
    )
    required = catalogue.declared_requirements(candidate)
    contracts = []
    for requirement in required:
        contracts.append([
            requirement.component_id, requirement.release_id, requirement.requirement_id,
            "REQUIRES", requirement.contract_id, None, str(requirement.versions.minimum),
            str(requirement.versions.maximum_exclusive), requirement.provider_component_id,
            requirement.schema_behavior_digest, requirement.optional,
        ])
    resolutions = [
        ["GATEWAY", "gateway-release", requirement.requirement_id,
         requirement.provider_component_id,
         requirement.provider_component_id.lower() + "-release",
         "provide:" + requirement.schema_behavior_digest, "COMPATIBLE", "CONTRACT_MATCH"]
        for requirement in required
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


def _run_historical_reviewed_runner(subject_path: Path, candidate_root: Path,
                                    test_case: unittest.TestCase) -> dict:
    code = (
        "import importlib,json,sys; from pathlib import Path; "
        "module=importlib.import_module('component_contract_endpoint_rehearsal_865'); "
        "print('REVIEWED_RUNNER=' + str(Path(module.__file__).resolve())); "
        "print(json.dumps(module.run(Path(sys.argv[1]), candidate_root=Path(sys.argv[2])), "
        "sort_keys=True, separators=(',', ':')))"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        str(root) for root in archive.candidate_runner_pythonpath(candidate_root, ROOT)
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(subject_path), str(candidate_root)],
        cwd=ROOT, env=env, capture_output=True, text=True, check=False, timeout=120,
    )
    test_case.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    runner_line = next((line for line in result.stdout.splitlines()
                        if line.startswith("REVIEWED_RUNNER=")), "")
    test_case.assertEqual(
        runner_line, "REVIEWED_RUNNER=" + str(
            ROOT / "operations" / "infrastructure" /
            "component_contract_endpoint_rehearsal_865.py"
        ),
    )
    return json.loads(result.stdout.splitlines()[-1])


def _extract_historical_candidate(destination: Path) -> Path:
    candidate = destination / _HISTORICAL_SHA
    candidate.mkdir(parents=True)
    raw = subprocess.check_output(["git", "archive", _HISTORICAL_SHA], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        archive.extractall(candidate)
    (candidate / "INSTALLED_COMMIT").write_text(_HISTORICAL_SHA + "\n")
    return candidate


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
    def test_foreign_private_proof_source_is_rejected_by_actual_source_binding(self):
        subject = _subject()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "subject.json"
            path.write_bytes(json.dumps(
                subject, sort_keys=True, separators=(",", ":"),
            ).encode("ascii"))
            path.chmod(0o600)
            with self.assertRaisesRegex(
                    rehearsal.EndpointRehearsalBlocked,
                    r"CANDIDATE_ENDPOINT_ENDPOINT_SOURCE_FOREIGN:p90\.private\.signed-proof"):
                rehearsal._endpoint_source(root / "not-the-candidate", "p90.private.signed-proof")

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
    def test_verifier_consumer_contract_rejects_invalid_endpoint_evidence(self):
        selected, artifact, subject = _protected_inputs()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            candidate_root = _extract_historical_candidate(root / "candidate")
            path = root / "subject.json"
            path.write_bytes(json.dumps(subject, sort_keys=True, separators=(",", ":"))
                            .encode("ascii"))
            path.chmod(0o600)
            proof = _run_historical_reviewed_runner(path, candidate_root, self)
            run_id = "20261217T010203Z_abcdef1234"
            run_path = root / "runs" / (run_id + ".json")
            receipt_path = Path(
                "/data/cripta/research/testenvs/p90_causal_candidate_865/runs"
            ) / (run_id + ".json")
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
                "candidate_root": str(
                    receipt_path.parent.parent / subject["candidate_release"]["source_commit"]
                ),
                "state": "PASS", "test_cluster_stopped": True,
                "mode": "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL",
                "reviewed_main": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=ROOT,
                ).decode("ascii").strip(),
                "github_tree_inventory_sha256": "2" * 64,
                "preflight_log": str(receipt_path.with_suffix(".preflight.log")),
                "preflight_log_sha256": backfill.digest(log),
                "prod_db_changed": False, "prod_services_changed": False,
                "prod_symlink_changed": False, "exchange_mutation": False,
            })
            run_path.parent.mkdir()
            run_path.write_bytes(receipt)
            run_path.with_suffix(".preflight.log").write_bytes(log)
            reference = {"run_id": run_id, "receipt_sha256": backfill.digest(receipt),
                         "log_sha256": backfill.digest(log)}
            identity = json.loads(receipt)
            self.assertTrue(all((
                identity["id"] == run_id,
                identity["expected_commit"] == subject["candidate_release"]["source_commit"],
                identity["candidate_root"] == str(
                    receipt_path.parent.parent / subject["candidate_release"]["source_commit"]
                ),
                identity["preflight_log"] == str(receipt_path.with_suffix(".preflight.log")),
                identity["preflight_log_sha256"] == reference["log_sha256"],
                identity["state"] == "PASS",
                identity["test_cluster_stopped"] is True,
                identity["mode"] == "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL",
                identity["github_tree_inventory_sha256"] == "2" * 64,
                all(identity[key] is False for key in (
                    "prod_db_changed", "prod_services_changed", "prod_symlink_changed",
                    "exchange_mutation",
                )),
            )), identity)
            backfill.verify_candidate_contract_rehearsal(
                subject, reference, receipt, log, receipt_path=receipt_path,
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
                        variant_receipt, variant, receipt_path=receipt_path,
                    )

            verify_variant(proof, missing=True)
            verify_variant(proof, duplicate=True)
            corrupt = json.loads(backfill._canonical(proof))
            corrupt["cases"][0]["result"] = "FAIL"
            verify_variant(corrupt)
            foreign = {**proof, "subject": {**subject, "request_sha256": "0" * 64}}
            verify_variant(foreign)

    @unittest.skipUnless(
        hasattr(os, "geteuid") and os.geteuid() == 107
        and os.environ.get("CODEX_002_SERVER_INTEGRATION") == "1",
        "owner-approved robot server integration only",
    )
    def test_robot_runner_generates_real_log_and_receipt_for_protected_subject(self):
        """Server-stage proof: no fixture log/receipt is accepted here."""
        reviewed_main = os.environ["CODEX_002_REVIEWED_MAIN"]
        existing_receipt = os.environ["CODEX_002_EXISTING_RECEIPT_SHA256"]
        subject_path = Path(os.environ["CODEX_002_DIRECTED_SUBJECT"])
        candidate_sha = _HISTORICAL_SHA
        before = {
            path.name for path in archive._PARENT.joinpath("runs").glob("*.json")
        }
        status = archive.run(
            candidate_sha, reviewed_main=reviewed_main,
            existing_receipt=existing_receipt,
            directed_subject=str(subject_path),
        )
        self.assertEqual(status, 0)
        after = sorted(
            path for path in archive._PARENT.joinpath("runs").glob("*.json")
            if path.name not in before
        )
        self.assertEqual(len(after), 1)
        receipt_path = after[0]
        receipt_raw = receipt_path.read_bytes()
        receipt = json.loads(receipt_raw)
        log_path = Path(receipt["preflight_log"])
        log_raw = log_path.read_bytes()
        reference = {
            "run_id": receipt["id"],
            "receipt_sha256": backfill.digest(receipt_raw),
            "log_sha256": backfill.digest(log_raw),
        }
        subject = json.loads(subject_path.read_bytes())
        backfill.verify_candidate_contract_rehearsal(
            subject, reference, receipt_raw, log_raw, receipt_path=receipt_path,
        )
        self.assertEqual(
            len([line for line in log_raw.splitlines()
                 if line.startswith(b"P90_DIRECTED_CONTRACT_ATTESTATION=")]),
            1,
        )

    def test_historical_archive_keeps_candidate_tree_separate_from_reviewed_runner(self):
        commit = "9a4ab718ef4e94ca3df5cb3554744085d88c2122"
        available = subprocess.run(
            ["git", "cat-file", "-e", commit + "^{commit}"], cwd=ROOT,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode == 0
        self.assertTrue(available, "historical candidate object must be fetched by CI")
        self.assertEqual(
            subprocess.check_output(["git", "rev-parse", commit + "^{tree}"], cwd=ROOT)
            .decode("ascii").strip(),
            "6769fcf7093c1627051b6b396fca2c98ea3896ae",
        )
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
        self.assertEqual(len(manifest), 13)
        self.assertTrue(all(
            any(name == path or name.startswith(path.rstrip("/") + "/") for name in names)
            for path in manifest
        ))
        self.assertNotIn("operations/infrastructure/component_contract_endpoint_rehearsal_865.py",
                         manifest)
        self.assertNotIn("tests/test_component_contract_endpoint_rehearsal_865.py",
                         manifest)

    @unittest.skipUnless(hasattr(os, "geteuid"), "Linux candidate runner only")
    def test_existing_archive_accepts_current_reviewed_runner_and_subject(self):
        candidate_sha = "9a4ab718ef4e94ca3df5cb3554744085d88c2122"
        reviewed_main = "d" * 40
        observed = {}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parent = root / "candidate"
            parent.mkdir()
            candidate = parent / candidate_sha
            candidate.mkdir()
            runs = parent / "runs"
            runs.mkdir()
            subject = runs / "subject.json"
            subject.write_bytes(b"{}")
            subject.chmod(0o600)
            worktrees = root / "worktrees"
            worktrees.mkdir()
            worktrees.chmod(0o700)
            reviewed_root = worktrees / "reviewed"
            reviewed_root.mkdir()
            reviewed_root.chmod(0o700)

            def checked(command, **_kwargs):
                return reviewed_main if command[3] == "rev-parse" else ""

            def fake_candidate(candidate_root, sha, run_id, **kwargs):
                observed.update({"candidate": candidate_root, "sha": sha, **kwargs})
                (runs / (run_id + ".preflight.log")).write_bytes(b"actual reviewed runner log")

            geteuid_calls = 0
            owner_uid = subject.stat().st_uid

            def geteuid():
                nonlocal geteuid_calls
                geteuid_calls += 1
                return 107 if geteuid_calls == 1 else owner_uid

            with (
                patch.object(archive, "_PARENT", parent),
                patch.object(archive, "_DISPOSABLE_PARENT", parent),
                patch.object(archive, "_REVIEWED_SOURCE", reviewed_root),
                patch.object(archive, "_RESEARCH_WORKTREES", worktrees),
                patch.object(archive, "_path_owned"),
                patch.object(archive, "_checked", side_effect=checked),
                patch.object(archive, "_legacy_receipt", return_value=runs / "prior.json"),
                patch.object(archive, "_require_stopped_test_cluster"),
                patch.object(archive, "_verify_existing_archive"),
                patch.object(archive, "_verify_rehearsed_source_bytes"),
                patch.object(archive, "_inventory_digest", return_value="a" * 64),
                patch.object(archive, "_seal_archive_file"),
                patch.object(archive, "_run_candidate", side_effect=fake_candidate),
                patch.object(archive.os, "geteuid", side_effect=geteuid),
            ):
                status = archive.run(
                    candidate_sha, reviewed_main=reviewed_main,
                    existing_receipt="b" * 64, directed_subject=str(subject),
                )

        self.assertEqual(status, 0)
        self.assertEqual(observed["candidate"], candidate)
        self.assertEqual(observed["sha"], candidate_sha)
        self.assertEqual(observed["directed_subject"], subject)
        self.assertEqual(observed["reviewed_runner_root"], reviewed_root)
        self.assertEqual(observed["reviewed_runner_commit"], reviewed_main)
        self.assertTrue(observed["rebuild_venv"])

    @unittest.skipUnless(hasattr(os, "geteuid"), "Linux candidate runner only")
    def test_predecessor_accepts_actual_reconstructed_schema_and_rejects_unknowns(self):
        candidate_sha = _HISTORICAL_SHA
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            candidate = root / candidate_sha
            candidate.mkdir()
            candidate.chmod(0o700)
            runs = root / "runs"
            runs.mkdir()
            runs.chmod(0o700)
            run_id = "20261217T061915Z_4a057d7e33"
            receipt_path = runs / (run_id + ".json")
            log_path = runs / (run_id + ".preflight.log")
            log = b"C0_CANDIDATE_GRAPH=PASS\nC1_CAUSAL_SIMULATED=PASS\n" \
                  b"C2_PG16_SOURCE_LOCK_ROLE=PASS\n" \
                  b"C2_REAL_AF_UNIX_SYNTHETIC_PRIVATE_IPC=PASS\n" \
                  b"C2_FULL_SCHEMA_CI_67=PASS\n" \
                  b"P90_REVIEWED_REHEARSAL_TOOLING=PASS commit=" + b"c" * 40 + b"\n" \
                  b"P90_CANDIDATE_PREFLIGHT=PASS_OFFLINE_ARCHIVE_C0_C1_C2_SQL\n"
            log_path.write_bytes(log)
            log_path.chmod(0o600)
            receipt = {
                "candidate_root": str(candidate), "exchange_mutation": False,
                "expected_commit": candidate_sha, "finished_utc":
                "2026-12-17T06:20:33.423827+00:00",
                "github_tree_inventory_sha256": "d" * 64, "id": run_id,
                "mode": archive._RECONSTRUCTED_MODE, "preflight_log": str(log_path),
                "preflight_log_sha256": archive.hashlib.sha256(log).hexdigest(),
                "prod_db_changed": False, "prod_services_changed": False,
                "prod_symlink_changed": False, "reviewed_main": "c" * 40,
                "started_utc": "2026-12-17T06:19:15.867717+00:00",
                "state": "PASS", "test_cluster_stopped": True,
            }
            receipt_path.write_bytes(json.dumps(
                receipt, sort_keys=True, indent=2,
            ).encode("ascii") + b"\n")
            receipt_path.chmod(0o600)
            receipt_sha = archive.hashlib.sha256(receipt_path.read_bytes()).hexdigest()
            with patch.object(archive, "_PARENT", root):
                self.assertEqual(
                    archive._legacy_receipt(candidate, candidate_sha, receipt_sha),
                    receipt_path,
                )
                for mutation in (
                    {"unknown": True},
                    {"mode": archive._FRESH_MODE},
                    {"reviewed_main": "bad"},
                ):
                    changed = dict(receipt)
                    changed.update(mutation)
                    receipt_path.write_bytes(json.dumps(
                        changed, sort_keys=True, indent=2,
                    ).encode("ascii") + b"\n")
                    with self.assertRaises(archive.CandidateBlocked):
                        archive._legacy_receipt(
                            candidate, candidate_sha,
                            archive.hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
                        )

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

