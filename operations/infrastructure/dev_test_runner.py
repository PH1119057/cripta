#!/usr/bin/env python3
"""Persistent, bounded DEV/TEST runner for the robot.

The launcher is installed root-owned and is the only trusted entry point.
Test snapshots are treated as data until the fixed profile has been checked.
The tested process is always UID 107 (``cripta``) inside a systemd sandbox;
production paths, network, credentials and systemd control are not exposed.

This rail is deliberately separate from the production Release Controller and
from the CODEX-002 production/archive evidence.  Its receipts are labelled
DEV_TEST and are never release evidence.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

_SANDBOX_SOURCE = Path("/data/cripta/devtest-001")
_TESTENVS = _SANDBOX_SOURCE / "testenvs"
_HOST_ROOT = _SANDBOX_SOURCE / "devtest/dev-env-001"
_SANDBOX_ROOT = os.environ.get("DEV_TEST_SANDBOX_ROOT")
ROOT = Path(_SANDBOX_ROOT) if _SANDBOX_ROOT else _HOST_ROOT
STAGING = ROOT / "staging"
RUNS = ROOT / "runs"
TOOLING_VENV = ROOT / "tooling-venv"
if _SANDBOX_ROOT:
    PGROOT = Path(os.environ["DEV_TEST_SANDBOX_PGROOT"])
    CANDIDATE_PARENT = Path(os.environ["DEV_TEST_SANDBOX_CANDIDATE"])
    WHEELHOUSE = Path(os.environ["DEV_TEST_SANDBOX_WHEELHOUSE"])
    TOOLING_VENV = Path(os.environ["DEV_TEST_SANDBOX_TOOLING_VENV"])
else:
    PGROOT = _TESTENVS / "p90_causal_pg16"
    CANDIDATE_PARENT = _TESTENVS / "p90_causal_candidate_865"
    WHEELHOUSE = ROOT / "wheelhouse"
LOCK = ROOT / ".runner.lock"
TRUSTED = Path(os.environ.get(
    "DEV_TEST_TRUSTED_LAUNCHER", "/usr/local/libexec/cripta-devtest-launcher"
))
TRUSTED_CHILD = Path(os.environ.get("DEV_TEST_TRUSTED_LAUNCHER_CHILD", str(TRUSTED)))
TRUSTED_CHILD_SCRIPT = os.environ.get("DEV_TEST_TRUSTED_LAUNCHER_CHILD_SCRIPT")
RUNUSER = Path("/usr/sbin/runuser")
ACTOR = 107
GROUP = 109
SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA64 = re.compile(r"^[0-9a-f]{64}$")
RUN_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z_[a-f0-9]{10}$")
UNIT_NAME = re.compile(r"^[A-Za-z0-9:@._-]{1,128}$")
OWNER_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
FAILURE_CODE = re.compile(r"^[A-Z][A-Z0-9_]{2,127}$")
HISTORICAL = "9a4ab718ef4e94ca3df5cb3554744085d88c2122"
CONTROL_PLAN_ID = "historical-candidate-progression-v2"
PRIOR_RECEIPT = "7c975ff5050862fe8d2fa81ee978beeff9e0bf141abd05263bc315115c855692"
SUBJECT_NAME = (
    "directed-subject-859d0b1080ba2ca8f535c2210fa405f50a28b794d286b054b4a0d295f7d03260.json"
)
PROD_CANDIDATE = Path("/data/cripta/research/testenvs/p90_causal_candidate_865")
PROD_PG = Path("/data/cripta/research/testenvs/p90_causal_pg16")
REVIEWED_SOURCE = Path("/srv/cripta/source_checkout")

JsonObject = dict[str, Any]

PROFILES: dict[str, JsonObject] = {
    "codex002-baseline": {
        "kind": "candidate_archive",
        "expected_failure": "CANDIDATE_PRIOR_RECEIPT_IDENTITY",
        "progress_failure": None,
        "source": "main",
    },
    "codex002-fix": {
        "kind": "candidate_archive",
        "expected_failure": None,
        "progress_failure": "CANDIDATE_PRIOR_REVIEWED_TOOLING_EVIDENCE",
        "source": "ef1ba4b1",
    },
    "codex002-c2": {
        "kind": "pg16",
        "expected_failure": None,
        "progress_failure": None,
        "source": "ef1ba4b1",
    },
    "compile": {
        "kind": "source_profile",
        "command": ["-m", "compileall", "-q", "-f", "operations/infrastructure", "src",
                     "tests", "config", "research/server"],
                 "source": "snapshot"},
    "ruff": {"kind": "source_profile", "command": ["-m", "ruff", "check"],
              "source": "snapshot"},
    "mypy": {"kind": "source_profile", "command": ["-m", "mypy"],
              "source": "snapshot"},
    "pytest-targeted": {"kind": "source_profile", "target_required": True,
                         "command": ["-m", "pytest", "-q"], "source": "snapshot"},
    "linux": {"kind": "source_profile", "command": ["-c", (
        "import os,sys; assert sys.platform == 'linux'; assert os.name == 'posix'"
    )],
               "source": "snapshot"},
    "ipc": {"kind": "source_profile", "command": ["-c", (
        "import socket; a,b=socket.socketpair(); a.sendall(b'probe'); "
        "assert b.recv(5)==b'probe'; a.close(); b.close()"
    )],
            "source": "snapshot"},
    "release-regression": {
        "kind": "source_profile",
        "command": ["-m", "pytest", "-q", "tests/test_dev_test_runner.py",
                    "tests/test_component_registry_schema.py", "-k", "not live"],
        "source": "snapshot"},
}

TARGETS = {
    "component-registry-schema": ["tests/test_component_registry_schema.py"],
    "component-release-plan": ["tests/test_component_release_plan.py"],
    "devtest-control": [
        "tests/test_dev_test_runner.py::test_exit_zero_with_failure_evidence_is_rejected",
    ],
}

TOOLING_PACKAGES = (
    "pytest", "pytest-asyncio", "hypothesis", "mypy", "ruff", "pydantic",
    "sqlalchemy", "typing-extensions", "typing-inspection", "annotated-types",
)

MIN_DISK_FREE_BYTES = 1 * 1024 * 1024 * 1024
MIN_MEMORY_AVAILABLE_BYTES = 256 * 1024 * 1024
TERMINAL_STATES = {
    "CONTROL_PASS", "PASS", "FAIL", "CANCELLED", "LAUNCH_FAILED", "TIMEOUT",
    "SKIPPED_EMPTY_SCOPE",
}


class RunnerBlocked(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _geteuid() -> int:
    getter = getattr(os, "geteuid", None)
    if not callable(getter):
        raise RunnerBlocked("UNIX_IDENTITY_UNAVAILABLE")
    return int(getter())


def _getegid() -> int:
    getter = getattr(os, "getegid", None)
    if not callable(getter):
        raise RunnerBlocked("UNIX_IDENTITY_UNAVAILABLE")
    return int(getter())


def _chown(path: str | Path, uid: int, gid: int, **kwargs: Any) -> None:
    chown = getattr(os, "chown", None)
    if not callable(chown):
        raise RunnerBlocked("UNIX_OWNERSHIP_API_UNAVAILABLE")
    chown(path, uid, gid, **kwargs)


def _fwalk(*args: Any, **kwargs: Any) -> Any:
    fwalk = getattr(os, "fwalk", None)
    if not callable(fwalk):
        raise RunnerBlocked("UNIX_RECURSION_API_UNAVAILABLE")
    return fwalk(*args, **kwargs)


def _git_blob_sha(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


def _json(path: Path, value: object, *, mode: int = 0o640) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True) + "\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _read_json(path: Path) -> JsonObject:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise RunnerBlocked("JSON_INVALID:" + path.name) from exc
    if not isinstance(value, dict):
        raise RunnerBlocked("JSON_OBJECT_REQUIRED:" + path.name)
    return value


def _owner_id(value: str | None = None) -> str:
    candidate = value or os.environ.get("SUDO_UID") or ("uid:" + str(_geteuid()))
    if not OWNER_ID.fullmatch(candidate):
        raise RunnerBlocked("OWNER_ID_INVALID")
    return candidate


def _caller_owner_id() -> str:
    return _owner_id()


def _resource_gate() -> dict[str, int]:
    usage = shutil.disk_usage(Path("/data/cripta"))
    if usage.free < MIN_DISK_FREE_BYTES:
        raise RunnerBlocked("RESOURCE_DISK_FREE_LOW")
    available = 0
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                available = int(line.split()[1]) * 1024
                break
    except (OSError, ValueError, IndexError):
        raise RunnerBlocked("RESOURCE_MEMORY_UNKNOWN") from None
    if available < MIN_MEMORY_AVAILABLE_BYTES:
        raise RunnerBlocked("RESOURCE_MEMORY_LOW")
    return {"disk_free_bytes": usage.free, "disk_used_bytes": usage.used,
            "memory_available_bytes": available}


def _lock_payload(run_id: str) -> JsonObject | None:
    if not LOCK.exists():
        return None
    try:
        value = _read_json(LOCK)
    except RunnerBlocked:
        raise RunnerBlocked("RUN_LOCK_CORRUPT") from None
    if value.get("run_id") != run_id:
        return value
    return value


def _acquire_lock(run_id: str, owner_id: str) -> None:
    LOCK.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = {"schema": 1, "run_id": run_id, "owner_id": owner_id,
               "pid": os.getpid(), "created_at_utc": _now()}
    try:
        fd = os.open(LOCK, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        holder = _lock_payload(run_id)
        if holder and holder.get("run_id") != run_id:
            raise RunnerBlocked("RUN_LOCK_HELD:" + str(holder.get("run_id"))) from None
        raise RunnerBlocked("RUN_LOCK_HELD") from None
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, sort_keys=True)
        stream.write("\n")
    _chown(LOCK, ACTOR, GROUP)


def _release_lock(run_id: str) -> None:
    if not LOCK.exists():
        return
    holder = _lock_payload(run_id)
    if holder is not None and holder.get("run_id") == run_id:
        LOCK.unlink()


def _failure_evidence(output: str) -> str | None:
    lines = [line.strip() for line in output.splitlines()
             if line.startswith("CANDIDATE_OFFLINE_END_TO_END=")]
    if len(lines) > 1:
        has_pass = any(line == "CANDIDATE_OFFLINE_END_TO_END=PASS" for line in lines)
        has_failure = any(line.startswith("CANDIDATE_OFFLINE_END_TO_END=FAIL:")
                          for line in lines)
        raise RunnerBlocked(
            "CONTROL_EVIDENCE_CONTRADICTORY" if has_pass and has_failure
            else "CONTROL_EVIDENCE_DUPLICATE"
        )
    if lines and lines[0] == "CANDIDATE_OFFLINE_END_TO_END=PASS":
        return None
    failures = [line.removeprefix("CANDIDATE_OFFLINE_END_TO_END=FAIL:")
                for line in lines if line.startswith("CANDIDATE_OFFLINE_END_TO_END=FAIL:")]
    if len(failures) > 1:
        raise RunnerBlocked("CONTROL_EVIDENCE_DUPLICATE")
    if not failures:
        return None
    if not FAILURE_CODE.fullmatch(failures[0]):
        raise RunnerBlocked("CONTROL_EVIDENCE_CORRUPT")
    return failures[0]


def _classify_control(
    profile: str,
    returncode: int,
    output: str,
    *,
    prior_gate_proven: bool = False,
) -> tuple[str, str | None, str]:
    try:
        actual_failure = _failure_evidence(output)
    except RunnerBlocked as exc:
        return "FAIL", None, str(exc)
    if returncode == 0 and actual_failure is not None:
        return "FAIL", actual_failure, "EXIT0_WITH_FAILURE_EVIDENCE"
    config = PROFILES[profile]
    if config.get("expected_failure") is not None:
        if returncode == 2 and actual_failure == config["expected_failure"]:
            return "CONTROL_PASS", actual_failure, "EXPECTED_NEGATIVE_CONTROL"
        return "FAIL", actual_failure, "EXPECTED_NEGATIVE_CONTROL_NOT_PROVEN"
    required_next = config.get("progress_failure")
    if required_next is not None:
        pass_evidence = output.splitlines().count("CANDIDATE_OFFLINE_END_TO_END=PASS")
        if returncode == 0 and pass_evidence == 1:
            return "PASS", None, "COMMAND_PASS"
        if returncode == 2 and prior_gate_proven and actual_failure == required_next:
            return "CONTROL_PASS", actual_failure, "PROVEN_PROGRESS_TO_NEXT_FAILURE"
        return "FAIL", actual_failure, "PROGRESS_CONTROL_NOT_PROVEN"
    return (("PASS", actual_failure, "COMMAND_PASS") if returncode == 0
            else ("FAIL", actual_failure, "COMMAND_FAIL"))


def _root_only() -> None:
    if _geteuid() != 0:
        raise RunnerBlocked("TRUSTED_LAUNCHER_ROOT_REQUIRED")
    _validate_trusted_launcher(TRUSTED)


def _actor_only() -> None:
    if _geteuid() != ACTOR:
        raise RunnerBlocked("DEV_TEST_ACTOR_MISMATCH")
    _validate_trusted_launcher(TRUSTED)


def _actor_command(command: list[str]) -> list[str]:
    _root_only()
    if not RUNUSER.is_file() or RUNUSER.is_symlink():
        raise RunnerBlocked("ACTOR_SWITCH_UNAVAILABLE")
    info = RUNUSER.stat()
    if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
        raise RunnerBlocked("ACTOR_SWITCH_IDENTITY_INVALID")
    return [str(RUNUSER), "-u", "cripta", "--", *command]


def _trusted_system_python() -> Path:
    python = Path(sys.executable).resolve()
    try:
        info = python.stat()
    except OSError as exc:
        raise RunnerBlocked("SYSTEM_PYTHON_UNAVAILABLE") from exc
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) & 0o022):
        raise RunnerBlocked("SYSTEM_PYTHON_IDENTITY_INVALID")
    return python


def _validate_trusted_launcher(path: Path) -> None:
    try:
        info = path.lstat()
    except OSError as exc:
        raise RunnerBlocked("TRUSTED_LAUNCHER_UNAVAILABLE") from exc
    if path.is_symlink() or not stat.S_ISREG(info.st_mode):
        raise RunnerBlocked("TRUSTED_LAUNCHER_NOT_REGULAR")
    if info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o755:
        raise RunnerBlocked("TRUSTED_LAUNCHER_IDENTITY_INVALID")


def _safe_run_id(value: str) -> None:
    if not RUN_ID.fullmatch(value):
        raise RunnerBlocked("RUN_ID_INVALID")


def _unit_name(run_id: str) -> str:
    _safe_run_id(run_id)
    unit = "cripta-devtest-" + run_id
    if not UNIT_NAME.fullmatch(unit):
        raise RunnerBlocked("RUN_UNIT_INVALID")
    return unit


def _private_dir(path: Path, *, create: bool = True) -> None:
    if path.is_symlink():
        raise RunnerBlocked("SYMLINK_PATH:" + str(path))
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir():
        raise RunnerBlocked("DIRECTORY_REQUIRED:" + str(path))
    os.chmod(path, 0o700)


def _ensure_root() -> None:
    _root_only()
    for path in (
        _SANDBOX_SOURCE, _TESTENVS, ROOT, STAGING, RUNS, PGROOT, CANDIDATE_PARENT,
        WHEELHOUSE, TOOLING_VENV,
    ):
        _private_dir(path)
        _chown(path, ACTOR, GROUP)


def _chown_tree(path: Path, uid: int = ACTOR, gid: int = GROUP) -> None:
    """Change only entries inside a trusted tree; never follow symlinks."""
    if path.is_symlink() or not path.is_dir():
        raise RunnerBlocked("OWNERSHIP_ROOT_INVALID")
    if not getattr(shutil.rmtree, "avoids_symlink_attacks", False):
        raise RunnerBlocked("SYMLINK_SAFE_RECURSION_UNAVAILABLE")
    try:
        for _dirpath, dirnames, filenames, dirfd in _fwalk(
            path, topdown=True, follow_symlinks=False,
        ):
            for name in (*dirnames, *filenames):
                info = os.lstat(name, dir_fd=dirfd)
                if stat.S_ISLNK(info.st_mode):
                    raise RunnerBlocked("SYMLINK_TREE_DENIED:" + name)
                _chown(name, uid, gid, dir_fd=dirfd, follow_symlinks=False)
            _chown(".", uid, gid, dir_fd=dirfd, follow_symlinks=False)
    except OSError as exc:
        raise RunnerBlocked("OWNERSHIP_TREE_UPDATE_FAILED") from exc


def _remove_tree(path: Path, allowed_root: Path) -> None:
    """Remove a disposable directory only with fd-safe recursive removal."""
    try:
        relative = path.absolute().relative_to(allowed_root.absolute())
    except ValueError as exc:
        raise RunnerBlocked("CLEANUP_PATH_OUTSIDE_ALLOWED_TREE") from exc
    if not relative or path.is_symlink() or not path.is_dir():
        raise RunnerBlocked("CLEANUP_TARGET_INVALID")
    if not getattr(shutil.rmtree, "avoids_symlink_attacks", False):
        raise RunnerBlocked("SYMLINK_SAFE_CLEANUP_UNAVAILABLE")
    try:
        shutil.rmtree(path)
    except OSError as exc:
        raise RunnerBlocked("CLEANUP_FAILED") from exc


def _chmod_tree(
    path: Path, *, root_mode: int, dir_mode: int, file_mode: int,
    preserve_exec: bool = False,
) -> None:
    """Apply modes inside a trusted tree without following symlinks."""
    if path.is_symlink() or not path.is_dir():
        raise RunnerBlocked("MODE_ROOT_INVALID")
    try:
        for dirpath, dirnames, filenames, dirfd in _fwalk(
            path, topdown=True, follow_symlinks=False,
        ):
            os.chmod(
                ".", root_mode if Path(dirpath) == path else dir_mode,
                dir_fd=dirfd, follow_symlinks=False,
            )
            for name in (*dirnames, *filenames):
                info = os.lstat(name, dir_fd=dirfd)
                if stat.S_ISLNK(info.st_mode):
                    raise RunnerBlocked("SYMLINK_TREE_DENIED:" + name)
                if stat.S_ISDIR(info.st_mode):
                    mode = dir_mode
                else:
                    execute_bits = stat.S_IMODE(info.st_mode) & 0o111
                    mode = file_mode | execute_bits if preserve_exec else file_mode
                os.chmod(name, mode, dir_fd=dirfd, follow_symlinks=False)
    except OSError as exc:
        raise RunnerBlocked("MODE_TREE_UPDATE_FAILED") from exc


def _relative_member(name: str) -> str:
    if not name.startswith("payload/"):
        raise RunnerBlocked("SNAPSHOT_MEMBER_SCOPE")
    rel = name.removeprefix("payload/")
    candidate = Path(rel)
    if not rel or candidate.is_absolute() or ".." in candidate.parts:
        raise RunnerBlocked("SNAPSHOT_MEMBER_TRAVERSAL")
    return rel


def _validate_manifest(manifest: JsonObject) -> None:
    if manifest.get("schema") != 1:
        raise RunnerBlocked("SNAPSHOT_SCHEMA_UNKNOWN")
    for key in ("source_commit", "source_tree", "package_sha256"):
        value = manifest.get(key)
        regex = SHA40 if key != "package_sha256" else SHA64
        if not isinstance(value, str) or not regex.fullmatch(value):
            raise RunnerBlocked("SNAPSHOT_" + key.upper() + "_INVALID")
    files = manifest.get("files")
    if not isinstance(files, list) or not files or len(files) > 10000:
        raise RunnerBlocked("SNAPSHOT_FILE_INVENTORY_INVALID")
    seen: set[str] = set()
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise RunnerBlocked("SNAPSHOT_FILE_ENTRY_INVALID")
        item_path = item["path"]
        path_obj = Path(item_path)
        if (
            not item_path
            or item_path.startswith(("/", "\\"))
            or "\\" in item_path
            or path_obj.is_absolute()
            or ".." in path_obj.parts
        ):
            raise RunnerBlocked("SNAPSHOT_FILE_ENTRY_PATH_INVALID")
        rel = _relative_member("payload/" + item_path)
        if rel in seen or not SHA40.fullmatch(str(item.get("blob", ""))):
            raise RunnerBlocked("SNAPSHOT_FILE_ENTRY_DUPLICATE_OR_HASH_INVALID")
        seen.add(rel)
    changed_files = manifest.get("changed_files")
    if not isinstance(changed_files, list) or len(changed_files) > 10000:
        raise RunnerBlocked("SNAPSHOT_CHANGED_FILE_INVENTORY_INVALID")
    for item_path in changed_files:
        if not isinstance(item_path, str) or item_path not in seen:
            raise RunnerBlocked("SNAPSHOT_CHANGED_FILE_NOT_IN_INVENTORY")


def _extract_safe(archive: Path, manifest: JsonObject, destination: Path) -> None:
    expected = {str(item["path"]): item["blob"] for item in manifest["files"]}
    destination.mkdir(mode=0o700)
    payload = destination / "payload"
    # Extraction is performed by the unprivileged DEV/TEST actor; lock the
    # tree down only after every member and blob hash has been verified.
    payload.mkdir(mode=0o700)
    with tarfile.open(archive, mode="r:") as tar:
        members = tar.getmembers()
        actual: set[str] = set()
        for member in members:
            if member.name in {"payload", "payload/"}:
                continue
            rel = _relative_member(member.name)
            if member.isdir():
                if rel:
                    (payload / rel).mkdir(mode=0o700, parents=True, exist_ok=True)
                continue
            if not member.isfile() or member.issym() or member.islnk() or member.isdev():
                raise RunnerBlocked("SNAPSHOT_SPECIAL_FILE_DENIED")
            if rel in actual or rel not in expected:
                raise RunnerBlocked("SNAPSHOT_FILE_SET_MISMATCH")
            target = payload / rel
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise RunnerBlocked("SNAPSHOT_FILE_READ_FAILED")
            data = source.read()
            target.write_bytes(data)
            # Keep only the executable-bit classes from the signed archive.
            # Never carry setuid/setgid/sticky or archive write permissions.
            os.chmod(target, 0o444 | (stat.S_IMODE(member.mode) & 0o111))
            if _git_blob_sha(data) != expected[rel]:
                raise RunnerBlocked("SNAPSHOT_FILE_HASH_MISMATCH")
            actual.add(rel)
        if actual != set(expected):
            raise RunnerBlocked("SNAPSHOT_FILE_INVENTORY_MISMATCH")
    metadata = dict(manifest)
    metadata["staged_at_utc"] = _now()
    _json(destination / "snapshot.json", metadata, mode=0o444)
    _chmod_tree(
        destination, root_mode=0o555, dir_mode=0o555, file_mode=0o444,
        preserve_exec=True,
    )
    _chown_tree(destination, 0, 0)


def stage(archive_arg: str, manifest_arg: str) -> str:
    _ensure_root()
    archive = Path(archive_arg)
    manifest_path = Path(manifest_arg)
    if archive.is_symlink() or not archive.is_file() or archive.stat().st_size > 500 * 1024 * 1024:
        raise RunnerBlocked("SNAPSHOT_ARCHIVE_IDENTITY")
    manifest = _read_json(manifest_path)
    _validate_manifest(manifest)
    if _sha256(archive) != manifest["package_sha256"]:
        raise RunnerBlocked("SNAPSHOT_PACKAGE_HASH_MISMATCH")
    destination = STAGING / manifest["source_commit"]
    if destination.exists():
        existing = _read_json(destination / "snapshot.json")
        if (existing.get("package_sha256") == manifest["package_sha256"]
                and isinstance(existing.get("changed_files"), list)):
            return str(destination)
        destination = STAGING / (
            manifest["source_commit"] + ".compat-" + manifest["package_sha256"]
        )
        if destination.exists():
            existing = _read_json(destination / "snapshot.json")
            if existing.get("package_sha256") != manifest["package_sha256"]:
                raise RunnerBlocked("SNAPSHOT_COMPAT_ALREADY_STAGED_DIFFERENT_BYTES")
            return str(destination)
    temporary = STAGING / (manifest["source_commit"] + ".tmp-" + uuid4().hex[:10])
    try:
        _extract_safe(archive, manifest, temporary)
        temporary.rename(destination)
    finally:
        if temporary.exists():
            _remove_tree(temporary, STAGING)
    return str(destination)


def _staged_snapshot(snapshot: str) -> Path:
    if not SHA40.fullmatch(snapshot):
        raise RunnerBlocked("SNAPSHOT_COMMIT_INVALID")
    primary = STAGING / snapshot
    candidates = []
    if primary.is_dir() and not primary.is_symlink():
        candidates.append(primary)
    prefix = snapshot + ".compat-"
    for path in STAGING.iterdir():
        if path.name.startswith(prefix) and path.is_dir() and not path.is_symlink():
            candidates.append(path)
    valid = []
    for path in candidates:
        metadata = _read_json(path / "snapshot.json")
        try:
            _validate_manifest(metadata)
        except RunnerBlocked:
            continue
        if metadata.get("source_commit") == snapshot:
            valid.append(path)
    if primary in valid:
        return primary
    if len(valid) == 1:
        return valid[0]
    if not valid:
        raise RunnerBlocked("STAGED_SNAPSHOT_COMPATIBILITY_MISSING")
    raise RunnerBlocked("STAGED_SNAPSHOT_AMBIGUOUS")


def _copy_tree_without_venv(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_dir():
        raise RunnerBlocked("FIXTURE_SOURCE_INVALID")
    for item in source.iterdir():
        if item.name == ".venv":
            continue
        target = destination / item.name
        if item.is_symlink():
            raise RunnerBlocked("FIXTURE_SOURCE_SYMLINK")
        if item.is_dir():
            target.mkdir(mode=0o700)
            _copy_tree_without_venv(item, target)
        elif item.is_file():
            shutil.copyfile(item, target)
            source_mode = stat.S_IMODE(item.stat().st_mode)
            os.chmod(target, source_mode & 0o755)
        else:
            raise RunnerBlocked("FIXTURE_SOURCE_SPECIAL_FILE")


def _reconcile_fixture_modes(source: Path, destination: Path) -> None:
    """Repair only disposable-copy modes, never candidate bytes or links."""
    if source.is_symlink() or not source.is_dir() or destination.is_symlink():
        raise RunnerBlocked("FIXTURE_RECONCILIATION_ROOT_INVALID")
    for item in source.iterdir():
        if item.name == ".venv":
            continue
        target = destination / item.name
        if item.is_symlink() or target.is_symlink():
            raise RunnerBlocked("FIXTURE_RECONCILIATION_SYMLINK")
        if item.is_dir():
            if not target.is_dir():
                raise RunnerBlocked("FIXTURE_RECONCILIATION_DIRECTORY_MISSING")
            _reconcile_fixture_modes(item, target)
        elif item.is_file():
            if not target.is_file():
                raise RunnerBlocked("FIXTURE_RECONCILIATION_FILE_MISSING")
            os.chmod(target, stat.S_IMODE(item.stat().st_mode) & 0o755)
        else:
            raise RunnerBlocked("FIXTURE_SOURCE_SPECIAL_FILE")


def prepare_fixture() -> str:
    """Make a disposable fixture copy; never mutate registered P90 paths."""
    _ensure_root()
    destination = CANDIDATE_PARENT
    source = PROD_CANDIDATE / HISTORICAL
    receipt = PROD_CANDIDATE / "runs" / "20261217T061915Z_4a057d7e33.json"
    log = receipt.with_suffix(".preflight.log")
    subject = PROD_CANDIDATE / "runs" / SUBJECT_NAME
    for path in (source, receipt, log, subject):
        if path.is_symlink() or not path.exists():
            raise RunnerBlocked("FIXTURE_SOURCE_MISSING_OR_SYMLINK")
    marker = destination / HISTORICAL / "INSTALLED_COMMIT"
    if marker.exists():
        _reconcile_fixture_modes(source, destination / HISTORICAL)
        return str(destination)
    candidate = destination / HISTORICAL
    candidate.mkdir(mode=0o700)
    _copy_tree_without_venv(source, candidate)
    (candidate / ".venv").mkdir(mode=0o700)
    runs = destination / "runs"
    runs.mkdir(mode=0o700)
    for source_file in (receipt, log, subject):
        target = runs / source_file.name
        shutil.copyfile(source_file, target)
        os.chmod(target, 0o600 if source_file == subject else 0o640)
    _chown_tree(destination)
    if _sha256(runs / receipt.name) != PRIOR_RECEIPT:
        raise RunnerBlocked("FIXTURE_RECEIPT_HASH_MISMATCH")
    metadata = {
        "schema": 1, "kind": "DEV_TEST_FIXTURE", "candidate": HISTORICAL,
        "receipt_sha256": _sha256(runs / receipt.name),
        "log_sha256": _sha256(runs / log.name),
        "subject_sha256": _sha256(runs / subject.name),
        "source_candidate": str(source),
        "created_at_utc": _now(),
    }
    _json(destination / "fixture.json", metadata)
    _chown_tree(destination)
    return str(destination)


def _candidate_python() -> Path:
    python = CANDIDATE_PARENT / HISTORICAL / ".venv/bin/python"
    if not python.is_file():
        raise RunnerBlocked("CANDIDATE_VENV_MISSING")
    try:
        target = python.resolve(strict=True)
        info = target.stat()
    except OSError as exc:
        raise RunnerBlocked("CANDIDATE_VENV_TARGET_INVALID") from exc
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) & 0o022):
        raise RunnerBlocked("CANDIDATE_VENV_TARGET_IDENTITY_INVALID")
    probe = subprocess.run(
        _actor_command([str(python), "-c", "import psycopg; print(psycopg.__version__)"]),
        capture_output=True, text=True, check=False, timeout=30,
    )
    if probe.returncode:
        raise RunnerBlocked("CANDIDATE_VENV_IMPORT_FAILED")
    return python


def boundary_check() -> dict[str, object]:
    """Prove the privileged boundary without launching a test profile."""
    _root_only()
    system_python = _trusted_system_python()
    actor_probe = subprocess.run(
        _actor_command([
            str(system_python), "-c",
            "import os; print(f'{os.geteuid()}:{os.getegid()}')",
        ]), capture_output=True, text=True, check=False, timeout=30,
    )
    if actor_probe.returncode != 0 or actor_probe.stdout.strip() != f"{ACTOR}:{GROUP}":
        raise RunnerBlocked("ACTOR_BOUNDARY_NOT_PROVEN")
    candidate = CANDIDATE_PARENT / HISTORICAL / ".venv/bin/python"
    if not candidate.is_symlink() or not candidate.is_file():
        raise RunnerBlocked("CANDIDATE_VENV_SYMLINK_REQUIRED")
    target = candidate.resolve(strict=True)
    target_info = target.stat()
    if (not stat.S_ISREG(target_info.st_mode) or target_info.st_uid != 0
            or stat.S_IMODE(target_info.st_mode) & 0o022):
        raise RunnerBlocked("CANDIDATE_VENV_TARGET_IDENTITY_INVALID")
    tooling = TOOLING_VENV / "bin/python"
    tooling_identity = None
    if tooling.exists():
        if tooling.is_symlink() or not tooling.is_file():
            raise RunnerBlocked("TOOLING_VENV_IDENTITY_INVALID")
        tooling_info = tooling.stat()
        if tooling_info.st_uid != ACTOR or stat.S_IMODE(tooling_info.st_mode) & 0o022:
            raise RunnerBlocked("TOOLING_VENV_IDENTITY_INVALID")
        tooling_identity = {"uid": tooling_info.st_uid, "gid": tooling_info.st_gid}
    return {
        "trusted_system_python": str(system_python),
        "runuser": str(RUNUSER),
        "actor_probe": actor_probe.stdout.strip(),
        "candidate_python": str(candidate),
        "candidate_target": str(target),
        "candidate_target_uid": target_info.st_uid,
        "candidate_target_mode": stat.S_IMODE(target_info.st_mode),
        "tooling_python": str(tooling),
        "tooling_identity": tooling_identity,
        "root_execution_of_user_code": False,
    }


def _snapshot_manifest_sha_proven(manifest: JsonObject) -> bool:
    tooling = manifest.get("tooling")
    source_commit = manifest.get("source_commit")
    expected = tooling.get("snapshot_manifest_sha256") if isinstance(tooling, dict) else None
    if not isinstance(source_commit, str) or not isinstance(expected, str):
        return False
    try:
        staged = _staged_snapshot(source_commit)
        return (SHA64.fullmatch(expected) is not None
                and _sha256(staged / "snapshot.json") == expected)
    except (OSError, RunnerBlocked):
        return False


def _shared_tooling_identity(manifest: JsonObject) -> JsonObject | None:
    tooling = manifest.get("tooling")
    if not isinstance(tooling, dict):
        return None
    return {key: value for key, value in tooling.items()
            if key != "snapshot_manifest_sha256"}


def _prior_gate_proven(manifest: JsonObject) -> bool:
    prior_run_id = manifest.get("prior_run_id")
    if not isinstance(prior_run_id, str):
        return False
    try:
        _safe_run_id(prior_run_id)
        prior_dir = RUNS / prior_run_id
        prior_manifest = _read_json(prior_dir / "manifest.json")
        receipt_path = prior_dir / "receipt.json"
        receipt = _read_json(receipt_path)
    except RunnerBlocked:
        return False
    if prior_dir.is_symlink() or receipt_path.is_symlink():
        return False
    prior_plan = prior_manifest.get("control_plan")
    current_plan = manifest.get("control_plan")
    if (
        not isinstance(prior_plan, dict) or not isinstance(current_plan, dict)
        or prior_plan.get("id") != CONTROL_PLAN_ID
        or current_plan.get("id") != CONTROL_PLAN_ID
        or prior_plan.get("role") != "baseline"
        or current_plan.get("role") != "fix"
        or prior_plan.get("source_commit") != prior_manifest.get("source_commit")
        or current_plan.get("source_commit") != manifest.get("source_commit")
        or prior_manifest.get("source_commit") == manifest.get("source_commit")
    ):
        return False
    if (not _snapshot_manifest_sha_proven(prior_manifest)
            or not _snapshot_manifest_sha_proven(manifest)
            or _shared_tooling_identity(prior_manifest) != _shared_tooling_identity(manifest)):
        return False
    if (prior_manifest.get("profile") != "codex002-baseline"
            or prior_manifest.get("state") != "CONTROL_PASS"
            or prior_manifest.get("reviewed_main") != manifest.get("reviewed_main")
            or prior_manifest.get("receipt_sha256") != _sha256(receipt_path)):
        return False
    if (receipt.get("state") != "CONTROL_PASS"
            or receipt.get("profile") != "codex002-baseline"
            or receipt.get("source_commit") != prior_manifest.get("source_commit")
            or receipt.get("reviewed_main") != manifest.get("reviewed_main")
            or receipt.get("actual_failure") != "CANDIDATE_PRIOR_RECEIPT_IDENTITY"
            or receipt.get("control_plan") != prior_plan):
        return False
    for key in ("candidate_commit", "reviewed_main", "prior_receipt_sha256", "fixture"):
        if key == "candidate_commit":
            if receipt.get(key) != HISTORICAL:
                return False
        elif key == "reviewed_main" or key == "prior_receipt_sha256":
            if prior_manifest.get(key) != manifest.get(key):
                return False
        elif prior_manifest.get(key) != manifest.get(key):
            return False
    log_value = receipt.get("log")
    if not isinstance(log_value, str):
        return False
    log = Path(log_value)
    if log != prior_dir / "runner.log":
        return False
    if log.is_symlink() or not log.is_file() or receipt.get("log_sha256") != _sha256(log):
        return False
    return "CANDIDATE_PRIOR_RECEIPT_IDENTITY" in log.read_text(
        encoding="utf-8", errors="replace"
    )


def _resources() -> dict[str, int]:
    usage = shutil.disk_usage(Path("/data/cripta"))
    available = 0
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                available = int(line.split()[1]) * 1024
                break
    except (OSError, ValueError, IndexError):
        available = 0
    return {
        "disk_free_bytes": usage.free,
        "disk_used_bytes": usage.used,
        "memory_available_bytes": available,
    }


def _verify_reviewed_source(reviewed_main: str) -> None:
    if not SHA40.fullmatch(reviewed_main):
        raise RunnerBlocked("REVIEWED_MAIN_INVALID")
    try:
        head = subprocess.check_output(
            _actor_command(["git", "-C", str(REVIEWED_SOURCE), "rev-parse", "HEAD"]),
            text=True, stderr=subprocess.STDOUT, timeout=20,
        ).strip()
        dirty = subprocess.check_output(
            _actor_command(["git", "-C", str(REVIEWED_SOURCE), "status", "--porcelain=v1"]),
            text=True, stderr=subprocess.STDOUT, timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RunnerBlocked("REVIEWED_SOURCE_UNAVAILABLE") from exc
    if head != reviewed_main or dirty:
        raise RunnerBlocked("REVIEWED_SOURCE_SHA_OR_CLEAN_MISMATCH")


def _locked_requirements(lockfile: Path) -> list[str]:
    try:
        lock = tomllib.loads(lockfile.read_text(encoding="utf-8"))
        packages = {item["name"]: item for item in lock["package"]}
    except (OSError, KeyError, TypeError, ValueError, tomllib.TOMLDecodeError) as exc:
        raise RunnerBlocked("TOOLING_LOCK_INVALID") from exc
    seen: set[str] = set()
    pending = list(TOOLING_PACKAGES)
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        package = packages.get(name)
        if not isinstance(package, dict) or not isinstance(package.get("version"), str):
            raise RunnerBlocked("TOOLING_LOCK_PACKAGE_MISSING:" + name)
        seen.add(name)
        for dependency in package.get("dependencies", []):
            if not isinstance(dependency, dict):
                continue
            marker = dependency.get("marker")
            if isinstance(marker, str) and not _lock_marker_applies(marker):
                continue
            dependency_name = dependency.get("name")
            if isinstance(dependency_name, str):
                pending.append(dependency_name)
    return [name + "==" + packages[name]["version"] for name in sorted(seen)]


def _lock_marker_applies(marker: str) -> bool:
    environment = {
        "platform_machine": platform.machine().lower(),
        "platform_python_implementation": platform.python_implementation(),
        "sys_platform": sys.platform,
    }
    normalized = marker.replace(" ", "")
    known = {
        "platform_python_implementation!='PyPy'":
            environment["platform_python_implementation"] != "PyPy",
        "sys_platform=='win32'": environment["sys_platform"] == "win32",
        "sys_platform=='linux'": environment["sys_platform"] == "linux",
        "platform_machine=='AMD64'": environment["platform_machine"] == "amd64",
        "platform_machine=='WIN32'": environment["platform_machine"] == "win32",
        "platform_machine=='aarch64'": environment["platform_machine"] == "aarch64",
        "platform_machine=='amd64'": environment["platform_machine"] == "amd64",
        "platform_machine=='ppc64le'": environment["platform_machine"] == "ppc64le",
        "platform_machine=='win32'": environment["platform_machine"] == "win32",
        "platform_machine=='x86_64'": environment["platform_machine"] == "x86_64",
    }
    if normalized in known:
        return known[normalized]
    if " or " in marker:
        return any(_lock_marker_applies(part) for part in marker.split(" or "))
    raise RunnerBlocked("TOOLING_LOCK_MARKER_UNSUPPORTED:" + marker)


def _tooling_identity(requirements: list[str]) -> JsonObject:
    python = TOOLING_VENV / "bin/python"
    if not python.is_file() or python.is_symlink():
        raise RunnerBlocked("TOOLING_VENV_MISSING")
    try:
        info = python.stat()
    except OSError as exc:
        raise RunnerBlocked("TOOLING_VENV_MISSING") from exc
    if info.st_uid != ACTOR or stat.S_IMODE(info.st_mode) & 0o022:
        raise RunnerBlocked("TOOLING_VENV_IDENTITY_INVALID")
    names = tuple(item.split("==", 1)[0] for item in requirements)
    probe = subprocess.run(
        _actor_command([str(python), "-c", (
            "import importlib.metadata as m, json, os, sys; "
            "names=" + repr(names) + "; "
            "print(json.dumps({'python':sys.executable,'version':sys.version,'packages':"
            "{n:m.version(n) for n in names},'uid':os.geteuid(),'gid':os.getegid()}))"
        )]), capture_output=True, text=True, check=False, timeout=30,
    )
    if probe.returncode:
        raise RunnerBlocked("TOOLING_PROBE_FAILED")
    try:
        identity = json.loads(probe.stdout)
    except ValueError as exc:
        raise RunnerBlocked("TOOLING_PROBE_INVALID") from exc
    if (not isinstance(identity, dict) or not isinstance(identity.get("packages"), dict)
            or identity.get("uid") != ACTOR or identity.get("gid") != GROUP):
        raise RunnerBlocked("TOOLING_PROBE_INVALID")
    expected = dict(item.split("==", 1) for item in requirements)
    missing = [name for name in expected if name not in identity["packages"]]
    if missing:
        raise RunnerBlocked("TOOLING_DEPENDENCY_MISSING:" + ",".join(missing))
    mismatched = [
        name for name, version in expected.items()
        if identity["packages"].get(name) != version
    ]
    if mismatched:
        raise RunnerBlocked("TOOLING_DEPENDENCY_VERSION_MISMATCH:" + ",".join(mismatched))
    return identity


def _prepare_tooling(payload: Path) -> JsonObject:
    """Build the locked DEV/TEST venv outside the tested child process."""
    _root_only()
    lockfile = payload / "uv.lock"
    if not lockfile.is_file() or lockfile.is_symlink():
        raise RunnerBlocked("TOOLING_LOCK_MISSING")
    lock_sha = _sha256(lockfile)
    requirements = _locked_requirements(lockfile)
    marker = ROOT / "tooling-identity.json"
    if TOOLING_VENV.is_dir() and marker.is_file():
        try:
            existing = _read_json(marker)
        except RunnerBlocked:
            existing = {}
        if (existing.get("lock_sha256") == lock_sha
                and existing.get("requirements") == requirements):
            identity = _tooling_identity(requirements)
            identity["lock_sha256"] = lock_sha
            identity["requirements"] = requirements
            return identity
    temporary = ROOT / ("tooling-venv.tmp-" + uuid4().hex[:10])
    if temporary.exists():
        _remove_tree(temporary, ROOT)
    try:
        result = subprocess.run(
            _actor_command([
                str(_trusted_system_python()), "-m", "venv", "--copies", str(temporary),
            ]),
            capture_output=True, text=True, check=False, timeout=120,
        )
        if result.returncode:
            raise RunnerBlocked("TOOLING_VENV_CREATE_FAILED")
        pip = temporary / "bin/pip"
        result = subprocess.run(
            _actor_command([
                str(pip), "install", "--no-index", "--find-links", str(WHEELHOUSE),
                "--disable-pip-version-check", "--no-deps", *requirements,
            ]),
            capture_output=True, text=True, check=False, timeout=600,
        )
        if result.returncode:
            raise RunnerBlocked("TOOLING_DEPENDENCY_INSTALL_FAILED")
        if TOOLING_VENV.exists():
            _remove_tree(TOOLING_VENV, ROOT)
        temporary.rename(TOOLING_VENV)
        identity = _tooling_identity(requirements)
        identity["lock_sha256"] = lock_sha
        identity["requirements"] = requirements
        _json(marker, identity, mode=0o640)
        _chown(marker, ACTOR, GROUP)
        return identity
    finally:
        if temporary.exists():
            _remove_tree(temporary, ROOT)


def _target_paths(target: str | None) -> list[str]:
    if target is None or target not in TARGETS:
        raise RunnerBlocked("TARGET_NOT_ALLOWLISTED")
    return list(TARGETS[target])


def _selected_paths(profile: str, metadata: JsonObject, target: str | None) -> list[str]:
    changed = metadata.get("changed_files")
    inventory = {str(item["path"]) for item in metadata.get("files", [])}
    if not isinstance(changed, list) or any(not isinstance(path, str) for path in changed):
        raise RunnerBlocked("SNAPSHOT_CHANGED_FILE_INVENTORY_INVALID")
    changed_paths = [path for path in changed if path in inventory]
    if profile == "ruff":
        return [
            path for path in changed_paths
            if path.endswith(".py")
            and (path.startswith("operations/infrastructure/") or path.startswith("tests/"))
        ]
    if profile == "mypy":
        return [path for path in changed_paths
                if path.endswith(".py") and path.startswith("operations/infrastructure/")]
    if profile == "pytest-targeted":
        paths = _target_paths(target)
        if any(path.split("::", 1)[0] not in inventory for path in paths):
            raise RunnerBlocked("TARGET_NOT_IN_SNAPSHOT")
        return paths
    return []


def _isolation_probe(run_dir: Path, payload: Path) -> JsonObject:
    result: JsonObject = {"uid": _geteuid(), "gid": _getegid()}
    if _geteuid() != ACTOR:
        raise RunnerBlocked("ISOLATION_UID_MISMATCH")
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    except OSError as exc:
        result["external_network_socket_blocked"] = True
        result["external_network_errno"] = exc.errno
    else:
        sock.close()
        raise RunnerBlocked("ISOLATION_EXTERNAL_NETWORK_SOCKET_ALLOWED")
    try:
        with (payload / "pyproject.toml").open("ab"):
            pass
    except OSError:
        result["snapshot_write_blocked"] = True
    else:
        raise RunnerBlocked("ISOLATION_SNAPSHOT_WRITE_ALLOWED")
    try:
        list(Path("/srv/cripta/runtime").iterdir())
    except OSError as exc:
        result["production_runtime_blocked"] = True
        result["production_runtime_errno"] = exc.errno
    else:
        raise RunnerBlocked("ISOLATION_PRODUCTION_RUNTIME_VISIBLE")
    forbidden = [
        key for key in os.environ
        if any(token in key.upper() for token in ("SECRET", "TOKEN", "PASSWORD"))
    ]
    if forbidden:
        raise RunnerBlocked("ISOLATION_SECRET_ENV_PRESENT")
    result["clean_environment"] = True
    result["run_dir"] = str(run_dir)
    return result


def _systemd_properties(run_dir: Path) -> list[str]:
    sandbox_root = Path("/data/cripta/research/devtest/dev-env-001")
    sandbox_run = sandbox_root / "runs" / run_dir.name
    return [
        "NoNewPrivileges=yes", "PrivateTmp=yes", "PrivateNetwork=yes",
        "ProtectSystem=strict", "ProtectHome=yes", "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes", "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes", "LockPersonality=yes", "RestrictNamespaces=yes",
        "RestrictAddressFamilies=AF_UNIX", "CapabilityBoundingSet=",
        "AmbientCapabilities=", "ProtectProc=invisible", "MemoryMax=1G",
        "CPUQuota=100%", "TasksMax=256", "LimitNOFILE=1024",
        "TimeoutStartSec=900", "TimeoutStopSec=30", "UMask=0077",
        "WorkingDirectory=" + str(sandbox_run),
        "BindPaths=" + str(_SANDBOX_SOURCE) + ":/data/cripta/research",
        "ReadOnlyPaths=" + str(sandbox_run / "payload"),
        "ReadOnlyPaths=" + str(sandbox_root / "tooling-venv"),
        "ReadOnlyPaths=" + str(sandbox_root / "wheelhouse"),
        "InaccessiblePaths=" + " ".join((
            "/var/lib/cripta", "/srv/cripta/runtime", "/var/lib/postgresql",
            "/etc/ssh", "/home", "/root",
        )),
    ]


def launch(
    profile: str,
    snapshot: str,
    reviewed_main: str,
    owner_id: str | None = None,
    target: str | None = None,
    prior_run_id: str | None = None,
) -> str:
    _ensure_root()
    if profile not in PROFILES:
        raise RunnerBlocked("PROFILE_NOT_ALLOWLISTED")
    if profile == "codex002-fix":
        if not isinstance(prior_run_id, str):
            raise RunnerBlocked("PRIOR_RUN_REQUIRED")
        _safe_run_id(prior_run_id)
    elif prior_run_id is not None:
        raise RunnerBlocked("PRIOR_RUN_NOT_ALLOWED")
    if not SHA40.fullmatch(snapshot):
        raise RunnerBlocked("SNAPSHOT_COMMIT_INVALID")
    _verify_reviewed_source(reviewed_main)
    if PROFILES[profile].get("target_required"):
        _target_paths(target)
    elif target is not None:
        raise RunnerBlocked("TARGET_NOT_ALLOWED_FOR_PROFILE")
    staged = _staged_snapshot(snapshot)
    metadata = _read_json(staged / "snapshot.json")
    if metadata.get("source_commit") != snapshot:
        raise RunnerBlocked("STAGED_SNAPSHOT_IDENTITY")
    child_script = None
    if TRUSTED_CHILD_SCRIPT is not None:
        child_script = Path(TRUSTED_CHILD_SCRIPT)
        try:
            info = child_script.lstat()
        except OSError as exc:
            raise RunnerBlocked("REVIEWED_CHILD_SCRIPT_UNAVAILABLE") from exc
        if (
            child_script.is_symlink() or child_script.resolve() != child_script
            or not child_script.is_relative_to((staged / "payload").resolve())
            or not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) & 0o022
        ):
            raise RunnerBlocked("REVIEWED_CHILD_SCRIPT_IDENTITY")
    selected_paths = _selected_paths(profile, metadata, target)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:10]
    run_dir = RUNS / run_id
    unit = _unit_name(run_id)
    owner = _owner_id(owner_id)
    _acquire_lock(run_id, owner)
    try:
        resources = _resource_gate()
        fixture_path = Path(prepare_fixture())
        tooling = _prepare_tooling(staged / "payload")
        if PROFILES[profile]["kind"] == "pg16":
            _candidate_python()
        run_dir.mkdir(mode=0o700)
        (run_dir / "payload").mkdir(mode=0o700)
        (run_dir / "tmp").mkdir(mode=0o700)
        shutil.copytree(staged / "payload", run_dir / "payload", dirs_exist_ok=True)
        _chmod_tree(
            run_dir / "payload", root_mode=0o700, dir_mode=0o555, file_mode=0o444,
            preserve_exec=True,
        )
    except BaseException:
        _release_lock(run_id)
        if run_dir.exists():
            _remove_tree(run_dir, RUNS)
        raise
    manifest = {
        "schema": 1, "kind": "DEV_TEST", "state": "LAUNCHING",
        "run_id": run_id, "profile": profile, "source_commit": snapshot,
        "source_tree": metadata["source_tree"],
        "actor": {"uid": ACTOR, "gid": GROUP}, "hostname": platform.node(),
        "started_at_utc": _now(), "owner_id": owner, "expected_candidate": HISTORICAL,
        "reviewed_main": reviewed_main, "prior_receipt_sha256": PRIOR_RECEIPT,
        "target": target, "target_paths": _target_paths(target) if target else [],
        "selected_paths": selected_paths,
        "prior_run_id": prior_run_id,
        "fixture": {
            "path": str(fixture_path / "fixture.json"),
            "sha256": _sha256(fixture_path / "fixture.json"),
        },
        "control_plan": (
            {
                "id": CONTROL_PLAN_ID,
                "role": "baseline" if profile == "codex002-baseline" else "fix",
                "source_commit": snapshot,
            }
            if profile in {"codex002-baseline", "codex002-fix"} else None
        ),
        "systemd_unit": unit,
        "resource_before": resources, "paths": {
            "run": str(run_dir), "payload": str(run_dir / "payload"),
            "candidate_fixture": str(CANDIDATE_PARENT), "pg16": str(PGROOT),
            "wheelhouse": str(WHEELHOUSE),
        },
        "limits": {"cpu_quota": "100%", "memory_max": "1G", "timeout_seconds": 900},
        "tooling": {"name": "cripta-devtest-launcher", "schema": 2,
                    "runner": "operations/infrastructure/dev_test_runner.py",
                    "snapshot_manifest_sha256": _sha256(staged / "snapshot.json"),
                    "venv": tooling},
    }
    _json(run_dir / "manifest.json", manifest)
    _chown_tree(run_dir)
    command = [
        "systemd-run", "--system", "--no-block", "--collect", "--unit=" + unit,
        "--uid=" + str(ACTOR), "--gid=" + str(GROUP),
    ]
    for prop in _systemd_properties(run_dir):
        command.append("--property=" + prop)
    command.extend((
        "--setenv=DEV_TEST_SANDBOX_ROOT=/data/cripta/research/devtest/dev-env-001",
        "--setenv=DEV_TEST_SANDBOX_PGROOT=" + str(PROD_PG),
        # The sandbox bind maps the host disposable tree to this in-sandbox
        # path; never expose the host-only path to the actor child.
        "--setenv=DEV_TEST_SANDBOX_CANDIDATE=" + str(PROD_CANDIDATE),
        "--setenv=P90_CANDIDATE_ROOT=" + str(PROD_CANDIDATE),
        "--setenv=DEV_TEST_REVIEWED_TOOLING_ROOT=/data/cripta/research/worktrees/devtest-reviewed-tooling",
        "--setenv=DEV_TEST_SANDBOX_WHEELHOUSE=/data/cripta/research/devtest/dev-env-001/wheelhouse",
        "--setenv=DEV_TEST_SANDBOX_TOOLING_VENV=/data/cripta/research/devtest/dev-env-001/tooling-venv",
        "--setenv=DEV_TEST_TRUSTED_LAUNCHER=" + str(TRUSTED_CHILD),
    ))
    child_command = [str(TRUSTED_CHILD)]
    if child_script is not None:
        child_command.append(str(child_script))
    command.extend((*child_command, "child", "--run-id", run_id))
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
    if result.returncode:
        manifest["state"] = "LAUNCH_FAILED"
        manifest["launch_output"] = (result.stdout + result.stderr)[-2000:]
        _json(run_dir / "manifest.json", manifest)
        _release_lock(run_id)
        raise RunnerBlocked("SYSTEMD_LAUNCH_FAILED")
    return run_id


def _candidate_command(
    payload: Path,
    profile: str,
    reviewed_main: str,
    target: str | None = None,
    run_dir: Path | None = None,
    selected_paths: list[str] | None = None,
    reviewed_runner_commit: str | None = None,
) -> list[str]:
    if PROFILES[profile]["kind"] == "pg16":
        candidate = PROD_CANDIDATE / HISTORICAL
        return [
            str(candidate / ".venv/bin/python"),
            str(candidate / "operations/infrastructure/p90_causal_pg16_testenv.py"),
            "--candidate-archive", "--expected-commit", HISTORICAL,
        ]
    if PROFILES[profile]["kind"] == "source_profile":
        command = list(PROFILES[profile]["command"])
        if profile in {"ruff", "mypy"}:
            paths = selected_paths or []
            if not paths:
                raise RunnerBlocked("EMPTY_SCOPE_NOT_EXECUTABLE")
            command.extend(paths)
        if run_dir is not None and "pytest" in command:
            command.extend(("-o", "cache_dir=" + str(run_dir / "cache" / "pytest")))
        if profile == "pytest-targeted":
            command.extend(_target_paths(target))
        return [str(TOOLING_VENV / "bin/python"), *command]
    command = [
        str(TOOLING_VENV / "bin/python"),
        str(payload / "operations/infrastructure/p90_causal_candidate_archive_865.py"),
        "--expected-commit", HISTORICAL, "--reviewed-main", reviewed_main,
        "--existing-receipt", PRIOR_RECEIPT,
        "--directed-subject", str(CANDIDATE_PARENT / "runs" / SUBJECT_NAME),
    ]
    reviewed_root = os.environ.get("DEV_TEST_REVIEWED_TOOLING_ROOT")
    if reviewed_root and reviewed_runner_commit is not None:
        if not SHA40.fullmatch(reviewed_runner_commit):
            raise RunnerBlocked("REVIEWED_TOOLING_COMMIT_INVALID")
        command.extend((
            "--reviewed-source-root", reviewed_root,
            "--reviewed-runner-commit", reviewed_runner_commit,
        ))
    return command


def child(run_id: str) -> int:
    _actor_only()
    _safe_run_id(run_id)
    run_dir = RUNS / run_id
    manifest_path = run_dir / "manifest.json"
    manifest = _read_json(manifest_path)
    profile = manifest.get("profile")
    if profile not in PROFILES:
        raise RunnerBlocked("PROFILE_NOT_ALLOWLISTED")
    payload = run_dir / "payload"
    _private_dir(run_dir, create=False)
    probe = _isolation_probe(run_dir, payload)
    _json(run_dir / "isolation.json", probe)
    started = _now()
    log = run_dir / "runner.log"
    reviewed_main = manifest.get("reviewed_main")
    if not isinstance(reviewed_main, str):
        raise RunnerBlocked("REVIEWED_MAIN_MISSING")
    target = manifest.get("target")
    selected_paths = manifest.get("selected_paths")
    if (not isinstance(selected_paths, list)
            or any(not isinstance(path, str) for path in selected_paths)):
        raise RunnerBlocked("SNAPSHOT_SELECTED_PATHS_INVALID")
    prior_gate_proven = False
    if profile == "codex002-fix":
        prior_gate_proven = _prior_gate_proven(manifest)
        if not prior_gate_proven:
            log.write_text("DEV_TEST=FAIL:PRIOR_GATE_NOT_PROVEN\n", encoding="utf-8")
            receipt = {
                "schema": 1, "kind": "DEV_TEST_RECEIPT", "state": "FAIL",
                "run_id": run_id, "profile": profile,
                "source_commit": manifest["source_commit"],
                "source_tree": manifest["source_tree"], "candidate_commit": HISTORICAL,
                "reviewed_main": manifest["reviewed_main"],
                "actor": {"uid": ACTOR, "gid": GROUP},
                "hostname": manifest["hostname"], "started_at_utc": started,
                "finished_at_utc": _now(), "exit_code": 2,
                "actual_failure": None, "expected_failure": None,
                "reason": "PRIOR_GATE_NOT_PROVEN",
                "progress_failure": PROFILES[profile].get("progress_failure"),
                "command": [], "cwd": str(payload), "environment_keys": [],
                "pythonpath": [], "isolation": probe, "log": str(log),
                "prior_run_id": manifest.get("prior_run_id"), "prior_gate_proven": False,
                "control_plan": manifest.get("control_plan"),
                "tooling": manifest.get("tooling"), "resource_before": manifest["resource_before"],
                "log_sha256": _sha256(log), "resource_after": _resources(),
                "production_mutation": False, "release_evidence": False,
            }
            _json(run_dir / "receipt.json", receipt)
            manifest.update({
                "state": "FAIL", "finished_at_utc": receipt["finished_at_utc"],
                "exit_code": 2, "receipt_sha256": _sha256(run_dir / "receipt.json"),
            })
            _json(manifest_path, manifest)
            _release_lock(run_id)
            return 2
    if profile in {"ruff", "mypy"} and not selected_paths:
        log.write_text("DEV_TEST=SKIPPED_EMPTY_SCOPE\n", encoding="utf-8")
        receipt = {
            "schema": 1, "kind": "DEV_TEST_RECEIPT", "state": "SKIPPED_EMPTY_SCOPE",
            "run_id": run_id, "profile": profile,
            "source_commit": manifest["source_commit"], "source_tree": manifest["source_tree"],
            "candidate_commit": HISTORICAL, "reviewed_main": manifest["reviewed_main"],
            "actor": {"uid": ACTOR, "gid": GROUP}, "hostname": manifest["hostname"],
            "started_at_utc": started, "finished_at_utc": _now(), "exit_code": None,
            "actual_failure": None, "expected_failure": None,
            "reason": "NO_VALIDATED_CHANGED_PYTHON_SCOPE", "progress_failure": None,
            "prior_run_id": manifest.get("prior_run_id"), "prior_gate_proven": prior_gate_proven,
            "control_plan": manifest.get("control_plan"),
            "command": [], "cwd": str(payload), "environment_keys": [], "pythonpath": [],
            "isolation": probe, "log": str(log), "tooling": manifest.get("tooling"),
            "resource_before": manifest["resource_before"], "log_sha256": _sha256(log),
            "resource_after": _resources(), "production_mutation": False,
            "release_evidence": False,
        }
        _json(run_dir / "receipt.json", receipt)
        manifest.update({
            "state": "SKIPPED_EMPTY_SCOPE", "finished_at_utc": receipt["finished_at_utc"],
            "exit_code": None, "receipt_sha256": _sha256(run_dir / "receipt.json"),
        })
        _json(manifest_path, manifest)
        _release_lock(run_id)
        return 3
    command = _candidate_command(
        payload, profile, reviewed_main, target, run_dir, selected_paths,
        manifest["source_commit"],
    )
    env = {
        "PATH": str(TOOLING_VENV / "bin") + ":/usr/bin:/bin", "HOME": str(run_dir / "home"),
        "TMPDIR": str(run_dir / "tmp"), "LANG": "C", "LC_ALL": "C",
        "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_OPTIONAL_LOCKS": "0", "PIP_NO_INDEX": "1",
        "PIP_FIND_LINKS": str(WHEELHOUSE), "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PYTHONPYCACHEPREFIX": str(run_dir / "pycache"),
        "PYTHONPATH": os.pathsep.join((str(payload), str(payload / "src"),
                                        str(payload / "operations" / "infrastructure"))),
        "RUFF_CACHE_DIR": str(run_dir / "cache" / "ruff"),
        "MYPY_CACHE_DIR": str(run_dir / "cache" / "mypy"),
        "XDG_CACHE_HOME": str(run_dir / "cache"),
    }
    reviewed_tooling_root = os.environ.get("DEV_TEST_REVIEWED_TOOLING_ROOT")
    if reviewed_tooling_root:
        env["DEV_TEST_REVIEWED_TOOLING_ROOT"] = reviewed_tooling_root
    (run_dir / "home").mkdir(mode=0o700, exist_ok=True)
    (run_dir / "cache").mkdir(mode=0o700, exist_ok=True)
    manifest["state"] = "RUNNING"
    manifest["pythonpath"] = [item for item in env["PYTHONPATH"].split(os.pathsep)]
    _json(manifest_path, manifest)
    timed_out = False
    try:
        (run_dir / "pycache").mkdir(mode=0o700, exist_ok=True)
        with log.open("wb") as stream:
            result = subprocess.run(
                command, cwd=payload, env=env, stdout=stream, stderr=subprocess.STDOUT,
                check=False, timeout=manifest.get("limits", {}).get("timeout_seconds", 900),
            )
    except subprocess.TimeoutExpired:
        timed_out = True
        result = subprocess.CompletedProcess(command, 124)
        log.open("ab").write(b"DEV_TEST_TIMEOUT=FAIL:RUNNER_TIMEOUT\n")
    output = log.read_text(encoding="utf-8", errors="replace")
    if _read_json(manifest_path).get("state") == "CANCELLED":
        _release_lock(run_id)
        return 2
    reason = "RUNNER_TIMEOUT" if timed_out else ""
    if timed_out:
        state, actual_failure = "TIMEOUT", None
    else:
        try:
            state, actual_failure, reason = _classify_control(
                profile, result.returncode, output,
                prior_gate_proven=prior_gate_proven,
            )
        except RunnerBlocked as exc:
            state, actual_failure, reason = "FAIL", None, str(exc)
    receipt = {
        "schema": 1, "kind": "DEV_TEST_RECEIPT", "state": state,
        "run_id": run_id, "profile": profile, "source_commit": manifest["source_commit"],
        "source_tree": manifest["source_tree"], "candidate_commit": HISTORICAL,
        "reviewed_main": manifest["reviewed_main"], "actor": {"uid": ACTOR, "gid": GROUP},
        "hostname": manifest["hostname"], "started_at_utc": started,
        "finished_at_utc": _now(), "exit_code": result.returncode,
        "actual_failure": actual_failure,
        "expected_failure": PROFILES[profile].get("expected_failure"),
        "reason": reason,
        "progress_failure": PROFILES[profile].get("progress_failure"),
        "prior_run_id": manifest.get("prior_run_id"),
        "prior_gate_proven": prior_gate_proven,
        "control_plan": manifest.get("control_plan"),
        "command": command, "cwd": str(payload), "environment_keys": sorted(env),
        "pythonpath": manifest["pythonpath"], "isolation": probe, "log": str(log),
        "tooling": manifest.get("tooling"), "resource_before": manifest["resource_before"],
        "log_sha256": _sha256(log), "resource_after": _resources(),
        "production_mutation": False, "release_evidence": False,
    }
    _json(run_dir / "receipt.json", receipt)
    manifest.update({
        "state": state,
        "finished_at_utc": receipt["finished_at_utc"],
        "exit_code": result.returncode,
        "receipt_sha256": _sha256(run_dir / "receipt.json"),
    })
    _json(manifest_path, manifest)
    _release_lock(run_id)
    return 0 if state in {"CONTROL_PASS", "PASS"} else 2


def status(run_id: str) -> JsonObject:
    _safe_run_id(run_id)
    run_dir = RUNS / run_id
    result: JsonObject = {"run_id": run_id, "path": str(run_dir)}
    for name in ("manifest.json", "isolation.json", "receipt.json"):
        path = run_dir / name
        if path.is_file():
            result[name.removesuffix(".json")] = _read_json(path)
    manifest = result.get("manifest")
    if isinstance(manifest, dict):
        unit = manifest.get("systemd_unit")
        if isinstance(unit, str) and unit == _unit_name(run_id):
            try:
                probe = subprocess.run(
                    ["systemctl", "show", unit,
                     "--property=ActiveState,SubState,Result", "--value"],
                    capture_output=True, text=True, check=False, timeout=5,
                )
                result["unit_status"] = {
                    "returncode": probe.returncode,
                    "output": probe.stdout[-500:] if probe.returncode == 0 else "UNKNOWN",
                }
            except (OSError, subprocess.SubprocessError):
                result["unit_status"] = {"returncode": None, "output": "UNKNOWN"}
        else:
            result["unit_status"] = {"returncode": None, "output": "INVALID"}
        result["reconciliation"] = (
            "TERMINAL_RECEIPT_PRESENT" if "receipt" in result else "RECONCILE_BEFORE_RETRY"
        )
    return result


def _owned_manifest(run_id: str, owner_id: str) -> tuple[Path, JsonObject]:
    _root_only()
    _safe_run_id(run_id)
    owner = _owner_id(owner_id)
    if owner != _caller_owner_id():
        raise RunnerBlocked("RUN_OWNER_MISMATCH")
    run_dir = RUNS / run_id
    if run_dir.is_symlink() or not run_dir.is_dir():
        raise RunnerBlocked("RUN_NOT_FOUND")
    manifest = _read_json(run_dir / "manifest.json")
    if manifest.get("run_id") != run_id or manifest.get("owner_id") != owner:
        raise RunnerBlocked("RUN_OWNER_MISMATCH")
    return run_dir, manifest


def _wait_unit_stopped(unit: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        probe = subprocess.run(
            ["systemctl", "show", unit, "--property=ActiveState", "--value"],
            capture_output=True, text=True, check=False, timeout=5,
        )
        state = probe.stdout.strip()
        if probe.returncode != 0 or state in {"inactive", "failed", "dead"}:
            return
        time.sleep(0.25)
    raise RunnerBlocked("RUN_CANCEL_UNCONFIRMED")


def cancel(run_id: str, owner_id: str) -> None:
    run_dir, manifest = _owned_manifest(run_id, owner_id)
    if manifest.get("state") in TERMINAL_STATES:
        return
    unit = manifest.get("systemd_unit")
    if not isinstance(unit, str) or unit != _unit_name(run_id):
        raise RunnerBlocked("RUN_UNIT_INVALID")
    result = subprocess.run(["systemctl", "stop", unit], capture_output=True,
                            text=True, check=False, timeout=30)
    if result.returncode:
        raise RunnerBlocked("RUN_CANCEL_FAILED")
    _wait_unit_stopped(unit)
    current = _read_json(run_dir / "manifest.json")
    if current.get("state") not in TERMINAL_STATES:
        current.update({"state": "CANCELLED", "cancelled_at_utc": _now(),
                        "cancel_exit_code": result.returncode})
        _json(run_dir / "manifest.json", current)
        if not (run_dir / "receipt.json").is_file():
            _json(run_dir / "receipt.json", {
                "schema": 1, "kind": "DEV_TEST_RECEIPT", "state": "CANCELLED",
                "run_id": run_id, "profile": current.get("profile"),
                "source_commit": current.get("source_commit"),
                "source_tree": current.get("source_tree"),
                "reviewed_main": current.get("reviewed_main"),
                "actor": {"uid": ACTOR, "gid": GROUP}, "exit_code": 143,
                "reason": "OWNER_CANCELLED", "production_mutation": False,
                "release_evidence": False,
            })
        manifest = current
    _json(run_dir / "manifest.json", manifest)
    _release_lock(run_id)


def cleanup(run_id: str, owner_id: str) -> None:
    run_dir, manifest = _owned_manifest(run_id, owner_id)
    if manifest.get("state") not in TERMINAL_STATES:
        raise RunnerBlocked("RUN_NOT_TERMINAL")
    if (run_dir / "receipt.json").is_file() is False and manifest.get("state") != "CANCELLED":
        raise RunnerBlocked("RUN_RECEIPT_REQUIRED")
    _release_lock(run_id)
    if LOCK.exists():
        raise RunnerBlocked("RUN_LOCK_HELD")
    _remove_tree(run_dir, RUNS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    stage_parser = sub.add_parser("stage")
    stage_parser.add_argument("--archive", required=True)
    stage_parser.add_argument("--manifest", required=True)
    sub.add_parser("prepare-fixture")
    sub.add_parser("boundary-check")
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--profile", choices=sorted(PROFILES), required=True)
    run_parser.add_argument("--snapshot", required=True)
    run_parser.add_argument("--reviewed-main", required=True)
    run_parser.add_argument("--target", choices=sorted(TARGETS))
    run_parser.add_argument("--prior-run-id")
    child_parser = sub.add_parser("child")
    child_parser.add_argument("--run-id", required=True)
    status_parser = sub.add_parser("status")
    status_parser.add_argument("--run-id", required=True)
    cancel_parser = sub.add_parser("cancel")
    cancel_parser.add_argument("--run-id", required=True)
    cancel_parser.add_argument("--owner-id", required=True)
    cleanup_parser = sub.add_parser("cleanup")
    cleanup_parser.add_argument("--run-id", required=True)
    cleanup_parser.add_argument("--owner-id", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "stage":
            print("STAGED=" + stage(args.archive, args.manifest), flush=True)
        elif args.command == "prepare-fixture":
            print("FIXTURE=" + prepare_fixture(), flush=True)
        elif args.command == "boundary-check":
            print(json.dumps(boundary_check(), ensure_ascii=True, sort_keys=True), flush=True)
        elif args.command == "run":
            print("RUN_ID=" + launch(
                args.profile, args.snapshot, args.reviewed_main, target=args.target,
                prior_run_id=args.prior_run_id,
            ), flush=True)
        elif args.command == "child":
            return child(args.run_id)
        elif args.command == "status":
            print(json.dumps(status(args.run_id), ensure_ascii=True, sort_keys=True), flush=True)
        elif args.command == "cancel":
            cancel(args.run_id, args.owner_id)
            print("CANCELLED=" + args.run_id, flush=True)
        elif args.command == "cleanup":
            cleanup(args.run_id, args.owner_id)
            print("CLEANED=" + args.run_id, flush=True)
        return 0
    except (RunnerBlocked, OSError, subprocess.SubprocessError) as exc:
        if args.command == "child":
            with contextlib.suppress(OSError, RunnerBlocked):
                _release_lock(args.run_id)
        print("DEV_TEST=FAIL:" + (str(exc) or type(exc).__name__), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
