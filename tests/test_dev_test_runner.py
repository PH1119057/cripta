"""Unit contract for the persistent robot DEV/TEST runner."""
from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import tarfile
from pathlib import Path

import pytest

from operations.infrastructure import dev_test_runner as runner


def _manifest(path: str = "pyproject.toml") -> dict:
    return {
        "schema": 1,
        "source_commit": "a" * 40,
        "source_tree": "b" * 40,
        "package_sha256": "c" * 64,
        "files": [{"path": path, "blob": "d" * 40}],
        "changed_files": [path],
    }


def test_unknown_snapshot_schema_is_fail_closed() -> None:
    data = _manifest()
    data["schema"] = 2
    with pytest.raises(runner.RunnerBlocked, match="SCHEMA_UNKNOWN"):
        runner._validate_manifest(data)


@pytest.mark.parametrize(
    "path", ["../escape", "/absolute", "C:\\absolute", "a/../../escape", ""]
)
def test_snapshot_paths_cannot_escape_payload(path: str) -> None:
    with pytest.raises(runner.RunnerBlocked):
        runner._validate_manifest(_manifest(path))


def test_profile_allowlist_is_small_and_explicit() -> None:
    assert set(runner.PROFILES) == {
        "codex002-baseline",
        "codex002-fix",
        "codex002-c2",
        "compile",
        "ruff",
        "mypy",
        "pytest-targeted",
        "linux",
        "ipc",
        "release-regression",
    }
    assert runner.PROFILES["codex002-baseline"]["expected_failure"] == (
        "CANDIDATE_PRIOR_RECEIPT_IDENTITY"
    )
    assert runner.PROFILES["codex002-fix"]["source"] == "ef1ba4b1"


def test_candidate_command_keeps_historical_and_reviewed_identities_separate(
    tmp_path: Path,
) -> None:
    reviewed_main = "a" * 40
    command = runner._candidate_command(tmp_path, "codex002-baseline", reviewed_main)
    assert command[command.index("--expected-commit") + 1] == runner.HISTORICAL
    assert command[command.index("--reviewed-main") + 1] == reviewed_main
    assert command[command.index("--existing-receipt") + 1] == runner.PRIOR_RECEIPT


