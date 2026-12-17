"""Permanent host adapter for reviewed component-local releases.

First supported owner: PRIVATE_RUNTIME. The no-argument management controller
supplies exact verified main blobs, CI and source admission. No strategy,
Exchange mutation, registration, SQL migration, credential or global symlink
write is available here. Runtime/signed reads run as cripta; only bounded
artifact, backup, journal and exact systemd binding operations run as root.
"""
from __future__ import annotations

import fcntl
import grp
import hashlib
import importlib
import io
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from component_release_job import JobPlan, PublishedArtifact, ReleaseJobLedger

from component_release_exit_legacy_prepare import _fingerprint_venv
from component_release_runtime import (
    SystemdComponentBindings,
    component_release_root,
    generation_progress,
    pinned_binding,
    retryable_verified_rollback,
    transient_read_failure,
    transition_component,
    verified_rollback_receipt,
)
from observer_signed_stability_865 import (
    ReleaseTiming, parse_release_timing, signed_sample_decision,
)

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_SUB = re.compile(r"ta-[0-9a-f]{32}\Z")
_PRIVATE = "operations/connectivity/private_runtime.py"
_SHARED = (
    "src/bybit_workbench/universal_exit/p90l90_real_flat_account.py",
    "src/bybit_workbench/universal_exit/p90l90_real_private_ipc.py",
)
_PRIVATE_FILES = (
    "src", _PRIVATE, "operations/connectivity/exact_close.py",
    "operations/connectivity/position_cycle.py",
    "operations/connectivity/protection_math.py",
    "operations/connectivity/runtime_schema.py",
    "research/server/connectivity/safety_observer.py",
    "operations/runtime/runtime_requirements.lock", "pyproject.toml", "uv.lock",
)
_SIGNED_HELPERS = (
    "component_release_signed_evidence.py",
    "component_release_exit_signed_preflight.py",
)
_FIELDS = {
    "schema_version", "component", "baseline", "payload", "client_baseline",
    "client_payload", "sub_account", "dependency_commit",
    "dependency_fingerprint", "dependency_lock_sha256", "rehearsal_commit",
    "rehearsal_receipt", "rehearsal_sha256", "rehearsal_log_sha256",
}
_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
_COMPONENTS = Path("/srv/cripta/components")
_LEGACY = Path("/srv/cripta/runtime")
_GLOBAL = Path("/var/lib/cripta/release/INSTALLED_COMMIT")
_GLOBAL_ENV = Path("/etc/cripta/release.env")
_BACKUP_MARKER = Path("/var/lib/cripta/backup/latest.json")
_BACKUP_PARENT = Path("/data/cripta/backups/system")
_STATUS = Path("/var/lib/cripta/private_runtime")


_OBSERVATION_CLOSURE: ContextVar[bool] = ContextVar("observation_closure", default=False)
_JOB_EXIT_LINEAGE_REPAIR: ContextVar[dict[str, str] | None] = ContextVar(
    "job_exit_lineage_repair", default=None,
)


def _component_closure_matches(closure: Path, state_root: Path) -> bool:
    """Only the fixed observation selector may use the private sticky tmp root."""
    if not closure.name.startswith("component-verified-"):
        return False
    if not _OBSERVATION_CLOSURE.get():
        return closure.parent == state_root
    if closure.parent != Path("/tmp") or closure.resolve() != closure:
        return False
    try:
        parent, info = closure.parent.lstat(), closure.lstat()
    except OSError:
        return False
    return (stat.S_ISDIR(parent.st_mode) and parent.st_uid == parent.st_gid == 0
            and stat.S_IMODE(parent.st_mode) == 0o1777
            and stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
            and stat.S_IMODE(info.st_mode) == 0o700)


def _need(condition: bool, reason: str) -> None:
    if not condition:
        raise RuntimeError("COMPONENT_HOST_" + reason)


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(data: object) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")


def parse_request(raw: bytes) -> dict[str, Any]:
    _need(len(raw) <= 16384, "REQUEST_BOUNDS")
    plan = json.loads(raw)
    _need(isinstance(plan, dict), "REQUEST_FIELDS")
    version = plan.get("schema_version")
    _need(type(version) is int and version in (1, 2)
          and plan.get("component") == "PRIVATE_RUNTIME", "REQUEST_OWNER")
    extra = {"prior_request_commit", "helper_commit"} if version == 2 else set()
    _need(set(plan) == _FIELDS | extra, "REQUEST_FIELDS")
    commits = ("baseline", "payload", "client_baseline", "client_payload",
               "dependency_commit", "rehearsal_commit", *sorted(extra))
    _need(all(isinstance(plan[k], str) and _SHA.fullmatch(plan[k]) is not None
              for k in commits), "REQUEST_SHA")
    _need(all(isinstance(plan[k], str) and _DIGEST.fullmatch(plan[k]) is not None
              for k in ("dependency_fingerprint", "dependency_lock_sha256",
                        "rehearsal_sha256", "rehearsal_log_sha256")), "REQUEST_DIGEST")
    _need(isinstance(plan["rehearsal_receipt"], str) and re.fullmatch(
        r"[A-Za-z0-9_-]+/runs/[0-9]{8}T[0-9]{6}Z_[a-f0-9]{10}\.json",
        plan["rehearsal_receipt"],
    ) is not None, "REQUEST_REHEARSAL_PATH")
    _need(isinstance(plan["sub_account"], str)
          and _SUB.fullmatch(plan["sub_account"]) is not None, "REQUEST_SUB_ACCOUNT")
    _need(plan["baseline"] != plan["payload"]
          and plan["client_baseline"] != plan["client_payload"], "REQUEST_EMPTY_DELTA")
    return plan


def verify_source_scope(
    plan: dict[str, Any], main: str, git_bytes: Callable[..., bytes],
) -> None:
    _need(_SHA.fullmatch(main) is not None, "MAIN_SHA")
    successor = plan["schema_version"] == 2
    keys: tuple[str, ...] = ("baseline", "payload", "client_baseline", "client_payload",
                             "dependency_commit", "rehearsal_commit")
    if successor:
        keys += ("prior_request_commit", "helper_commit")
    for key in keys:
        git_bytes("merge-base", "--is-ancestor", plan[key], main)
    worker_paths = {_PRIVATE} if successor else {_PRIVATE, *_SHARED}
    for old, new, expected in (
        ("baseline", "payload", worker_paths),
        ("client_baseline", "client_payload", set(_SHARED)),
    ):
        git_bytes("merge-base", "--is-ancestor", plan[old], plan[new])
        actual = git_bytes(
            "diff", "--name-only", "--no-renames", plan[old], plan[new], "--",
        ).decode("utf-8").splitlines()
        _need(len(actual) == len(expected) and set(actual) == expected, "EXACT_PAYLOAD_SCOPE")
        for path in expected:
            _need(git_bytes("show", plan[new] + ":" + path)
                  == git_bytes("show", main + ":" + path), "REVIEWED_PAYLOAD_DRIFT")
    if successor:
        # This is a worker-only successor. Neither the provider's IPC modules
        # nor the independently pinned consumer's bytes may change here.
        for path in _SHARED:
            _need(git_bytes("show", plan["payload"] + ":" + path)
                  == git_bytes("show", plan["client_payload"] + ":" + path),
                  "SUCCESSOR_CLIENT_ABI_DRIFT")
        for path in (
            "operations/infrastructure/p90_causal_candidate_archive_865.py",
            "tests/test_p90_causal_release_preflight_865.py",
            "operations/connectivity/p90_real_persistent_trail.py",
        ):
            _need(git_bytes("show", plan["rehearsal_commit"] + ":" + path)
                  == git_bytes("show", main + ":" + path), "SUCCESSOR_REHEARSAL_TOOL_DRIFT")


def verify_successor_prior_plan(
    plan: dict[str, Any], prior: dict[str, Any], prior_main: str,
) -> None:
    _need(plan["schema_version"] == 2 and prior["payload"] == plan["baseline"],
          "SUCCESSOR_PRIOR_PAYLOAD")
    for key in ("sub_account", "client_baseline", "client_payload", "dependency_commit",
                "dependency_fingerprint", "dependency_lock_sha256"):
        _need(prior[key] == plan[key], "SUCCESSOR_PRIOR_CONTRACT_DRIFT")
    helper_commit = prior_main if prior["schema_version"] == 1 else prior["helper_commit"]
    _need(plan["helper_commit"] == helper_commit, "SUCCESSOR_HELPER_DRIFT")


def _rehearsal_mode_verified(plan: dict[str, Any], receipt: dict[str, Any], path: Path) -> bool:
    mode = receipt.get("mode")
    reconstructed = "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL"
    if plan["schema_version"] == 1:
        return mode == reconstructed
    # The canonical isolated worktree runner verifies the exact Git tree
    # before and after testing, seals the same log and proves test PG stopped.
    # Its distinct mode is not mislabeled as a protected-main reconstruction.
    inventory = receipt.get("github_tree_inventory_sha256")
    return (
        mode in (reconstructed, "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL")
        and path.parent.parent.name == "p90_causal_candidate_865"
        and isinstance(inventory, str) and _DIGEST.fullmatch(inventory) is not None
        and receipt.get("candidate_root") == str(path.parent.parent / plan["rehearsal_commit"])
    )


def verify_rehearsal(plan: dict[str, Any], git_bytes: Callable[..., bytes]) -> None:
    """Reuse the pinned offline C0/C1/C2 only for unchanged worker/IPC bytes."""
    parent = Path("/data/cripta/research/testenvs")
    path = parent / plan["rehearsal_receipt"]
    _need(path.resolve() == path and path.is_relative_to(parent)
          and path.stat().st_size <= 65536, "REHEARSAL_RECEIPT_PATH")
    raw = path.read_bytes()
    _need(_hash(raw) == plan["rehearsal_sha256"], "REHEARSAL_RECEIPT_DIGEST")
    receipt = json.loads(raw)
    _need(receipt.get("expected_commit") == plan["rehearsal_commit"]
          and receipt.get("state") == "PASS" and receipt.get("test_cluster_stopped") is True
          and _rehearsal_mode_verified(plan, receipt, path)
          and all(receipt.get(k) is False for k in (
              "prod_db_changed", "prod_services_changed", "prod_symlink_changed",
              "exchange_mutation",
          )), "REHEARSAL_RECEIPT_STATE")
    log = path.with_suffix(".preflight.log")
    _need(log.resolve() == log and log.stat().st_size <= 1024 * 1024
          and receipt.get("preflight_log") == str(log), "REHEARSAL_LOG_PATH")
    log_bytes = log.read_bytes()
    _need(_hash(log_bytes) == plan["rehearsal_log_sha256"], "REHEARSAL_LOG_DIGEST")
    _need(all(token in log_bytes for token in (
        b"C0_CANDIDATE_GRAPH=PASS", b"C1_CAUSAL_SIMULATED=PASS",
        b"C2_PG16_SOURCE_LOCK_ROLE=PASS", b"C2_REAL_AF_UNIX_SYNTHETIC_PRIVATE_IPC=PASS",
        b"C2_FULL_SCHEMA_CI_66=PASS", b"C3_SIGNED_REAL_EXCHANGE=NOT_EXERCISED",
    )), "REHEARSAL_LEVELS")
    for file in (_PRIVATE, *_SHARED):
        _need(git_bytes("show", plan["rehearsal_commit"] + ":" + file)
              == git_bytes("show", plan["payload"] + ":" + file), "REHEARSAL_PAYLOAD_DRIFT")
    if plan["schema_version"] == 2:
        _need(not git_bytes("diff", "--name-only", "--no-renames",
                            plan["rehearsal_commit"], plan["payload"], "--",
                            *_PRIVATE_FILES).strip(), "SUCCESSOR_REHEARSAL_CLOSURE_DRIFT")


def archive_files(raw: bytes) -> dict[str, bytes]:
    """Read a bounded exact Git tar, never extract links or special files."""
    _need(len(raw) <= 64 * 1024 * 1024, "ARCHIVE_BOUNDS")
    result: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        for member in tar:
            path = PurePosixPath(member.name)
            name = path.as_posix()
            _need(not path.is_absolute()
                  and all(p not in ("", ".", "..") for p in member.name.rstrip("/").split("/"))
                  and name not in ("", ".") and "\\" not in name and name not in seen,
                  "ARCHIVE_PATH")
            seen.add(name)
            _need(len(seen) <= 5000, "ARCHIVE_COUNT")
            if member.isdir():
                continue
            _need(member.isfile() and 0 <= member.size <= 16 * 1024 * 1024,
                  "ARCHIVE_MEMBER")
            total += member.size
            _need(total <= 128 * 1024 * 1024, "ARCHIVE_TOTAL")
            handle = tar.extractfile(member)
            _need(handle is not None, "ARCHIVE_READ")
            assert handle is not None
            data = handle.read()
            _need(len(data) == member.size, "ARCHIVE_TRUNCATED")
            result[name] = data
    _need(bool(result), "ARCHIVE_EMPTY")
    return result


def _observation_anchor(path: Path) -> Any:
    module = sys.modules.get("component_registry_backfill")
    if module is not None:
        if _OBSERVATION_CLOSURE.get():
            return module._inventory_anchor(path)
        preinitial_anchor = getattr(module, "_preinitial_inventory_anchor", None)
        if preinitial_anchor is not None:
            anchor = preinitial_anchor(path)
            if anchor is not None:
                return anchor
        history_anchor = getattr(module, "_exit_history_anchor", None)
        if history_anchor is not None:
            return history_anchor(path)
    return None


def _read_evidence(path: Path, maximum: int = 16 * 1024**2, *,
                   expected: os.stat_result | None = None) -> bytes:
    """Anchored bytes for scoped proofs, unchanged reader for legacy routes."""
    anchor = _observation_anchor(path)
    if anchor is not None:
        return anchor.read(path, maximum, allow_empty=True, expected=expected)
    return path.read_bytes()


def _protected(path: Path, *, directory: bool = False) -> os.stat_result:
    anchor = _observation_anchor(path)
    if anchor is not None:
        return anchor.inspect(path, directory=directory)
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    _need(path.resolve() == path and kind(info.st_mode) and info.st_uid == 0
          and not info.st_mode & 0o022, "PROTECTED_PATH")
    if not directory:
        _need(info.st_nlink == 1, "PROTECTED_LINK")
    return info


_SHARED_RELEASE_LOCK = Path("/run/lock/cripta-install-verified-release.lock")


def _create_shared_lock(parent_fd: int) -> None:
    """Exclusive creation of the fixed transient lock; never replace an inode."""
    try:
        fd = os.open(
            _SHARED_RELEASE_LOCK.name,
            os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent_fd,
        )
    except FileExistsError:
        # A concurrent approved creator may have won. The caller verifies
        # the existing inode and uses the ordinary exclusive flock gate.
        return
    try:
        os.fchmod(fd, 0o600)
        os.fsync(fd)
    finally:
        os.close(fd)


def _ensure_shared_release_lock(lock_path: Path) -> None:
    """Restore the existing lock after /run is recreated, no generic path writer."""
    _need(os.geteuid() == 0 and lock_path == _SHARED_RELEASE_LOCK, "LOCK_BOOTSTRAP_SCOPE")
    _protected(lock_path.parent.parent, directory=True)
    parent = lock_path.parent
    info = parent.lstat()
    _need(parent.resolve() == parent and stat.S_ISDIR(info.st_mode)
          and info.st_uid == info.st_gid == 0
          and stat.S_IMODE(info.st_mode) in (0o755, 0o1777), "LOCK_BOOTSTRAP_PARENT")
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(fd)
        _need((opened.st_dev, opened.st_ino) == (info.st_dev, info.st_ino)
              and opened.st_mode == info.st_mode and opened.st_uid == opened.st_gid == 0,
              "LOCK_BOOTSTRAP_PARENT_DRIFT")
        _create_shared_lock(fd)
        checked = _protected(lock_path)
        relative = os.stat(lock_path.name, dir_fd=fd, follow_symlinks=False)
        current = parent.lstat()
        _need((checked.st_dev, checked.st_ino) == (relative.st_dev, relative.st_ino)
              and (current.st_dev, current.st_ino) == (opened.st_dev, opened.st_ino)
              and checked.st_gid == 0 and stat.S_IMODE(checked.st_mode) in (0o600, 0o644),
              "LOCK_BOOTSTRAP_IDENTITY")
    finally:
        os.close(fd)


def _dir(path: Path, gid: int) -> None:
    _protected(path.parent, directory=True)
    if not path.exists():
        path.mkdir(mode=0o750)
        os.chown(path, 0, gid)
        path.chmod(0o750)
    info = _protected(path, directory=True)
    _need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o750, "DIRECTORY_OWNER")


def _write(path: Path, data: bytes, gid: int, mode: int = 0o440) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        os.fchown(fd, 0, gid)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb", closefd=False) as out:
            out.write(data)
            out.flush()
            os.fsync(fd)
    finally:
        os.close(fd)


def _syncdir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _verify_venv(path: Path, fingerprint: str) -> None:
    _protected(path, directory=True)
    _need(_fingerprint_venv(path)["fingerprint"] == fingerprint, "DEPENDENCY_FINGERPRINT")
    for file in path.rglob("*"):
        z = file.lstat()
        _need(z.st_uid == 0 and (file.is_symlink() or not z.st_mode & 0o022),
              "DEPENDENCY_OWNER")


def _candidate_files(
    plan: dict[str, Any], main: str, git_bytes: Callable[..., bytes], root: Path,
) -> dict[str, bytes]:
    files = archive_files(git_bytes("archive", "--format=tar", plan["payload"], "--",
                                    *_PRIVATE_FILES))
    _need(all(p in files for p in _PRIVATE_FILES if p != "src"), "PRIVATE_CLOSURE")
    _need(set(_SHARED) <= set(files), "PRIVATE_IPC_CLOSURE")
    client = archive_files(git_bytes("archive", "--format=tar", plan["client_payload"],
                                    "--", "src"))
    _need(set(_SHARED) <= set(client), "CLIENT_IPC_CLOSURE")
    files.update({"signed-client/" + path: data for path, data in client.items()})
    for name in _SIGNED_HELPERS:
        files["signed-client/" + name] = git_bytes(
            "show", main + ":operations/infrastructure/" + name,
        )
    pythonpath = ":".join(str(root / p) for p in (
        "src", "operations/connectivity", "research/server/connectivity",
    ))
    files["release.env"] = (
        "CRIPTA_RELEASE_COMMIT=" + plan["payload"] + "\nPYTHONPATH=" + pythonpath + "\n"
    ).encode("ascii")
    files["INSTALLED_COMMIT"] = (plan["payload"] + "\n").encode("ascii")
    return files


def _verify_artifact(
    root: Path, files: dict[str, bytes], fingerprint: str, manifest: bytes,
) -> None:
    _protected(root, directory=True)
    actual = set()
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if relative == ".venv" or relative.startswith(".venv/"):
            continue
        _protected(path, directory=path.is_dir())
        if path.is_dir():
            continue
        actual.add(relative)
    _need(actual == set(files) | {"COMPONENT_MANIFEST.json"}, "ARTIFACT_FILE_SET")
    _need((root / "COMPONENT_MANIFEST.json").read_bytes() == manifest, "ARTIFACT_MANIFEST")
    for name, data in files.items():
        _need((root / name).read_bytes() == data, "ARTIFACT_BYTES")
    _verify_venv(root / ".venv", fingerprint)


def prepare_candidate(
    plan: dict[str, Any], main: str, git_bytes: Callable[..., bytes], gid: int,
) -> tuple[Path, dict[str, bytes], bytes]:
    root = component_release_root("PRIVATE_RUNTIME", plan["payload"])
    _protected(_COMPONENTS, directory=True)
    _dir(root.parent.parent, gid)
    _dir(root.parent, gid)
    dependency = _COMPONENTS / "exit/releases" / plan["dependency_commit"]
    lock = dependency / "operations/infrastructure/exit_component_requirements.lock"
    _protected(lock)
    _need(_hash(lock.read_bytes()) == plan["dependency_lock_sha256"], "DEPENDENCY_LOCK")
    _verify_venv(dependency / ".venv", plan["dependency_fingerprint"])
    files = _candidate_files(plan, main, git_bytes, root)
    manifest = _json({
        "component": "PRIVATE_RUNTIME", "payload_commit": plan["payload"],
        "client_commit": plan["client_payload"],
        "dependency_lock_sha256": plan["dependency_lock_sha256"],
        "dependency_fingerprint": plan["dependency_fingerprint"],
        "files": {path: _hash(raw) for path, raw in files.items()},
        "state": "PREPARED_NOT_INSTALLED",
    })
    if root.exists():
        _verify_artifact(root, files, plan["dependency_fingerprint"], manifest)
        return root, files, manifest
    stage = Path(tempfile.mkdtemp(prefix=".prepare-", dir=root.parent))
    try:
        os.chown(stage, 0, gid)
        stage.chmod(0o750)
        for name, data in files.items():
            target = stage / name
            parents = list(target.parents)
            for parent in reversed(parents[:parents.index(stage)]):
                _dir(parent, gid)
            _write(target, data, gid)
        shutil.copytree(dependency / ".venv", stage / ".venv", symlinks=True)
        for path in [stage / ".venv", *(stage / ".venv").rglob("*")]:
            os.chown(path, 0, gid, follow_symlinks=False)
        _write(stage / "COMPONENT_MANIFEST.json", manifest, gid)
        _verify_artifact(stage, files, plan["dependency_fingerprint"], manifest)
        for path in stage.rglob("*"):
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as handle:
                    os.fsync(handle.fileno())
        for path in sorted((p for p in stage.rglob("*") if p.is_dir() and not p.is_symlink()),
                           key=lambda p: len(p.parts), reverse=True):
            _syncdir(path)
        _syncdir(stage)
        _need(not root.exists(), "ARTIFACT_RACE")
        os.rename(stage, root)
        _syncdir(root.parent)
        _verify_artifact(root, files, plan["dependency_fingerprint"], manifest)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return root, files, manifest


def _ctl(*args: str) -> str:
    return SystemdComponentBindings._ctl(*args)


def _unit(unit: str) -> dict[str, str]:
    raw = _ctl("show", unit, "-p", "Id", "-p", "MainPID", "-p", "NRestarts",
               "-p", "ActiveState", "-p", "SubState", "-p", "WorkingDirectory",
               "-p", "ExecStart", "-p", "FragmentPath", "-p", "DropInPaths")
    fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    _need(fields.get("Id") == unit and fields.get("MainPID", "").isdigit()
          and fields.get("NRestarts", "").isdigit(), "UNIT_IDENTITY")
    return fields


def _loaded(unit: str, root: Path, entry: str, *, commit: str) -> dict[str, Any]:
    fields = _unit(unit)
    pid = int(fields["MainPID"])
    _need(pid > 0 and fields["ActiveState"] == "active"
          and fields["SubState"] == "running", "PROCESS_NOT_RUNNING")
    proc = Path("/proc") / str(pid)
    _need((proc / "cwd").resolve() == root, "PROCESS_CWD")
    args = (proc / "cmdline").read_bytes().split(b"\0")
    _need(any(arg.startswith(b"/") and Path(os.fsdecode(arg)).resolve() == root / entry
              for arg in args), "PROCESS_ENTRYPOINT")
    commits = [row.split(b"=", 1)[1] for row in (proc / "environ").read_bytes().split(b"\0")
               if row.startswith(b"CRIPTA_RELEASE_COMMIT=")]
    _need(commits == [commit.encode("ascii")], "PROCESS_RELEASE_COMMIT")
    ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    _need(_unit(unit)["MainPID"] == str(pid), "PROCESS_CHANGED")
    return {"pid": pid, "ticks": ticks, "commit": commit,
            "restarts": fields["NRestarts"], "cwd": str(root)}


def _dependent_identity(unit: str, legacy: Path, baseline: str) -> str:
    entry = "operations/connectivity/universal_entry_consumer.py"
    identity = _loaded(unit, legacy, entry, commit=baseline)
    fields = _unit(unit)
    # ExecStart contains live PID/exit timestamps. Hash the effective static
    # binding and exact loaded argv instead; a coordinated restart changes PID.
    argv = (Path("/proc") / str(identity["pid"]) / "cmdline").read_bytes()
    config = [fields["FragmentPath"], *fields["DropInPaths"].split()]
    _need(all(path.startswith("/etc/systemd/system/") for path in config),
          "DEPENDENT_BINDING_SCOPE")
    return _hash(_json({
        "cwd": fields["WorkingDirectory"],
        "config": {path: _hash(Path(path).read_bytes()) for path in config},
        "argv": _hash(argv),
        "code": _hash((legacy / entry).read_bytes()),
        "commit": baseline,
    }))


def _static_execstart(value: str) -> str:
    """Strip only systemd's runtime bookkeeping, not the command or flags."""
    suffix = (
        r" ; start_time=\[[^\]\r\n]*\] ; stop_time=\[[^\]\r\n]*\]"
        r" ; pid=[0-9]+ ; code=[^;{}\r\n]+ ; status=[^;{}\r\n]+(?= \})"
    )
    if not value:
        return value
    normalized, count = re.subn(suffix, "", value)
    _need(count > 0 and " ; start_time=" not in normalized
          and " ; stop_time=" not in normalized and " ; pid=" not in normalized,
          "NEIGHBOR_EXECSTART_FORMAT")
    return normalized


def _static_unit(fields: dict[str, str]) -> dict[str, str]:
    return {**fields, "ExecStart": _static_execstart(fields["ExecStart"])}


def _neighbor_unit(unit: str) -> dict[str, Any]:
    fields = _unit(unit)
    static: dict[str, Any] = _static_unit(fields)
    config = [fields["FragmentPath"], *fields["DropInPaths"].split()]
    _need(all(p.startswith(("/etc/systemd/system/", "/usr/lib/systemd/system/"))
              for p in config), "NEIGHBOR_CONFIG_SCOPE")
    static["config_sha256"] = {p: _hash(Path(p).read_bytes()) for p in config}
    pid = int(fields["MainPID"])
    if pid:
        proc = Path("/proc") / str(pid)
        ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
        static["process"] = {
            "start_ticks": ticks, "argv_sha256": _hash((proc / "cmdline").read_bytes()),
            "cwd": str((proc / "cwd").resolve()), "exe": os.readlink(proc / "exe"),
        }
        _need((proc / "stat").read_text().rsplit(")", 1)[1].split()[19] == ticks,
              "NEIGHBOR_PROCESS_GENERATION_DRIFT")
    else:
        static["process"] = None
    _need(_static_unit(_unit(unit)) == _static_unit(fields), "NEIGHBOR_SNAPSHOT_DRIFT")
    return static


def _neighbor_prior_matches(saved: dict[str, Any], current: dict[str, Any]) -> bool:
    """Old journals lack hashes/ticks; compare all recorded static fields.

    New snapshots retain and compare every stronger field. Do not erase or
    retrofit an old receipt. Current process/config evidence is collected
    independently and is the baseline for the next transaction.
    """
    if set(saved) != set(current) or set(saved["units"]) != set(current["units"]):
        return False
    if any(saved[k] != current[k] for k in saved if k != "units"):
        return False
    for unit, old in saved["units"].items():
        new = current["units"][unit]
        if "process" in old or "config_sha256" in old:
            if old != new:
                return False
        elif _static_unit(old) != {k: v for k, v in new.items()
                                   if k not in ("process", "config_sha256")}:
            return False
    return True


def _neighbors(sub: str, excluded: tuple[str, ...]) -> dict[str, Any]:
    units = (
        "cripta-native-public-trade-source.service",
        "cripta-universal-entry-observer.service",
        "cripta-universal-entry-consumer.service",
        "cripta-universal-entry-consumer@" + sub + ".service",
        "cripta-universal-exit-consumer.service",
        "cripta-private-runtime.service", "cripta-private-runtime@" + sub + ".service",
        "cripta-account-position@" + sub + ".service",
        "cripta-lifecycle-account@" + sub + ".service",
        "cripta-lifecycle-supervisor.service", "cripta-position-supervisor.service",
        "cripta-runtime-recovery-supervisor.service", "cripta-safety-observer.service",
        "cripta-universal-exit-shadow.service", "cripta-dashboard.service",
        "postgresql@16-main.service",
    )
    return {
        "units": {unit: _neighbor_unit(unit) for unit in units if unit not in excluded},
        "global": _hash(_GLOBAL.read_bytes()), "global_env": _hash(_GLOBAL_ENV.read_bytes()),
        "runtime": str((_LEGACY / "current").resolve()),
    }


