import hashlib
import importlib
import json
import os

import pytest


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="Unix actor contract")
@pytest.mark.parametrize("include_reviewed_marker", (True, False))
def test_reconstructed_predecessor_accepts_legacy_and_current_log_formats(
    tmp_path, include_reviewed_marker,
):
    runner = importlib.import_module("p90_causal_candidate_archive_865")
    candidate_sha = "9a4ab718ef4e94ca3df5cb3554744085d88c2122"
    reviewed_main = "a" * 40
    candidate = tmp_path / candidate_sha
    run_id = "20261217T061915Z_4a057d7e33"
    receipt_path = tmp_path / (run_id + ".json")
    log_path = tmp_path / (run_id + ".preflight.log")
    reviewed = (
        b"P90_REVIEWED_REHEARSAL_TOOLING=PASS commit="
        + reviewed_main.encode("ascii") + b"\n"
        if include_reviewed_marker else b""
    )
    log = reviewed + b"P90_CANDIDATE_PREFLIGHT=PASS_OFFLINE_ARCHIVE_C0_C1_C2_SQL\n"
    receipt = {
        "candidate_root": str(candidate),
        "exchange_mutation": False,
        "expected_commit": candidate_sha,
        "finished_utc": "2026-12-17T06:20:00+00:00",
        "github_tree_inventory_sha256": "b" * 64,
        "id": run_id,
        "mode": "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL",
        "preflight_log": str(log_path),
        "preflight_log_sha256": hashlib.sha256(log).hexdigest(),
        "prod_db_changed": False,
        "prod_services_changed": False,
        "prod_symlink_changed": False,
        "reviewed_main": reviewed_main,
        "started_utc": "2026-12-17T06:19:15+00:00",
        "state": "PASS",
        "test_cluster_stopped": True,
    }
    receipt_path.write_bytes(json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode())
    log_path.write_bytes(log)
    os.chmod(receipt_path, 0o640)
    os.chmod(log_path, 0o640)

    runner._verify_predecessor_receipt(
        receipt_path,
        candidate,
        candidate_sha,
        hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
    )


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="Unix actor contract")
def test_reviewed_runner_identity_is_separate_from_protected_main():
    runner = importlib.import_module("p90_causal_candidate_archive_865")
    candidate = "9a4ab718ef4e94ca3df5cb3554744085d88c2122"
    reviewed_main = "4b1fd8614737e010750e0fe8b2c46de5e5c9b113"
    reviewed_runner = "fb6e4b83de24acd5838e42881fda32da22506c7b"

    assert runner._expected_worktree_head(
        candidate, reviewed_main, None, reviewed_runner,
    ) == reviewed_runner
    assert runner._expected_worktree_head(
        candidate, reviewed_main, None, None,
    ) == reviewed_main