def test_safe_archive_rejects_symlink(tmp_path: Path) -> None:
    archive = tmp_path / "snapshot.tar"
    manifest = _manifest()
    manifest["package_sha256"] = "0" * 64
    with tarfile.open(archive, "w") as tar:
        info = tarfile.TarInfo("payload/pyproject.toml")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tar.addfile(info)
    manifest["package_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    with pytest.raises(runner.RunnerBlocked, match="SPECIAL_FILE"):
        runner._extract_safe(archive, manifest, tmp_path / "dest")


def test_safe_archive_preserves_only_executable_bits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    if os.name != "posix":
        pytest.skip("POSIX mode semantics required")
    archive = tmp_path / "snapshot.tar"
    data = b"#!/bin/sh\nprintf ok\\n\n"
    path = "tool"
    manifest = _manifest(path)
    manifest["files"][0]["blob"] = runner._git_blob_sha(data)
    with tarfile.open(archive, "w") as tar:
        info = tarfile.TarInfo("payload/" + path)
        info.size = len(data)
        info.mode = 0o6755
        tar.addfile(info, io.BytesIO(data))
    manifest["package_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()

    # Ownership finalization belongs to the root-only stage command; this
    # unit isolates extraction mode/hash behavior under the test actor.
    monkeypatch.setattr(runner, "_chown_tree", lambda *_args, **_kwargs: None)
    destination = tmp_path / "dest"
    runner._extract_safe(archive, manifest, destination)
    extracted = destination / "payload" / path
    assert extracted.read_bytes() == data
    assert stat.S_IMODE(extracted.stat().st_mode) == 0o555


def test_sandbox_properties_deny_network_and_production_paths(tmp_path: Path) -> None:
    props = runner._systemd_properties(tmp_path)
    assert "PrivateNetwork=yes" in props
    assert "RestrictAddressFamilies=AF_UNIX" in props
    inaccessible = next(item for item in props if item.startswith("InaccessiblePaths="))
    assert "/srv/cripta/runtime" in inaccessible
    assert "/etc/ssh" in inaccessible
    assert "CapabilityBoundingSet=" in props


def test_progress_control_requires_real_next_failure() -> None:
    state, failure, reason = runner._classify_control(
        "codex002-fix", 2,
        "CANDIDATE_OFFLINE_END_TO_END=FAIL:CANDIDATE_PRIOR_REVIEWED_TOOLING_EVIDENCE\n",
        prior_gate_proven=True,
    )
    assert (state, failure) == ("CONTROL_PASS", "CANDIDATE_PRIOR_REVIEWED_TOOLING_EVIDENCE")
    assert reason == "PROVEN_PROGRESS_TO_NEXT_FAILURE"


def test_progress_control_accepts_single_runner_pass_after_full_chain() -> None:
    state, failure, reason = runner._classify_control(
        "codex002-fix", 0,
        "CANDIDATE_OFFLINE_END_TO_END=PASS\n",
        prior_gate_proven=True,
    )
    assert (state, failure, reason) == ("PASS", None, "COMMAND_PASS")


@pytest.mark.parametrize(
    ("output", "error"),
    [
        ("", "PROGRESS_CONTROL_NOT_PROVEN"),
        ("CANDIDATE_OFFLINE_END_TO_END=FAIL:bad-value\n",
         "CONTROL_EVIDENCE_CORRUPT"),
        ("CANDIDATE_OFFLINE_END_TO_END=FAIL:A\n"
         "CANDIDATE_OFFLINE_END_TO_END=FAIL:B\n", "CONTROL_EVIDENCE_DUPLICATE"),
        ("FOREIGN=CANDIDATE_OFFLINE_END_TO_END=FAIL:FOREIGN\n", "PROGRESS_CONTROL_NOT_PROVEN"),
        ("CANDIDATE_OFFLINE_END_TO_END=PASS\n"
         "CANDIDATE_OFFLINE_END_TO_END=FAIL:NEXT_STAGE\n", "CONTROL_EVIDENCE_CONTRADICTORY"),
        ("CANDIDATE_OFFLINE_END_TO_END=FAIL:WORKTREE_SHA_OR_CLEAN_MISMATCH\n",
         "PROGRESS_CONTROL_NOT_PROVEN"),
        ("CANDIDATE_OFFLINE_END_TO_END=FAIL:UNRELATED_ERROR\n",
         "PROGRESS_CONTROL_NOT_PROVEN"),
        ("CANDIDATE_OFFLINE_END_TO_END=FAIL:CANDIDATE_PRIOR_RECEIPT_IDENTITY\n",
         "PROGRESS_CONTROL_NOT_PROVEN"),
    ],
)
def test_progress_control_rejects_missing_corrupt_duplicate_foreign_or_contradictory_evidence(
    output: str, error: str,
) -> None:
    state, failure, reason = runner._classify_control("codex002-fix", 2, output)
    assert state == "FAIL"
    assert reason == error


def test_expected_negative_control_requires_exact_original_failure() -> None:
    state, failure, reason = runner._classify_control(
        "codex002-baseline", 2,
        "CANDIDATE_OFFLINE_END_TO_END=FAIL:CANDIDATE_PRIOR_RECEIPT_IDENTITY\n",
    )
    assert (state, failure) == ("CONTROL_PASS", "CANDIDATE_PRIOR_RECEIPT_IDENTITY")
    assert reason == "EXPECTED_NEGATIVE_CONTROL"


def test_candidate_commands_use_static_profile_contract() -> None:
    command = runner._candidate_command(Path("/run/payload"), "compile", "a" * 40)
    assert command == [str(runner.TOOLING_VENV / "bin/python"), "-m", "compileall", "-q", "-f",
                       "operations/infrastructure", "src", "tests", "config", "research/server"]
    assert "--directed-subject" in runner._candidate_command(
        Path("/run/payload"), "codex002-fix", "a" * 40,
    )
    command = runner._candidate_command(Path("/run/payload"), "codex002-fix", "a" * 40)
    assert command[command.index("--directed-subject") + 1] == str(
        runner.CANDIDATE_PARENT / "runs" / runner.SUBJECT_NAME
    )
    with pytest.raises(runner.RunnerBlocked, match="EMPTY_SCOPE_NOT_EXECUTABLE"):
        runner._candidate_command(
            Path("/run/payload"), "ruff", "a" * 40, selected_paths=[],
        )
    pytest_command = runner._candidate_command(
        Path("/run/payload"), "pytest-targeted", "a" * 40,
        "component-registry-schema", Path("/run/one"),
    )
    assert "cache_dir=" + str(Path("/run/one") / "cache" / "pytest") in pytest_command


def test_progress_control_rejects_arbitrary_failure_without_prior_gate() -> None:
    state, failure, reason = runner._classify_control(
        "codex002-fix", 2,
        "CANDIDATE_OFFLINE_END_TO_END=FAIL:CANDIDATE_PRIOR_REVIEWED_TOOLING_EVIDENCE\n",
        prior_gate_proven=False,
    )
    assert (state, failure, reason) == (
        "FAIL", "CANDIDATE_PRIOR_REVIEWED_TOOLING_EVIDENCE", "PROGRESS_CONTROL_NOT_PROVEN",
    )


def test_exit_zero_with_failure_evidence_is_rejected() -> None:
    state, failure, reason = runner._classify_control(
        "codex002-fix", 0,
        "CANDIDATE_OFFLINE_END_TO_END=FAIL:CANDIDATE_PRIOR_REVIEWED_TOOLING_EVIDENCE\n",
        prior_gate_proven=True,
    )
    assert (state, failure, reason) == (
        "FAIL", "CANDIDATE_PRIOR_REVIEWED_TOOLING_EVIDENCE", "EXIT0_WITH_FAILURE_EVIDENCE",
    )


def test_prior_gate_is_bound_to_current_run_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setattr(runner, "RUNS", tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    for source in ("a" * 40, "c" * 40):
        staged = staging / source
        staged.mkdir()
        snapshot = {
            "schema": 1, "source_commit": source, "source_tree": "b" * 40,
            "package_sha256": "c" * 64,
            "files": [{"path": "x.py", "blob": "d" * 40}],
            "changed_files": ["x.py"],
        }
        (staged / "snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")
    monkeypatch.setattr(runner, "STAGING", staging)
    run_id = "20261217T120000Z_aaaaaaaaaa"
    prior = tmp_path / run_id
    prior.mkdir()
    log = prior / "runner.log"
    log.write_text(
        "CANDIDATE_OFFLINE_END_TO_END=FAIL:CANDIDATE_PRIOR_RECEIPT_IDENTITY\n",
        encoding="utf-8",
    )
    fixture = {"path": "/fixture.json", "sha256": "e" * 64}
    tooling = {
        "name": "cripta-devtest-launcher", "schema": 2,
        "runner": "operations/infrastructure/dev_test_runner.py",
        "venv": {"lock_sha256": "f" * 64, "requirements": ["ruff==0.16.3"]},
    }
    baseline_snapshot_sha = runner._sha256(staging / ("a" * 40) / "snapshot.json")
    fix_snapshot_sha = runner._sha256(staging / ("c" * 40) / "snapshot.json")
    plan = {
        "id": runner.CONTROL_PLAN_ID, "role": "baseline", "source_commit": "a" * 40,
    }
    receipt = {
        "state": "CONTROL_PASS", "profile": "codex002-baseline",
        "source_commit": "a" * 40, "reviewed_main": "b" * 40,
        "candidate_commit": runner.HISTORICAL,
        "actual_failure": "CANDIDATE_PRIOR_RECEIPT_IDENTITY",
        "log": str(log), "log_sha256": runner._sha256(log),
        "control_plan": plan,
    }
    receipt_path = prior / "receipt.json"
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    manifest = {
        "profile": "codex002-baseline", "state": "CONTROL_PASS",
        "source_commit": "a" * 40, "reviewed_main": "b" * 40,
        "receipt_sha256": runner._sha256(receipt_path),
        "prior_receipt_sha256": "d" * 64, "fixture": fixture, "tooling": tooling,
        "control_plan": plan,
    }
    manifest["tooling"] = {**tooling, "snapshot_manifest_sha256": baseline_snapshot_sha}
    (prior / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    current = {
        "prior_run_id": run_id, "source_commit": "c" * 40, "reviewed_main": "b" * 40,
        "prior_receipt_sha256": "d" * 64, "fixture": fixture, "tooling": tooling,
        "control_plan": {
            "id": runner.CONTROL_PLAN_ID, "role": "fix", "source_commit": "c" * 40,
        },
    }
    current["tooling"] = {**tooling, "snapshot_manifest_sha256": fix_snapshot_sha}
    assert runner._prior_gate_proven(current) is True
    receipt_path.write_text(json.dumps({**receipt, "log_sha256": "0" * 64}), encoding="utf-8")
    assert runner._prior_gate_proven(current) is False


def test_recursive_ownership_refuses_symlink_targets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    if not hasattr(os, "chown"):
        pytest.skip("ownership changes unavailable")
    tree = tmp_path / "tree"
    tree.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("sentinel", encoding="utf-8")
    link = tree / "link"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation unavailable")
    monkeypatch.setattr(runner.shutil.rmtree, "avoids_symlink_attacks", True, raising=False)
    calls: list[tuple[object, ...]] = []

    def record_chown(*args: object, **kwargs: object) -> None:
        calls.append(args + (kwargs,))

    monkeypatch.setattr(runner.os, "chown", record_chown)
    with pytest.raises(runner.RunnerBlocked, match="SYMLINK_TREE_DENIED"):
        runner._chown_tree(tree)
    assert os.stat(outside).st_uid >= 0
    assert not any(str(outside) in repr(call) for call in calls)


def test_fixture_copy_preserves_git_executable_mode_without_links(
    tmp_path: Path,
) -> None:
    if os.name != "posix":
        pytest.skip("POSIX mode semantics required")
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.mkdir()
    destination.mkdir()
    executable = source / "tool"
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    executable.chmod(0o755)
    runner._copy_tree_without_venv(source, destination)
    copied = destination / "tool"
    assert copied.read_text(encoding="utf-8") == "#!/bin/sh\n"
    assert stat.S_IMODE(copied.stat().st_mode) == 0o755
    assert not copied.is_symlink()
    copied.chmod(0o600)
    runner._reconcile_fixture_modes(source, destination)
    assert stat.S_IMODE(copied.stat().st_mode) == 0o755


def test_unit_name_accepts_canonical_uppercase_run_id() -> None:
    run_id = "20261217T170000Z_aaaaaaaaaa"
    assert runner._unit_name(run_id) == "cripta-devtest-" + run_id


def test_target_selection_is_allowlisted() -> None:
    assert runner._target_paths("component-registry-schema") == [
        "tests/test_component_registry_schema.py"
    ]
    with pytest.raises(runner.RunnerBlocked, match="TARGET_NOT_ALLOWLISTED"):
        runner._target_paths("tests/test_dev_test_runner.py")
    assert runner._target_paths("devtest-control") == [
        "tests/test_dev_test_runner.py::test_exit_zero_with_failure_evidence_is_rejected"
    ]


def test_tooling_requirements_are_exact_lock_dependency_closure() -> None:
    requirements = runner._locked_requirements(Path("uv.lock"))
    assert "pytest==8.4.2" in requirements
    assert "mypy==1.20.2" in requirements
    assert "ruff==0.16.3" in requirements
    assert "pydantic==2.13.4" in requirements
    assert [item.split("==", 1)[0] for item in requirements] == sorted(
        item.split("==", 1)[0] for item in requirements
    )


def test_snapshot_scope_selects_changed_acceptance_files() -> None:
    metadata = {
        "files": [{"path": path} for path in (
            "operations/infrastructure/dev_test_runner.py",
            "tests/test_dev_test_runner.py",
            "README.md",
        )],
        "changed_files": [
            "operations/infrastructure/dev_test_runner.py",
            "tests/test_dev_test_runner.py",
            "README.md",
        ],
    }
    assert runner._selected_paths("ruff", metadata, None) == [
        "operations/infrastructure/dev_test_runner.py",
        "tests/test_dev_test_runner.py",
    ]
    assert runner._selected_paths("mypy", metadata, None) == [
        "operations/infrastructure/dev_test_runner.py",
    ]


def test_exclusive_lock_rejects_second_writer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    lock = tmp_path / "runner.lock"
    monkeypatch.setattr(runner, "LOCK", lock)
    monkeypatch.setattr(runner.os, "chown", lambda *_args: None, raising=False)
    first = "20261217T120000Z_aaaaaaaaaa"
    second = "20261217T120001Z_bbbbbbbbbb"
    runner._acquire_lock(first, "owner-a")
    with pytest.raises(runner.RunnerBlocked, match="RUN_LOCK_HELD"):
        runner._acquire_lock(second, "owner-b")
    runner._release_lock(first)
    assert not lock.exists()
