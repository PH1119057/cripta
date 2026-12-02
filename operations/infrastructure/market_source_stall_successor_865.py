"""#865 offline successor source witness; never an installer or service owner.

The full Git closure is checked, including inherited non-producer changes.
Historical installed closure has one explicitly attested legacy audit blob.
No source normalization is allowed unless both successor and old blob match.
The manifest is external to the immutable source archive (no self-hash).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from operations.infrastructure import verify_release_candidate_git as archive

REVIEWED = Path(__file__).with_name("market_source_stall_successor_delta_865.json")
ROOTS = (
    "src", "operations/monitoring", "operations/runtime/runtime_requirements.lock",
    "operations/systemd/cripta-native-public-trade-source.service",
)


def blob(raw: bytes) -> str:
    return hashlib.sha1(
        b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False,
    ).hexdigest()


def require(ok: bool, code: str) -> None:
    if not ok:
        raise RuntimeError("MARKET_SOURCE_SUCCESSOR_" + code)


def reviewed_delta() -> dict[str, Any]:
    return json.loads(REVIEWED.read_bytes())


def normalize_historical_blob(path: str, data: bytes) -> bytes:
    """Reverse ONLY the pinned exact diagnostic successor, never arbitrary drift."""
    row = reviewed_delta()["runtime_delta"].get(path)
    if row is None:
        return data
    require(row["old_blob"] is not None, "ADDED_PATH_HAS_NO_HISTORICAL_BYTES")
    require(blob(data) == row["new_blob"], "SUCCESSOR_BLOB_DRIFT")
    lines = data.decode("utf-8").splitlines(keepends=True)
    for edit in reversed(row["reverse"]):
        start, end = edit["start"], edit["end"]
        require(0 <= start <= end <= len(lines), "REVERSE_RANGE")
        require("".join(lines[start:end]) == edit["new"], "REVERSE_DELTA_DRIFT")
        lines[start:end] = edit["old"].splitlines(keepends=True)
    previous = "".join(lines).encode("utf-8")
    require(blob(previous) == row["old_blob"], "HISTORICAL_BLOB_DRIFT")
    return previous


def _inventory(repo: Path, commit: str) -> dict[str, list[str]]:
    require(archive.SHA.fullmatch(commit) is not None, "COMMIT")
    require(archive._git(repo, "rev-parse", commit + "^{commit}") == commit, "COMMIT")
    return {k: list(v) for k, v in archive._expected(repo, commit, ROOTS).items()}


def _delta(old: dict, new: dict) -> dict:
    return {
        k: {"old": old.get(k), "new": new.get(k)}
        for k in sorted(old.keys() | new.keys()) if old.get(k) != new.get(k)
    }


def _canonical(data: object) -> bytes:
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()


def verify_rollback(root: Path, inventory: dict[str, list[str]]) -> None:
    require(root.is_dir() and not root.is_symlink(), "ROLLBACK_ROOT")
    require(archive._actual_paths(root) == set(inventory), "ROLLBACK_PATH_SET")
    for path, (mode, oid) in inventory.items():
        file = root / path
        require(file.is_file() and file.resolve() == file, "ROLLBACK_FILE_TYPE")
        require(blob(file.read_bytes()) == oid, "ROLLBACK_BLOB")
        require(bool(file.stat().st_mode & 0o111) == (mode == "100755"), "ROLLBACK_MODE")


def build_manifest(
    repo: Path, successor_commit: str, candidate: Path, rollback: Path,
) -> dict[str, Any]:
    """Pure read-only verification; caller stores result outside both trees."""
    reviewed = reviewed_delta()
    base_commit = reviewed["base_commit"]
    main = reviewed["pre_diagnostics_main"]
    # Pin the policy bytes to the exact candidate commit, not moving HEAD.
    require(
        archive._git(repo, "show", successor_commit + ":operations/infrastructure/"
                     + REVIEWED.name, binary=True) == REVIEWED.read_bytes(),
        "REVIEWED_POLICY_DRIFT",
    )
    old = _inventory(repo, base_commit)
    baseline = _inventory(repo, main)
    target = _inventory(repo, successor_commit)
    require(_delta(old, baseline) == reviewed["inherited_git_delta"], "INHERITED_DELTA")
    expected = {
        k: {"old": ["100644", v["old_blob"]] if v["old_blob"] else None,
            "new": ["100644", v["new_blob"]]}
        for k, v in reviewed["runtime_delta"].items()
    }
    require(_delta(baseline, target) == expected, "UNREVIEWED_SUCCESSOR_DELTA")
    require(archive.verify(repo, successor_commit, candidate, ROOTS) == len(target),
            "CANDIDATE_INVENTORY")
    for path, row in reviewed["runtime_delta"].items():
        data = (candidate / path).read_bytes()
        require(blob(data) == row["new_blob"], "CANDIDATE_DELTA_BLOB")
        if row["old_blob"] is not None:
            require(normalize_historical_blob(path, data) == archive._git(
                repo, "show", base_commit + ":" + path, binary=True,
            ), "REVERSE_NOT_BASE")
    physical = dict(old)
    for path, row in reviewed["base_physical_overlay"].items():
        require(old[path] == row["git"], "HISTORICAL_OVERLAY")
        physical[path] = row["installed"]
    verify_rollback(rollback, physical)
    lock = ROOTS[2]
    require(old[lock] == target[lock], "DEPENDENCY_LOCK_DELTA")
    for root in (candidate, rollback):
        require(hashlib.sha256((root / lock).read_bytes()).hexdigest()
                == reviewed["dependency_sha256"], "DEPENDENCY_LOCK_HASH")
    return {
        "schema": "MARKET_SOURCE_STALL_SUCCESSOR_865_OFFLINE_V1",
        "source_commit": successor_commit,
        "base_source_commit": base_commit,
        "rollback_source_commit": base_commit,
        "pre_diagnostics_main": main,
        "base_component_manifest_sha256": reviewed["base_component_manifest_sha256"],
        "base_component_tree_sha256": reviewed["base_component_tree_sha256"],
        "base_unit_sha256": reviewed["base_unit_sha256"],
        "dependency_lock": {"path": lock, "git_blob": target[lock][1],
                            "sha256": reviewed["dependency_sha256"]},
        "candidate_inventory": target,
        "rollback_inventory": physical,
        "candidate_inventory_sha256": hashlib.sha256(_canonical(target)).hexdigest(),
        "rollback_inventory_sha256": hashlib.sha256(_canonical(physical)).hexdigest(),
        "git_base_to_successor_delta": _delta(old, target),
        "physical_base_to_successor_delta": _delta(physical, target),
        "diagnostic_delta": expected,
        "inherited_git_delta": reviewed["inherited_git_delta"],
        "base_physical_overlay": reviewed["base_physical_overlay"],
        "source_archive_verified": True,
        "rollback_source_archive_verified": True,
        "installed_runtime_verified": False,
        "loaded_runtime_verified": False,
        "cutover_authorized": False,
    }