def _fresh_backup() -> dict[str, Any]:
    _protected(_BACKUP_MARKER)
    marker = json.loads(_BACKUP_MARKER.read_bytes())
    stamp = marker.get("created_at_utc")
    _need(marker.get("state") == "verified" and isinstance(stamp, str)
          and re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", stamp) is not None, "BACKUP_MARKER")
    created = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    _need(timedelta(0) <= datetime.now(UTC) - created < timedelta(hours=2),
          "BACKUP_NOT_FRESH")
    root = _BACKUP_PARENT / stamp
    _need(marker.get("path") == str(root), "BACKUP_PATH")
    _protected(root, directory=True)
    _protected(root / "manifest.json")
    _protected(root / "SHA256SUMS")
    info = json.loads((root / "manifest.json").read_bytes())
    _need(info.get("database") == "cripta" and info.get("created_at_utc") == stamp,
          "BACKUP_DATABASE")
    checksums = {}
    for line in (root / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        parts = line.split("  ")
        _need(len(parts) == 2 and _DIGEST.fullmatch(parts[0]) is not None
              and parts[1] not in checksums, "BACKUP_CHECKSUM_MANIFEST")
        checksums[parts[1]] = parts[0]
    _need(set(checksums) == {"cripta.pgdump", "project.tar.gz", "configuration.tar.gz"},
          "BACKUP_FILE_SET")
    for name, expected in checksums.items():
        _protected(root / name)
        with (root / name).open("rb") as handle:
            _need(hashlib.file_digest(handle, "sha256").hexdigest() == expected,
                  "BACKUP_BYTES")
    return marker


def _release_backup(
    component: str, baseline: str, *, prior_manifest_sha256: str | None,
) -> dict[str, Any]:
    """Reference an already verified immutable predecessor, not a system dump.

    Caller has verified the complete prior closure and dependency identity
    under the release lock. The legacy first-adoption path has not yet proved
    that independent rollback scope; preserve its existing backup gate.
    """
    _need(component in ("PRIVATE_RUNTIME", "ENTRY_OBSERVER")
          and _SHA.fullmatch(baseline) is not None, "ROLLBACK_REFERENCE_SCOPE")
    if prior_manifest_sha256 is None:
        return _fresh_backup()
    _need(_DIGEST.fullmatch(prior_manifest_sha256) is not None,
          "ROLLBACK_REFERENCE_DIGEST")
    root = component_release_root(component, baseline)
    _protected(root, directory=True)
    marker = root / "INSTALLED_COMMIT"
    manifest = root / "COMPONENT_MANIFEST.json"
    _protected(marker)
    _protected(manifest)
    _need(marker.read_bytes() == (baseline + "\n").encode("ascii"),
          "ROLLBACK_REFERENCE_COMMIT")
    _need(_hash(manifest.read_bytes()) == prior_manifest_sha256,
          "ROLLBACK_REFERENCE_MANIFEST")
    return {
        "mode": "COMPONENT_IMMUTABLE_REFERENCE",
        "component": component,
        "prior_commit": baseline,
        "prior_root": str(root),
        "prior_manifest_sha256": prior_manifest_sha256,
        "db_scope": ("NONE" if component == "PRIVATE_RUNTIME"
                     else "APPEND_ONLY_ADOPTION_RECONCILIATION"),
    }


def _verify_rollback_checkpoint(
    root: Path, manifest: bytes, bindings: dict[str, bytes],
) -> None:
    """Verify only the durable files owned by this release attempt."""
    _protected(root, directory=True)
    _protected(root / "manifest.json")
    _need(_read_evidence(root / "manifest.json") == manifest,
          "ROLLBACK_CHECKPOINT_MANIFEST")
    _need(bool(bindings), "ROLLBACK_CHECKPOINT_BINDINGS")
    for name, expected in bindings.items():
        _need(Path(name).name == name and name not in ("", ".", "..", "manifest.json"),
              "ROLLBACK_CHECKPOINT_SCOPE")
        path = root / name
        _protected(path)
        _need(_read_evidence(path) == expected, "ROLLBACK_CHECKPOINT_BINDING")


def record_deferred_activation(
    state_root: Path, raw: bytes, *, component: str, payload: str,
    baseline: str, artifact_sha256: str, prior_unit_sha256: str, reason: str,
    rollback_journal_sha256: str | None = None,
    retained_checkpoint_sha256: str | None = None,
) -> str:
    """Record package verification, never selected/loaded or behavior acceptance.

    Called under the existing release lock before a NEW activation intent.
    Prior physical rollback must be independently reconciled by the adapter.
    Immutable receipt is idempotent and does not replace a cutover journal.
    """
    _need(component == "ENTRY_OBSERVER" and _SHA.fullmatch(payload) is not None
          and _SHA.fullmatch(baseline) is not None and payload != baseline
          and _DIGEST.fullmatch(artifact_sha256) is not None
          and _DIGEST.fullmatch(prior_unit_sha256) is not None
          and reason == "UPSTREAM_RETAINED_SESSION_TERMINAL_GAP",
          "DEFERRED_ACTIVATION_SCOPE")
    _protected(state_root, directory=True)
    request = _hash(raw)
    path = state_root / ("component-" + request + ".deferred.json")
    reconciled = rollback_journal_sha256 is not None
    _need((not reconciled and retained_checkpoint_sha256 is None)
          or (reconciled and _DIGEST.fullmatch(rollback_journal_sha256 or "") is not None
              and _DIGEST.fullmatch(retained_checkpoint_sha256 or "") is not None),
          "DEFERRED_ROLLBACK_PROOF")
    receipt = _json({
        "schema": ("COMPONENT_ACTIVATION_DEFERRED_V2" if reconciled
                   else "COMPONENT_ACTIVATION_DEFERRED_V1"),
        "request_sha256": request, "component": component,
        "package_commit": payload, "package_manifest_sha256": artifact_sha256,
        "selected_commit": baseline, "prior_unit_sha256": prior_unit_sha256,
        "loaded_commit": None, "runtime_behavior": "NOT_VERIFIED",
        "activation": "NOT_REATTEMPTED" if reconciled else "NOT_ATTEMPTED",
        "reason": reason,
        **({
            "physical_rollback": "RECONCILED",
            "rollback_journal_sha256": rollback_journal_sha256,
            "retained_checkpoint_sha256": retained_checkpoint_sha256,
        } if reconciled else {}),
    }) + b"\n"
    if path.exists() or path.is_symlink():
        _protected(path)
        _need(path.read_bytes() == receipt, "DEFERRED_ACTIVATION_RECEIPT_DRIFT")
    else:
        _write(path, receipt, 0, 0o600)
        _syncdir(state_root)
        _protected(path)
        _need(path.read_bytes() == receipt, "DEFERRED_ACTIVATION_RECEIPT_DRIFT")
    return "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"


class ComponentGenerationJournal:
    """One request's immutable selection admission and append-only outcomes.

    The existing controller holds the release lock. A truncated write is an
    unknown outcome. No service or authorization operation belongs here.
    """

    def __init__(self, state_root: Path, raw: bytes):
        _protected(state_root, directory=True)
        self.path = state_root / ("component-" + _hash(raw) + ".generation.jsonl")
        self.request_sha256 = _hash(raw)

    def exists(self) -> bool:
        return self.path.exists() or self.path.is_symlink()

    def read(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        info = _protected(self.path)
        _need(stat.S_IMODE(info.st_mode) == 0o600 and info.st_gid == 0
              and 0 < info.st_size <= 16 * 1024 * 1024, "GENERATION_JOURNAL_IDENTITY")
        raw = self.path.read_bytes()
        _need(raw.endswith(b"\n"), "GENERATION_JOURNAL_TRUNCATED")
        rows = [json.loads(line) for line in raw.splitlines()]
        _need(bool(rows) and all(isinstance(row, dict) for row in rows),
              "GENERATION_JOURNAL_FORMAT")
        header = rows[0]
        _need(set(header) == {"schema", "phase", "request_sha256", "admission"}
              and header["schema"] == "COMPONENT_GENERATION_JOURNAL_V1"
              and header["phase"] == "GENERATION_ADMISSION"
              and header["request_sha256"] == self.request_sha256
              and isinstance(header["admission"], dict),
              "GENERATION_JOURNAL_ADMISSION")
        previous = _hash(_json(header))
        for row in rows[1:]:
            _need(set(row) == {"phase", "at", "prior_sha256", "evidence"}
                  and row["prior_sha256"] == previous
                  and isinstance(row["phase"], str) and isinstance(row["evidence"], dict),
                  "GENERATION_JOURNAL_CHAIN")
            at = datetime.fromisoformat(row["at"])
            _need(at.utcoffset() == timedelta(0), "GENERATION_JOURNAL_CLOCK")
            previous = _hash(_json(row))
        _need(raw == b"".join(_json(row) + b"\n" for row in rows),
              "GENERATION_JOURNAL_CANONICAL_BYTES")
        generation_progress([row["phase"] for row in rows[1:]])
        return header["admission"], rows[1:]

    def create(self, admission: dict[str, Any]) -> None:
        _need(not self.exists(), "GENERATION_JOURNAL_ALREADY_PRESENT")
        header = {
            "schema": "COMPONENT_GENERATION_JOURNAL_V1",
            "phase": "GENERATION_ADMISSION", "request_sha256": self.request_sha256,
            "admission": admission,
        }
        _write(self.path, _json(header) + b"\n", 0, 0o600)
        _syncdir(self.path.parent)
        _need(self.read() == (admission, []), "GENERATION_JOURNAL_WRITE_READBACK")

    def record(self, phase: str, **evidence: object) -> None:
        admission, rows = self.read()
        generation_progress([*(row["phase"] for row in rows), phase])
        previous = rows[-1] if rows else {
            "schema": "COMPONENT_GENERATION_JOURNAL_V1",
            "phase": "GENERATION_ADMISSION", "request_sha256": self.request_sha256,
            "admission": admission,
        }
        _record(self.path, phase, prior_sha256=_hash(_json(previous)), evidence=evidence)
        confirmed, events = self.read()
        _need(confirmed == admission and events[:-1] == rows
              and events[-1]["phase"] == phase and events[-1]["evidence"] == evidence,
              "GENERATION_JOURNAL_WRITE_READBACK")


def _cripta_read(
    root: Path, pythonpath: str, args: list[str], *, output_limit: int = 16384,
    observer_signed: bool = False, sealed_dependency: Path | None = None,
) -> str:
    _need(0 < output_limit <= 131072, "READ_OUTPUT_BOUNDS")
    python = [str(root / ".venv/bin/python"), "-B"]
    if sealed_dependency is not None:
        _need(not observer_signed
              and sealed_dependency.parent == _COMPONENTS / "dependencies"
              and _DIGEST.fullmatch(sealed_dependency.name) is not None,
              "SEALED_READ_DEPENDENCY")
        python = [str(sealed_dependency / "usr/bin/python"), "-B", "-S", "-P"]
        pythonpath += ":" + str(sealed_dependency / "usr/lib/python3.12/site-packages")
    try:
        result = subprocess.run([
            "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
            *(["--expand-environment=no"] if observer_signed else []),
            "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
            "--property=NoNewPrivileges=yes", "--property=ProtectHome=yes",
            "--property=ProtectSystem=strict", "--property=TimeoutStartSec=40",
            "/usr/bin/env", "PYTHONDONTWRITEBYTECODE=1", "PYTHONNOUSERSITE=1",
            "PYTHONPATH=" + pythonpath, *python, *args,
        ], capture_output=True, text=True, timeout=45, env=_ENV)
    except subprocess.TimeoutExpired:
        if observer_signed:
            raise RuntimeError("COMPONENT_HOST_OBSERVER_SIGNED_READ_TIMEOUT") from None
        raise
    if observer_signed:
        if result.returncode:
            failures = re.findall(
                r"(?m)^OBSERVER_SIGNED_READER_FAILURE:([A-Z0-9_]{1,120})$", result.stderr,
            )
            code = failures[0] if len(failures) == 1 else "CHILD_UNCLASSIFIED"
            raise RuntimeError("COMPONENT_HOST_OBSERVER_SIGNED_" + code)
        _need(len(result.stdout) <= output_limit, "OBSERVER_SIGNED_OUTPUT_BOUNDS")
    else:
        _need(result.returncode == 0 and len(result.stdout) <= output_limit,
              "CRIPTA_READ_UNVERIFIED")
    return result.stdout


def _candidate_import(root: Path) -> None:
    # Import only; do not call private_runtime.main or any Exchange transport.
    # The exact startup schema contract is itself a read-only SELECT validator.
    code = """
import json, sys
from pathlib import Path
import psycopg, websocket, private_runtime, runtime_schema
root = Path(sys.prefix)
for m in (psycopg, websocket, private_runtime, runtime_schema):
    if not Path(m.__file__).resolve().is_relative_to(root.parent):
        raise RuntimeError("IMPORT_ROOT_DRIFT")
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    options="-c default_transaction_read_only=on -c statement_timeout=7000") as db:
    if db.execute("SELECT current_user,current_database(),"
                  "current_setting('transaction_read_only')").fetchone() != (
                      "cripta", "cripta", "on",
                  ):
        raise RuntimeError("DB_ACTOR")
    runtime_schema.validate_runtime_schema_contract(db)
print(json.dumps({"schema":runtime_schema.EXPECTED_RUNTIME_SCHEMA_VERSION,"ok":True}))
"""
    pythonpath = ":".join(str(root / p) for p in (
        "src", "operations/connectivity", "research/server/connectivity",
    ))
    result = json.loads(_cripta_read(root, pythonpath, ["-c", code]))
    _need(result.get("ok") is True and isinstance(result.get("schema"), str),
          "CANDIDATE_IMPORT_SCHEMA")


def _signed(root: Path) -> dict[str, Any]:
    client = root / "signed-client"
    value = json.loads(_cripta_read(
        root, str(client / "src") + ":" + str(client), [str(client / _SIGNED_HELPERS[0])],
    ))
    _need(isinstance(value, dict), "SIGNED_READ_FORMAT")
    return value


def _observer_signed_program(sources: dict[str, str]) -> str:
    """Only the two fixed reviewed helper blobs; no caller-supplied program."""
    _need(set(sources) == {name.removesuffix(".py") for name in _SIGNED_HELPERS},
          "OBSERVER_SIGNED_HELPER_SET")
    for name, source in sources.items():
        _need(0 < len(source) <= 65536, "OBSERVER_SIGNED_HELPER_BOUNDS")
        compile(source, name, "exec")
    return (
        "import json,re,sys,types\n"
        "try:\n"
        "    sources=" + repr(sources) + "\n"
        "    for name in ('component_release_exit_signed_preflight',"
        "'component_release_signed_evidence'):\n"
        "        if name in sys.modules: raise RuntimeError('IMPORT_PREEXISTING')\n"
        "        module=types.ModuleType(name)\n"
        "        sys.modules[name]=module\n"
        "        exec(compile(sources[name],name,'exec'),module.__dict__)\n"
        "    result=sys.modules['component_release_signed_evidence']."
        "collect_component_signed_evidence_once(observer_release=True)\n"
        "    print(json.dumps(result,sort_keys=True))\n"
        "except Exception as exc:\n"
        "    code=str(exc).replace(':','_')\n"
        "    if not re.fullmatch(r'(?:P90_PRIVATE_IPC_|COMPONENT_SIGNED_EVIDENCE_|"
        "EXIT_SIGNED_PREFLIGHT_)[A-Z0-9_]{1,100}',code) or len(code)>120:\n"
        "        code='CHILD_UNCLASSIFIED'\n"
        "    print('OBSERVER_SIGNED_READER_FAILURE:'+code,file=sys.stderr,flush=True)\n"
        "    raise SystemExit(1) from None\n"
    )


def _observer_signed_reader(
    root: Path, main: str, git_bytes: Callable[..., bytes],
) -> Callable[[], dict[str, Any]]:
    """Use the verified management helpers with the sealed private client ABI.

    No change to provider code, installed client bytes or credential actor.
    Re-attest the entire pinned signed-client tree and dependency identity
    before executing the exact Git-reviewed helper program as cripta.
    """
    _protected(root, directory=True)
    manifest_path = root / "COMPONENT_MANIFEST.json"
    _protected(manifest_path)
    manifest = json.loads(manifest_path.read_bytes())
    client = root / "signed-client"
    _protected(client, directory=True)
    expected = {name: digest for name, digest in manifest["files"].items()
                if name.startswith("signed-client/")}
    actual = set()
    for path in client.rglob("*"):
        _protected(path, directory=path.is_dir())
        if not path.is_dir():
            name = path.relative_to(root).as_posix()
            actual.add(name)
            _need(name in expected and _hash(path.read_bytes()) == expected[name],
                  "OBSERVER_SIGNED_CLIENT_BYTES")
    _need(actual == set(expected) and all("signed-client/" + name in actual
                                         for name in _SIGNED_HELPERS),
          "OBSERVER_SIGNED_CLIENT_INVENTORY")
    _verify_venv(root / ".venv", manifest["dependency_fingerprint"])
    sources = {
        name.removesuffix(".py"): git_bytes(
            "show", main + ":operations/infrastructure/" + name,
        ).decode("utf-8") for name in _SIGNED_HELPERS
    }
    program = _observer_signed_program(sources)

    def read() -> dict[str, Any]:
        value = json.loads(_cripta_read(
            root, str(client / "src") + ":" + str(client), ["-c", program],
            observer_signed=True,
        ))
        _need(isinstance(value, dict), "OBSERVER_SIGNED_READ_FORMAT")
        return value

    return read


def _signed_state(value: dict[str, Any]) -> tuple[str, datetime]:
    at = datetime.fromisoformat(value["observed_at"])
    financial = value["financial"]
    _need(set(financial) == {"mainnet", "permissions", "arms", "account_arms",
                             "queued", "running"}
          and all(type(v) is int and v == 0 for v in financial.values()), "FINANCIAL_DRIFT")
    return signed_sample_decision(value["signed"], observed_at=at), at


def _private_generation(sub: str) -> tuple[tuple[int, int, int], ...]:
    """Bind readiness to each exact current process generation, not a status mtime."""
    boot_rows = [line.split()[1] for line in Path("/proc/stat").read_text().splitlines()
                 if line.startswith("btime ")]
    _need(len(boot_rows) == 1, "PROCESS_BOOT_TIME_UNVERIFIED")
    boot = int(boot_rows[0])
    hz = os.sysconf("SC_CLK_TCK")
    _need(hz > 0, "PROCESS_CLOCK_UNVERIFIED")
    generations = []
    for unit in ("cripta-private-runtime.service", "cripta-private-runtime@" + sub + ".service"):
        state = _unit(unit)
        pid = int(state["MainPID"])
        _need(pid > 0 and state["ActiveState"] == "active"
              and state["SubState"] == "running", "PROCESS_NOT_RUNNING")
        ticks = int((Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19])
        _need(_unit(unit)["MainPID"] == str(pid), "PROCESS_CHANGED")
        # btime and the worker's WS timestamps have one-second resolution.
        # Require a verified WS message strictly after the conservative
        # process-start floor. An old-generation status cannot meet this.
        generations.append((pid, ticks, boot + ticks // hz))
    return tuple(generations)


def _status_ready(
    sub: str, generation: tuple[tuple[int, int, int], ...] | None = None,
) -> bool:
    if generation is None:
        generation = _private_generation(sub)
    paths = (_STATUS / "status.json", _STATUS / ("sub-" + sub) / ("status-" + sub + ".json"))
    _need(len(generation) == len(paths), "PROCESS_GENERATION_SET")
    now = time.time()
    for path, (_, _, started) in zip(paths, generation, strict=True):
        try:
            mtime = path.stat().st_mtime
            if not 0 <= now - mtime <= 10 or mtime <= started:
                return False
            status = json.loads(path.read_bytes())
        except FileNotFoundError:
            return False
        private, trade = status.get("private", {}), status.get("trade", {})
        connected = private.get("connected_at_epoch")
        confirmed = private.get("subscriptions_confirmed_at_epoch")
        verified = private.get("last_verified_message_epoch")
        if (private.get("state") != "connected" or private.get("reconciliation_error")
                or private.get("hot_positions") != 0 or private.get("hot_orders") != 0
                or type(connected) is not int or type(confirmed) is not int
                or type(verified) is not int
                or not started <= connected <= confirmed <= verified <= now
                or verified <= started or now - verified > 45
                or set(private.get("subscriptions_topics", ())) != {
                    "order.linear", "execution.linear", "position.linear", "wallet",
                }
                or status.get("schema", {}).get("state") != "READY"
                or status.get("identity", {}).get("state") != "READY"
                or trade.get("state") != "authenticated-locked"
                or trade.get("commands_sent") != 0):
            return False
    return True


def _private_technical_sample(
    sub: str, generation: tuple[tuple[int, int, int], ...],
) -> tuple[tuple[str, str], ...] | None:
    """Worker-owned liveness/schema/account proof, not an inventory gate.

    The command heartbeat is independent of Exchange readiness. Do not infer
    recovery or financial readiness from the heartbeat or from a status file.
    """
    paths = (_STATUS / "status.json", _STATUS / ("sub-" + sub) / ("status-" + sub + ".json"))
    _need(len(generation) == len(paths), "PROCESS_GENERATION_SET")
    now = time.time()
    identities = []
    for path, (_, _, started) in zip(paths, generation, strict=True):
        try:
            mtime = path.stat().st_mtime
            if not 0 <= now - mtime <= 10 or mtime <= started:
                return None
            status = json.loads(path.read_bytes())
        except FileNotFoundError:
            return None
        identity = status.get("identity", {})
        command = status.get("command", {})
        heartbeat = command.get("heartbeat_epoch")
        if (status.get("schema", {}).get("state") != "READY"
                or identity.get("state") != "READY"
                or command.get("state") != "running"
                or type(heartbeat) is not int
                or not started < heartbeat <= now or now - heartbeat > 10):
            return None
        account = identity.get("trading_account_id")
        connector = identity.get("account_connector_id")
        _need(isinstance(account, str) and _SUB.fullmatch(account) is not None
              and isinstance(connector, str) and re.fullmatch(r"ac-[0-9a-f]{32}", connector)
              is not None, "PRIVATE_STATUS_ACCOUNT_IDENTITY")
        identities.append((account, connector))
    _need(identities[1][0] == sub and identities[0][0] != sub
          and identities[0][1] != identities[1][1], "PRIVATE_STATUS_ACCOUNT_SCOPE")
    return tuple(identities)


def _wait_private_technical(
    sub: str, timing: ReleaseTiming,
    expected: tuple[tuple[str, str], ...] | None = None,
) -> tuple[tuple[str, str], ...]:
    generation = _private_generation(sub)
    deadline = time.monotonic() + timing.startup_seconds
    while time.monotonic() < deadline:
        _need(_private_generation(sub) == generation, "STARTUP_GENERATION_CHANGED")
        observed = _private_technical_sample(sub, generation)
        if observed is not None:
            _need(expected is None or observed == expected, "PRIVATE_STATUS_ACCOUNT_DRIFT")
            _need(_private_generation(sub) == generation, "STARTUP_GENERATION_CHANGED")
            return observed
        time.sleep(timing.startup_poll_seconds)
    raise RuntimeError("COMPONENT_HOST_PRIVATE_TECHNICAL_STARTUP_TIMEOUT")


def _private_recovery_observation(
    root: Path, accounts: tuple[tuple[str, str], ...],
    generation: tuple[tuple[int, int, int], ...], *,
    sealed_dependency: Path | None = None,
) -> dict[str, Any]:
    """Observe the runtime's own DB evidence. Never issue a new Exchange GET."""
    program = """
import json,sys,psycopg
args=json.loads(sys.argv[1])
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    options="-c default_transaction_read_only=on -c statement_timeout=3000") as db:
    assert db.execute("SELECT current_user,current_setting('transaction_read_only')"
        ).fetchone()==("cripta","on")
    rows=[]
    for account,connector,started in args:
        row=db.execute(
            "SELECT generation_id,completed_at FROM runtime.account_state_generations "
            "WHERE trading_account_id=%s AND account_connector_id=%s "
            "AND identity_status='PROVEN' AND state='COMPLETE' "
            "AND started_at>to_timestamp(%s) ORDER BY completed_at DESC LIMIT 1",
            (account,connector,started)).fetchone()
        rows.append({"state":"RECONCILIATION_OBSERVED","generation_id":row[0],
                     "completed_at":row[1].isoformat()} if row else {"state":"NOT_VERIFIED"})
print(json.dumps(rows))
"""
    args = [[*identity, started] for identity, (_, _, started)
            in zip(accounts, generation, strict=True)]
    try:
        rows = json.loads(_cripta_read(
            root, str(root / "src"), ["-c", program, json.dumps(args)],
            **({"sealed_dependency": sealed_dependency} if sealed_dependency is not None else {}),
        ))
        _need(isinstance(rows, list) and len(rows) == len(accounts), "RECOVERY_READ_FORMAT")
        return {"accounts": rows, "financial_readiness": "NOT_CHECKED",
                "history_recovery": "NOT_ATTESTED_BY_INSTALLER"}
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired):
        return {"accounts": [{"state": "NOT_VERIFIED"} for _ in accounts],
                "financial_readiness": "NOT_CHECKED",
                "history_recovery": "NOT_ATTESTED_BY_INSTALLER",
                "reason": "RECOVERY_OBSERVATION_UNAVAILABLE"}


def _release_timing(main: str, git_bytes: Callable[..., bytes], component: str) -> ReleaseTiming:
    raw = git_bytes("show", main + ":operations/infrastructure/component_release_timing.json")
    _need(len(raw) <= 16384, "TIMING_PROFILE_SIZE")
    return parse_release_timing(raw, component)


def _ready_signed(
    root: Path, sub: str, *, reader: Callable[[], dict[str, Any]] | None = None,
    timing: ReleaseTiming | None = None,
) -> dict[str, Any]:
    timing = timing or ReleaseTiming()
    generation = _private_generation(sub)
    deadline = time.monotonic() + timing.startup_seconds
    while time.monotonic() < deadline:
        _need(_private_generation(sub) == generation, "STARTUP_GENERATION_CHANGED")
        if _status_ready(sub, generation):
            try:
                proof = reader() if reader is not None else _signed(root)
                state, _ = _signed_state(proof)
            except RuntimeError as exc:
                if not transient_read_failure(str(exc)):
                    raise
                time.sleep(timing.startup_poll_seconds)
                continue
            _need(_private_generation(sub) == generation, "STARTUP_GENERATION_CHANGED")
            if (state == "SIGNED_FLAT" and time.monotonic() <= deadline
                    and _status_ready(sub, generation)):
                _need(all(datetime.fromisoformat(row["observed_at"]).timestamp() > started
                          for row, (_, _, started) in zip(
                              (proof["signed"]["MAIN"], proof["signed"]["SUB"]),
                              generation, strict=True,
                          )), "SIGNED_STARTUP_GENERATION")
                return proof
        time.sleep(timing.startup_poll_seconds)
    raise RuntimeError("COMPONENT_HOST_SIGNED_STARTUP_TIMEOUT")


def _record(path: Path, phase: str, **fields: object) -> None:
    _protected(path)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
    try:
        with os.fdopen(fd, "ab", closefd=False) as out:
            event = {"phase": phase, "at": datetime.now(UTC).isoformat(), **fields}
            out.write(_json(event) + b"\n")
            out.flush()
            os.fsync(fd)
    finally:
        os.close(fd)


def _attempt_backup(backup_root: Path, request_sha: str, attempt: int) -> Path:
    _need(attempt >= 1, "ATTEMPT_NUMBER")
    suffix = "" if attempt == 1 else ".attempt-" + str(attempt)
    return backup_root / ("component-" + request_sha + suffix)


def _reconcile_prior_attempt(
    journal: Path, backup_root: Path, request_sha: str, reviewed_main: str,
    previous: dict[str, bytes | None], neighbors: dict[str, Any],
    dependent_identity: str, artifact_sha: str,
) -> int:
    """Reconcile a proved old generation before a repaired-source retry.

    Never erase the previous intent or replay an unknown forward cutover.
    This path is restricted to an observed rollback start/verified rollback,
    exact prior bindings, unchanged dependent code and protected neighbors.
    Caller already independently checked live legacy code and signed FLAT.
    """
    _protected(journal)
    raw = journal.read_bytes()
    events = [json.loads(line) for line in raw.splitlines()]
    admissions = [row for row in events if row.get("phase") == "ADMISSION"]
    _need(bool(admissions) and all(row.get("request_sha256") == request_sha
          for row in admissions), "PRIOR_ADMISSION_IDENTITY")
    last = events[-1]["phase"]
    allowed = ("ROLLBACK_START_INTENT", "COMPONENT_ROLLBACK_VERIFIED")
    _need(last in allowed or last.startswith("COMPONENT_ROLLBACK_CAUSE:"),
          "PRIOR_OUTCOME_RECONCILE_FIRST")
    prior_main = admissions[-1]["main"]
    segment = events[events.index(admissions[-1]):]
    _need(_SHA.fullmatch(prior_main) is not None
          and (prior_main != reviewed_main
               or retryable_verified_rollback([row["phase"] for row in segment])),
          "RETRY_REQUIRES_REPAIRED_SOURCE")
    backup = _attempt_backup(backup_root, request_sha, len(admissions))
    _protected(backup, directory=True)
    manifest_path = backup / "manifest.json"
    _protected(manifest_path)
    saved = json.loads(manifest_path.read_bytes())
    _need(saved.get("reviewed_main") == prior_main
          and saved.get("request_sha256") == request_sha
          and saved.get("candidate_sha256") == artifact_sha
          and _neighbor_prior_matches(saved["neighbors"], neighbors)
          and saved.get("dependent_identity") == dependent_identity, "PRIOR_BACKUP_DRIFT")
    for unit, binding in previous.items():
        path = backup / (unit + ".prior.json")
        _protected(path)
        prior = json.loads(path.read_bytes())
        _need(prior.get("binding_hex") == (binding.hex() if binding is not None else None)
              and prior.get("unit", {}).get("Id") == unit, "PRIOR_ROLLBACK_BINDING_DRIFT")
    return len(admissions) + 1


def _load_observer_adapter(
    reviewed_main: str, git_bytes: Callable[..., bytes], state_root: Path,
) -> Any:
    """Load fixed reviewed evidence/adapter modules in the controller's sealed closure."""
    closure = Path(__file__).resolve().parent
    _need(_component_closure_matches(closure, state_root), "OBSERVER_CLOSURE_IDENTITY")
    _protected(closure, directory=True)
    names = (
        "observer_gap_acceptance_865", "observer_retained_resume_865",
        "component_release_observer_gap_recovery_865", "component_release_observer",
    )
    for name in names:
        _need(name not in sys.modules, "OBSERVER_IMPORT_PREEXISTING")
        data = git_bytes("show", reviewed_main + ":operations/infrastructure/" + name + ".py")
        _need(0 < len(data) <= 1024 * 1024, "OBSERVER_MODULE_BOUNDS")
        compile(data, name, "exec")
        _write(closure / (name + ".py"), data, 0, 0o400)
    for name in names:
        module = importlib.import_module(name)
        _need(Path(module.__file__).resolve() == closure / (name + ".py"),
              "OBSERVER_IMPORT_DRIFT")
    return sys.modules[names[-1]]


def _registry_delivery_root() -> tuple[Path, int]:
    """Admit an existing non-secret projection; never create or chmod it."""
    root = _COMPONENTS / "registry-receipts"
    gid = grp.getgrnam("cripta").gr_gid
    _need(gid != 0, "REGISTRY_DELIVERY_ROOT")
    for parent in reversed(root.parents):
        _protected(parent, directory=True)
    info = _protected(root, directory=True)
    _need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o750,
          "REGISTRY_DELIVERY_ROOT")
    return root, gid


def _load_registry_writer(
    reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, lock_path: Path, lock_fd: int,
) -> Any:
    """Construct the registry backend inside the existing verified release rail.

    The registry directory is prepared separately under the same admitted root
    actor. This factory does not create the schema, select a graph, start a
    service or enable any migration automatically.
    """
    import types

    _need(os.geteuid() == 0 and _SHA.fullmatch(reviewed_main) is not None,
          "REGISTRY_CONTROLLER_ACTOR")
    closure = Path(__file__).resolve().parent
    _need(closure.parent == state_root and closure.name.startswith("component-verified-"),
          "REGISTRY_CLOSURE_IDENTITY")
    _protected(closure, directory=True)
    lock_info = _protected(lock_path)
    held = os.fstat(lock_fd)
    _need((held.st_dev, held.st_ino) == (lock_info.st_dev, lock_info.st_ino),
          "REGISTRY_LOCK_IDENTITY")
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    source_check()
    root = state_root / "component-registry"
    info = _protected(root, directory=True)
    _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o700,
          "REGISTRY_RECEIPT_ROOT")
    delivery_root, delivery_gid = _registry_delivery_root()
    paths = (
        ("bybit_workbench.component_compatibility_registry",
         "src/bybit_workbench/component_compatibility_registry.py"),
        ("component_registry_receipts", "operations/infrastructure/component_registry_receipts.py"),
        ("component_registry_writer", "operations/infrastructure/component_registry_writer.py"),
        ("component_registry_peer", "operations/infrastructure/component_registry_peer.py"),
    )
    sources = tuple((name, git_bytes("show", reviewed_main + ":" + path))
                    for name, path in paths)
    host_source = (
        "component_dependency_closure",
        git_bytes("show", reviewed_main +
                  ":operations/infrastructure/component_dependency_closure.py"),
    )
    loaded = []
    try:
        for name, data in (*sources, host_source):
            _need(0 < len(data) <= 1024*1024, "REGISTRY_MODULE_IDENTITY")
            if name == host_source[0] and name in sys.modules:
                # Backfill uses the existing verified dependency adapter first.
                # Reuse only that exact protected module, never an arbitrary import.
                path = closure / (name + ".py")
                _protected(path)
                _need(Path(sys.modules[name].__file__).resolve() == path
                      and path.read_bytes() == data, "REGISTRY_MODULE_IDENTITY")
                continue
            _need(name not in sys.modules, "REGISTRY_MODULE_IDENTITY")
            module = types.ModuleType(name)
            module.__file__ = str(closure / (name.rsplit(".", 1)[-1] + ".py"))
            sys.modules[name] = module
            loaded.append(name)
            exec(compile(data, module.__file__, "exec"), module.__dict__)
            module.__dict__["__cripta_reviewed_main__"] = reviewed_main
            module.__dict__["__cripta_source_sha256__"] = _hash(data)
        peer = sys.modules["component_registry_peer"]
        writer = sys.modules["component_registry_writer"]
        receipts = sys.modules["component_registry_receipts"]
        source_check()
        backend = writer.RegistryWriter(
            peer.RegistryPeer(peer.local_runner(sources)),
            receipts.ReceiptDirectory(
                root, owner_uid=0, delivery=receipts.RuntimeReceiptDirectory(
                    delivery_root, owner_uid=0, reader_gid=delivery_gid,
                ),
            ),
        )
        return sys.modules[host_source[0]].DependencyRegistryWriter(
            backend, _COMPONENTS / "dependencies", owner_uid=0,
        )
    except BaseException:
        for name in reversed(loaded):
            sys.modules.pop(name, None)
        raise


def _load_registry_inventory(
    reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, lock_path: Path, lock_fd: int,
) -> tuple[Any, Any]:
    """Read-only backfill helper inside the existing verified management closure.

    No selector or standalone privileged command is introduced. The controller
    must separately admit the complete reviewed contract graph and legacy
    shadow probes before registry preparation/activation.
    """
    closure = Path(__file__).resolve().parent
    _need(os.geteuid() == 0 and _component_closure_matches(closure, state_root),
          "REGISTRY_CLOSURE_IDENTITY")
    _protected(closure, directory=True)
    info = _protected(lock_path)
    held = os.fstat(lock_fd)
    _need((info.st_dev, info.st_ino) == (held.st_dev, held.st_ino), "REGISTRY_LOCK_IDENTITY")
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    source_check()
    name = "component_registry_backfill"
    path = closure / (name + ".py")
    data = git_bytes("show", reviewed_main + ":operations/infrastructure/" + name + ".py")
    _need(0 < len(data) <= 1024*1024, "REGISTRY_MODULE_BOUNDS")
    dependencies = ("component_dependency_prepare", "component_dependency_closure")
    if any(dependency in sys.modules for dependency in dependencies):
        _need(all(dependency in sys.modules for dependency in dependencies),
              "REGISTRY_MODULE_IDENTITY")
        for dependency in dependencies:
            verified = closure / (dependency + ".py")
            _protected(verified)
            _need(Path(sys.modules[dependency].__file__).resolve() == verified
                  and verified.read_bytes() == git_bytes(
                      "show", reviewed_main + ":operations/infrastructure/" + dependency + ".py",
                  ), "REGISTRY_MODULE_IDENTITY")
        stage = sys.modules[dependencies[0]]
        _need(stage.dep is sys.modules[dependencies[1]], "REGISTRY_MODULE_IDENTITY")
    else:
        _need(name not in sys.modules, "REGISTRY_MODULE_IDENTITY")
        stage = _load_dependency_prepare(reviewed_main, git_bytes, state_root)
    if name in sys.modules:
        module = sys.modules[name]
        _protected(path)
        _need(Path(module.__file__).resolve() == path and path.read_bytes() == data,
              "REGISTRY_MODULE_IDENTITY")
    else:
        compile(data, name, "exec")
        _write(path, data, 0, 0o400)
        module = importlib.import_module(name)
        _need(Path(module.__file__).resolve() == path, "REGISTRY_MODULE_IDENTITY")
    return module, stage


def _collect_registry_inventory(
    reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, lock_path: Path, lock_fd: int,
    *, observation_only: bool = False,
) -> Any:
    module, stage = _load_registry_inventory(
        reviewed_main, git_bytes, source_check, state_root, lock_path, lock_fd,
    )
    return module.collect_inventory(
        stage=stage, reviewed_main=reviewed_main, git_bytes=git_bytes,
        source_check=source_check, state_root=state_root, backup_root=backup_root,
        lock_path=lock_path, lock_fd=lock_fd,
        **({"observation_only": True} if observation_only else {}),
    )


def _observation_layout(state_root: Path, backup_root: Path) -> tuple[
    Path, dict[Path, tuple[int, int, int]],
]:
    """Exact existing evidence roots; no caller-supplied parent exceptions."""
    state_parent = Path("/var/lib/cripta")
    data_parent = Path("/data/cripta")
    archive = data_parent / "script_archive"
    release_root = state_parent / "release"
    _need(os.geteuid() == os.getegid() == 0
          and state_root == state_parent / "release-controller"
          and backup_root == archive / "release_backups"
          and _GLOBAL.parent == release_root, "REGISTRY_OBSERVATION_ROOT_SCOPE")
    actor = pwd.getpwnam("cripta")
    gid = grp.getgrnam("cripta").gr_gid
    _need(actor.pw_uid != 0 and actor.pw_gid == gid != 0,
          "REGISTRY_OBSERVATION_PARENT_ACTOR")
    return release_root, {
        state_parent: (actor.pw_uid, gid, 0o750),
        data_parent: (actor.pw_uid, gid, 0o750),
        archive: (0, gid, 0o750),
        state_root: (0, 0, 0o700),
        backup_root: (0, 0, 0o700),
        release_root: (0, gid, 0o750),
    }


def _observe_registry_inventory(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, lock_path: Path,
) -> str:
    """Fixed observation, never a registry writer or service actuator."""
    request = json.loads(raw)
    _need(request == {"schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_INVENTORY"}
          and type(request["schema_version"]) is int, "REGISTRY_OBSERVATION_REQUEST")
    source_check()
    _need(_reviewed_request_bytes(reviewed_main, _hash(raw), git_bytes) == raw,
          "REGISTRY_OBSERVATION_SOURCE")
    release_root, layout = _observation_layout(state_root, backup_root)
    _protected(state_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    token = _OBSERVATION_CLOSURE.set(True)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        module, stage = _load_registry_inventory(
            reviewed_main, git_bytes, source_check, state_root, lock_path, fd,
        )
        with module._pinned_inventory_roots(
            state_root, backup_root, release_root=release_root, layout=layout,
        ):
            result = module.collect_inventory(
                stage=stage, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root, backup_root=backup_root,
                lock_path=lock_path, lock_fd=fd, observation_only=True,
            )
            _need({m.component for m in result} == set(stage.registered_component_scope())
                  and len(result) == 23 and sum(len(m.processes) for m in result) == 24,
                  "REGISTRY_OBSERVATION_SCOPE")
            data = _json({
                "schema_version": 1, "state": "PHYSICAL_INVENTORY_OBSERVED",
                "reviewed_main": reviewed_main, "request_sha256": _hash(raw),
                "observed_at": datetime.now(UTC).isoformat(),
                "inventory_sha256": module.inventory_digest(result),
                "physical_inventory": module.inventory_snapshot(result),
                "activation_authority": False, "registry_written": False,
            })
            source_check()
            anchor = module._inventory_anchor(state_root)
            _need(anchor is not None and anchor.path == state_root,
                  "REGISTRY_OBSERVATION_RECEIPT_ROOT")
            key = anchor.publish_inventory_receipt(data)
            _need(key == _hash(data), "REGISTRY_OBSERVATION_RECEIPT")
        print("REGISTRY_INVENTORY_RECEIPT=" + key, flush=True)
        print("REGISTRY_INVENTORY_COUNTS=23/24 activation_authority=NO", flush=True)
        return "COMPONENT_STATUS_OBSERVED"
    finally:
        _OBSERVATION_CLOSURE.reset(token)
        os.close(fd)


def _load_registry_shadow_verifiers(
    reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, lock_path: Path, lock_fd: int,
) -> Any:
    """Fixed controller-only verification closure, loaded from exact Git bytes.

    No runtime package search, filesystem creation or child process is needed.
    Evidence collection remains a separate trusted, least-privilege actor;
    this loader does not run a database/Exchange/IPC probe or activate a graph.
    """
    import types

    closure = Path(__file__).resolve().parent
    _need(os.geteuid() == 0 and _SHA.fullmatch(reviewed_main) is not None
          and _component_closure_matches(closure, state_root), "REGISTRY_SHADOW_CLOSURE")
    _protected(closure, directory=True)
    info = _protected(lock_path)
    held = os.fstat(lock_fd)
    _need((info.st_dev, info.st_ino) == (held.st_dev, held.st_ino), "REGISTRY_LOCK_IDENTITY")
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    base_paths: tuple[tuple[str, str], ...] = ()
    backfill = sys.modules.get("component_registry_backfill")
    read_scope = getattr(backfill, "_PREINITIAL_INVENTORY_READ", None)
    if _OBSERVATION_CLOSURE.get() or (read_scope is not None and read_scope.get()):
        # Pure in-memory plan construction only. Do NOT construct the
        # registry writer/backend, peer connection or receipt delivery root.
        _need("component_registry_backfill" in sys.modules, "REGISTRY_SHADOW_PREREQUISITE")
        base_paths = (
            ("bybit_workbench.component_compatibility_registry",
             "src/bybit_workbench/component_compatibility_registry.py"),
            ("component_registry_receipts", "operations/infrastructure/component_registry_receipts.py"),
            ("component_registry_writer", "operations/infrastructure/component_registry_writer.py"),
        )
    else:
        _need(all(name in sys.modules for name in (
            "bybit_workbench.component_compatibility_registry",
            "component_registry_writer", "component_registry_receipts", "component_registry_backfill",
        )), "REGISTRY_SHADOW_PREREQUISITE")
    catalogue = "bybit_workbench.p90_component_contracts"
    paths = (
        *base_paths,
        (catalogue, "src/bybit_workbench/p90_component_contracts.py"),
        *((name, "operations/infrastructure/" + name + ".py") for name in (
            "component_registry_health_shadow",
            "component_registry_account_shadow",
            "component_registry_r06_shadow",
            "component_registry_observer_market_shadow",
            "component_registry_private_proof_shadow",
            "component_registry_private_proof_endpoint",
            "component_registry_private_proof_collector",
            "component_registry_remaining_sources",
            "component_registry_remaining_live",
            "component_registry_account_health_collector",
            "component_registry_market_collector",
        )),
    )
    source_check()
    preloaded: set[str] = set()
    for name, path in base_paths:
        module = sys.modules.get(name)
        if module is None:
            continue
        data = git_bytes("show", reviewed_main + ":" + path)
        _need(
            module.__dict__.get("__name__") == name
            and module.__dict__.get("__file__")
                == str(closure / (name.rsplit(".", 1)[-1] + ".py"))
            and module.__dict__.get("__cripta_reviewed_main__") == reviewed_main
            and module.__dict__.get("__cripta_source_sha256__") == _hash(data),
            "REGISTRY_SHADOW_PREEXISTING",
        )
        preloaded.add(name)
    remaining = tuple((name, path) for name, path in paths if name not in preloaded)
    _need(all(name not in sys.modules for name, _ in remaining), "REGISTRY_SHADOW_PREEXISTING")
    verified = []
    for name, path in paths:
        if name in preloaded:
            continue
        data = git_bytes("show", reviewed_main + ":" + path)
        _need(0 < len(data) <= 1024 * 1024, "REGISTRY_SHADOW_MODULE_BOUNDS")
        origin = "<reviewed:" + reviewed_main + ":" + path + ">"
        verified.append((name, origin, compile(data, origin, "exec")))
    source_check()
    loaded = []
    try:
        for name, origin, code in verified:
            _need(name not in sys.modules, "REGISTRY_SHADOW_PREEXISTING")
            module = types.ModuleType(name)
            module.__file__ = origin
            module.__package__ = name.rpartition(".")[0]
            sys.modules[name] = module
            loaded.append(name)
            exec(code, module.__dict__)
        source_check()
        return sys.modules[catalogue]
    except BaseException:
        for name in reversed(loaded):
            sys.modules.pop(name, None)
        raise



def _collect_registry_shadow_evidence(
    *, reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    inventory: Any, stage: Any, backfill: Any, catalogue: Any,
) -> tuple[Any, dict[str, Any], str]:
    """The fixed observation operation owns every endpoint result.

    Draft receipts exist only in memory. No caller evidence, registry backend,
    database writes or service actuator. Legacy verdicts are derived from
    actual verified observations; compatibility is not financial readiness.
    """
    from component_registry_health_shadow import collect_owner_health
    from component_registry_private_proof_collector import collect_private_proof
    from component_registry_remaining_live import collect_remaining_live
    from component_registry_remaining_sources import collect_remaining_replay

    before = backfill.inventory_digest(inventory)
    generation = "shadow-" + before
    releases = tuple(member.release() for member in inventory)
    provided = tuple(p for release in releases for p in catalogue.declared_provisions(release))
    required = tuple(q for release in releases for q in catalogue.declared_requirements(release))
    lanes = catalogue.declared_lane_scope()
    _need(len(lanes) == len(required) == 28, "REGISTRY_SHADOW_SCOPE")
    catalogue.require_declared_graph(releases, provided, required, lanes)
    plan = backfill._initial_graph_plan(
        generation_id=generation, inventory=inventory, provided=provided, required=required,
    )
    args = dict(components=stage._COMPONENTS, reviewed_main=reviewed_main,
                git_bytes=git_bytes, source_check=source_check, inventory=inventory, plan=plan)
    source_check()
    # Replay may be the slower operation. Collect current market/health
    # samples after it; each original reader owns its own freshness checks.
    replay = collect_remaining_replay(**args)
    remaining = collect_remaining_live(**args, replay=replay)
    private = collect_private_proof(**args, observed_at=datetime.now(UTC))
    evidence = _collect_registry_initial_attestation(
        inventory=inventory, plan=plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        source_check=source_check, stage=stage, backfill=backfill, catalogue=catalogue,
    )
    owner = collect_owner_health(**args)
    evidence = backfill.bind_initial_collected_evidence(
        evidence, owner_health=owner, private_proof=private, remaining=remaining,
    )
    result = backfill.verify_initial_shadow(
        generation_id=generation, inventory=inventory, evidence=evidence,
    )
    _need(backfill.inventory_digest(inventory) == before
          and result["inventory_sha256"] == before
          and result["activation_authority"] is False and result["registry_written"] is False
          and len(result["lanes"]) == 28, "REGISTRY_SHADOW_RESULT")
    source_check()
    return evidence, result, generation


def _preinitial_references(request: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    """Only the two proved FLAT-parser prerequisites; not an activation request."""
    _need(set(request) == {"schema_version", "operation", "mode", "prepared"}
          and type(request["schema_version"]) is int and request["schema_version"] == 6
          and request["operation"] == "OBSERVE_COMPONENT_REGISTRY_SHADOW"
          and request["mode"] == "PREINITIAL_PREREQUISITE"
          and isinstance(request["prepared"], list) and 1 <= len(request["prepared"]) <= 2,
          "REGISTRY_PREINITIAL_REQUEST")
    refs = tuple(request["prepared"])
    for row in refs:
        _need(isinstance(row, dict) and set(row) == {
            "component", "prepare_commit", "prepare_request_sha256", "prepare_receipt_sha256",
        } and row["component"] in ("ENTRY_OBSERVER", "GATEWAY")
              and isinstance(row["prepare_commit"], str)
              and _SHA.fullmatch(row["prepare_commit"]) is not None
              and all(isinstance(row[k], str) and _DIGEST.fullmatch(row[k]) is not None
                      for k in ("prepare_request_sha256", "prepare_receipt_sha256")),
              "REGISTRY_PREINITIAL_REFERENCE")
    components = tuple(row["component"] for row in refs)
    _need(components in (("ENTRY_OBSERVER",), ("GATEWAY",), ("ENTRY_OBSERVER", "GATEWAY")),
          "REGISTRY_PREINITIAL_REFERENCE_SCOPE")
    return refs


def _preinitial_request_scope(
    request: dict[str, Any],
) -> tuple[tuple[dict[str, Any], ...], frozenset[str]]:
    """Return the typed preinitial scope without widening old references."""
    if isinstance(request, dict) and request.get("mode") == "PREINITIAL_EXIT":
        _need(set(request) == {
            "schema_version", "operation", "mode", "component",
        } and type(request["schema_version"]) is int
              and request["schema_version"] == 6
              and request["operation"] == "OBSERVE_COMPONENT_REGISTRY_SHADOW"
              and request["component"] == "EXIT",
              "REGISTRY_PREINITIAL_EXIT_REQUEST")
        return (), frozenset({"EXIT"})
    refs = _preinitial_references(request)
    return refs, frozenset(ref["component"] for ref in refs)


def _collect_preinitial_evidence(
    *, refs: tuple[dict[str, Any], ...], reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], inventory: Any, stage: Any, backfill: Any, catalogue: Any,
    state_root: Path, backup_root: Path, changed_components: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Observe prepared bytes separately from the real installed endpoint graph.

    No registry backend, candidate delivery, actuator or ACTIVE generation.
    Successful groups are observations, not a substitute for final shadow
    verification; domain refusals stay visible in the separate receipt.
    """
    from bybit_workbench.component_compatibility_registry import ActiveSelection
    from component_registry_account_health_collector import (
        AccountHealthCollectorBlocked, collect_account_health,
    )
    from component_registry_health_shadow import HealthShadowBlocked, collect_owner_health
    from component_registry_market_collector import MarketCollectorBlocked, collect_market_shadow
    from component_registry_private_proof_collector import (
        collect_preinitial_exit_private_proof, collect_prepared_private_proof,
    )
    from component_registry_private_proof_shadow import PrivateProofShadowBlocked
    from component_registry_remaining_live import collect_remaining_live
    from component_registry_remaining_sources import (
        RemainingSourceBlocked, collect_remaining_replay,
    )
    from component_registry_writer import build_plan

    before = backfill.inventory_digest(inventory)
    releases = tuple(member.release() for member in inventory)
    provided = tuple(p for release in releases for p in catalogue.declared_provisions(release))
    required = tuple(q for release in releases for q in catalogue.declared_requirements(release))
    lanes = catalogue.declared_lane_scope()
    _need(len(lanes) == len(required) == 28, "REGISTRY_PREINITIAL_LANES")
    catalogue.require_declared_graph(releases, provided, required, lanes)
    changed = (frozenset(ref["component"] for ref in refs)
               if changed_components is None else changed_components)
    expected_counts = {
        frozenset({"ENTRY_OBSERVER"}): 6,
        frozenset({"GATEWAY"}): 8,
        frozenset({"ENTRY_OBSERVER", "GATEWAY"}): 13,
        frozenset({"EXIT"}): 9,
    }
    affected = {(q.component_id, q.requirement_id) for q in required
                if q.component_id in changed or q.provider_component_id in changed}
    _need(changed in expected_counts and len(affected) == expected_counts[changed]
          and affected <= lanes, "REGISTRY_PREINITIAL_AFFECTED_SCOPE")
    # Exactly the same *in-memory draft* as installed shadow. Its temporary
    # receipts only bind the current collectors; never written or activated.
    draft = "shadow-" + before
    plan = build_plan(
        generation_id=draft, previous_generation=None,
        selected=tuple(ActiveSelection(draft, release, draft, release) for release in releases),
        provided=provided, required=required,
        installed_at={member.component: member.accepted_at for member in inventory},
    )
    args = dict(components=stage._COMPONENTS, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, inventory=inventory, plan=plan)
    groups: dict[str, Any] = {
        component + "_prepared_private_proof": {
            "state": "NOT_CHECKED", "reason": "NO_PREPARED_REFERENCE",
        }
        for component in ("ENTRY_OBSERVER", "GATEWAY") if component not in changed
    }

    def observe(name: str, call: Callable[[], Any], blocked: type[RuntimeError]) -> None:
        source_check()
        try:
            rows = call()
        except blocked as exc:
            # Only the existing typed collector refusal is recorded, never
            # arbitrary exceptions, raw SQL/IPC output or tool-policy bypass.
            reason = str(exc).partition(":")[0]
            _need(re.fullmatch(r"[A-Z][A-Z0-9_]{1,127}", reason) is not None,
                  "REGISTRY_PREINITIAL_REFUSAL_FORMAT")
            groups[name] = {"state": "BLOCKED", "reason": reason}
        else:
            groups[name] = {"state": "OBSERVED", "evidence": rows}
        source_check()
        _need(backfill.inventory_digest(inventory) == before,
              "REGISTRY_PREINITIAL_INVENTORY_DRIFT")

    # Verify the exact protected preparation and actual prior/provider roots.
    # A prepared endpoint is never passed as an installed inventory member.
    for ref in refs:
        component = ref["component"]
        commit = ref["prepare_commit"]
        git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
        prepared = _reviewed_request_bytes(commit, ref["prepare_request_sha256"], git_bytes)
        _need(_hash(prepared) == ref["prepare_request_sha256"]
              and stage._successor_request(prepared)["component"] == component,
              "REGISTRY_PREINITIAL_PREPARATION_DRIFT")
        def candidate_probe(
            ref: dict[str, Any] = ref, prepared: bytes = prepared,
        ) -> dict[str, Any]:
            return collect_prepared_private_proof(
                stage=stage, selection=ref, prepared=prepared, reviewed_main=reviewed_main,
                git_bytes=git_bytes, source_check=source_check, state_root=state_root,
                backup_root=backup_root, inventory=inventory, observed_at=datetime.now(UTC),
            )

        observe(component + "_prepared_private_proof", candidate_probe, PrivateProofShadowBlocked)
        row = groups[component + "_prepared_private_proof"]
        if row["state"] == "OBSERVED":
            proof = row["evidence"]
            _need(proof["evidence_kind"] == "PREPARED_PRIVATE_PROOF_ENDPOINT"
                  and proof["consumer"] == component
                  and proof["prepare_receipt_sha256"] == ref["prepare_receipt_sha256"]
                  and proof["inventory_sha256"] == before
                  and proof["candidate_loaded"] is False
                  and proof["activation_authority"] is False
                  and proof["registry_written"] is False,
                  "REGISTRY_PREINITIAL_PREPARED_AUTHORITY")

    # The previous full shadow stopped on the first installed FLAT parser.
    # Collect every independent *installed* group without substituting
    # the candidates, preserving exact failures as diagnostic evidence.
    observe("remaining_replay", lambda: collect_remaining_replay(**args), RemainingSourceBlocked)
    if groups["remaining_replay"]["state"] == "OBSERVED":
        observe("remaining_live", lambda: collect_remaining_live(
            **args, replay=groups["remaining_replay"]["evidence"],
        ), RemainingSourceBlocked)
    else:
        groups["remaining_live"] = {"state": "NOT_CHECKED", "reason": "REPLAY_REQUIRED"}
    observe("exit_private_proof", lambda: collect_preinitial_exit_private_proof(
        **args, observed_at=datetime.now(UTC),
    ), PrivateProofShadowBlocked)
    observe("account_health", lambda: collect_account_health(**args), AccountHealthCollectorBlocked)
    observe("market", lambda: collect_market_shadow(**args), MarketCollectorBlocked)
    observe("owner_health", lambda: collect_owner_health(**args), HealthShadowBlocked)
    # Keep installed and candidate scopes separate even if every collector
    # succeeds. The current group evidence still belongs to the prior roots.
    scopes = {
        "ENTRY_OBSERVER_prepared_private_proof": {("ENTRY_OBSERVER", "private-proof")},
        "GATEWAY_prepared_private_proof": {("GATEWAY", "private-proof")},
        "exit_private_proof": {("EXIT", "private-proof")},
        "remaining_live": {
            ("PRIVATE_RUNTIME", "entry-main-command"), ("PRIVATE_RUNTIME", "entry-sub-command"),
            ("PRIVATE_RUNTIME", "exit-command"), ("EXIT", "private-position"),
            ("EXIT", "postfill-source"), ("EXIT", "native-mfe-closed5m"),
        },
        "market": {
            ("ENTRY_OBSERVER", "market-publication"), ("EXIT", "market-publication"),
            ("PRIVATE_RUNTIME", "market-quote"), ("EXIT", "market-quote"),
        },
        "owner_health": {
            ("LIFECYCLE_SUPERVISOR", "observer-status"),
            ("LIFECYCLE_SUPERVISOR", "exit-status"), ("GATEWAY", "exit-status"),
        },
    }
    assigned = set().union(*scopes.values())
    scopes["account_health"] = set(lanes) - assigned
    _need(assigned <= lanes and len(scopes["account_health"]) == 12
          and sum(map(len, scopes.values())) == len(lanes), "REGISTRY_PREINITIAL_GROUP_SCOPE")

    def identities(rows: Any) -> set[tuple[str, str]]:
        return {(row["consumer"], row["lane"]) for row in rows}

    for name in ("remaining_live", "market", "owner_health"):
        if groups[name]["state"] == "OBSERVED":
            rows = groups[name]["evidence"]
            _need(identities(rows) == scopes[name] and len(rows) == len(scopes[name]),
                  "REGISTRY_PREINITIAL_GROUP_COVERAGE")
    if groups["exit_private_proof"]["state"] == "OBSERVED":
        rows = groups["exit_private_proof"]["evidence"]
        _need(len(rows) == 1 and identities([r["source"] for r in rows])
              == scopes["exit_private_proof"], "REGISTRY_PREINITIAL_EXIT_COVERAGE")
    if groups["account_health"]["state"] == "OBSERVED":
        account, health, equality, baseline = groups["account_health"]["evidence"]
        keys = identities((*account, *health, *baseline))
        keys.update((r["consumer"], "r06-checkpoint") for r in equality)
        _need(keys == scopes["account_health"]
              and len(account) + len(health) + len(equality) + len(baseline) == 13,
              "REGISTRY_PREINITIAL_ACCOUNT_COVERAGE")
    for name, scope in scopes.items():
        groups[name]["lanes"] = sorted(scope)
        groups[name]["evidence_scope"] = (
            "PREPARED_ISOLATED" if name.endswith("_prepared_private_proof")
            else "CURRENT_INSTALLED"
        )
    groups["remaining_replay"]["evidence_scope"] = "CURRENT_INSTALLED_REPLAY"
    return {
        "state": "PREINITIAL_EVIDENCE_OBSERVED", "inventory_sha256": before,
        "declared_lane_count": len(lanes), "affected_lanes": sorted(affected),
        "groups": groups, "activation_authority": False, "registry_written": False,
        "runtime_behavior_verified": False, "full_shadow_verified": False,
    }


def _observe_registry_shadow(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, lock_path: Path,
    job_receipt: Callable[[str, bytes], None] | None = None,
) -> str:
    """Fixed full directed shadow/parity observation, no activation path."""
    request = json.loads(raw)
    preinitial = isinstance(request, dict) and request.get("mode") in (
        "PREINITIAL_PREREQUISITE", "PREINITIAL_EXIT",
    )
    refs, changed_components = _preinitial_request_scope(request) if preinitial else ((), None)
    if not preinitial:
        _need(request == {"schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_SHADOW"}
              and type(request["schema_version"]) is int, "REGISTRY_SHADOW_REQUEST")
    source_check()
    _need(_reviewed_request_bytes(reviewed_main, _hash(raw), git_bytes) == raw,
          "REGISTRY_SHADOW_SOURCE")
    release_root, layout = _observation_layout(state_root, backup_root)
    _protected(state_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    token = _OBSERVATION_CLOSURE.set(True)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        module, stage = _load_registry_inventory(
            reviewed_main, git_bytes, source_check, state_root, lock_path, fd,
        )
        with module._pinned_inventory_roots(
            state_root, backup_root, release_root=release_root, layout=layout,
        ):
            def collect() -> Any:
                inventory = module.collect_inventory(
                    stage=stage, reviewed_main=reviewed_main, git_bytes=git_bytes,
                    source_check=source_check, state_root=state_root, backup_root=backup_root,
                    lock_path=lock_path, lock_fd=fd, observation_only=True,
                )
                _need({m.component for m in inventory} == set(stage.registered_component_scope())
                      and len(inventory) == 23 and sum(len(m.processes) for m in inventory) == 24,
                      "REGISTRY_SHADOW_PHYSICAL_SCOPE")
                return inventory

            inventory = collect()
            catalogue = _load_registry_shadow_verifiers(
                reviewed_main, git_bytes, source_check, state_root, lock_path, fd,
            )
            if preinitial:
                result = _collect_preinitial_evidence(
                    refs=refs, reviewed_main=reviewed_main, git_bytes=git_bytes,
                    source_check=source_check, inventory=inventory, stage=stage,
                    backfill=module, catalogue=catalogue, state_root=state_root,
                    backup_root=backup_root, changed_components=changed_components,
                )
                before = module.inventory_digest(inventory)
                _need(result["inventory_sha256"] == before
                      and module.inventory_digest(collect()) == before,
                      "REGISTRY_PREINITIAL_COHORT_DRIFT")
                data = _json({
                    **result, "schema_version": 1, "reviewed_main": reviewed_main,
                    "request_sha256": _hash(raw), "observed_at": datetime.now(UTC).isoformat(),
                    "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                    "physical_inventory": module.inventory_snapshot(inventory),
                })
                source_check()
                anchor = module._inventory_anchor(state_root)
                _need(anchor is not None and anchor.path == state_root,
                      "REGISTRY_PREINITIAL_RECEIPT_ROOT")
                key = anchor.publish_preinitial_receipt(data)
                _need(key == _hash(data), "REGISTRY_PREINITIAL_RECEIPT")
                if job_receipt is not None:
                    path = state_root / ("registry-preinitial-" + key + ".json")
                    info = anchor.inspect(path)
                    _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600,
                          "JOB_OBSERVATION_RECEIPT_MODE")
                    stored = anchor.read(path, 4 * 1024 * 1024, expected=info)
                    _need(stored == data, "JOB_OBSERVATION_RECEIPT_DRIFT")
                    job_receipt(key, stored)
                print("REGISTRY_PREINITIAL_RECEIPT=" + key, flush=True)
                print("REGISTRY_PREINITIAL_GROUPS=" + _json({
                    name: {k: row[k] for k in ("state", "reason") if k in row}
                    for name, row in result["groups"].items()
                }).decode("ascii"), flush=True)
                print("REGISTRY_PREINITIAL_FULL_SHADOW_VERIFIED=NO", flush=True)
                return "COMPONENT_STATUS_OBSERVED"
            evidence, result, generation = _collect_registry_shadow_evidence(
                reviewed_main=reviewed_main, git_bytes=git_bytes, source_check=source_check,
                inventory=inventory, stage=stage, backfill=module, catalogue=catalogue,
            )
            before = module.inventory_digest(inventory)
            _need(evidence.inventory_sha256 == result["inventory_sha256"] == before
                  and module.inventory_digest(collect()) == before, "REGISTRY_SHADOW_COHORT_DRIFT")
            _need(result["state"] == "SHADOW_PARITY_VERIFIED"
                  and result["activation_authority"] is False and result["registry_written"] is False
                  and len(result["lanes"]) == 28, "REGISTRY_SHADOW_RESULT")
            data = _json({
                "schema_version": 1, "state": "SHADOW_PARITY_VERIFIED",
                "reviewed_main": reviewed_main, "request_sha256": _hash(raw),
                "observed_at": datetime.now(UTC).isoformat(), "generation_id": generation,
                "inventory_sha256": before, "physical_inventory": module.inventory_snapshot(inventory),
                "comparison": result, "activation_authority": False, "registry_written": False,
                "legacy": [[c, lane, evidence.legacy[c, lane]]
                           for c, lane in sorted(evidence.reviewed_lanes)],
                **{name: getattr(evidence, name) for name in (
                    "r06_equality", "market_shadow", "health_shadow", "account_shadow",
                    "baseline_shadow", "private_proof_shadow", "remaining_endpoint_shadow",
                )},
            })
            source_check()
            anchor = module._inventory_anchor(state_root)
            _need(anchor is not None and anchor.path == state_root, "REGISTRY_SHADOW_RECEIPT_ROOT")
            key = anchor.publish_shadow_receipt(data)
            _need(key == _hash(data), "REGISTRY_SHADOW_RECEIPT")
            if job_receipt is not None:
                path = state_root / ("registry-shadow-" + key + ".json")
                info = anchor.inspect(path)
                _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600,
                      "JOB_OBSERVATION_RECEIPT_MODE")
                stored = anchor.read(path, 4 * 1024 * 1024, expected=info)
                _need(stored == data, "JOB_OBSERVATION_RECEIPT_DRIFT")
                job_receipt(key, stored)
        print("REGISTRY_SHADOW_RECEIPT=" + key, flush=True)
        print("REGISTRY_SHADOW_COUNTS=28/28 activation_authority=NO", flush=True)
        return "COMPONENT_STATUS_OBSERVED"
    finally:
        _OBSERVATION_CLOSURE.reset(token)
        os.close(fd)


_JOB_PREPARATION_RECEIPT: ContextVar[Callable[[Path, bytes, bytes], None] | None] = ContextVar(
    "job_preparation_receipt", default=None,
)
_JOB_PREPARATION_PUBLICATION: ContextVar[tuple[str, str] | None] = ContextVar(
    "job_preparation_publication", default=None,
)


def _job_preparation_publication(raw: bytes, reviewed_main: str) -> str:
    """Separate immutable artifact provenance from the loaded controller tree."""
    context = _JOB_PREPARATION_PUBLICATION.get()
    if context is None:
        return reviewed_main
    publication, expected = context
    _need(_SHA.fullmatch(publication) is not None and expected == _hash(raw),
          "JOB_PREPARATION_PUBLICATION")
    return publication


def _notify_job_preparation(path: Path, raw: bytes, receipt: bytes) -> None:
    """Called by the existing locked adapter only after preparation readback."""
    capture = _JOB_PREPARATION_RECEIPT.get()
    if capture is not None:
        capture(path, raw, receipt)


def _read_job_preparation(path: Path, *, state_root: Path, raw: bytes,
                          expected: bytes) -> bytes:
    """Read the fixed receipt by descriptor while the actuator owns its lock."""
    _need(path == state_root / ("successor-" + _hash(raw) + ".json"),
          "JOB_PREPARATION_RECEIPT_PATH")
    root = _protected(state_root, directory=True)

    def identity(info: os.stat_result) -> tuple[int, ...]:
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
                info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    parent = os.open(state_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        _need((os.fstat(parent).st_dev, os.fstat(parent).st_ino) == (root.st_dev, root.st_ino),
              "JOB_PREPARATION_ROOT_DRIFT")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=parent)
        try:
            before = os.fstat(fd)
            _need(stat.S_ISREG(before.st_mode) and before.st_uid == before.st_gid == 0
                  and stat.S_IMODE(before.st_mode) == 0o600 and before.st_nlink == 1
                  and 0 < before.st_size <= 4096, "JOB_PREPARATION_RECEIPT_MODE")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                stored = stream.read(4097)
            _need(len(stored) == before.st_size and stored == expected
                  and identity(os.fstat(fd)) == identity(before)
                  and identity(os.stat(path.name, dir_fd=parent, follow_symlinks=False))
                  == identity(before), "JOB_PREPARATION_RECEIPT_DRIFT")
        finally:
            os.close(fd)
        after = _protected(state_root, directory=True)
        _need((after.st_dev, after.st_ino) == (root.st_dev, root.st_ino),
              "JOB_PREPARATION_ROOT_DRIFT")
        return stored
    finally:
        os.close(parent)


def _job_preparation_outcome(
    raw: bytes, receipt: bytes, *, lineage_repair: dict[str, str] | None = None,
) -> str:
    request = json.loads(raw)
    row = json.loads(receipt)
    expected_prior_manifest = request.get("prior_manifest_sha256")
    if lineage_repair is not None:
        _need(
            lineage_repair.get("raw_sha256") == _hash(raw)
            and lineage_repair.get("requested_prior_manifest_sha256")
            == request.get("prior_manifest_sha256"),
            "JOB_PREPARATION_LINEAGE_REPAIR",
        )
        expected_prior_manifest = lineage_repair.get("verified_prior_manifest_sha256")
    _need(isinstance(row, dict) and row.get("state") == "SEALED_SUCCESSOR_PREPARED"
          and row.get("request_sha256") == _hash(raw)
          and row.get("component") == request.get("component")
          and row.get("source_commit") == request.get("source_commit")
          and row.get("dependency_digest") == request.get("dependency_digest")
          and row.get("prior_manifest_sha256") == expected_prior_manifest
          and all(row.get(name) is False for name in (
              "activation_authority", "sql_applied", "runtime_behavior_verified",
          ))
          and all(isinstance(row.get(name), str) and _DIGEST.fullmatch(row[name])
                  for name in ("manifest_sha256", "candidate_unit_sha256")),
          "JOB_PREPARATION_RECEIPT_IDENTITY")
    return _hash(receipt)


def run_job_preparation(
    plan: JobPlan, ledger: ReleaseJobLedger, *, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, lock_path: Path,
    published_preparation: Callable[[PublishedArtifact], bytes],
) -> str:
    """Execute the existing owner-specific preparation and bind actual readback.

    This internal adapter does not authenticate an invocation or grant
    activation authority. The enclosing controller must hold the job fence.
    """
    _need(os.geteuid() == 0, "ROOT_REQUIRED")
    state, records = ledger.snapshot(plan)
    _need(state in ("ADMITTED", "RUNNING") and len(records) < len(plan.steps)
          and plan.steps[len(records)].operation == "PREPARE", "JOB_PREPARATION_NEXT_STEP")
    raw = ledger.next_request(plan, published_preparation=published_preparation)
    assert raw is not None
    _need(_JOB_PREPARATION_RECEIPT.get() is None
          and _JOB_PREPARATION_PUBLICATION.get() is None, "JOB_PREPARATION_REENTRY")
    from component_release_job import derive_preparation_request

    item = next(a for a in plan.artifacts if a.reference == plan.steps[len(records)].artifact)
    published = published_preparation(item)
    _need(derive_preparation_request(plan, item, published) == raw,
          "JOB_PREPARATION_PUBLICATION")
    git_bytes("merge-base", "--is-ancestor", item.publication, reviewed_main)
    _need(git_bytes("show", item.publication + ":" + _SELECTOR_PATH) == published,
          "JOB_PREPARATION_PUBLICATION_BYTES")
    publication = item.publication if raw == published else reviewed_main
    source_check()
    claim = ledger.claim(plan, reviewed_main=reviewed_main, raw=raw)
    receipts: list[str] = []

    def capture(path: Path, request: bytes, expected: bytes) -> None:
        _need(not receipts and request == raw, "JOB_PREPARATION_SCOPE")
        stored = _read_job_preparation(path, state_root=state_root, raw=raw, expected=expected)
        receipts.append(_job_preparation_outcome(raw, stored))

    token = _JOB_PREPARATION_RECEIPT.set(capture)
    publication_token = _JOB_PREPARATION_PUBLICATION.set((publication, _hash(raw)))
    try:
        with _pinned_request_history(ledger.historical_request):
            result = run_component_release(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root, backup_root=backup_root,
                lock_path=lock_path,
            )
    finally:
        _JOB_PREPARATION_PUBLICATION.reset(publication_token)
        _JOB_PREPARATION_RECEIPT.reset(token)
    _need(result == "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
          and len(receipts) == 1, "JOB_PREPARATION_OUTCOME_UNPROVEN")
    source_check()
    return ledger.finish(plan, claim, adapter_result=result, receipt_sha256=receipts[0],
                         protected_receipt_verified=True)


def _exit_preparation_lineage_repair(
    raw: bytes, *, target_present: bool,
) -> dict[str, str] | None:
    """Return the one exact EXIT lineage repair for a sealed predecessor.

    The old preparation request names the historical sealed artifact, while
    the physical predecessor carries the current COMPONENT_MANIFEST.json.
    Both are accepted only after the manifest's complete lineage proves that
    this is the same predecessor.  This helper is read-only and is used by
    both preparation re-attestation and the following activation step.
    """
    request = json.loads(raw)
    _need(
        isinstance(request, dict)
        and request.get("schema_version") == 6
        and request.get("operation") == "PREPARE_SEALED_SUCCESSOR"
        and request.get("component") == "EXIT"
        and isinstance(request.get("source_commit"), str)
        and isinstance(request.get("baseline_commit"), str)
        and isinstance(request.get("dependency_digest"), str)
        and isinstance(request.get("prior_unit_sha256"), str)
        and isinstance(request.get("prior_manifest_sha256"), str)
        and isinstance(request.get("prior_binding_main"), str)
        and isinstance(request.get("prior_binding_request_sha256"), str)
        and isinstance(request.get("prior_successor_main"), str)
        and isinstance(request.get("prior_successor_request_sha256"), str),
        "JOB_PREPARATION_MISSING_RECEIPT_SCOPE",
    )
    releases = Path("/srv/cripta/components/exit/releases")
    target = releases / request["source_commit"]
    if target_present:
        _need(os.path.lexists(target), "JOB_PREPARATION_TARGET_MISSING")
        candidate = target / "COMPONENT_MANIFEST.json"
        candidate_info = _protected(candidate)
        _need(0 < candidate_info.st_size <= 1024 * 1024, "JOB_PREPARATION_TARGET_BOUNDS")
        candidate_meta = json.loads(candidate.read_bytes())
        _need(
            isinstance(candidate_meta, dict)
            and candidate_meta.get("schema") == 1
            and candidate_meta.get("component") == "EXIT"
            and candidate_meta.get("source_commit") == request["source_commit"],
            "JOB_PREPARATION_TARGET_LINEAGE",
        )
    else:
        _need(not os.path.lexists(target), "JOB_PREPARATION_TARGET_ALREADY_PRESENT")
    prior = releases / request["baseline_commit"]
    _protected(prior, directory=True)
    # Older EXIT releases contain COMPONENT_MANIFEST.json; the newer
    # EXIT_COMPONENT_PREPARED.json receipt is not present on this predecessor.
    manifest = prior / "COMPONENT_MANIFEST.json"
    info = _protected(manifest)
    raw_manifest = manifest.read_bytes()
    _need(0 < info.st_size <= 1024 * 1024, "JOB_PREPARATION_PRIOR_MANIFEST_BOUNDS")
    verified_sha256 = _hash(raw_manifest)
    if verified_sha256 == request["prior_manifest_sha256"]:
        return None
    try:
        metadata = json.loads(raw_manifest)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise RuntimeError("COMPONENT_HOST_JOB_PREPARATION_PRIOR_MANIFEST_JSON") from exc
    _need(
        isinstance(metadata, dict)
        and metadata.get("schema") == 1
        and metadata.get("component") == "EXIT"
        and metadata.get("source_commit") == request["baseline_commit"]
        and metadata.get("dependency_digest") == request["dependency_digest"]
        and metadata.get("unit_sha256") == request["prior_unit_sha256"]
        and metadata.get("rollback") == "SEALED_PREDECESSOR"
        and metadata.get("prior_manifest_sha256") == request["prior_manifest_sha256"]
        and metadata.get("prior_binding_main") == request["prior_binding_main"]
        and metadata.get("prior_binding_request_sha256")
        == request["prior_binding_request_sha256"]
        and metadata.get("prior_successor_main") == request["prior_successor_main"]
        and metadata.get("prior_successor_request_sha256")
        == request["prior_successor_request_sha256"],
        "JOB_PREPARATION_PRIOR_MANIFEST_LINEAGE",
    )
    repair = {
        "raw_sha256": _hash(raw),
        "baseline_commit": request["baseline_commit"],
        "requested_prior_manifest_sha256": request["prior_manifest_sha256"],
        "verified_prior_manifest_sha256": verified_sha256,
    }
    successor = _current_exit_successor_identity(
        request["baseline_commit"], request["dependency_digest"],
    )
    if successor is not None:
        repair.update(successor)
    return repair


def _require_missing_preparation_recovery_scope(raw: bytes) -> dict[str, str]:
    """Allow one exact recovery only when no successor can already exist.

    The durable claim is still an unresolved intent.  Reusing its actuator is
    safe only for the narrowly typed EXIT preparation request when the target
    release directory is absent and the pinned predecessor manifest is exact.
    A present target, symlink, or predecessor drift remains fail-closed.
    """
    repair = _exit_preparation_lineage_repair(raw, target_present=False)
    _need(repair is not None, "JOB_PREPARATION_PRIOR_MANIFEST_NOT_REPAIRED")
    return repair


def _current_exit_successor_identity(
    baseline_commit: str, dependency_digest: str,
) -> dict[str, str] | None:
    """Find the one live successor journal for the exact physical baseline.

    This is only used by exact missing-preparation recovery.  It rebinds the
    retained request to the current live successor generation when the old
    request names an earlier member of the same immutable chain.
    """
    state_root = Path("/var/lib/cripta/release-controller")
    try:
        fields = _unit("cripta-universal-exit-consumer.service")
        pid = int(fields["MainPID"])
        root = Path(fields["WorkingDirectory"])
        ticks = (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]
    except (KeyError, OSError, ValueError, IndexError):
        return None
    if pid <= 0 or root.name != baseline_commit:
        return None
    matches: list[dict[str, str]] = []
    for path in sorted(state_root.glob("exit-successor-*.jsonl")):
        try:
            key = path.name.removeprefix("exit-successor-").removesuffix(".jsonl")
            rows = [json.loads(line) for line in _read_evidence(path, 1024 * 1024).splitlines()]
            first, last = rows[0], rows[-1]
            process = last.get("evidence", {}).get("process", {})
            if (last.get("source_commit") == baseline_commit
                    and last.get("dependency_digest") == dependency_digest
                    and last.get("neighbors_unchanged") is True
                    and last.get("trading_effect") == "NONE"
                    and process.get("pid") == pid
                    and str(process.get("pid_start_ticks")) == ticks
                    and process.get("n_restarts") == 0
                    and first.get("request_sha256") == key):
                matches.append({
                    "verified_prior_successor_main": first["reviewed_main"],
                    "verified_prior_successor_request_sha256": key,
                })
        except (KeyError, IndexError, OSError, TypeError, ValueError):
            continue
    return matches[0] if len(matches) == 1 else None


@contextmanager
def _job_exit_lineage_repair(
    repair: dict[str, str] | None, *, reviewed_main: str,
    git_bytes: Callable[..., bytes], state_root: Path,
) -> Iterator[None]:
    if repair is None:
        yield
        return
    _need(_JOB_EXIT_LINEAGE_REPAIR.get() is None,
          "JOB_PREPARATION_LINEAGE_REPAIR_REENTRY")
    token = _JOB_EXIT_LINEAGE_REPAIR.set(repair)
    try:
        yield
    finally:
        _JOB_EXIT_LINEAGE_REPAIR.reset(token)


@contextmanager
def _pinned_stage_exit_lineage_repair(
    stage: Any, repair: dict[str, str] | None,
) -> Iterator[None]:
    """Propagate a host job's repair into the loaded dependency adapter.

    Registry reuse loads the dependency adapter dynamically.  Keeping the
    host-level repair context alone lets the adapter rebuild the candidate
    correctly while reconstructing the prepared receipt from the stale
    request pin.  The adapter must see the same exact repair for both paths.
    """
    if repair is None:
        yield
        return
    with stage._pinned_exit_lineage_repair(**repair):
        yield


def _activation_exit_lineage_repair(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
) -> dict[str, str] | None:
    """Carry the exact preparation lineage repair into ACTIVATE."""
    selection = json.loads(raw)
    if not isinstance(selection, dict) or selection.get("component") != "EXIT":
        return None
    commit = selection.get("prepare_commit")
    request_sha256 = selection.get("prepare_request_sha256")
    _need(isinstance(commit, str) and _SHA.fullmatch(commit) is not None
          and isinstance(request_sha256, str) and _DIGEST.fullmatch(request_sha256) is not None,
          "JOB_ACTIVATION_PREPARATION_IDENTITY")
    prepared = _reviewed_request_bytes(commit, request_sha256, git_bytes)
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    return _exit_preparation_lineage_repair(prepared, target_present=True)


def run_job_reuse_preparation(
    plan: JobPlan, ledger: ReleaseJobLedger, *, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, lock_path: Path,
    published_preparation: Callable[[PublishedArtifact], bytes], reconcile: bool = False,
    reconcile_reviewed_main: str | None = None,
    reconcile_exact_identity: bool = False,
) -> str:
    """Re-attest an existing seal without staging, changing units or writing SQL.

    This also recovers a lost response after a durable preparation receipt.
    Missing or stale evidence never falls through to a preparation actuator.
    """
    _need(os.geteuid() == 0, "ROOT_REQUIRED")
    state, records = ledger.snapshot(plan)
    source_check()
    if reconcile:
        claim = ledger.unresolved_claim_exact(plan)
        _need(state == "OUTCOME_UNPROVEN" and plan.steps[claim.ordinal].operation == "PREPARE",
              "JOB_PREPARATION_RECONCILE_SCOPE")
        raw = claim.raw
        ordinal = claim.ordinal
    else:
        _need(state in ("ADMITTED", "RUNNING") and len(records) < len(plan.steps)
              and plan.steps[len(records)].operation == "PREPARE",
              "JOB_PREPARATION_REUSE_SCOPE")
        ordinal = len(records)
        raw = ledger.next_request(plan, published_preparation=published_preparation)
        assert raw is not None
    from component_release_job import derive_preparation_request

    item = next(a for a in plan.artifacts if a.reference == plan.steps[ordinal].artifact)
    published = published_preparation(item)
    _need(derive_preparation_request(plan, item, published) == raw,
          "JOB_PREPARATION_PUBLICATION")
    git_bytes("merge-base", "--is-ancestor", item.publication, reviewed_main)
    publication = item.publication if raw == published else reviewed_main
    path = state_root / ("successor-" + _hash(raw) + ".json")
    repair = None
    if item.component == "EXIT" and os.path.lexists(path):
        repair = _exit_preparation_lineage_repair(raw, target_present=True)
    if reconcile and reconcile_exact_identity and not os.path.lexists(path):
        repair = _require_missing_preparation_recovery_scope(raw)
        receipts: list[str] = []

        def capture(recovered_path: Path, request: bytes, expected: bytes) -> None:
            _need(not receipts and request == raw, "JOB_PREPARATION_SCOPE")
            stored = _read_job_preparation(
                recovered_path, state_root=state_root, raw=raw, expected=expected,
            )
            receipts.append(_job_preparation_outcome(raw, stored, lineage_repair=repair))

        token = _JOB_PREPARATION_RECEIPT.set(capture)
        publication_token = _JOB_PREPARATION_PUBLICATION.set((publication, _hash(raw)))
        history = ledger.historical_request
        retained_main = getattr(claim, "reviewed_main", reviewed_main)

        def recovery_history(main: str, request_sha256: str) -> bytes | None:
            # The retained preparation intent may have been admitted on an
            # older reviewed main.  During exact missing-receipt recovery the
            # controller runs the merged descendant, so the immutable raw
            # request must be resolved from the retained claim, not guessed
            # from the descendant's current Git selector.  This alias is
            # limited to the one exact request and requires ancestry proof.
            if (main == reviewed_main and request_sha256 == _hash(raw)
                    and retained_main != reviewed_main):
                _need(_SHA.fullmatch(retained_main) is not None,
                      "JOB_PREPARATION_HISTORY_MAIN")
                git_bytes("merge-base", "--is-ancestor", retained_main, reviewed_main)
                recovered = history(retained_main, request_sha256)
                _need(recovered == raw, "JOB_PREPARATION_HISTORY_DRIFT")
                return recovered
            return history(main, request_sha256)

        try:
            with _job_exit_lineage_repair(
                repair, reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
            ):
                with _pinned_request_history(recovery_history):
                    result = run_component_release(
                        raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                        source_check=source_check, state_root=state_root, backup_root=backup_root,
                        lock_path=lock_path,
                    )
        finally:
            _JOB_PREPARATION_PUBLICATION.reset(publication_token)
            _JOB_PREPARATION_RECEIPT.reset(token)
        _need(result == "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
              and len(receipts) == 1, "JOB_PREPARATION_OUTCOME_UNPROVEN")
        source_check()
        return ledger.finish(
            plan, claim, adapter_result=result, receipt_sha256=receipts[0],
            protected_receipt_verified=True,
        )
    release_root, layout = _observation_layout(state_root, backup_root)
    _protected(state_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    token = _OBSERVATION_CLOSURE.set(True)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with _job_exit_lineage_repair(
            repair, reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
        ):
            with _pinned_request_history(ledger.historical_request):
                module, stage = _load_registry_inventory(
                    reviewed_main, git_bytes, source_check, state_root, lock_path, fd,
                )
                with module._pinned_inventory_roots(
                    state_root, backup_root, release_root=release_root, layout=layout,
                ):
                    anchor = module._inventory_anchor(path)
                    _need(anchor is not None and anchor.path == state_root,
                          "JOB_PREPARATION_REUSE_ROOT")
                    info = anchor.inspect(path)
                    _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600,
                          "JOB_PREPARATION_RECEIPT_MODE")
                    data = anchor.read(path, 4096, expected=info)
                    key = _job_preparation_outcome(raw, data, lineage_repair=repair)
                    selection = {
                        "component": item.component, "prepare_commit": publication,
                        "prepare_request_sha256": _hash(raw), "prepare_receipt_sha256": key,
                    }
                    _load_registry_shadow_verifiers(
                        reviewed_main, git_bytes, source_check, state_root, lock_path, fd,
                    )
                    def collect() -> Any:
                        return module.collect_inventory(
                            stage=stage, reviewed_main=reviewed_main, git_bytes=git_bytes,
                            source_check=source_check, state_root=state_root, backup_root=backup_root,
                            lock_path=lock_path, lock_fd=fd, observation_only=True,
                        )
                    inventory = collect()
                    with _pinned_stage_exit_lineage_repair(stage, repair):
                        artifact = module.prepared_registry_artifact(
                            stage, selection=selection, prepared=raw, reviewed_main=reviewed_main,
                            git_bytes=git_bytes, state_root=state_root, backup_root=backup_root,
                        )
                        if item.component == "ENTRY_OBSERVER" and plan.intent.purpose == "PREINITIAL_PARITY":
                            module.verify_preinitial_prepared_prior(
                                stage, artifact, inventory, selection=selection, prepared=raw,
                                reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
                                backup_root=backup_root,
                            )
                        else:
                            module.verify_prepared_registry_prior(artifact, inventory)
                    _need(artifact.receipt_digest == key
                          and module.inventory_digest(collect()) == module.inventory_digest(inventory)
                          and anchor.read(path, 4096, expected=info) == data,
                          "JOB_PREPARATION_REUSE_DRIFT")
                    source_check()
                    if not reconcile:
                        claim = ledger.claim(plan, reviewed_main=reviewed_main, raw=raw,
                                             reuse_prepared=True)
                    return ledger.finish(
                        plan, claim, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
                        receipt_sha256=key, protected_receipt_verified=True,
                    )
    finally:
        _OBSERVATION_CLOSURE.reset(token)
        os.close(fd)


_JOB_ACTIVATION_RECEIPT: ContextVar[Callable[[bytes, str, str], None] | None] = ContextVar(
    "job_activation_receipt", default=None,
)
_JOB_ACTIVATION_RECONCILE: ContextVar[bool] = ContextVar(
    "job_activation_reconcile", default=False,
)
_JOB_ACTIVATION_REQUEST_REVIEWED_MAIN: ContextVar[str | None] = ContextVar(
    "job_activation_request_reviewed_main", default=None,
)


def _require_job_activation_journal(raw: bytes, journal: Path, backup: Path,
                                    reviewed_main: str) -> None:
    """An in-flight claim is not permission to begin a new activation."""
    _need(os.path.lexists(journal) and os.path.lexists(backup),
          "JOB_ACTIVATION_RECONCILE_JOURNAL_REQUIRED")
    _protected(backup, directory=True)
    info = _protected(journal)
    _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600,
          "JOB_ACTIVATION_JOURNAL_MODE")
    data = _read_evidence(journal, 16 * 1024 * 1024, expected=info)
    _need(bool(data) and data.endswith(b"\n"), "JOB_ACTIVATION_JOURNAL_BOUNDS")
    first = json.loads(data.splitlines()[0])
    _need(isinstance(first, dict) and first.get("phase") == "ADMISSION"
          and first.get("request_sha256") == _hash(raw)
          and first.get("reviewed_main") == reviewed_main,
          "JOB_ACTIVATION_RECONCILE_JOURNAL_IDENTITY")


def _job_activation_journal_outcome(raw: bytes, journal: bytes, result: str,
                                    plan: dict[str, Any], reviewed_main: str) -> str:
    """Only the terminal journal of the already verified mechanical transition."""
    _need(0 < len(journal) <= 16 * 1024 * 1024 and journal.endswith(b"\n"),
          "JOB_ACTIVATION_JOURNAL_BOUNDS")
    rows = [json.loads(line) for line in journal.splitlines()]
    first, last = rows[0], rows[-1]
    _need(result in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ALREADY_ACCEPTED",
                     "COMPONENT_GENERATION_ROLLED_BACK"), "JOB_ACTIVATION_RESULT")
    new = result != "COMPONENT_GENERATION_ROLLED_BACK"
    _need(first.get("phase") == "ADMISSION" and first.get("request_sha256") == _hash(raw)
          and first.get("reviewed_main") == reviewed_main
          and last.get("phase") == ("COMPONENT_RUNTIME_ACCEPTED" if new
                                    else "COMPONENT_ROLLBACK_VERIFIED")
          and last.get("source_commit") == plan["source_commit" if new else "baseline_commit"]
          and last.get("dependency_digest") == plan["dependency_digest"]
          and last.get("neighbors_unchanged") is True, "JOB_ACTIVATION_JOURNAL_IDENTITY")
    return _hash(journal)


def _job_registry_terminal_outcome(raw: bytes, terminal: bytes, *,
                                    result: str, scope: dict[str, str]) -> str:
    """Bind the already reconciled registry writer's immutable terminal phase."""
    _need(0 < len(terminal) <= 64 * 1024
          and result in ("ACTIVATED", "NOT_ACTIVATED"), "JOB_REGISTRY_TERMINAL")
    row = json.loads(terminal)
    _need(isinstance(row, dict) and row.get("schema") == 1
          and row.get("request_sha256") == _hash(raw)
          and row.get("scope") == scope and row.get("result") == result
          and isinstance(row.get("plan_sha256"), str)
          and _DIGEST.fullmatch(row["plan_sha256"]) is not None,
          "JOB_REGISTRY_TERMINAL_IDENTITY")
    return _hash(terminal)


def run_job_activation(
    plan: JobPlan, ledger: ReleaseJobLedger, *, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, lock_path: Path,
    reconcile: bool = False, reconcile_exact_identity: bool = False,
) -> str:
    """New activation or exact existing adapter journal reconciliation."""
    _need(os.geteuid() == 0, "ROOT_REQUIRED")
    state, records = ledger.snapshot(plan)
    _need(_JOB_ACTIVATION_RECEIPT.get() is None, "JOB_ACTIVATION_REENTRY")
    source_check()
    request_reviewed_main = reviewed_main
    if reconcile:
        claim = (
            ledger.unresolved_claim_exact(plan) if reconcile_exact_identity else
            ledger.unresolved_claim(plan, reviewed_main=reviewed_main)
        )
        _need(state == "OUTCOME_UNPROVEN" and plan.steps[claim.ordinal].operation == "ACTIVATE",
              "JOB_ACTIVATION_RECONCILE_SCOPE")
        raw = claim.raw
        if reconcile_exact_identity:
            # The execution closure may be a newer verified descendant, but
            # the retained intent remains bound to its original reviewed
            # commit.  Keep that identity for request/journal lookup and
            # receipt validation; source_check still fences the new closure.
            request_reviewed_main = claim.reviewed_main
    else:
        _need(state in ("ADMITTED", "RUNNING") and len(records) < len(plan.steps)
              and plan.steps[len(records)].operation == "ACTIVATE", "JOB_ACTIVATION_NEXT_STEP")

        def no_prepare(_: Any) -> bytes:
            raise RuntimeError("COMPONENT_HOST_JOB_ACTIVATION_PREPARE_FORBIDDEN")

        raw = ledger.next_request(plan, published_preparation=no_prepare)
        assert raw is not None
        claim = ledger.claim(plan, reviewed_main=reviewed_main, raw=raw)
    repair = _activation_exit_lineage_repair(
        raw, reviewed_main=request_reviewed_main, git_bytes=git_bytes,
    )
    receipts: list[tuple[str, str]] = []

    def capture(request: bytes, result: str, key: str) -> None:
        _need(not receipts and request == raw and _DIGEST.fullmatch(key) is not None,
              "JOB_ACTIVATION_RECEIPT_SCOPE")
        receipts.append((result, key))

    token = _JOB_ACTIVATION_RECEIPT.set(capture)
    reconcile_token = _JOB_ACTIVATION_RECONCILE.set(reconcile)
    identity_token = _JOB_ACTIVATION_REQUEST_REVIEWED_MAIN.set(request_reviewed_main)
    try:
        with _job_exit_lineage_repair(
            repair, reviewed_main=request_reviewed_main, git_bytes=git_bytes, state_root=state_root,
        ):
            with _pinned_request_history(ledger.historical_request):
                status = run_component_release(
                    raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                    source_check=source_check, state_root=state_root, backup_root=backup_root,
                    lock_path=lock_path,
                )
    finally:
        _JOB_ACTIVATION_REQUEST_REVIEWED_MAIN.reset(identity_token)
        _JOB_ACTIVATION_RECONCILE.reset(reconcile_token)
        _JOB_ACTIVATION_RECEIPT.reset(token)
    _need(len(receipts) == 1 and status == receipts[0][0], "JOB_ACTIVATION_OUTCOME_UNPROVEN")
    source_check()
    return ledger.finish(plan, claim, adapter_result=status, receipt_sha256=receipts[0][1],
                         protected_receipt_verified=True)


def _job_observation_outcome(
    raw: bytes, receipt: bytes, key: str, *, reviewed_main: str,
    expected_lanes: frozenset[tuple[str, str]],
    git_bytes: Callable[..., bytes], boot_id: str,
) -> str:
    """Classify anchored receipt bytes, never stdout or a caller's PASS flag."""
    _need(0 < len(receipt) <= 4 * 1024 * 1024 and _hash(receipt) == key,
          "JOB_OBSERVATION_RECEIPT_HASH")
    row = json.loads(receipt)
    request = json.loads(raw)
    _need(isinstance(row, dict) and row.get("schema_version") == 1
          and row.get("reviewed_main") == reviewed_main
          and row.get("request_sha256") == _hash(raw)
          and row.get("activation_authority") is False
          and row.get("registry_written") is False, "JOB_OBSERVATION_IDENTITY")
    if request.get("mode") == "PREINITIAL_PREREQUISITE":
        refs = _preinitial_references(request)
        _need(len(refs) == 1, "JOB_OBSERVATION_SCOPE")
        ref = refs[0]
        prepared = _reviewed_request_bytes(
            ref["prepare_commit"], ref["prepare_request_sha256"], git_bytes,
        )
        _need(_hash(prepared) == ref["prepare_request_sha256"],
              "JOB_OBSERVATION_PREPARE")
        plan = json.loads(prepared)
        _preinitial_activation_receipt(
            receipt, {**ref, "preinitial_observation_sha256": key}, plan,
            reviewed_main=reviewed_main, git_bytes=git_bytes, boot_id=boot_id,
        )
        return "PREINITIAL_EVIDENCE_OBSERVED"
    comparison = row.get("comparison")
    _need(row.get("state") == "SHADOW_PARITY_VERIFIED"
          and isinstance(comparison, dict)
          and comparison.get("state") == "SHADOW_PARITY_VERIFIED"
          and comparison.get("activation_authority") is False
          and comparison.get("registry_written") is False
          and comparison.get("inventory_sha256") == row.get("inventory_sha256"),
          "JOB_OBSERVATION_SHADOW")
    lanes = comparison.get("lanes")
    _need(isinstance(lanes, list) and len(lanes) == len(expected_lanes) == 28
          and all(isinstance(lane, dict) for lane in lanes)
          and {(lane.get("consumer"), lane.get("lane")) for lane in lanes} == expected_lanes,
          "JOB_OBSERVATION_LANES")
    return "SHADOW_PARITY_VERIFIED_28_OF_28"


def run_job_observation(
    plan: JobPlan, ledger: ReleaseJobLedger, *, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, lock_path: Path,
    reconcile: bool = False,
) -> str:
    """Internal verified-controller adapter for an observation.

    Admission, publication verification and the job-wide fence remain the
    enclosing controller's responsibility. Explicit reconciliation can
    recollect only read-only observation evidence for the exact old claim.
    The fixed observation adapter retains its own lock and physical gates.
    """
    _need(os.geteuid() == 0, "ROOT_REQUIRED")
    state, records = ledger.snapshot(plan)
    source_check()
    if reconcile:
        claim = ledger.unresolved_claim(plan, reviewed_main=reviewed_main)
        _need(state == "OUTCOME_UNPROVEN" and plan.steps[claim.ordinal].operation in (
            "OBSERVE_PREINITIAL", "OBSERVE_FULL_SHADOW",
        ), "JOB_OBSERVATION_RECONCILE_SCOPE")
        # Read-only collection of a fresh proof, not re-execution of a
        # runtime mutation or acceptance of an unverified old receipt.
        raw = claim.raw
    else:
        _need(state in ("ADMITTED", "RUNNING") and len(records) < len(plan.steps)
              and plan.steps[len(records)].operation in (
                  "OBSERVE_PREINITIAL", "OBSERVE_FULL_SHADOW",
              ), "JOB_OBSERVATION_NEXT_STEP")

        def no_prepare(_: Any) -> bytes:
            raise RuntimeError("COMPONENT_HOST_JOB_OBSERVATION_PREPARE_FORBIDDEN")

        raw = ledger.next_request(plan, published_preparation=no_prepare)
        assert raw is not None
        claim = ledger.claim(plan, reviewed_main=reviewed_main, raw=raw)
    outcomes: list[tuple[str, str]] = []

    def capture(key: str, receipt: bytes) -> None:
        _need(not outcomes, "JOB_OBSERVATION_MULTIPLE_RECEIPTS")
        # The verified observation closure loaded the canonical catalogue.
        from bybit_workbench.p90_component_contracts import declared_lane_scope

        result = _job_observation_outcome(
            raw, receipt, key, reviewed_main=reviewed_main,
            expected_lanes=declared_lane_scope(), git_bytes=git_bytes,
            boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        )
        outcomes.append((result, key))

    with _pinned_request_history(ledger.historical_request):
        status = _observe_registry_shadow(
            raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, state_root=state_root, backup_root=backup_root,
            lock_path=lock_path, job_receipt=capture,
        )
    _need(status == "COMPONENT_STATUS_OBSERVED" and len(outcomes) == 1,
          "JOB_OBSERVATION_OUTCOME_UNPROVEN")
    result, key = outcomes[0]
    source_check()
    return ledger.finish(plan, claim, adapter_result=result, receipt_sha256=key,
                         protected_receipt_verified=True)



def _registry_writer_capability_evidence(status_text: str | None = None) -> dict[str, Any]:
    """Prove the exact capabilities required by the fixed postgres peer."""
    _need(os.geteuid() == 0 and os.getegid() == 0, "REGISTRY_CONTROLLER_ACTOR")
    if status_text is None:
        try:
            status_text = Path("/proc/self/status").read_text(encoding="ascii")
        except OSError:
            raise RuntimeError("REGISTRY_CONTROLLER_CAPABILITIES_UNAVAILABLE") from None
    values: dict[str, str] = {}
    for name in ("CapEff", "CapPrm", "CapBnd"):
        rows = [line.split(":", 1)[1].strip() for line in status_text.splitlines()
                if line.startswith(name + ":")]
        _need(len(rows) == 1 and bool(rows[0])
              and all(char in "0123456789abcdefABCDEF" for char in rows[0]),
              "REGISTRY_CONTROLLER_CAPABILITIES_UNAVAILABLE")
        values[name] = rows[0].lower()
    required = (1 << 6) | (1 << 7)  # CAP_SETGID | CAP_SETUID; runuser's exact scope.
    _need(all((int(value, 16) & required) == required for value in values.values()),
          "REGISTRY_CONTROLLER_CAPABILITIES")
    return {
        "uid": os.geteuid(), "gid": os.getegid(),
        "cap_eff": values["CapEff"], "cap_prm": values["CapPrm"],
        "cap_bnd": values["CapBnd"], "required_mask": hex(required),
    }


def _activate_initial_registry(
    reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, lock_path: Path, lock_fd: int,
    *, generation_id: str, request_sha256: str,
) -> str:
    """Internal initial registration in the verified controller closure.

    Complete fixed endpoint attestation is required before a release selector
    may invoke this helper. No request-supplied module or implicit activation.
    """
    actor = _registry_writer_capability_evidence()
    print("REGISTRY_INITIAL_ACTOR_PREFLIGHT=" + _json({
        **actor, "reviewed_main": reviewed_main, "request_sha256": request_sha256,
    }).decode("ascii"), flush=True)
    first = _collect_registry_inventory(
        reviewed_main, git_bytes, source_check, state_root, backup_root, lock_path, lock_fd,
        observation_only=True,
    )
    stage = sys.modules["component_dependency_prepare"]
    backfill = sys.modules["component_registry_backfill"]
    scope = frozenset(stage.registered_component_scope())
    adapter = _load_registry_writer(
        reviewed_main, git_bytes, source_check, state_root, lock_path, lock_fd,
    )
    # This fixed read-only peer request proves runuser's actual postgres UID
    # and the PostgreSQL session/database identity before any registry write.
    adapter._writer.database.observe(generation_id)
    print("REGISTRY_INITIAL_POSTGRES_PEER_PREFLIGHT=PASS "
          "os_actor=postgres db_user=postgres db_session_user=postgres "
          "db_role=cripta_component_registry_writer", flush=True)
    module = _load_registry_shadow_verifiers(
        reviewed_main, git_bytes, source_check, state_root, lock_path, lock_fd,
    )

    def checked_attestation(inventory: Any) -> Any:
        # Build the exact reviewed graph before collecting any proof. The
        # fixed collectors below are controller-owned; request bytes cannot
        # supply a green lane, private proof, or remaining-endpoint result.
        from component_registry_health_shadow import collect_owner_health
        from component_registry_private_proof_collector import collect_private_proof
        from component_registry_remaining_live import collect_remaining_live
        from component_registry_remaining_sources import collect_remaining_replay

        releases = tuple(member.release() for member in inventory)
        provided = tuple(item for release in releases for item in module.declared_provisions(release))
        required = tuple(item for release in releases for item in module.declared_requirements(release))
        lanes = module.declared_lane_scope()
        _need(len(lanes) == len(required) == 28, "REGISTRY_INITIAL_GRAPH_SCOPE")
        module.require_declared_graph(releases, provided, required, lanes)
        plan = backfill._initial_graph_plan(
            generation_id=generation_id, inventory=inventory, provided=provided, required=required,
        )
        remaining = collect_remaining_replay(
            components=stage._COMPONENTS, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, inventory=inventory, plan=plan,
        )
        remaining_evidence = collect_remaining_live(
            components=stage._COMPONENTS, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, inventory=inventory, plan=plan, replay=remaining,
        )
        private_proof = collect_private_proof(
            components=stage._COMPONENTS, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, inventory=inventory, plan=plan, observed_at=datetime.now(UTC),
        )
        evidence = _collect_registry_initial_attestation(
            inventory=inventory, plan=plan, reviewed_main=reviewed_main,
            git_bytes=git_bytes, source_check=source_check, stage=stage,
            backfill=backfill, catalogue=module,
        )
        _need(not evidence.private_proof_shadow, "REGISTRY_PRIVATE_PROOF_EXTERNAL")
        _need(not evidence.remaining_endpoint_shadow, "REGISTRY_REMAINING_PROOF_EXTERNAL")
        owner_health = collect_owner_health(
            components=stage._COMPONENTS, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, inventory=inventory, plan=plan,
        )
        return backfill.bind_initial_collected_evidence(
            evidence, owner_health=owner_health, private_proof=private_proof,
            remaining=remaining_evidence,
        )

    initial = [first]

    def collect() -> Any:
        if initial:
            return initial.pop()
        return _collect_registry_inventory(
            reviewed_main, git_bytes, source_check, state_root, backup_root, lock_path, lock_fd,
            observation_only=True,
        )

    result = str(backfill.activate_initial_registry(
        adapter=adapter, generation_id=generation_id, collect=collect,
        attest=checked_attestation, source_check=source_check,
        expected_components=scope, expected_processes=24,
    ))
    _need(result in ("ACTIVATED", "ALREADY_ACTIVATED",
                     "ACTIVATED_TRANSITIONAL", "ALREADY_ACTIVATED_TRANSITIONAL",
                     "RECONCILED_TRANSITIONAL"),
          "REGISTRY_INITIAL_OUTCOME_UNPROVEN")
    print("REGISTRY_INITIAL_WRITER_ROLE=PASS "
          "db_role=cripta_component_registry_writer", flush=True)
    print("REGISTRY_INITIAL_RESULT=" + result + " generation_id=" + generation_id, flush=True)
    return ("COMPONENT_REGISTRY_INITIAL_TRANSITIONAL_ACCEPTED"
            if result.endswith("_TRANSITIONAL")
            else "COMPONENT_REGISTRY_INITIAL_ACCEPTED")



def _collect_registry_initial_attestation(
    *, inventory: Any, plan: Any, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], stage: Any, backfill: Any, catalogue: Any,
) -> Any:
    """Collect the same 16 base lanes for shadow and initial registration."""
    from component_registry_account_health_collector import collect_account_health
    from component_registry_market_collector import collect_market_shadow
    from component_registry_r06_shadow import MAIN_ID, SUB_ID

    before = backfill.inventory_digest(inventory)
    releases = tuple(member.release() for member in inventory)
    provided = tuple(item for release in releases for item in catalogue.declared_provisions(release))
    required = tuple(item for release in releases for item in catalogue.declared_requirements(release))
    lanes = catalogue.declared_lane_scope()
    _need(len(lanes) == len(required) == 28, "REGISTRY_INITIAL_GRAPH_SCOPE")
    catalogue.require_declared_graph(releases, provided, required, lanes)
    args = {
        "components": stage._COMPONENTS, "reviewed_main": reviewed_main,
        "git_bytes": git_bytes, "source_check": source_check,
        "inventory": inventory, "plan": plan,
    }
    source_check()
    account, entry_health, equality, baseline = collect_account_health(**args)
    market = collect_market_shadow(**args)
    legacy: dict[tuple[str, str], str] = {}

    def add(key: tuple[str, str], state: str) -> None:
        _need(key in lanes and key not in legacy and state in (
            "COMPATIBLE", "DEGRADED", "BLOCKED_INPUT_CONTRACT",
        ), "REGISTRY_BASE_LEGACY_SCOPE")
        legacy[key] = state

    for row in account:
        add((row["consumer"], row["lane"]), row["legacy_state"])
    for row in entry_health:
        _need(row.get("legacy_ready") is True and row.get("directed_ready") is True,
              "REGISTRY_BASE_ENTRY_HEALTH")
        add((row["consumer"], row["lane"]), "COMPATIBLE")
    # The actual R06 producer reports a reviewed legacy false negative,
    # not two positive boolean verdicts or a lane field. Gateway has two
    # Strategy samples for its single directed checkpoint lane.
    expected = {
        ("ENTRY_MAIN", MAIN_ID), ("ENTRY_SUB", SUB_ID),
        ("GATEWAY", MAIN_ID), ("GATEWAY", SUB_ID),
    }
    _need(len(equality) == len(expected)
          and {(row.get("consumer"), row.get("strategy_id")) for row in equality} == expected
          and all(row.get("legacy_state") == "BLOCKED_INPUT_CONTRACT"
                  and row.get("directed_state") == "COMPATIBLE"
                  and row.get("legacy_reason") == "R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT"
                  and row.get("directed_reason") is None for row in equality),
          "REGISTRY_BASE_R06_EQUALITY")
    for consumer in ("ENTRY_MAIN", "ENTRY_SUB", "GATEWAY"):
        add((consumer, "r06-checkpoint"), "BLOCKED_INPUT_CONTRACT")
    for row in baseline:
        _need("legacy_baseline_result" in row and "directed_baseline_result" in row
              and row["legacy_baseline_result"] == row["directed_baseline_result"],
              "REGISTRY_BASE_BASELINE_PARITY")
        add((row["consumer"], row["lane"]), "COMPATIBLE")
    for row in market:
        # Collector independently verifies the exact four lanes and their
        # positive input / typed refusal parity. No synthetic endpoint proof.
        add((row["consumer"], row["lane"]), row.get("legacy_state", "COMPATIBLE"))
    _need(len(legacy) == 16, "REGISTRY_BASE_COVERAGE")
    evidence = backfill.InitialContractEvidence(
        inventory_sha256=before, provided=provided, required=required,
        reviewed_lanes=lanes, legacy=legacy, r06_equality=equality,
        market_shadow=market, health_shadow=entry_health,
        account_shadow=account, baseline_shadow=baseline,
    )
    _need(backfill.inventory_digest(inventory) == before, "REGISTRY_INITIAL_INVENTORY_DRIFT")
    source_check()
    return evidence


_INITIAL_REGISTRY_GENERATION = "initial-865-20261214"


def _verify_active_registry(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, lock_path: Path,
) -> str:
    """Fixed read-only post-ACTIVE audit under the existing controller lock."""
    request = json.loads(raw)
    _need(request == {"schema_version": 6, "operation": "VERIFY_ACTIVE_COMPONENT_REGISTRY"}
          and type(request["schema_version"]) is int, "REGISTRY_ACTIVE_AUDIT_REQUEST")
    source_check()
    _need(_reviewed_request_bytes(reviewed_main, _hash(raw), git_bytes) == raw,
          "REGISTRY_ACTIVE_AUDIT_SOURCE")
    _protected(state_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    os.set_inheritable(fd, False)
    try:
        held, current = os.fstat(fd), _protected(lock_path)
        _need((held.st_dev, held.st_ino) == (current.st_dev, current.st_ino),
              "REGISTRY_ACTIVE_AUDIT_LOCK_DRIFT")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        module, stage = _load_registry_inventory(
            reviewed_main, git_bytes, source_check, state_root, lock_path, fd,
        )
        with module._pinned_preinitial_inventory(state_root, backup_root):
            adapter = _load_registry_writer(
                reviewed_main, git_bytes, source_check, state_root, lock_path, fd,
            )
            writer = adapter._writer
            plan = writer.selected_plan()
            inventory = _collect_registry_inventory(
                reviewed_main, git_bytes, source_check, state_root, backup_root, lock_path, fd,
                observation_only=True,
            )
            index, pids = module.selected_readback(
                plan.index, inventory, writer.receipts, observation_only=True,
            )
            adapter._loaded(index, pids)
            _need(set(pids) == set(stage.registered_component_scope()) and len(pids) == 23
                  and sum(map(len, pids.values())) == 24 and len(plan.resolutions) == 28,
                  "REGISTRY_ACTIVE_AUDIT_SCOPE")
            _need(writer.selected_plan() == plan, "REGISTRY_ACTIVE_AUDIT_DRIFT")
            source_check()
            from component_registry_writer import plan_admission

            data = {
                "generation_id": plan.generation_id, "index_sha256": _hash(index),
                "components": len(pids), "processes": sum(map(len, pids.values())),
                "db_graph_verified": True, "sealed_receipts_verified": True,
                "runtime_projections_verified": True, "physical_identity_verified": True,
                "stored_resolutions": len(plan.resolutions),
                "transitional_components": sorted(plan_admission(plan)),
                "registry_written": False, "runtime_behavior_verified": False,
                "activation_authority": False,
            }
            print("REGISTRY_ACTIVE_READBACK=" + _json(data).decode("ascii"), flush=True)
        return "COMPONENT_STATUS_OBSERVED"
    finally:
        os.close(fd)



_LINEAGE_TARGETS = frozenset({"ENTRY_OBSERVER", "RUNTIME_RECOVERY_SUPERVISOR"})


def _lineage_shadow(raw: bytes, *, expected: str, prior: Any, inventory: Any,
                    module: Any, reviewed_main: str, git_bytes: Callable[..., bytes]) -> None:
    """Reuse the exact full, protected 28-lane observation for this cohort."""
    from component_registry_receipts import parse

    _need(_hash(raw) == expected, "LINEAGE_SHADOW_DIGEST")
    row = json.loads(raw)
    comparison = row.get("comparison", {})
    lanes = comparison.get("lanes", [])
    _need(row.get("schema_version") == 1 and row.get("state") == "SHADOW_PARITY_VERIFIED"
          and row.get("activation_authority") is False and row.get("registry_written") is False
          and comparison.get("state") == "SHADOW_PARITY_VERIFIED"
          and comparison.get("activation_authority") is False
          and comparison.get("registry_written") is False
          and len(lanes) == len(prior.resolutions) == 28
          and {(x["consumer"], x["lane"]) for x in lanes} ==
          {(r[0], r[2]) for r in prior.resolutions}
          and all(x["directed"] == "COMPATIBLE" for x in lanes)
          and all(r[-2] == "COMPATIBLE" for r in prior.resolutions),
          "LINEAGE_SHADOW_LANES")
    snapshot = module.inventory_snapshot(inventory)
    _need(row.get("inventory_sha256") == module.inventory_digest(inventory)
          and comparison.get("inventory_sha256") == row["inventory_sha256"]
          and row.get("physical_inventory") == json.loads(_json(snapshot)),
          "LINEAGE_SHADOW_COHORT")
    main = row.get("reviewed_main")
    _need(isinstance(main, str) and _SHA.fullmatch(main) is not None,
          "LINEAGE_SHADOW_SOURCE")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    _need(_hash(git_bytes("show", main + ":" + _SELECTOR_PATH)) ==
          row.get("request_sha256"), "LINEAGE_SHADOW_REQUEST")
    selected = parse(prior.index)
    _need({m.component: m.release().release_id for m in inventory} ==
          {k: v["release"]["release_id"] for k, v in selected["members"].items()},
          "LINEAGE_SHADOW_RELEASE")


def _lineage_process(member: Any) -> dict[str, Any]:
    from dataclasses import asdict

    _need(len(member.processes) == 1, "LINEAGE_PROCESS_SCOPE")
    process = member.processes[0]
    unit = process.unit
    fields = dict(line.split("=", 1) for line in _ctl(
        "show", unit, "-p", "MainPID", "-p", "NRestarts", "-p", "InvocationID",
        "-p", "User", "-p", "Group", "-p", "ActiveState", "-p", "SubState",
        "-p", "NeedDaemonReload", "-p", "Job",
    ).splitlines() if "=" in line)
    _need(fields["MainPID"] == str(process.pid)
          and fields["NRestarts"] == str(process.n_restarts)
          and fields["ActiveState"] == "active" and fields["SubState"] == "running"
          and fields["NeedDaemonReload"] == "no" and fields["Job"] in ("", "0")
          and fields["User"] == fields["Group"] == "cripta"
          and re.fullmatch(r"[a-f0-9]{32}", fields["InvocationID"]) is not None
          and fields["InvocationID"] != "0"*32, "LINEAGE_PROCESS_DRIFT")
    proc = Path("/proc") / str(process.pid)
    _need((proc / "stat").read_text().rsplit(")", 1)[1].split()[19] == process.start_ticks,
          "LINEAGE_PROCESS_TICKS")
    info = proc.stat()
    _need(info.st_uid == pwd.getpwnam("cripta").pw_uid
          and info.st_gid == grp.getgrnam("cripta").gr_gid, "LINEAGE_PROCESS_ACTOR")
    return {**asdict(process), "invocation_id": fields["InvocationID"]}


def _lineage_recovery_event(stage: Any, member: Any, journal: dict[str, Any]) -> dict[str, Any]:
    """Fixed admin read of the actual completed event, never a recovery request."""
    stage._require_ws_migration_capabilities()
    sql = b"""
SET TRANSACTION ISOLATION LEVEL SERIALIZABLE READ ONLY;
SET LOCAL statement_timeout='10s';
SET LOCAL lock_timeout='3s';
SET LOCAL TIME ZONE 'UTC';
SELECT json_build_object(
 'actor',current_user,'session',session_user,'database',current_database(),
 'read_only',current_setting('transaction_read_only'),
 'event',(SELECT row_to_json(e) FROM (
   SELECT event_id,release_commit,blocked_at,recovered_at
   FROM runtime.account_ws_technical_resume_events
   WHERE trading_account_id='ta-853ac5fcd58185697396d33cd57459fa'
     AND account_connector_id='ac-ec57819f875f1bfd929a382d6dc8a125'
   ORDER BY event_id DESC LIMIT 1) e));
"""
    result = subprocess.run([
        "/usr/sbin/runuser", "-u", "postgres", "--", "/usr/lib/postgresql/16/bin/psql",
        "-X", "-w", "-h", "/var/run/postgresql", "-p", "5432", "-U", "postgres",
        "-d", "cripta", "-qAt", "-v", "ON_ERROR_STOP=1", "--single-transaction", "--file=-",
    ], input=sql, capture_output=True, check=False, timeout=30, cwd="/",
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PGCONNECT_TIMEOUT": "5"})
    _need(result.returncode == 0 and 0 < len(result.stdout) <= 4096,
          "LINEAGE_RECOVERY_EVENT_READ")
    row = json.loads(result.stdout)
    event = row.get("event")
    _need((row.get("actor"), row.get("session"), row.get("database"), row.get("read_only"))
          == ("postgres", "postgres", "cripta", "on") and isinstance(event, dict)
          and type(event.get("event_id")) is int and event["event_id"] > 0
          and event["release_commit"] == journal["release"]
          and datetime.fromisoformat(event["blocked_at"]) ==
          datetime.fromisoformat(journal["blocked_at"]), "LINEAGE_RECOVERY_EVENT")
    unit = member.processes[0].unit
    started = int(_ctl("show", unit, "-p", "ExecMainStartTimestampMonotonic", "--value").strip())
    elapsed = time.monotonic_ns() // 1000 - started
    _need(started > 0 and elapsed >= 0, "LINEAGE_RECOVERY_PROCESS_START")
    process_start = datetime.now(UTC) - timedelta(microseconds=elapsed)
    _need(process_start <= datetime.fromisoformat(event["blocked_at"])
          <= datetime.fromisoformat(event["recovered_at"]) <= datetime.now(UTC),
          "LINEAGE_RECOVERY_EVENT_INVOCATION")
    return {**event, "process_started_at": process_start.isoformat()}


def _collect_current_lineage(
    *, module: Any, stage: Any, adapter: Any, prior: Any, inventory: Any,
    collect: Callable[[], Any], shadow_sha256: str, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None], state_root: Path,
) -> dict[str, str]:
    """Independent role and continuous current-process acceptance; no service action."""
    from component_registry_receipts import canonical, parse

    members = {m.component: m for m in inventory}
    observer_member, recovery_member = (members[c] for c in
                                        ("ENTRY_OBSERVER", "RUNTIME_RECOVERY_SUPERVISOR"))
    scope = stage.registered_component_scope()
    observer = module._verified_adapter(
        stage, "component_dependency_observer", stage._load_observer_dependency,
        reviewed_main, git_bytes, state_root,
    )
    roots = {c: stage._COMPONENTS / scope[c][0] / "releases" / members[c].source_commit
             for c in _LINEAGE_TARGETS}
    dependencies = {c: adapter.parent / members[c].dependency_digest for c in _LINEAGE_TARGETS}
    # All 24 current process bindings plus the existing evidence neighbor.
    units = {p.unit for m in inventory for p in m.processes}
    units.add("cripta-gateway-prearm@evidence.service")
    def neighbors() -> dict[str, Any]:
        return {u: _neighbor_unit(u) for u in sorted(units)}

    baseline_neighbors = neighbors()
    boot_path = Path("/proc/sys/kernel/random/boot_id")
    boot_id = boot_path.read_text().strip()
    processes = {c: _lineage_process(members[c]) for c in _LINEAGE_TARGETS}
    inventory_hash = module.inventory_digest(inventory)
    observer_root = roots["ENTRY_OBSERVER"]
    observer_dep = dependencies["ENTRY_OBSERVER"]
    observer_plan = {"source_commit": observer_member.source_commit,
                     "producer_commit": members["MARKET_SOURCE"].source_commit}
    recovery_owner = stage._OWNERS["RUNTIME_RECOVERY_SUPERVISOR"]
    recovery_unit = recovery_member.processes[0].unit
    writer_fields = dict(line.split("=", 1) for line in _ctl(
        "show", recovery_unit, "-p", "User", "-p", "Group", "-p", "ProtectSystem",
        "-p", "ReadWritePaths",
    ).splitlines() if "=" in line)
    journal_raw = stage._successor_writer_state(
        writer_fields, journal=stage._RECOVERY_JOURNAL,
        uid=pwd.getpwnam("cripta").pw_uid, gid=grp.getgrnam("cripta").gr_gid,
    )
    journal = json.loads(journal_raw)
    _need(journal.get("phase") == "COMPLETE"
          and journal.get("reason") == "SCOPED_TECHNICAL_LATCH_CLEARED",
          "LINEAGE_RECOVERY_JOURNAL")
    event = _lineage_recovery_event(stage, recovery_member, journal)
    sql = git_bytes("show", recovery_member.source_commit + ":" + stage._WS_SQL_PATH)
    schema_sha = stage._run_ws_schema_program(
        sql, sql, "check_unchanged", record=lambda *args, **kwargs: None,
    )
    recovery_before = stage._next_monitor_status(recovery_owner)
    _need(recovery_before.get("journal_sha256") == _hash(journal_raw)
          and recovery_before["evidence"]["sub_ws_technical"]["state"] == "NO_LATCH"
          and recovery_before["release"] == journal["release"], "LINEAGE_RECOVERY_BASELINE")

    timing = _release_timing(reviewed_main, git_bytes, "ENTRY_OBSERVER")
    started_at = datetime.now(UTC)
    begin = time.monotonic()
    previous = begin
    max_gap = 0.0
    initial = last = None
    first_pub = last_pub = first_mtime = last_mtime = samples = 0
    while True:
        source_check()
        _need(boot_path.read_text().strip() == boot_id and neighbors() == baseline_neighbors
              and all(_lineage_process(members[c]) == processes[c] for c in _LINEAGE_TARGETS),
              "LINEAGE_NEIGHBOR_OR_PROCESS_DRIFT")
        status = stage._binding_status(observer._OWNER)
        current = observer.run_probe(observer_dep, observer_root, observer._RUNNING_DB)
        publication = observer.sample(
            observer_plan, current, status, started=time.time()-30, now=time.time(),
        )
        observer.prove_owner(current["owners"][0], observer_member.processes[0].pid)
        observer.prove_owner(current["source_owners"][0], members["MARKET_SOURCE"].processes[0].pid)
        recovery = stage._next_monitor_status(recovery_owner)
        mtime = stage._ws_file_observation(
            recovery, recovery_before, started=time.time()-25, previous=last_mtime,
        )
        liveness = recovery["evidence"]["sub_ws_liveness"]
        _need(liveness.get("state") == "OBSERVED_WITHIN_BUDGET"
              and type(liveness.get("age_seconds")) in (int, float)
              and 0 <= liveness["age_seconds"] <= 60, "LINEAGE_RECOVERY_LIVENESS")
        now = time.monotonic()
        _need(now-begin <= timing.total_seconds, "LINEAGE_STABILITY_DEADLINE")
        if initial is None:
            initial = current
            first_pub, first_mtime = publication, mtime
            started_at, begin = datetime.now(UTC), now
        else:
            _need(now-previous <= timing.max_sample_gap_seconds
                  and publication >= last_pub, "LINEAGE_SAMPLE_GAP_OR_REGRESSION")
            max_gap = max(max_gap, now-previous)
            observer.preserve(last, current)
        last, last_pub, last_mtime, previous = current, publication, mtime, now
        samples += 1
        if now-begin >= timing.stability_seconds:
            break
        time.sleep(timing.sample_seconds)
    ended_at = datetime.now(UTC)
    assert initial is not None and last is not None
    observer.running_progress(initial, last, now=time.time())
    _need(last_pub > first_pub and last_mtime-first_mtime >= 1770000,
          "LINEAGE_ROLE_PROGRESS")
    _need(stage._run_ws_schema_program(sql, sql, "check_unchanged",
                                       record=lambda *args, **kwargs: None) == schema_sha,
          "LINEAGE_SCHEMA_DRIFT")
    event_after = _lineage_recovery_event(stage, recovery_member, journal)
    _need({k: v for k, v in event_after.items() if k != "process_started_at"} ==
          {k: v for k, v in event.items() if k != "process_started_at"},
          "LINEAGE_RECOVERY_EVENT_DRIFT")
    _need(module.inventory_digest(collect()) == inventory_hash
          and neighbors() == baseline_neighbors
          and all(_lineage_process(members[c]) == processes[c] for c in _LINEAGE_TARGETS)
          and stage._next_monitor_status(recovery_owner)["journal_sha256"] == _hash(journal_raw),
          "LINEAGE_FINAL_DRIFT")
    source_check()
    selected = parse(prior.index)
    window = {"started_at": started_at.isoformat(), "ended_at": ended_at.isoformat(),
              "seconds": previous-begin, "samples": samples, "max_gap_seconds": max_gap}
    roles = {
        "ENTRY_OBSERVER": {
            "state": "R06_PG_NO_ORDER_SOURCE_ONLY",
            "source_session_id": initial["source"]["source_session_id"],
            "first_publication": first_pub, "last_publication": last_pub,
            "initial_checkpoint_sha256": _hash(canonical(initial["rows"])),
            "terminal_checkpoint_sha256": _hash(canonical(last["rows"])),
            "history_preserved": True, "unique_owner_verified": True,
        },
        "RUNTIME_RECOVERY_SUPERVISOR": {
            "state": "OBSERVE_ONLY", "journal_sha256": _hash(journal_raw),
            "schema_sha256": schema_sha, "event_id": event["event_id"],
            "release": event["release_commit"], "blocked_at": event["blocked_at"],
            "recovered_at": event["recovered_at"],
            "process_started_at": event["process_started_at"],
            "first_mtime_ms": first_mtime, "last_mtime_ms": last_mtime,
            "liveness_max_age_seconds": 60, "no_dispatch": True,
        },
    }
    _need(initial["source"]["source_session_id"] == last["source"]["source_session_id"],
          "LINEAGE_SOURCE_EPOCH")
    store = adapter._writer.receipts
    result = {}
    for component in sorted(_LINEAGE_TARGETS):
        entry = selected["members"][component]
        result[component] = store.record_lineage_proof(canonical({
            "schema": 1, "state": "CURRENT_INVOCATION_ACCEPTED", "component": component,
            "release": entry["release"], "prior_generation": prior.generation_id,
            "prior_receipt_sha256": entry["receipt_digest"], "shadow_sha256": shadow_sha256,
            "reviewed_main": reviewed_main, "inventory_sha256": inventory_hash,
            "boot_id": boot_id, "process": processes[component],
            "selection_journal_sha256": members[component].selection_journal_sha256,
            "window": window, "role": roles[component],
            "neighbors_sha256": _hash(canonical(baseline_neighbors)),
            "activation_authority": False, "financial_readiness": "NOT_CHECKED_HERE",
        }))
    return result


def _commit_lineage_plan(
    *, adapter: Any, module: Any, prior: bytes, plan: Any, key: str,
    collect: Callable[[], Any], source_check: Callable[[], None],
) -> str:
    """Same-artifact selection has no mechanical actuator; recover from actual DB state."""
    from component_registry_receipts import canonical, digest, parse

    writer = adapter._writer
    store, db = writer.receipts, writer.database
    candidate = plan.index
    before, after = parse(prior), parse(candidate)
    _need(plan.previous_generation == before["generation_id"] and plan.rollback_of is None
          and {k: v["release"] for k, v in before["members"].items()} ==
          {k: v["release"] for k, v in after["members"].items()}, "LINEAGE_PLAN_SCOPE")
    fence = canonical({
        "schema": 1, "previous_generation": before["generation_id"],
        "previous_index_digest": digest(prior), "candidate_generation": plan.generation_id,
        "candidate_index_digest": digest(candidate),
    })
    marker = canonical({"schema": 1, "request_sha256": key, "index_sha256": digest(candidate)})

    def physical(index: bytes) -> Any:
        source_check()
        observed, pids = module.selected_readback(
            index, collect(), store, observation_only=True,
        )
        _need(observed == index, "LINEAGE_PHYSICAL_INDEX")
        adapter._loaded(index, pids)
        source_check()
        return pids

    def verify_candidate_proofs() -> None:
        from component_registry_writer import plan_lineage

        rows = {m.component: m for m in collect()}
        for c, proof in plan_lineage(plan).items():
            module.verify_lineage_invocation(rows[c], store.read_lineage_proof(
                proof, after["members"][c]["release"],
            ))

    source_check()
    observed = db.observe(plan.generation_id)
    terminal = store.transition_phase(key, "terminal")
    if observed.active == candidate:
        _need(observed.candidate == ("ACTIVE", plan.previous_generation, None)
              and store.transition_phase(key, "commit-intent") == marker,
              "LINEAGE_COMMIT_HISTORY")
        _need(observed.activation_evidence == ({
            "index_digest": digest(candidate), "previous": plan.previous_generation,
            "rollback_of": None,
        },), "LINEAGE_ACTIVATION_EVENT")
        pids = physical(candidate)
        if store.pending() is not None:
            _need(store.pending() == fence, "LINEAGE_FENCE")
            _need(adapter.reconcile(verified_physical_index=candidate, loaded_pids=pids)
                  == "ACTIVATED", "LINEAGE_RECONCILE")
        _need(writer.selected_plan() == plan, "LINEAGE_TERMINAL_GRAPH")
        outcome = canonical({"schema": 1, "result": "ACTIVATED",
                             "index_sha256": digest(candidate)})
        _need(terminal is None or terminal == outcome, "LINEAGE_TERMINAL_HISTORY")
        store.record_transition_phase(key, "terminal", outcome)
        return "ACTIVATED"
    _need(observed.active == store.active() == prior
          and observed.candidate in (None, ("PREPARED", plan.previous_generation, None))
          and not observed.activation_evidence, "LINEAGE_PRIOR_OUTCOME")
    pids = physical(prior)
    rolled_back = canonical({"schema": 1, "result": "NOT_ACTIVATED",
                             "index_sha256": digest(prior)})
    if terminal is not None:
        _need(terminal == rolled_back and store.pending() is None
              and observed.candidate == ("PREPARED", plan.previous_generation, None),
              "LINEAGE_ROLLBACK_HISTORY")
        store.verify_selected_delivery(prior)
        return "NOT_ACTIVATED"
    if store.pending() is not None:
        _need(store.pending() == fence and observed.candidate ==
              ("PREPARED", plan.previous_generation, None), "LINEAGE_FENCE")
        # A known uncommitted outcome restores the exact prior projection.
        _need(adapter.reconcile(verified_physical_index=prior, loaded_pids=pids)
              == "NOT_ACTIVATED", "LINEAGE_ROLLBACK")
    if store.transition_phase(key, "commit-intent") is not None:
        _need(store.transition_phase(key, "commit-intent") == marker
              and observed.candidate == ("PREPARED", plan.previous_generation, None),
              "LINEAGE_COMMIT_HISTORY")
        store.verify_selected_delivery(prior)
        store.record_transition_phase(key, "terminal", rolled_back)
        return "NOT_ACTIVATED"
    verify_candidate_proofs()
    if observed.candidate is None:
        adapter.prepare(plan)
    else:
        store.verify_index(candidate)
        db.verify_candidate(plan, prior)
    # Complete all durable admission checks before opening the pending fence.
    pids = physical(candidate)
    adapter.begin_activation(plan)
    _need(store.pending() == fence, "LINEAGE_FENCE")
    store.verify_delivery_fence(prior, candidate)
    db.verify_candidate(plan, prior)
    try:
        pids = physical(candidate)
    except Exception:
        # No commit intent exists, so a fresh prior readback can restore the fence.
        old_pids = physical(prior)
        _need(adapter.reconcile(verified_physical_index=prior, loaded_pids=old_pids)
              == "NOT_ACTIVATED", "LINEAGE_ROLLBACK")
        raise
    store.record_transition_phase(key, "commit-intent", marker)
    _need(adapter.activate(plan, verified_physical_index=candidate, loaded_pids=pids)
          == "ACTIVATED", "LINEAGE_ACTIVATION")
    physical(candidate)
    _need(writer.selected_plan() == plan, "LINEAGE_TERMINAL_GRAPH")
    store.record_transition_phase(key, "terminal", canonical({
        "schema": 1, "result": "ACTIVATED", "index_sha256": digest(candidate),
    }))
    return "ACTIVATED"


def _accept_current_component_lineage(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, lock_path: Path,
) -> str:
    """Only the reviewed fixed two-component request may close initial restrictions."""
    request = json.loads(raw)
    _need(isinstance(request, dict)
          and set(request) == {"schema_version", "operation", "shadow_sha256", "prior_generation"}
          and type(request["schema_version"]) is int and request["schema_version"] == 6
          and request["operation"] == "ACCEPT_CURRENT_COMPONENT_LINEAGE"
          and isinstance(request["shadow_sha256"], str)
          and _DIGEST.fullmatch(request["shadow_sha256"]) is not None
          and request["prior_generation"] == "initial-865-20261214",
          "LINEAGE_REQUEST")
    source_check()
    key = _hash(raw)
    _need(_reviewed_request_bytes(reviewed_main, key, git_bytes) == raw, "LINEAGE_SOURCE")
    if lock_path == _SHARED_RELEASE_LOCK and not os.path.lexists(lock_path):
        # /run is recreated on boot. Restore the existing canonical transient
        # lock before entering the lineage rail; no registry mutation occurs
        # until the lock identity and non-blocking flock are verified below.
        _ensure_shared_release_lock(lock_path)
    _protected(state_root, directory=True)
    lock = _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        held = os.fstat(fd)
        _need((held.st_dev, held.st_ino) == (lock.st_dev, lock.st_ino), "LINEAGE_LOCK")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        module, stage = _load_registry_inventory(
            reviewed_main, git_bytes, source_check, state_root, lock_path, fd,
        )
        with module._pinned_preinitial_inventory(state_root, backup_root):
            adapter = _load_registry_writer(reviewed_main, git_bytes, source_check,
                                            state_root, lock_path, fd)
            from component_registry_peer import decode_plan, wire_plan
            from component_registry_receipts import canonical, parse
            from component_registry_writer import build_lineage_acceptance_plan, plan_admission

            writer = adapter._writer
            store = writer.receipts

            def collect() -> Any:
                return _collect_registry_inventory(
                    reviewed_main, git_bytes, source_check, state_root, backup_root,
                    lock_path, fd, observation_only=True,
                )

            intent = store.transition_phase(key, "intent")
            if intent is None:
                prior = writer.selected_plan()
                _need(prior.generation_id == request["prior_generation"]
                      and set(plan_admission(prior)) == _LINEAGE_TARGETS,
                      "LINEAGE_PRIOR_SCOPE")
                inventory = collect()
                index, pids = module.selected_readback(
                    prior.index, inventory, store, observation_only=True,
                )
                adapter._loaded(index, pids)
                shadow = module._protected_read(
                    state_root / ("registry-shadow-" + request["shadow_sha256"] + ".json"),
                    4 * 1024 * 1024,
                )
                _lineage_shadow(shadow, expected=request["shadow_sha256"], prior=prior,
                                inventory=inventory, module=module, reviewed_main=reviewed_main,
                                git_bytes=git_bytes)
                proofs = _collect_current_lineage(
                    module=module, stage=stage, adapter=adapter, prior=prior, inventory=inventory,
                    collect=collect, shadow_sha256=request["shadow_sha256"],
                    reviewed_main=reviewed_main, git_bytes=git_bytes,
                    source_check=source_check, state_root=state_root,
                )
                plan = build_lineage_acceptance_plan(
                    prior=prior, generation_id="lineage-" + key, proof_sha256=proofs,
                )
                _need(set(proofs) == _LINEAGE_TARGETS and not plan_admission(plan),
                      "LINEAGE_ACCEPTANCE_SCOPE")
                prior_index = prior.index
                store.record_transition_phase(key, "intent", canonical({
                    "schema": 1, "request_sha256": key, "prior": parse(prior_index),
                    "plan": wire_plan(plan),
                }))
            else:
                saved = parse(intent)
                _need(set(saved) == {"schema", "request_sha256", "prior", "plan"}
                      and saved["schema"] == 1 and saved["request_sha256"] == key,
                      "LINEAGE_INTENT")
                prior_index, plan = canonical(saved["prior"]), decode_plan(saved["plan"])
                _need(plan.generation_id == "lineage-" + key
                      and plan.previous_generation == request["prior_generation"]
                      and parse(prior_index)["generation_id"] == plan.previous_generation
                      and not plan_admission(plan),
                      "LINEAGE_INTENT_SCOPE")
                from component_registry_writer import plan_lineage

                _need(set(plan_lineage(plan)) == _LINEAGE_TARGETS, "LINEAGE_INTENT_PROOFS")
            result = _commit_lineage_plan(
                adapter=adapter, module=module, prior=prior_index, plan=plan, key=key,
                collect=collect, source_check=source_check,
            )
            _need(result == "ACTIVATED", "LINEAGE_NOT_ACTIVATED")
            print("REGISTRY_LINEAGE_ACCEPTED=" + _json({
                "generation_id": plan.generation_id, "components": sorted(_LINEAGE_TARGETS),
                "index_sha256": _hash(plan.index), "financial_readiness": "NOT_CHECKED_HERE",
                "activation_authority": False, "runtime_reinstalled": False,
            }).decode("ascii"), flush=True)
            return "COMPONENT_RUNTIME_ACCEPTED"
    finally:
        os.close(fd)


def _parse_initial_registry_request(raw: bytes) -> str:
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RuntimeError("REGISTRY_INITIAL_REQUEST") from None
    _need(isinstance(value, dict)
          and set(value) == {"schema_version", "operation", "generation_id"}
          and type(value.get("schema_version")) is int and value["schema_version"] == 6
          and value.get("operation") == "ACTIVATE_INITIAL_COMPONENT_REGISTRY"
          and value.get("generation_id") == _INITIAL_REGISTRY_GENERATION,
          "REGISTRY_INITIAL_REQUEST")
    return _INITIAL_REGISTRY_GENERATION


def _run_initial_registry_activation(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, lock_path: Path,
) -> str:
    generation_id = _parse_initial_registry_request(raw)
    source_check()
    _need(_reviewed_request_bytes(reviewed_main, _hash(raw), git_bytes) == raw,
          "REGISTRY_INITIAL_SOURCE")
    _protected(state_root, directory=True)
    _protected(lock_path)
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    os.set_inheritable(lock_fd, False)
    try:
        held, current = os.fstat(lock_fd), _protected(lock_path)
        _need((held.st_dev, held.st_ino) == (current.st_dev, current.st_ino),
              "REGISTRY_INITIAL_LOCK_DRIFT")
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        module, _stage = _load_registry_inventory(
            reviewed_main, git_bytes, source_check, state_root, lock_path, lock_fd,
        )
        with module._pinned_preinitial_inventory(state_root, backup_root):
            result = _activate_initial_registry(
                reviewed_main, git_bytes, source_check, state_root, backup_root,
                lock_path, lock_fd, generation_id=generation_id, request_sha256=_hash(raw),
            )
        _need(result in ("COMPONENT_REGISTRY_INITIAL_ACCEPTED",
                         "COMPONENT_REGISTRY_INITIAL_TRANSITIONAL_ACCEPTED"),
              "REGISTRY_INITIAL_TERMINAL")
        source_check()
        return result
    finally:
        os.close(lock_fd)

def _verify_prior_successor(
    plan: dict[str, Any], main: str, git_bytes: Callable[..., bytes],
    state_root: Path, units: tuple[str, ...],
) -> Path:
    """Admit only the exact previously accepted component, never legacy by guess."""
    prior_raw = _private_request_at(plan["prior_request_commit"], git_bytes)
    prior = parse_request(prior_raw)
    prior_sha = _hash(prior_raw)
    journal = state_root / ("component-" + prior_sha + ".jsonl")
    _protected(journal)
    _need(0 < journal.stat().st_size <= 16 * 1024 * 1024, "SUCCESSOR_JOURNAL_BOUNDS")
    events = [json.loads(line) for line in journal.read_bytes().splitlines()]
    _need(bool(events), "SUCCESSOR_PRIOR_RECEIPT")
    last = events[-1]
    prior_main = last.get("reviewed_main")
    _need(last.get("phase") == "COMPONENT_RELEASE_COMMITTED"
          and last.get("installed") == plan["baseline"]
          and isinstance(prior_main, str) and _SHA.fullmatch(prior_main) is not None
          and any(row.get("phase") == "ADMISSION"
                  and row.get("request_sha256") == prior_sha for row in events),
          "SUCCESSOR_PRIOR_RECEIPT")
    git_bytes("merge-base", "--is-ancestor", prior_main, main)
    try:
        verified_prior_raw = _private_request_at(prior_main, git_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RuntimeError("COMPONENT_HOST_SUCCESSOR_PRIOR_REQUEST_DRIFT") from None
    _need(verified_prior_raw == prior_raw, "SUCCESSOR_PRIOR_REQUEST_DRIFT")
    verify_successor_prior_plan(plan, prior, prior_main)
    verify_source_scope(prior, prior_main, git_bytes)
    root = component_release_root("PRIVATE_RUNTIME", plan["baseline"])
    marker = root.parent.parent / "COMPONENT_INSTALLED_COMMIT"
    _protected(marker)
    _need(marker.read_bytes() == (plan["baseline"] + "\n").encode("ascii"),
          "SUCCESSOR_INSTALLED_IDENTITY_DRIFT")
    manifest_path = root / "COMPONENT_MANIFEST.json"
    _protected(manifest_path)
    manifest = manifest_path.read_bytes()
    _need(_hash(manifest) == last.get("artifact_sha256"), "SUCCESSOR_PRIOR_ARTIFACT_DRIFT")
    files = _candidate_files(prior, plan["helper_commit"], git_bytes, root)
    _verify_artifact(root, files, plan["dependency_fingerprint"], manifest)
    for unit in units:
        _loaded(unit, root, _PRIVATE, commit=plan["baseline"])
        _need(SystemdComponentBindings._read(SystemdComponentBindings._path(unit))
              == pinned_binding("PRIVATE_RUNTIME", unit, plan["baseline"]),
              "SUCCESSOR_PRIOR_BINDING_DRIFT")
    return root


def _advance_component_marker(marker: Path, old: str, new: str, gid: int) -> None:
    """Atomic compare-and-swap after accepted cutover; no speculative overwrite."""
    _need(_SHA.fullmatch(old) is not None and _SHA.fullmatch(new) is not None
          and old != new, "SUCCESSOR_MARKER_SHA")
    expected = (old + "\n").encode("ascii")
    target = (new + "\n").encode("ascii")
    _protected(marker.parent, directory=True)
    info = _protected(marker)
    _need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o440
          and marker.read_bytes() == expected, "SUCCESSOR_MARKER_COMPARE")
    fd, name = tempfile.mkstemp(prefix=".component-marker-", dir=marker.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            os.fchown(out.fileno(), 0, gid)
            os.fchmod(out.fileno(), 0o440)
            out.write(target)
            out.flush()
            os.fsync(out.fileno())
        _protected(marker)
        _need(marker.read_bytes() == expected, "SUCCESSOR_MARKER_COMPARE")
        os.replace(tmp, marker)
        _syncdir(marker.parent)
        _protected(marker)
        _need(marker.read_bytes() == target, "SUCCESSOR_MARKER_READBACK")
    finally:
        tmp.unlink(missing_ok=True)


def _accepted_private_root(
    raw: bytes, plan: dict[str, Any], events: list[dict[str, Any]],
    reviewed_main: str, git_bytes: Callable[..., bytes], units: tuple[str, ...],
) -> Path:
    """Re-attest a completed release, not a new private startup or trading proof."""
    last = events[-1]
    accepted_main = last.get("reviewed_main")
    _need(last.get("phase") == "COMPONENT_RELEASE_COMMITTED"
          and last.get("installed") == plan["payload"]
          and isinstance(accepted_main, str) and _SHA.fullmatch(accepted_main) is not None
          and any(row.get("phase") == "ADMISSION"
                  and row.get("request_sha256") == _hash(raw) for row in events),
          "PRIVATE_ACCEPTED_RECEIPT_DRIFT")
    git_bytes("merge-base", "--is-ancestor", accepted_main, reviewed_main)
    try:
        accepted_raw = _private_request_at(accepted_main, git_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RuntimeError("COMPONENT_HOST_PRIVATE_ACCEPTED_REQUEST_DRIFT") from None
    _need(accepted_raw == raw, "PRIVATE_ACCEPTED_REQUEST_DRIFT")
    root = component_release_root("PRIVATE_RUNTIME", plan["payload"])
    marker = root.parent.parent / "COMPONENT_INSTALLED_COMMIT"
    _protected(marker)
    _need(marker.read_bytes() == (plan["payload"] + "\n").encode("ascii"),
          "INSTALLED_IDENTITY_DRIFT")
    manifest_path = root / "COMPONENT_MANIFEST.json"
    _protected(manifest_path)
    manifest = manifest_path.read_bytes()
    _need(_hash(manifest) == last.get("artifact_sha256"), "PRIVATE_ACCEPTED_ARTIFACT_DRIFT")
    helper_main = plan["helper_commit"] if plan["schema_version"] == 2 else accepted_main
    files = _candidate_files(plan, helper_main, git_bytes, root)
    _verify_artifact(root, files, plan["dependency_fingerprint"], manifest)
    for unit in units:
        _loaded(unit, root, _PRIVATE, commit=plan["payload"])
        _need(SystemdComponentBindings._read(SystemdComponentBindings._path(unit))
              == pinned_binding("PRIVATE_RUNTIME", unit, plan["payload"]),
              "PRIVATE_ACCEPTED_BINDING_DRIFT")
    return root


def _match_accepted_neighbor_transition(
    saved: dict[str, Any], current: dict[str, Any], *,
    plan: dict[str, Any], prior_units: dict[str, Any],
    processes: dict[str, Any], dependent_verified: bool,
) -> bool:
    """Only a receipt-proven worker successor and its exact dependent restart.

    The current transaction still compares its complete live snapshot. This
    function compares two historical generations, never drops a live gate.
    """
    if _neighbor_prior_matches(saved, current):
        return True
    units = ("cripta-private-runtime.service",
             "cripta-private-runtime@" + plan["sub_account"] + ".service")
    dependent = "cripta-universal-entry-consumer@" + plan["sub_account"] + ".service"
    changed = {*units, dependent}
    if (plan["schema_version"] != 2 or not dependent_verified
            or set(prior_units) != set(processes) or set(processes) != set(units)
            or not changed <= set(saved["units"]) or not changed <= set(current["units"])):
        return False
    def unchanged(snapshot: dict[str, Any]) -> dict[str, Any]:
        return {**snapshot, "units": {
            k: v for k, v in snapshot["units"].items() if k not in changed
        }}
    if not _neighbor_prior_matches(unchanged(saved), unchanged(current)):
        return False
    old_root = str(component_release_root("PRIVATE_RUNTIME", plan["baseline"]))
    new_root = str(component_release_root("PRIVATE_RUNTIME", plan["payload"]))
    for unit in units:
        old, new = saved["units"][unit], current["units"][unit]
        prior = prior_units[unit]
        proof = processes[unit]
        old_proc, new_proc = old.get("process"), new.get("process")
        if not isinstance(old_proc, dict) or not isinstance(new_proc, dict):
            return False
        if (set(old) != set(new)
                or _static_unit(prior["unit"]) != {
                    k: v for k, v in old.items() if k not in ("process", "config_sha256")
                }
                or old["WorkingDirectory"] != old_root or old_proc["cwd"] != old_root
                or new["WorkingDirectory"] != new_root or new_proc["cwd"] != new_root
                or proof["commit"] != plan["payload"] or proof["cwd"] != new_root
                or str(proof["pid"]) != new["MainPID"] or proof["ticks"] != new_proc["start_ticks"]
                or proof["restarts"] != "0" or new["NRestarts"] != "0"
                or old["MainPID"] == new["MainPID"]
                or int(new_proc["start_ticks"]) <= int(old_proc["start_ticks"])
                or new_proc["exe"] != old_proc["exe"]
                or new["ExecStart"] != old["ExecStart"].replace(old_root, new_root)):
            return False
        allowed = {"MainPID", "WorkingDirectory", "ExecStart", "process", "config_sha256"}
        if any(old[k] != new[k] for k in old if k not in allowed):
            return False
        binding = str(SystemdComponentBindings._path(unit))
        old_binding = pinned_binding("PRIVATE_RUNTIME", unit, plan["baseline"])
        new_binding = pinned_binding("PRIVATE_RUNTIME", unit, plan["payload"])
        if (prior["binding_hex"] != old_binding.hex()
                or old["config_sha256"].get(binding) != _hash(old_binding)
                or new["config_sha256"] != {**old["config_sha256"], binding: _hash(new_binding)}):
            return False
    old, new = saved["units"][dependent], current["units"][dependent]
    old_proc, new_proc = old.get("process"), new.get("process")
    if not isinstance(old_proc, dict) or not isinstance(new_proc, dict):
        return False
    return (
        set(old) == set(new) and old["MainPID"] != new["MainPID"]
        and old["NRestarts"] == new["NRestarts"] == "0"
        and int(new_proc["start_ticks"]) > int(old_proc["start_ticks"])
        and {k: v for k, v in old_proc.items() if k != "start_ticks"}
        == {k: v for k, v in new_proc.items() if k != "start_ticks"}
        and all(old[k] == new[k] for k in old if k not in ("MainPID", "process"))
    )


def _historical_neighbor_matcher(
    raw: bytes, plan: dict[str, Any], events: list[dict[str, Any]],
    backup_root: Path,
) -> Callable[[dict[str, Any], dict[str, Any]], bool]:
    """Build from the protected, already re-attested terminal private receipt."""
    def matches(saved: dict[str, Any], current: dict[str, Any]) -> bool:
        if _neighbor_prior_matches(saved, current):
            return True
        if plan["schema_version"] != 2:
            return False
        admissions = [row for row in events if row.get("phase") == "ADMISSION"]
        stability = [row for row in events if row.get("phase") == "PRIVATE_STABILITY_PROVEN"]
        last = events[-1]
        _need(bool(admissions) and bool(stability)
              and admissions[-1]["main"] == last["reviewed_main"]
              and stability[-1]["seconds"] >= 1800
              and events.index(stability[-1]) > events.index(admissions[-1]),
              "HISTORICAL_PRIVATE_ACCEPTANCE")
        backup = _attempt_backup(backup_root, _hash(raw), len(admissions))
        _protected(backup, directory=True)
        path = backup / "manifest.json"
        _protected(path)
        manifest = json.loads(path.read_bytes())
        _need(manifest["reviewed_main"] == last["reviewed_main"]
              and manifest["request_sha256"] == _hash(raw)
              and manifest["candidate_sha256"] == last["artifact_sha256"],
              "HISTORICAL_PRIVATE_BACKUP_DRIFT")
        units = ("cripta-private-runtime.service",
                 "cripta-private-runtime@" + plan["sub_account"] + ".service")
        prior_units = {}
        for unit in units:
            path = backup / (unit + ".prior.json")
            _protected(path)
            prior_units[unit] = json.loads(path.read_bytes())
        legacy_commit = _GLOBAL.read_text().strip()
        _need(_SHA.fullmatch(legacy_commit) is not None
              and (_LEGACY / "current").resolve() == _LEGACY / "releases" / legacy_commit,
              "HISTORICAL_DEPENDENT_BASELINE")
        dependent = "cripta-universal-entry-consumer@" + plan["sub_account"] + ".service"
        dependent_verified = (
            _dependent_identity(dependent, _LEGACY / "releases" / legacy_commit, legacy_commit)
            == manifest["dependent_identity"]
        )
        return _match_accepted_neighbor_transition(
            saved, current, plan=plan, prior_units=prior_units,
            processes=stability[-1]["processes"], dependent_verified=dependent_verified,
        )
    return matches


_SELECTOR_PATH = "operations/infrastructure/component_release_request.json"

# Request authority and Git source authority are intentionally distinct.
# Only the verified controller may bind its protected operational history.
_REQUEST_HISTORY: ContextVar[Callable[[str, str], bytes | None] | None] = ContextVar(
    "reviewed_release_request_history", default=None,
)


@contextmanager
def _pinned_request_history(lookup: Callable[[str, str], bytes | None]) -> Iterator[None]:
    """Bind one verified job ledger reader; never virtualize Git operations."""
    _need(_REQUEST_HISTORY.get() is None, "REQUEST_HISTORY_ALREADY_BOUND")
    token = _REQUEST_HISTORY.set(lookup)
    try:
        yield
    finally:
        _REQUEST_HISTORY.reset(token)


def _reviewed_request_bytes(
    main: str, request_sha256: str, git_bytes: Callable[..., bytes],
) -> bytes:
    """Exact protected operational intent, or the genuine legacy Git request.

    The caller still verifies ancestry, request digest/legacy batch child,
    admission, sealed artifact and outcome. An intent is not acceptance.
    A corrupt operational record never falls back to a Git selector.
    """
    lookup = _REQUEST_HISTORY.get()
    if lookup is not None:
        _need(isinstance(main, str) and _SHA.fullmatch(main) is not None
              and isinstance(request_sha256, str) and _DIGEST.fullmatch(request_sha256) is not None,
              "REQUEST_HISTORY_IDENTITY")
        raw = lookup(main, request_sha256)
        if raw is not None:
            _need(isinstance(raw, bytes) and 0 < len(raw) <= 4096
                  and _hash(raw) == request_sha256, "REQUEST_HISTORY_DRIFT")
            return raw
    return git_bytes("show", main + ":" + _SELECTOR_PATH)


# Fixed registry, never a path/module/unit supplied by a request. A known
# component without a complete adapter must fail before any host mutation.
_SELECTED_PAYLOADS = {
    "PRIVATE_RUNTIME": "operations/infrastructure/component_release_private_runtime_request.json",
    "ENTRY_OBSERVER": "operations/infrastructure/component_release_observer_request.json",
}
_KNOWN_COMPONENTS = frozenset({
    "PRIVATE_RUNTIME", "ENTRY_OBSERVER", "MARKET_SOURCE", "ENTRY", "EXIT",
    "DISPATCHER", "GATEWAY", "DASHBOARD_PRESENTATION",
})


def _component_selector(raw: bytes) -> dict[str, Any] | None:
    _need(len(raw) <= 16384, "REQUEST_BOUNDS")
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("schema_version") != 4:
        return None
    _need(type(value["schema_version"]) is int, "SELECTED_COMPONENT_SCHEMA")
    component = value.get("component")
    _need(isinstance(component, str) and component in _KNOWN_COMPONENTS,
          "SELECTED_COMPONENT_SCOPE")
    _need(component in _SELECTED_PAYLOADS, "SELECTED_COMPONENT_ADAPTER_NOT_IMPLEMENTED")
    fields = {"schema_version", "component", "request_sha256"}
    if component == "ENTRY_OBSERVER":
        fields |= {"sub_account", "historical_private_request_commit"}
    _need(set(value) == fields and isinstance(value["request_sha256"], str)
          and _DIGEST.fullmatch(value["request_sha256"]) is not None,
          "SELECTED_COMPONENT_IDENTITY")
    if component == "ENTRY_OBSERVER":
        _need(isinstance(value["sub_account"], str)
              and _SUB.fullmatch(value["sub_account"]) is not None
              and isinstance(value["historical_private_request_commit"], str)
              and _SHA.fullmatch(value["historical_private_request_commit"]) is not None,
              "SELECTED_COMPONENT_IDENTITY")
    return value


def _selected_payload(selection: dict[str, Any], main: str,
                      git_bytes: Callable[..., bytes]) -> bytes:
    path = _SELECTED_PAYLOADS[selection["component"]]
    raw = git_bytes("show", main + ":" + path)
    _need(len(raw) <= 16384 and _hash(raw) == selection["request_sha256"],
          "SELECTED_COMPONENT_DIGEST")
    return raw


def _private_request_at(main: str, git_bytes: Callable[..., bytes]) -> bytes:
    """Preserve historical direct request bytes and new selector identity."""
    raw = git_bytes("show", main + ":" + _SELECTOR_PATH)
    selection = _component_selector(raw)
    if selection is not None:
        _need(selection["component"] == "PRIVATE_RUNTIME", "HISTORICAL_PRIVATE_REQUEST_SCOPE")
        raw = _selected_payload(selection, main, git_bytes)
    parse_request(raw)
    return raw


def _selected_observer_request(raw: bytes) -> dict[str, Any] | None:
    _need(len(raw) <= 16384, "REQUEST_BOUNDS")
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("schema_version") != 3:
        return None
    _need(type(value["schema_version"]) is int
          and set(value) == {"schema_version", "component", "request_sha256",
                             "sub_account", "historical_private_request_commit"}
          and value["component"] == "ENTRY_OBSERVER",
          "SELECTED_COMPONENT_SCOPE")
    _need(isinstance(value["request_sha256"], str)
          and _DIGEST.fullmatch(value["request_sha256"]) is not None
          and isinstance(value["sub_account"], str)
          and _SUB.fullmatch(value["sub_account"]) is not None
          and isinstance(value["historical_private_request_commit"], str)
          and _SHA.fullmatch(value["historical_private_request_commit"]) is not None,
          "SELECTED_COMPONENT_IDENTITY")
    return value


def _run_selected_observer(
    raw: bytes, selection: dict[str, Any], *, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, lock_path: Path,
) -> str:
    """The same verified management entrypoint and exclusive release lock."""
    request_path = "operations/infrastructure/component_release_request.json"
    sub = selection["sub_account"]
    _protected(state_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        source_check()
        _need(git_bytes("show", reviewed_main + ":" + request_path) == raw,
              "SELECTED_COMPONENT_REQUEST_DRIFT")
        observer_raw = _selected_payload(selection, reviewed_main, git_bytes)
        matcher: Callable[[dict[str, Any], dict[str, Any]], bool] | None = None

        def historical_neighbors(saved: dict[str, Any], current: dict[str, Any]) -> bool:
            nonlocal matcher
            if _neighbor_prior_matches(saved, current):
                return True
            if matcher is None:
                # Only an observed historical neighbor change needs the
                # intervening component release receipt. Never repeat its
                # live signed startup or deploy it again.
                prior_main = selection["historical_private_request_commit"]
                git_bytes("merge-base", "--is-ancestor", prior_main, reviewed_main)
                prior_raw = _private_request_at(prior_main, git_bytes)
                plan = parse_request(prior_raw)
                _need(plan["sub_account"] == sub, "HISTORICAL_PRIVATE_ACCOUNT")
                journal = state_root / ("component-" + _hash(prior_raw) + ".jsonl")
                info = _protected(journal)
                _need(0 < info.st_size <= 16 * 1024 * 1024, "HISTORICAL_PRIVATE_JOURNAL")
                events = [json.loads(line) for line in journal.read_bytes().splitlines()]
                _need(bool(events), "HISTORICAL_PRIVATE_JOURNAL")
                units = ("cripta-private-runtime.service",
                         "cripta-private-runtime@" + sub + ".service")
                _accepted_private_root(prior_raw, plan, events, reviewed_main, git_bytes, units)
                matcher = _historical_neighbor_matcher(prior_raw, plan, events, backup_root)
            return matcher(saved, current)

        adapter = _load_observer_adapter(reviewed_main, git_bytes, state_root)
        return str(adapter.run_observer_release(
            observer_raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, state_root=state_root, backup_root=backup_root,
            sub=sub, historical_neighbors=historical_neighbors,
            timing=_release_timing(reviewed_main, git_bytes, "ENTRY_OBSERVER"),
        ))
    finally:
        os.close(fd)


def _load_dependency_prepare(
    reviewed_main: str, git_bytes: Callable[..., bytes], state_root: Path,
) -> Any:
    """Load only fixed reviewed modules in the controller's protected closure."""
    closure = Path(__file__).resolve().parent
    _need(_component_closure_matches(closure, state_root), "DEPENDENCY_CLOSURE_IDENTITY")
    _protected(closure, directory=True)
    names = ("component_dependency_closure", "component_dependency_prepare")
    for name in names:
        _need(name not in sys.modules, "DEPENDENCY_MODULE_PREEXISTING")
        data = git_bytes("show", reviewed_main + ":operations/infrastructure/" + name + ".py")
        _need(0 < len(data) <= 1024 * 1024, "DEPENDENCY_MODULE_BOUNDS")
        compile(data, name, "exec")
        _write(closure / (name + ".py"), data, 0, 0o400)
    for name in names:
        module = importlib.import_module(name)
        _need(Path(module.__file__).resolve() == closure / (name + ".py"),
              "DEPENDENCY_MODULE_IDENTITY")
    return sys.modules[names[-1]]


def _registry_transition_required(state_root: Path, raw: bytes) -> bool:
    """The old mechanical route cannot bypass an existing registry selection/fence."""
    root = state_root / "component-registry"
    if not os.path.lexists(root):
        return False
    _protected(root, directory=True)
    return any(os.path.lexists(root / name) for name in (
        "active.json", "pending.json", "transition-" + _hash(raw) + "-intent.json",
    ))


def _load_registry_schema(reviewed_main: str, git_bytes: Callable[..., bytes]) -> Any:
    name = "component_registry_schema"
    closure = Path(__file__).resolve().parent
    _need(name not in sys.modules, "REGISTRY_SCHEMA_MODULE_PREEXISTING")
    data = git_bytes("show", reviewed_main + ":operations/infrastructure/" + name + ".py")
    _need(0 < len(data) <= 128 * 1024, "REGISTRY_SCHEMA_MODULE_BOUNDS")
    compile(data, name, "exec")
    _write(closure / (name + ".py"), data, 0, 0o400)
    module = importlib.import_module(name)
    _need(Path(module.__file__).resolve() == closure / (name + ".py"),
          "REGISTRY_SCHEMA_MODULE_IDENTITY")
    return module


def _preinitial_activation_receipt(
    raw: bytes, selection: dict[str, Any], plan: dict[str, Any], *, reviewed_main: str,
    git_bytes: Callable[..., bytes], boot_id: str,
) -> dict[str, Any]:
    """A protected diagnostic receipt binds an artifact, not a generation."""
    key = selection["preinitial_observation_sha256"]
    _need(0 < len(raw) <= 4 * 1024 * 1024 and _hash(raw) == key,
          "PREINITIAL_ACTIVATION_RECEIPT_HASH")
    body = json.loads(raw)
    _need(isinstance(body, dict) and body.get("schema_version") == 1
          and body.get("state") == "PREINITIAL_EVIDENCE_OBSERVED"
          and body.get("boot_id") == boot_id and bool(boot_id)
          and all(body.get(k) is False for k in (
              "activation_authority", "registry_written", "runtime_behavior_verified",
              "full_shadow_verified",
          )), "PREINITIAL_ACTIVATION_RECEIPT_SCOPE")
    main = body.get("reviewed_main")
    _need(isinstance(main, str) and _SHA.fullmatch(main) is not None,
          "PREINITIAL_ACTIVATION_SOURCE")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    observed = _reviewed_request_bytes(main, body["request_sha256"], git_bytes)
    _need(_hash(observed) == body.get("request_sha256"), "PREINITIAL_ACTIVATION_SOURCE")
    refs = _preinitial_references(json.loads(observed))
    component = plan["component"]
    _need(component in ("ENTRY_OBSERVER", "GATEWAY") and selection["component"] == component
          and any(all(ref[k] == selection[k] for k in ref) for ref in refs),
          "PREINITIAL_ACTIVATION_PREPARATION")
    physical = body.get("physical_inventory")
    _need(isinstance(physical, list) and len(physical) == 23
          and len({m["component"] for m in physical}) == 23
          and sum(len(m["processes"]) for m in physical) == 24
          and _hash(_json(physical)) == body.get("inventory_sha256")
          and body.get("declared_lane_count") == 28, "PREINITIAL_ACTIVATION_INVENTORY")
    members = {m["component"]: m for m in physical}
    _need(component in members and "PRIVATE_RUNTIME" in members,
          "PREINITIAL_ACTIVATION_MEMBERS")
    prior = members[component]
    _need(prior["source_commit"] == plan["baseline_commit"]
          and prior["artifact_digest"] == plan["prior_manifest_sha256"]
          and prior["dependency_digest"] == plan["dependency_digest"],
          "PREINITIAL_ACTIVATION_PRIOR")
    groups = body["groups"]
    for name in ("remaining_replay", "remaining_live", "exit_private_proof",
                 "account_health", "market", "owner_health"):
        _need(groups[name]["state"] == "OBSERVED", "PREINITIAL_ACTIVATION_GROUP:" + name)
    prepared = groups[component + "_prepared_private_proof"]
    _need(prepared["state"] == "OBSERVED" and prepared["evidence_scope"] == "PREPARED_ISOLATED",
          "PREINITIAL_ACTIVATION_CANDIDATE_GROUP")
    proof = prepared["evidence"]
    _need(proof["evidence_kind"] == "PREPARED_PRIVATE_PROOF_ENDPOINT"
          and proof["consumer"] == component and proof["lane"] == "private-proof"
          and proof["inventory_sha256"] == body["inventory_sha256"]
          and proof["prepare_receipt_sha256"] == selection["prepare_receipt_sha256"]
          and proof["candidate_loaded"] is False and proof["activation_authority"] is False
          and proof["registry_written"] is False and proof["trading_effect"] == "NONE",
          "PREINITIAL_ACTIVATION_CANDIDATE_PROOF")
    return body


def _preinitial_observer_process(
    body: dict[str, Any], prepared_pid: int,
) -> tuple[int, str]:
    """Resolve an explicitly re-attested prior invocation, not an artifact PID."""
    members = [m for m in body["physical_inventory"] if m["component"] == "ENTRY_OBSERVER"]
    _need(len(members) == 1 and len(members[0]["processes"]) == 1,
          "PREINITIAL_OBSERVER_PROCESS")
    process = members[0]["processes"][0]
    pid, ticks, restarts = (process.get(k) for k in ("pid", "start_ticks", "n_restarts"))
    _need(type(prepared_pid) is int and prepared_pid > 0
          and process.get("unit") == "cripta-universal-entry-observer.service"
          and type(pid) is int and pid > 0 and isinstance(ticks, str) and ticks.isdigit()
          and type(restarts) is int and restarts == 0, "PREINITIAL_OBSERVER_PROCESS")
    proof = body["groups"]["ENTRY_OBSERVER_prepared_private_proof"]["evidence"]
    evidence = proof.get("prior_process_revalidation")
    if pid == prepared_pid:
        _need(evidence is None, "PREINITIAL_OBSERVER_PROCESS")
    else:
        _need(evidence == {
            "kind": "SAME_RELEASE_REATTESTED", "prepared_pid": prepared_pid,
            "observed_pid": pid, "start_ticks": ticks, "n_restarts": restarts,
        }, "PREINITIAL_OBSERVER_PROCESS")
    return pid, ticks


def _verified_preinitial_observer_process(
    selection: dict[str, Any], plan: dict[str, Any], prepared_pid: int, *,
    reviewed_main: str, git_bytes: Callable[..., bytes], state_root: Path, boot_id: str,
) -> tuple[int, str]:
    """Read the exact protected observation, including historical boot on readback."""
    _need(plan["component"] == "ENTRY_OBSERVER"
          and plan.get("observer_successor_mode") == "RUNNING", "PREINITIAL_OBSERVER_PROCESS")
    key = selection["preinitial_observation_sha256"]
    _need(isinstance(key, str) and _DIGEST.fullmatch(key) is not None,
          "PREINITIAL_ACTIVATION_RECEIPT_HASH")
    path = state_root / ("registry-preinitial-" + key + ".json")
    info = _protected(path)
    _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600
          and 0 < info.st_size <= 4 * 1024 * 1024, "PREINITIAL_ACTIVATION_RECEIPT_MODE")
    receipt = _read_evidence(path, 4 * 1024 * 1024, expected=info)
    body = _preinitial_activation_receipt(
        receipt, selection, plan, reviewed_main=reviewed_main, git_bytes=git_bytes, boot_id=boot_id,
    )
    return _preinitial_observer_process(body, prepared_pid)


def _preinitial_source_scope(
    plan: dict[str, Any], reviewed_main: str, git_bytes: Callable[..., bytes],
) -> None:
    component = plan["component"]
    helper = "operations/monitoring/r06_entry_resume.py"
    expected = set(_SHARED)
    if component == "ENTRY_OBSERVER":
        _need(plan.get("observer_successor_mode") == "RUNNING", "PREINITIAL_OBSERVER_MODE")
        expected.add(helper)
        _need(git_bytes("show", plan["source_commit"] + ":" + helper)
              == git_bytes("show", reviewed_main + ":" + helper),
              "PREINITIAL_OBSERVER_HELPER_DRIFT")
    else:
        _need(component == "GATEWAY", "PREINITIAL_ACTIVATION_COMPONENT")
    changed = set(git_bytes("diff", "--no-renames", "--name-only", "-z",
                            plan["baseline_commit"], plan["source_commit"], "--")
                  .decode().split("\0")) - {""}
    _need(changed == expected, "PREINITIAL_ACTIVATION_SOURCE_DELTA")


def _preinitial_callbacks(
    selection: dict[str, Any], plan: dict[str, Any], *, request_sha256: str,
    target_manifest: str, guard: Callable[[], None],
) -> tuple[Callable[[str, str, str], None] | None, Callable[..., dict[str, str]] | None]:
    """One exact artifact pair; same immutable evidence for both directions."""
    old, target = plan["baseline_commit"], plan["source_commit"]
    prior_manifest = plan["prior_manifest_sha256"]
    component = plan["component"]

    def ordinary(owner: str, baseline: str, commit: str) -> None:
        guard()
        _need((owner, baseline, commit) == (component, old, target),
              "PREINITIAL_ACTIVATION_COMPATIBILITY_SCOPE")

    def observer(**fields: Any) -> dict[str, str]:
        guard()
        direction = fields.get("direction")
        _need(direction in ("FORWARD", "ROLLBACK"), "PREINITIAL_ACTIVATION_DIRECTION")
        previous, selected, before, after = (
            (old, target, prior_manifest, target_manifest) if direction == "FORWARD"
            else (target, old, target_manifest, prior_manifest)
        )
        _need(fields == {
            "component": "ENTRY_OBSERVER", "request_sha256": request_sha256,
            "direction": direction, "previous": previous, "target": selected,
            "previous_manifest_sha256": before, "target_manifest_sha256": after,
        }, "PREINITIAL_ACTIVATION_HANDOFF_SCOPE")
        return {
            "previous_manifest_sha256": before, "target_manifest_sha256": after,
            "observation_sha256": selection["preinitial_observation_sha256"],
            "prepare_receipt_sha256": selection["prepare_receipt_sha256"],
        }

    _need(component in ("ENTRY_OBSERVER", "GATEWAY"), "PREINITIAL_ACTIVATION_COMPONENT")
    return (None, observer) if component == "ENTRY_OBSERVER" else (ordinary, None)


def _run_preinitial_successor_locked(
    raw: bytes, selection: dict[str, Any], prepared: bytes, plan: dict[str, Any], *,
    reviewed_main: str, request_reviewed_main: str | None = None,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, lock_path: Path, lock_fd: int,
    actuate: Callable[..., str],
) -> str:
    """Locked prerequisite only: never prepare/activate a registry generation."""
    from dataclasses import asdict

    request_main = request_reviewed_main or reviewed_main
    key = _hash(raw)
    component = plan["component"]
    boot = Path("/proc/sys/kernel/random/boot_id")
    boot_id = boot.read_text().strip()
    path = state_root / ("registry-preinitial-" + selection["preinitial_observation_sha256"] + ".json")
    info = _protected(path)
    _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600
          and 0 < info.st_size <= 4 * 1024 * 1024, "PREINITIAL_ACTIVATION_RECEIPT_MODE")
    receipt = _read_evidence(path, 4 * 1024 * 1024, expected=info)
    body = _preinitial_activation_receipt(
        receipt, selection, plan, reviewed_main=reviewed_main, git_bytes=git_bytes, boot_id=boot_id,
    )
    _preinitial_source_scope(plan, reviewed_main, git_bytes)

    def guard() -> None:
        source_check()
        held, current = os.fstat(lock_fd), _protected(lock_path)
        _need((held.st_dev, held.st_ino) == (current.st_dev, current.st_ino),
              "PREINITIAL_ACTIVATION_LOCK")
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root = state_root / "component-registry"
        _need(not _registry_transition_required(state_root, raw),
              "PREINITIAL_ACTIVATION_GENERATION_FENCE")
        if os.path.lexists(root):
            _protected(root, directory=True)
            _need(not any(root.glob("transition-*-intent.json")),
                  "PREINITIAL_ACTIVATION_TRANSITION_FENCE")
        _need(boot.read_text().strip() == boot_id
              and _protected(path).st_ino == info.st_ino
              and path.read_bytes() == receipt, "PREINITIAL_ACTIVATION_RECEIPT_DRIFT")

    guard()
    module, stage = _load_registry_inventory(
        reviewed_main, git_bytes, source_check, state_root, lock_path, lock_fd,
    )
    schema = _load_registry_schema(reviewed_main, git_bytes)
    schema.verify_preinitial_empty(stage)
    stem = ("observer-successor-" if component == "ENTRY_OBSERVER" else "successor-activation-") + key
    journal, backup = state_root / (stem + ".jsonl"), backup_root / stem
    resume = os.path.lexists(journal) or os.path.lexists(backup)
    _need(not resume or (os.path.lexists(journal) and os.path.lexists(backup)),
          "PREINITIAL_ACTIVATION_OUTCOME_RECONCILE")
    if _JOB_ACTIVATION_RECONCILE.get():
        _require_job_activation_journal(raw, journal, backup, request_main)
    with module._pinned_preinitial_inventory(state_root, backup_root):
        _load_registry_shadow_verifiers(
            reviewed_main, git_bytes, source_check, state_root, lock_path, lock_fd,
        )
        artifact = module.prepared_registry_artifact(
            stage, selection=selection, prepared=prepared, reviewed_main=reviewed_main,
            git_bytes=git_bytes, state_root=state_root, backup_root=backup_root,
        )
        proof = body["groups"][component + "_prepared_private_proof"]["evidence"]
        members = {m["component"]: m for m in body["physical_inventory"]}
        _need(proof["prior_release"] == module._observed_release(members[component])
              and proof["candidate_release"] == asdict(artifact.release)
              and proof["provider_release"] == module._observed_release(members["PRIVATE_RUNTIME"])
              and artifact.receipt_digest == selection["prepare_receipt_sha256"],
              "PREINITIAL_ACTIVATION_ARTIFACT")
        if not resume:
            inventory = module.collect_inventory(
                stage=stage, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root, backup_root=backup_root,
                lock_path=lock_path, lock_fd=lock_fd, observation_only=True,
            )
            _need(module.inventory_digest(inventory) == body["inventory_sha256"],
                  "PREINITIAL_ACTIVATION_PHYSICAL_DRIFT")
            # The fresh collector retains strict PID checks for every owner
            # except a fully re-attested same-release Observer predecessor.
            from component_registry_private_proof_collector import collect_prepared_private_proof

            fresh = collect_prepared_private_proof(
                stage=stage, selection=selection, prepared=prepared, reviewed_main=reviewed_main,
                git_bytes=git_bytes, source_check=source_check, state_root=state_root,
                backup_root=backup_root, inventory=inventory, observed_at=datetime.now(UTC),
            )
            _need(all(fresh[k] == proof[k] for k in (
                "prior_release", "candidate_release", "provider_release", "source_blobs", "probe",
                "inventory_sha256", "prepare_receipt_sha256",
            )) and fresh.get("prior_process_revalidation") == proof.get("prior_process_revalidation"),
                  "PREINITIAL_ACTIVATION_UPSTREAM_DRIFT")
        else:
            # Existing mechanical journal owns target reconciliation.
            # Other registered invocations must still be the observed ones.
            _protected(journal)
            _protected(backup, directory=True)
            for name, member in members.items():
                if name == component:
                    continue
                for process in member["processes"]:
                    fields = _unit(process["unit"])
                    pid = process["pid"]
                    ticks = (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]
                    _need(fields["MainPID"] == str(pid) and fields["ActiveState"] == "active"
                          and fields["SubState"] == "running"
                          and fields["NRestarts"] == str(process["n_restarts"])
                          and ticks == process["start_ticks"], "PREINITIAL_ACTIVATION_NEIGHBOR_DRIFT")
    # The anchored read-only context is closed before mechanical mutation.
    guard()
    compatibility, admission = _preinitial_callbacks(
        selection, plan, request_sha256=key, target_manifest=artifact.release.artifact_digest,
        guard=guard,
    )
    try:
        result = actuate(compatibility, admission, preinitial=True)
    except RuntimeError as exc:
        if _JOB_ACTIVATION_RECEIPT.get() is None or str(exc) not in (
            "COMPONENT_DEPLOY_FAILED_ROLLBACK_VERIFIED",
            "COMPONENT_DEPENDENCY_BIND_FAILED_ROLLBACK_VERIFIED",
        ):
            raise
        # Only these existing exact adapter outcomes plus the subsequently
        # read protected terminal rollback journal may close the job.
        result = "COMPONENT_GENERATION_ROLLED_BACK"
    guard()
    schema.verify_preinitial_empty(stage)
    _need(result in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ALREADY_ACCEPTED",
                     "COMPONENT_GENERATION_ROLLED_BACK"), "PREINITIAL_ACTIVATION_TERMINAL")
    capture = _JOB_ACTIVATION_RECEIPT.get()
    if capture is not None:
        with module._pinned_preinitial_inventory(state_root, backup_root):
            anchor = module._preinitial_inventory_anchor(journal)
            _need(anchor is not None and anchor.path == state_root, "JOB_ACTIVATION_JOURNAL_ROOT")
            journal_info = anchor.inspect(journal)
            _need(journal_info.st_gid == 0 and stat.S_IMODE(journal_info.st_mode) == 0o600,
                  "JOB_ACTIVATION_JOURNAL_MODE")
            stored = anchor.read(journal, 16 * 1024 * 1024, expected=journal_info)
            key = _job_activation_journal_outcome(raw, stored, result, plan, request_main)
        guard()
        capture(raw, result, key)
    return result


def _registry_successor_evidence(
    *, adapter: Any, scope: dict[str, str], request_sha256: str, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None], state_root: Path,
    backup_root: Path, lock_path: Path, lock_fd: int, saved_transition: Any,
    selection: dict[str, Any], prepared: bytes,
) -> Any:
    """Permanent route: actual inventory and saved graph, never a request-supplied plan.

    Fresh endpoint attestation is a separate prerequisite. Missing evidence
    cannot be replaced by semantic declarations or legacy commit equality.
    """
    module, stage = _load_registry_inventory(
        reviewed_main, git_bytes, source_check, state_root, lock_path, lock_fd,
    )

    def collect() -> Any:
        # The selected graph can contain an explicitly sealed transitional
        # member. Collect under the same pinned read rail used for initial
        # registration; selected_readback rejects any new unsealed admission.
        with module._pinned_preinitial_inventory(state_root, backup_root):
            return _collect_registry_inventory(
                reviewed_main, git_bytes, source_check, state_root, backup_root, lock_path,
                lock_fd, observation_only=True,
            )

    def attest_candidate(*, selected: Any, inventory: Any) -> Any:
        artifact = module.prepared_registry_artifact(
            stage, selection=selection, prepared=prepared, reviewed_main=reviewed_main,
            git_bytes=git_bytes, state_root=state_root, backup_root=backup_root,
        )
        module.verify_prepared_registry_prior(artifact, inventory)
        source_check()
        catalogue = _load_registry_shadow_verifiers(
            reviewed_main, git_bytes, source_check, state_root, lock_path, lock_fd,
        )
        proof = module.attest_reviewed_candidate(
            selected, artifact, catalogue, request_sha256=request_sha256,
            reviewed_main=reviewed_main, git_bytes=git_bytes,
        )
        if artifact.release.component_id in ("ENTRY_MAIN", "ENTRY_SUB"):
            from dataclasses import asdict

            current = json.loads(selected.index)
            component = artifact.release.component_id
            stage._entry_registry_preflight(
                candidate=asdict(artifact.release),
                prior=current["members"][component]["release"],
                generation_id=selected.generation_id,
            )
            source_check()
        return proof

    return module.build_transition_evidence(
        adapter=adapter, scope=scope, request_sha256=request_sha256, collect=collect,
        saved_transition=saved_transition, attest_candidate=attest_candidate,
    )


def _run_registry_successor_locked(
    raw: bytes, selection: dict[str, Any], prepared: bytes, plan: dict[str, Any], *,
    reviewed_main: str, request_reviewed_main: str | None = None,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, lock_path: Path, lock_fd: int,
    evidence: Callable[..., Any], actuate: Callable[..., str],
) -> str:
    """Fixed integration under the actuator's existing lock.

    Trusted controller code independently attests the reviewed graph and
    physical readback. The request cannot substitute a plan or a writer.
    """
    request_main = request_reviewed_main or reviewed_main
    source_check()
    receipt_path = state_root / ("successor-" + _hash(prepared) + ".json")
    info = _protected(receipt_path)
    _need(0 < info.st_size <= 4096, "REGISTRY_SUCCESSOR_RECEIPT_BOUNDS")
    receipt_raw = receipt_path.read_bytes()
    receipt = json.loads(receipt_raw)
    _need(_hash(receipt_raw) == selection["prepare_receipt_sha256"]
          and receipt.get("state") == "SEALED_SUCCESSOR_PREPARED"
          and receipt.get("request_sha256") == _hash(prepared)
          and receipt.get("component") == plan["component"]
          and receipt.get("source_commit") == plan["source_commit"]
          and receipt.get("prior_manifest_sha256") == plan["prior_manifest_sha256"]
          and receipt.get("dependency_digest") == plan["dependency_digest"]
          and receipt.get("activation_authority") is False
          and receipt.get("runtime_behavior_verified") is False
          and isinstance(receipt.get("manifest_sha256"), str)
          and _DIGEST.fullmatch(receipt["manifest_sha256"]) is not None,
          "REGISTRY_SUCCESSOR_RECEIPT")
    scope = {k: plan[k] for k in ("component", "baseline_commit", "source_commit",
                                  "prior_manifest_sha256", "dependency_digest")}
    scope["manifest_sha256"] = receipt["manifest_sha256"]
    adapter = _load_registry_writer(
        reviewed_main, git_bytes, source_check, state_root, lock_path, lock_fd,
    )
    key = _hash(raw)
    saved_transition = adapter.saved_transition(key, scope)
    candidate, readback = evidence(
        adapter=adapter, scope=dict(scope), request_sha256=key, reviewed_main=reviewed_main,
        git_bytes=git_bytes, source_check=source_check, state_root=state_root,
        backup_root=backup_root, lock_path=lock_path, lock_fd=lock_fd,
        saved_transition=saved_transition,
        **({"selection": selection, "prepared": prepared}
           if evidence is _registry_successor_evidence else {}),
    )
    if saved_transition is not None:
        _need(candidate == saved_transition[0], "REGISTRY_SUCCESSOR_SAVED_PLAN_DRIFT")
        candidate = saved_transition[0]

    def guard() -> None:
        source_check()
        held, current = os.fstat(lock_fd), _protected(lock_path)
        _need((held.st_dev, held.st_ino) == (current.st_dev, current.st_ino)
              and receipt_path.read_bytes() == receipt_raw, "REGISTRY_SUCCESSOR_DRIFT")
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def apply(tx: Any) -> str:
        try:
            return actuate(tx.scoped_compatibility(scope), tx.observer_admission(key)
                           if scope["component"] == "ENTRY_OBSERVER" else None)
        except RuntimeError as exc:
            # Fixed mechanical owners emit these codes only after durable,
            # independently verified rollback. The registry transaction still
            # requires exact physical prior and DB/receipt reconciliation.
            if str(exc) not in (
                "SUCCESSOR_ROLLED_BACK", "COMPONENT_DEPLOY_FAILED_ROLLBACK_VERIFIED",
                "COMPONENT_DEPENDENCY_BIND_FAILED_ROLLBACK_VERIFIED",
            ):
                raise
            return "COMPONENT_GENERATION_ROLLED_BACK"

    guard()
    activation = adapter.transition_activation(candidate, readback)
    if _JOB_ACTIVATION_RECONCILE.get() and saved_transition is None:
        _need(activation.prove_unstarted(key), "JOB_REGISTRY_RECONCILE_INTENT_REQUIRED")
    result = activation.run(
        request_sha256=key, scope=scope, source_check=guard, actuate=apply,
    )
    _need(result in ("ACTIVATED", "NOT_ACTIVATED"), "REGISTRY_SUCCESSOR_TERMINAL")
    status = ("COMPONENT_RUNTIME_ACCEPTED" if result == "ACTIVATED"
              else "COMPONENT_GENERATION_ROLLED_BACK")
    capture = _JOB_ACTIVATION_RECEIPT.get()
    if capture is not None:
        terminal = adapter._writer.receipts.transition_phase(key, "terminal")
        _need(isinstance(terminal, bytes), "JOB_REGISTRY_TERMINAL_MISSING")
        guard()
        capture(raw, status, _job_registry_terminal_outcome(
            raw, terminal, result=result, scope=scope,
        ))
    return status


def run_component_release(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, lock_path: Path,
    compatibility_check: Callable[[str, str, str], None] | None = None,
    observer_admission: Callable[..., dict[str, str]] | None = None,
    registry_evidence: Callable[..., Any] | None = None,
) -> str:
    _need(os.geteuid() == 0, "ROOT_REQUIRED")
    value = json.loads(raw)
    if isinstance(value, dict) and value.get("schema_version") == 6:
        if value.get("operation") == "ACCEPT_CURRENT_COMPONENT_LINEAGE":
            _need(registry_evidence is None and compatibility_check is None
                  and observer_admission is None, "REGISTRY_LINEAGE_CALLBACK_SCOPE")
            return _accept_current_component_lineage(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root, backup_root=backup_root,
                lock_path=lock_path,
            )
        if value.get("operation") == "VERIFY_ACTIVE_COMPONENT_REGISTRY":
            _need(registry_evidence is None and compatibility_check is None
                  and observer_admission is None, "REGISTRY_ACTIVE_AUDIT_CALLBACK_SCOPE")
            return _verify_active_registry(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root,
                backup_root=backup_root, lock_path=lock_path,
            )
        if lock_path == _SHARED_RELEASE_LOCK and not os.path.lexists(lock_path):
            # The source-verified permanent controller owns this one
            # transient lock path. All existing actuator flock gates remain.
            source_check()
            _need(_reviewed_request_bytes(reviewed_main, _hash(raw), git_bytes) == raw,
                  "LOCK_BOOTSTRAP_SOURCE")
            _ensure_shared_release_lock(lock_path)
        if value.get("operation") == "ACTIVATE_INITIAL_COMPONENT_REGISTRY":
            _need(registry_evidence is None and compatibility_check is None
                  and observer_admission is None, "REGISTRY_INITIAL_CALLBACK_SCOPE")
            return _run_initial_registry_activation(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root,
                backup_root=backup_root, lock_path=lock_path,
            )
        if value.get("operation") in ("OBSERVE_COMPONENT_REGISTRY_INVENTORY",
                                      "OBSERVE_COMPONENT_REGISTRY_SHADOW"):
            _need(registry_evidence is None and compatibility_check is None
                  and observer_admission is None, "REGISTRY_OBSERVATION_CALLBACK_SCOPE")
            observe = (_observe_registry_inventory
                       if value["operation"] == "OBSERVE_COMPONENT_REGISTRY_INVENTORY"
                       else _observe_registry_shadow)
            return observe(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes, source_check=source_check,
                state_root=state_root, backup_root=backup_root, lock_path=lock_path,
            )
        adapter = _load_dependency_prepare(reviewed_main, git_bytes, state_root)
        if value.get("operation") in ("INSTALL_COMPONENT_REGISTRY_SCHEMA",
                                      "ROLLBACK_COMPONENT_REGISTRY_SCHEMA",
                                      "INSTALL_R06_DIRECTED_SCHEMA",
                                      "ROLLBACK_R06_DIRECTED_SCHEMA",
                                      "INSTALL_R06_PREINITIAL_SCHEMA",
                                      "ROLLBACK_R06_PREINITIAL_SCHEMA"):
            _need(registry_evidence is None and compatibility_check is None
                  and observer_admission is None, "REGISTRY_SCHEMA_OPERATION_SCOPE")
            module = _load_registry_schema(reviewed_main, git_bytes)
            return str(module.run(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root,
                backup_root=backup_root, lock_path=lock_path, adapter=adapter,
            ))
        repair = _JOB_EXIT_LINEAGE_REPAIR.get()
        if repair is None:
            return str(adapter.bind_dependency(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root,
                backup_root=backup_root, lock_path=lock_path,
                **({"compatibility_check": compatibility_check} if compatibility_check else {}),
                **({"observer_admission": observer_admission} if observer_admission else {}),
                **({"registry_evidence": registry_evidence} if registry_evidence else {}),
            ))
        with adapter._pinned_exit_lineage_repair(**repair):
            return str(adapter.bind_dependency(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root,
                backup_root=backup_root, lock_path=lock_path,
                **({"compatibility_check": compatibility_check} if compatibility_check else {}),
                **({"observer_admission": observer_admission} if observer_admission else {}),
                **({"registry_evidence": registry_evidence} if registry_evidence else {}),
            ))
    _need(registry_evidence is None, "REGISTRY_SUCCESSOR_OPERATION_SCOPE")
    if isinstance(value, dict) and value.get("schema_version") == 5:
        return str(_load_dependency_prepare(reviewed_main, git_bytes, state_root).prepare(
            raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, state_root=state_root, lock_path=lock_path,
        ))
    selection = _component_selector(raw)
    if selection is not None and selection["component"] == "PRIVATE_RUNTIME":
        # The reviewed selector chooses only this immutable payload. Keep
        # the historical journal keyed by the payload, not selector bytes.
        selector_raw = raw
        raw = _selected_payload(selection, reviewed_main, git_bytes)
        upstream_check = source_check

        def selected_source_check() -> None:
            upstream_check()
            _need(git_bytes("show", reviewed_main + ":" + _SELECTOR_PATH) == selector_raw
                  and _selected_payload(selection, reviewed_main, git_bytes) == raw,
                  "SELECTED_COMPONENT_REQUEST_DRIFT")

        source_check = selected_source_check
        selection = None
    elif selection is None:
        selection = _selected_observer_request(raw)
    if selection is not None:
        return _run_selected_observer(
            raw, selection, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, state_root=state_root, backup_root=backup_root,
            lock_path=lock_path,
        )
    plan = parse_request(raw)
    successor = plan["schema_version"] == 2
    source_check()
    gid = grp.getgrnam("cripta").gr_gid
    sub = plan["sub_account"]
    units = ("cripta-private-runtime.service", "cripta-private-runtime@" + sub + ".service")
    dependents = ("cripta-universal-entry-consumer@" + sub + ".service",)
    excluded = (*units, *dependents)
    journal = state_root / ("component-" + _hash(raw) + ".jsonl")
    _protected(state_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        source_check()
        if journal.exists():
            _protected(journal)
            events = [json.loads(line) for line in journal.read_bytes().splitlines()]
            _need(bool(events), "PRIVATE_JOURNAL_EMPTY")
            last = events[-1]
            if last["phase"] == "COMPONENT_RELEASE_COMMITTED":
                _accepted_private_root(
                    raw, plan, events, reviewed_main, git_bytes, units,
                )
                return "COMPONENT_ALREADY_ACCEPTED"
        # Only a pending Private Runtime cutover needs current candidate
        # source/rehearsal admission. Committed history is immutable evidence.
        verify_source_scope(plan, reviewed_main, git_bytes)
        verify_rehearsal(plan, git_bytes)
        timing = _release_timing(reviewed_main, git_bytes, "PRIVATE_RUNTIME")
        legacy_commit = _GLOBAL.read_text().strip()
        _need(_SHA.fullmatch(legacy_commit) is not None, "LEGACY_BASELINE_DRIFT")
        legacy = _LEGACY / "releases" / legacy_commit
        _need((_LEGACY / "current").resolve() == legacy, "LEGACY_BASELINE_DRIFT")
        prior_manifest_sha256 = None
        if successor:
            prior_root = _verify_prior_successor(plan, reviewed_main, git_bytes, state_root, units)
            # Exact predecessor closure/manifest was verified against its
            # accepted journal under this same exclusive release lock.
            prior_manifest_sha256 = _hash(
                (prior_root / "COMPONENT_MANIFEST.json").read_bytes(),
            )
        else:
            _need(legacy_commit == plan["baseline"], "LEGACY_BASELINE_DRIFT")
            prior_root = legacy
            for unit in units:
                _loaded(unit, prior_root, _PRIVATE, commit=plan["baseline"])
            for path in (_PRIVATE, *_SHARED):
                _need((prior_root / path).read_bytes()
                      == git_bytes("show", plan["baseline"] + ":" + path), "LEGACY_CODE_DRIFT")
        backup = _release_backup(
            "PRIVATE_RUNTIME", plan["baseline"], prior_manifest_sha256=prior_manifest_sha256,
        )
        helper_main = plan["helper_commit"] if successor else reviewed_main
        root, files, manifest = prepare_candidate(plan, helper_main, git_bytes, gid)
        _candidate_import(root)
        accounts = _wait_private_technical(sub, timing)
        neighbors = _neighbors(sub, excluded)
        previous = {unit: SystemdComponentBindings._read(
            SystemdComponentBindings._path(unit),
        ) for unit in units}
        _protected(backup_root, directory=True)
        request_sha = _hash(raw)
        dependent_identity = _dependent_identity(dependents[0], legacy, legacy_commit)
        marker = root.parent.parent / "COMPONENT_INSTALLED_COMMIT"
        if successor:
            _protected(marker)
            _need(marker.read_bytes() == (plan["baseline"] + "\n").encode("ascii"),
                  "SUCCESSOR_INSTALLED_IDENTITY_DRIFT")
        else:
            _need(not marker.exists(), "PRIOR_INSTALLED_MARKER_PRESENT")
        attempt = 1
        reuse_rollback = False
        if journal.exists():
            attempt = _reconcile_prior_attempt(
                journal, backup_root, request_sha, reviewed_main, previous, neighbors,
                dependent_identity, _hash(manifest),
            )
            prior_events = [json.loads(line) for line in journal.read_bytes().splitlines()]
            last_admission = max(i for i, row in enumerate(prior_events)
                                 if row["phase"] == "ADMISSION")
            reuse_rollback = verified_rollback_receipt(
                [row["phase"] for row in prior_events[last_admission:]],
            )
        backup_dir = _attempt_backup(backup_root, request_sha, attempt)
        backup_dir.mkdir(mode=0o700)
        _syncdir(backup_root)
        prior_bindings = {
            unit + ".prior.json": _json({
                "binding_hex": data.hex() if data is not None else None,
                "unit": _unit(unit),
            }) for unit, data in previous.items()
        }
        for name, data in prior_bindings.items():
            _write(backup_dir / name, data, 0, 0o600)
        backup_manifest = _json({
            "reviewed_main": reviewed_main, "request_sha256": _hash(raw),
            "candidate_sha256": _hash(manifest), "backup": backup, "neighbors": neighbors,
            "dependent_identity": dependent_identity,
        })
        _write(backup_dir / "manifest.json", backup_manifest, 0, 0o600)
        _syncdir(backup_dir)
        _verify_rollback_checkpoint(backup_dir, backup_manifest, prior_bindings)
        if attempt == 1:
            _write(journal, _json({"phase": "ADMISSION", "main": reviewed_main,
                                   "request_sha256": request_sha}) + b"\n", 0, 0o600)
            _syncdir(state_root)
        else:
            _record(journal, "ADMISSION", main=reviewed_main, request_sha256=request_sha,
                    attempt=attempt, prior_outcome="EXACT_ROLLBACK_RECONCILED",
                    prior_journal_sha256=_hash(journal.read_bytes()))

        def record(phase: str) -> None:
            _record(journal, phase)

        def check_neighbors(prior: object) -> None:
            _need(_neighbors(sub, excluded) == prior, "NEIGHBOR_DRIFT")

        def loaded_check(unit: str, candidate: bool) -> None:
            path, commit = (root, plan["payload"]) if candidate else (prior_root, plan["baseline"])
            _loaded(unit, path, _PRIVATE, commit=commit)

        def preflight() -> object:
            source_check()
            _verify_rollback_checkpoint(backup_dir, backup_manifest, prior_bindings)
            if successor:
                _need(_release_backup(
                    "PRIVATE_RUNTIME", plan["baseline"],
                    prior_manifest_sha256=prior_manifest_sha256,
                ) == backup, "ROLLBACK_REFERENCE_DRIFT")
            _verify_artifact(root, files, plan["dependency_fingerprint"], manifest)
            if successor:
                _protected(marker)
                _need(marker.read_bytes() == (plan["baseline"] + "\n").encode("ascii"),
                      "SUCCESSOR_INSTALLED_IDENTITY_DRIFT")
            check_neighbors(neighbors)
            return neighbors

        def scope_check() -> None:
            _wait_private_technical(sub, timing, accounts)

        io_binding = SystemdComponentBindings(
            component="PRIVATE_RUNTIME", units=units, commit=plan["payload"],
            previous=previous, previous_running=dict.fromkeys(units, True),
            preflight=preflight, loaded_check=loaded_check,
            signed_check=None, scope_check=scope_check,
            neighbor_check=check_neighbors, restart_dependents=dependents,
            dependent_identity=lambda unit: _dependent_identity(unit, legacy, legacy_commit),
        )

        def accept() -> None:
            identities = {unit: _loaded(unit, root, _PRIVATE, commit=plan["payload"])
                          for unit in units}
            scope_check()
            generation = _private_generation(sub)
            started = time.monotonic()
            window: float | None = started
            last = started
            while time.monotonic() - started < timing.total_seconds:
                time.sleep(timing.sample_seconds)
                for unit, identity in identities.items():
                    _need(_loaded(unit, root, _PRIVATE, commit=plan["payload"]) == identity,
                          "PRIVATE_PROCESS_DRIFT")
                check_neighbors(neighbors)
                io_binding.verify(candidate=True)
                _need(_private_generation(sub) == generation, "PRIVATE_PROCESS_DRIFT")
                now = time.monotonic()
                _need(now - last <= timing.max_sample_gap_seconds, "PRIVATE_SAMPLE_GAP")
                last = now
                sample = _private_technical_sample(sub, generation)
                if sample is None:
                    window = None
                    continue
                _need(sample == accounts, "PRIVATE_STATUS_ACCOUNT_DRIFT")
                if window is None:
                    window = now
                if now - window >= timing.stability_seconds:
                    _record(journal, "PRIVATE_STABILITY_PROVEN",
                            seconds=now-window, processes=identities, timing=timing.receipt(),
                            verification_scope="TECHNICAL",
                            recovery=_private_recovery_observation(root, accounts, generation))
                    return
            raise RuntimeError("COMPONENT_HOST_PRIVATE_STABILITY_TIMEOUT")

        if reuse_rollback:
            _record(journal, "COMPONENT_ROLLBACK_RECEIPT_REUSED",
                    artifact_sha256=_hash(manifest), prior_attempt=attempt - 1)
        result = transition_component(
            io_binding, record=record, accept=accept, exercise_rollback=not reuse_rollback,
            scope_only=True,
        )
        _need(result == "COMPONENT_RUNTIME_ACCEPTED", "ACCEPTANCE_INCOMPLETE")
        if successor:
            _record(journal, "COMPONENT_MARKER_SWITCH_INTENT",
                    previous=plan["baseline"], installed=plan["payload"])
            _advance_component_marker(marker, plan["baseline"], plan["payload"], gid)
        else:
            _write(marker, (plan["payload"] + "\n").encode("ascii"), gid)
            _syncdir(marker.parent)
        _record(journal, "COMPONENT_RELEASE_COMMITTED", installed=plan["payload"],
                artifact_sha256=_hash(manifest), reviewed_main=reviewed_main)
        return result
    finally:
        os.close(fd)
